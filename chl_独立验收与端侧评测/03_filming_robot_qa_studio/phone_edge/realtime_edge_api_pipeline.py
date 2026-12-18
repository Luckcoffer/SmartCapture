"""Zero-Lag 3-Thread Edge Vision Pipeline + Bidirectional External Command/Telemetry API.

Architecture:
- Thread 1 (`LatestFrameSlot` + Grabber): Decodes live H.264/RTSP/scrcpy/camera stream with
  `-fflags nobuffer -flags low_delay` into an atomic single-frame slot (`maxlen=1`), dropping stale
  frames immediately so queue backlog latency is permanently 0 ms.
- Thread 2 (`S1TrackingEngine`): Runs `HybridEdgeVisionTracker` (`VitTrack` ONNX @ < 5 ms/frame),
  enforces One-by-One Step closed-loop precondition gates (`composition_ready` before `record_clip`),
  and streams non-blocking UDP JSON `servo_delta` commands (`dx, dy, cmd_pan_deg, cmd_tilt_deg`) to
  external actuators (ESP32 2-DOF gimbal / ROS2 bridge / external controller).
- Thread 3 (`ExternalCommandAPIServer`): Exposes BOTH HTTP REST (`/api/v1/command`, `/api/v1/telemetry`,
  `/api/v1/events`, `/api/v1/health`) AND a low-latency UDP JSON command socket (`0.0.0.0:9876`) so
  any external planner, VLM node, or hardware MCU can send commands and receive structured receipts.
- Offline Export: Writes QA Studio V1.1 (`tracking_frames.csv`, `agent_events.json`) plus RLDS
  (`rlds_episode.jsonl`) step trajectories for downstream imitation learning (`ACT` / `SmolVLA`).
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:
    cv2 = None  # type: ignore
    HAS_CV2 = False

try:
    from phone_edge.vittrack_onnx import HybridEdgeVisionTracker, ensure_vittrack_model
except ImportError:
    from vittrack_onnx import HybridEdgeVisionTracker, ensure_vittrack_model  # type: ignore


class LatestFrameSlot:
    """Lock-protected single-slot buffer (ring-buffer size = 1) that overwrites unread stale frames."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._frame: Optional[np.ndarray] = None
        self._seq: int = 0
        self._captured_ts: float = 0.0
        self._last_consumed_seq: int = 0
        self.frames_pushed: int = 0
        self.frames_dropped_stale: int = 0
        self.closed: bool = False

    def push(self, frame: np.ndarray) -> int:
        with self._cond:
            if self._seq > self._last_consumed_seq:
                self.frames_dropped_stale += 1
            self._seq += 1
            self._frame = frame
            self._captured_ts = time.perf_counter()
            self.frames_pushed += 1
            self._cond.notify_all()
            return self._seq

    def pull_latest(self, last_seen_seq: int, timeout_sec: float = 0.2) -> Tuple[int, Optional[np.ndarray], float]:
        with self._cond:
            if self._seq <= last_seen_seq and not self.closed:
                self._cond.wait(timeout=timeout_sec)
            if self._seq <= last_seen_seq or self._frame is None:
                return last_seen_seq, None, 0.0
            self._last_consumed_seq = self._seq
            age_ms = (time.perf_counter() - self._captured_ts) * 1000.0
            return self._seq, self._frame, round(age_ms, 2)

    def peek_latest_frame(self) -> Optional[np.ndarray]:
        with self._lock:
            return None if self._frame is None else self._frame.copy()

    def close(self) -> None:
        with self._cond:
            self.closed = True
            self._cond.notify_all()


class UDPJsonCommandSender:
    """Non-blocking UDP JSON publisher for 30Hz gimbal servo deltas and step state events."""

    def __init__(self, target_host: Optional[str] = None, target_port: Optional[int] = None) -> None:
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setblocking(False)
        self._target: Optional[Tuple[str, int]] = (
            (target_host, int(target_port)) if target_host and target_port else None
        )
        self.packets_sent: int = 0
        self.send_errors: int = 0

    def set_target(self, host: str, port: int) -> None:
        with self._lock:
            self._target = (str(host), int(port))

    def get_target(self) -> Optional[Tuple[str, int]]:
        with self._lock:
            return self._target

    def send_json(self, payload: Dict[str, Any]) -> bool:
        with self._lock:
            target = self._target
        if target is None:
            return False
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self._sock.sendto(raw, target)
            self.packets_sent += 1
            return True
        except Exception:
            self.send_errors += 1
            return False

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass


class RealtimeEdgeVisionPipeline:
    """Coordinates LatestFrameSlot, VitTrack S1 loop, One-by-One Step gate, RLDS log, and External APIs."""

    def __init__(
        self,
        task_id: str = "20261216_B_EDGE_API001",
        route: str = "desktop_B",
        model_path: Optional[str] = None,
        sharpness_threshold: float = 45.0,
        udp_target: Optional[Tuple[str, int]] = None,
        pan_gain_deg: float = -28.0,
        tilt_gain_deg: float = -22.0,
        is_bgr_input: bool = True,
    ) -> None:
        self.task_id = task_id
        self.route = route
        self.sharpness_threshold = sharpness_threshold
        self.pan_gain_deg = pan_gain_deg
        self.tilt_gain_deg = tilt_gain_deg

        self.slot = LatestFrameSlot()
        self.tracker = HybridEdgeVisionTracker(
            model_path=model_path,
            track_id="target_01",
            is_bgr_input=is_bgr_input,
        )
        self.udp_sender = UDPJsonCommandSender(
            udp_target[0] if udp_target else None,
            udp_target[1] if udp_target else None,
        )

        self._state_lock = threading.Lock()
        self._start_t = time.perf_counter()
        self._running = False
        self._worker_thread: Optional[threading.Thread] = None

        self.phase: str = "front_logo"
        self.recording: bool = False
        self.aborted: bool = False
        self.arrived: bool = False
        self.latest_telemetry: Dict[str, Any] = {
            "schema": "filming_edge.v1.1",
            "task_id": self.task_id,
            "seq": 0,
            "phase": self.phase,
            "recording": False,
            "visible": False,
            "in_center": False,
            "composition_ready": False,
            "dx": 0.0,
            "dy": 0.0,
            "bbox": [0, 0, 0, 0],
            "confidence": 0.0,
            "sharpness": 0.0,
            "infer_ms": 0.0,
        }
        self.agent_events: List[Dict[str, Any]] = []
        self.tracking_history: List[Dict[str, Any]] = []
        self.rlds_steps: List[Dict[str, Any]] = []

    def _now_rel_sec(self) -> float:
        return round(time.perf_counter() - self._start_t, 3)

    def start_worker(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker_thread = threading.Thread(target=self._s1_loop, name="S1TrackingWorker", daemon=True)
        self._worker_thread.start()

    def stop_worker(self) -> None:
        self._running = False
        self.slot.close()
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)
        self.udp_sender.close()

    def push_frame(self, frame: np.ndarray) -> int:
        return self.slot.push(frame)

    def process_frame_once(self, frame: np.ndarray, seq: int = 1, frame_age_ms: float = 0.0) -> Dict[str, Any]:
        res = self.tracker.update(frame, sharpness_threshold=self.sharpness_threshold)
        rel_t = self._now_rel_sec()
        cmd_pan = round(float(res["dx"]) * self.pan_gain_deg, 2) if res["visible"] else 0.0
        cmd_tilt = round(float(res["dy"]) * self.tilt_gain_deg, 2) if res["visible"] else 0.0

        with self._state_lock:
            phase = self.phase
            is_rec = self.recording

        packet = {
            "schema": "filming_edge.servo.v1.1",
            "msg_type": "servo_delta",
            "task_id": self.task_id,
            "seq": seq,
            "ts_ms": int(time.time() * 1000),
            "timestamp_sec": rel_t,
            "phase": phase,
            "recording": is_rec,
            "backend": res["backend"],
            "s2_source": res["s2_source"],
            "visible": res["visible"],
            "in_center": res["in_center"],
            "readable": res["readable"],
            "composition_ready": res["composition_ready"],
            "dx": res["dx"],
            "dy": res["dy"],
            "bbox": res["bbox"],
            "confidence": res["confidence"],
            "sharpness": res["sharpness"],
            "infer_ms": res["infer_ms"],
            "frame_age_ms": frame_age_ms,
            "dropped_stale_frames": self.slot.frames_dropped_stale,
            "cmd_pan_deg": cmd_pan,
            "cmd_tilt_deg": cmd_tilt,
        }

        with self._state_lock:
            self.latest_telemetry = packet
            self.tracking_history.append(
                {
                    "timestamp_sec": rel_t,
                    "frame_idx": len(self.tracking_history),
                    "frame_width": res["frame_width"],
                    "frame_height": res["frame_height"],
                    "visible": 1 if res["visible"] else 0,
                    "bbox_x": res["bbox_x"],
                    "bbox_y": res["bbox_y"],
                    "bbox_w": res["bbox_w"],
                    "bbox_h": res["bbox_h"],
                    "center_x": res["center_x"],
                    "center_y": res["center_y"],
                    "confidence": res["confidence"],
                    "track_id": res["track_id"],
                    "view_label": phase if res["visible"] else "occluded",
                    "sharpness": res["sharpness"],
                    "readable": 1 if res["readable"] else 0,
                }
            )
            self.rlds_steps.append(
                {
                    "episode_id": self.task_id,
                    "step_idx": len(self.rlds_steps),
                    "is_first": len(self.rlds_steps) == 0,
                    "is_last": False,
                    "is_terminal": False,
                    "observation": {
                        "phase": phase,
                        "visible": res["visible"],
                        "bbox_xywh": res["bbox"],
                        "dx_dy": [res["dx"], res["dy"]],
                        "sharpness": res["sharpness"],
                        "confidence": res["confidence"],
                    },
                    "action": {
                        "cmd_pan_deg": cmd_pan,
                        "cmd_tilt_deg": cmd_tilt,
                        "recording": is_rec,
                    },
                    "reward": 1.0 if res["composition_ready"] else 0.0,
                    "discount": 1.0,
                }
            )

        self.udp_sender.send_json(packet)
        return packet

    def _s1_loop(self) -> None:
        seen_seq = 0
        while self._running:
            seq, frm, age_ms = self.slot.pull_latest(seen_seq, timeout_sec=0.15)
            if frm is None or seq == seen_seq:
                continue
            seen_seq = seq
            self.process_frame_once(frm, seq=seq, frame_age_ms=age_ms)

    def _record_event(self, action: str, state: str, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        ev = {
            "timestamp_sec": self._now_rel_sec(),
            "action": action,
            "state": state,
            "meta": meta or {},
        }
        with self._state_lock:
            self.agent_events.append(ev)
        self.udp_sender.send_json(
            {
                "schema": "filming_edge.event.v1.1",
                "msg_type": "step_event",
                "task_id": self.task_id,
                **ev,
            }
        )
        return ev

    def handle_external_command(self, cmd_obj: Dict[str, Any]) -> Dict[str, Any]:
        """Process inbound JSON command from HTTP REST or UDP command port and return deterministic receipt."""
        cmd = str(cmd_obj.get("cmd", "")).strip()
        step_id = str(cmd_obj.get("step_id", f"STEP_{int(time.time()*1000)%100000}"))

        if cmd in ("ping", "query_state"):
            with self._state_lock:
                tel = dict(self.latest_telemetry)
                ev_count = len(self.agent_events)
            return {
                "ok": True,
                "cmd": cmd,
                "step_id": step_id,
                "task_id": self.task_id,
                "events_logged": ev_count,
                "telemetry": tel,
            }

        if cmd == "init_box":
            bbox = cmd_obj.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                return {"ok": False, "cmd": cmd, "step_id": step_id, "error": "bbox must be [x, y, w, h]"}
            clean = tuple(int(round(float(v))) for v in bbox)
            self.tracker.request_box_override(bbox=clean, source="external_init_box")
            return {"ok": True, "cmd": cmd, "step_id": step_id, "accepted_bbox": list(clean)}

        if cmd == "relock_auto":
            self.tracker.request_box_override(bbox=None, source="external_relock_auto")
            return {"ok": True, "cmd": cmd, "step_id": step_id, "status": "relock_scheduled"}

        if cmd == "inject_s2_grounding":
            bbox = cmd_obj.get("bbox")
            clean_b = (
                tuple(int(round(float(v))) for v in bbox)
                if isinstance(bbox, (list, tuple)) and len(bbox) == 4
                else None
            )
            v_label = cmd_obj.get("view_label")
            readable = cmd_obj.get("readable")
            model_name = str(cmd_obj.get("model", "s2_vlm_grounding"))
            if v_label:
                with self._state_lock:
                    self.phase = str(v_label)
            self.tracker.request_box_override(
                bbox=clean_b,
                view_label=v_label,
                readable=readable if isinstance(readable, bool) else None,
                source=model_name,
            )
            return {
                "ok": True,
                "cmd": cmd,
                "step_id": step_id,
                "s2_source": model_name,
                "phase": self.phase,
                "bbox_override": list(clean_b) if clean_b else "auto_tight",
            }

        if cmd == "set_phase":
            new_phase = str(cmd_obj.get("phase", "front_logo"))
            with self._state_lock:
                self.phase = new_phase
            self.tracker.view_label = new_phase
            return {"ok": True, "cmd": cmd, "step_id": step_id, "phase": new_phase}

        if cmd == "set_udp_target":
            host = str(cmd_obj.get("host", "127.0.0.1"))
            port = int(cmd_obj.get("port", 9877))
            self.udp_sender.set_target(host, port)
            return {"ok": True, "cmd": cmd, "step_id": step_id, "udp_target": f"{host}:{port}"}

        if cmd == "step_action":
            action = str(cmd_obj.get("action", "")).strip()
            params = cmd_obj.get("params") if isinstance(cmd_obj.get("params"), dict) else {}
            return self._execute_one_by_one_step(step_id=step_id, action=action, params=params)

        if cmd == "export_bundle":
            out_dir = str(cmd_obj.get("out_dir", ""))
            if not out_dir:
                return {"ok": False, "cmd": cmd, "step_id": step_id, "error": "out_dir required"}
            paths = self.export_logs(out_dir)
            return {"ok": True, "cmd": cmd, "step_id": step_id, "exported": paths}

        return {"ok": False, "cmd": cmd, "step_id": step_id, "error": f"unknown_cmd:{cmd}"}

    def _execute_one_by_one_step(self, step_id: str, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Enforce closed-loop One-by-One Step request-receipt preconditions (no blind open-loop execution)."""
        with self._state_lock:
            tel = dict(self.latest_telemetry)
            aborted = self.aborted

        if aborted and action != "abort_run":
            return {"ok": False, "step_id": step_id, "action": action, "state": "blocked_aborted"}

        if action == "verify_composition":
            view = str(params.get("view", self.phase))
            with self._state_lock:
                self.phase = view
            self.tracker.view_label = view
            ready = bool(tel.get("composition_ready"))
            st = "composition_ready" if ready else ("target_lost" if not tel.get("visible") else "adjusting_framing")
            ev = self._record_event("verify_composition", st, {"step_id": step_id, "view": view, "dx": tel.get("dx"), "dy": tel.get("dy")})
            return {"ok": ready, "step_id": step_id, "action": action, "state": st, "event": ev, "telemetry": tel}

        if action == "move_to_viewpoint":
            if self.route == "desktop_B":
                return {
                    "ok": False,
                    "step_id": step_id,
                    "action": action,
                    "state": "rejected_route_contract",
                    "reason": "desktop_B forbids forged chassis move_to_viewpoint arrival; use verify_composition",
                }
            self._record_event("move_to_viewpoint", "requested", {"step_id": step_id, **params})
            self._record_event("move_to_viewpoint", "accepted", {"step_id": step_id})
            if params.get("simulate_timeout"):
                with self._state_lock:
                    self.arrived = False
                ev = self._record_event("move_to_viewpoint", "serial_timeout", {"step_id": step_id})
                return {"ok": False, "step_id": step_id, "action": action, "state": "serial_timeout", "event": ev}
            with self._state_lock:
                self.arrived = True
            ev = self._record_event("move_to_viewpoint", "arrived", {"step_id": step_id})
            return {"ok": True, "step_id": step_id, "action": action, "state": "arrived", "event": ev}

        if action == "record_clip":
            # Hard precondition gate: must be composition_ready (or mobile_A arrived + visible)
            ready = bool(tel.get("composition_ready")) or (self.route == "mobile_A" and self.arrived and bool(tel.get("visible")))
            if not ready:
                return {
                    "ok": False,
                    "step_id": step_id,
                    "action": action,
                    "state": "blocked_precondition",
                    "reason": "composition_not_ready_or_target_lost",
                    "telemetry": tel,
                }
            with self._state_lock:
                self.recording = True
            ev = self._record_event("record_clip", "recording", {"step_id": step_id, "phase": self.phase})
            return {"ok": True, "step_id": step_id, "action": action, "state": "recording", "event": ev}

        if action == "stop_record":
            with self._state_lock:
                self.recording = False
            ev = self._record_event("stop_record", "stopped", {"step_id": step_id, "phase": self.phase})
            return {"ok": True, "step_id": step_id, "action": action, "state": "stopped", "event": ev}

        if action == "verify_outcome":
            with self._state_lock:
                rows = list(self.tracking_history)
            vis = [r for r in rows if r["visible"]]
            hit_rate = (
                sum(
                    1
                    for r in vis
                    if 0.20 <= (r["center_x"] / max(1, r["frame_width"])) <= 0.80
                    and 0.20 <= (r["center_y"] / max(1, r["frame_height"])) <= 0.80
                )
                / len(vis)
                if vis
                else 0.0
            )
            passed = bool(len(vis) > 0 and hit_rate >= 0.80)
            st = "verified_pass" if passed else "verified_fail"
            ev = self._record_event("verify_outcome", st, {"step_id": step_id, "center_hit_rate": round(hit_rate, 4)})
            return {"ok": passed, "step_id": step_id, "action": action, "state": st, "event": ev}

        if action == "abort_run":
            with self._state_lock:
                self.recording = False
                self.aborted = True
            ev = self._record_event("abort_run", "failed", {"step_id": step_id, "reason": params.get("reason", "external_abort")})
            return {"ok": True, "step_id": step_id, "action": action, "state": "failed", "event": ev}

        return {"ok": False, "step_id": step_id, "action": action, "error": f"unsupported_step_action:{action}"}

    def export_logs(self, out_dir: str) -> Dict[str, str]:
        """Export QA Studio V1.1 `tracking_frames.csv` + `agent_events.json` + RLDS `rlds_episode.jsonl`."""
        os.makedirs(out_dir, exist_ok=True)
        with self._state_lock:
            rows = list(self.tracking_history)
            events = list(self.agent_events)
            rlds = [dict(s) for s in self.rlds_steps]

        csv_path = os.path.join(out_dir, "tracking_frames.csv")
        fields = [
            "timestamp_sec",
            "frame_idx",
            "frame_width",
            "frame_height",
            "visible",
            "bbox_x",
            "bbox_y",
            "bbox_w",
            "bbox_h",
            "center_x",
            "center_y",
            "confidence",
            "track_id",
            "view_label",
            "sharpness",
            "readable",
        ]
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: r[k] for k in fields})

        ev_path = os.path.join(out_dir, "agent_events.json")
        with open(ev_path, "w", encoding="utf-8") as f:
            json.dump(events, f, ensure_ascii=False, indent=2)

        rlds_path = os.path.join(out_dir, "rlds_episode.jsonl")
        if rlds:
            rlds[-1]["is_last"] = True
            rlds[-1]["is_terminal"] = True
        with open(rlds_path, "w", encoding="utf-8") as f:
            for step in rlds:
                f.write(json.dumps(step, ensure_ascii=False) + "\n")

        return {
            "tracking_frames_csv": csv_path,
            "agent_events_json": ev_path,
            "rlds_episode_jsonl": rlds_path,
        }


class ExternalCommandAPIServer:
    """Dual-transport External API Server: HTTP REST + Low-Latency UDP JSON Command Port."""

    def __init__(
        self,
        pipeline: RealtimeEdgeVisionPipeline,
        http_host: str = "127.0.0.1",
        http_port: int = 8790,
        udp_cmd_host: str = "127.0.0.1",
        udp_cmd_port: int = 9876,
    ) -> None:
        self.pipeline = pipeline
        self.http_host = http_host
        self.http_port = http_port
        self.udp_cmd_host = udp_cmd_host
        self.udp_cmd_port = udp_cmd_port

        self._httpd: Optional[ThreadingHTTPServer] = None
        self._http_thread: Optional[threading.Thread] = None
        self._udp_sock: Optional[socket.socket] = None
        self._udp_thread: Optional[threading.Thread] = None
        self._running = False

    def start(self) -> Tuple[int, int]:
        if self._running:
            assert self._httpd is not None and self._udp_sock is not None
            return self._httpd.server_address[1], self._udp_sock.getsockname()[1]

        pipeline = self.pipeline

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _write_json(self, code: int, body: Dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()

            def do_GET(self) -> None:
                if self.path.startswith("/api/v1/health"):
                    self._write_json(
                        200,
                        {
                            "ok": True,
                            "task_id": pipeline.task_id,
                            "backend": pipeline.tracker.backend_name,
                            "frames_pushed": pipeline.slot.frames_pushed,
                            "frames_dropped_stale": pipeline.slot.frames_dropped_stale,
                            "udp_packets_sent": pipeline.udp_sender.packets_sent,
                        },
                    )
                    return
                if self.path.startswith("/api/v1/telemetry"):
                    with pipeline._state_lock:
                        tel = dict(pipeline.latest_telemetry)
                    self._write_json(200, {"ok": True, "telemetry": tel})
                    return
                if self.path.startswith("/api/v1/events"):
                    with pipeline._state_lock:
                        evs = list(pipeline.agent_events)
                    self._write_json(200, {"ok": True, "events": evs})
                    return
                self._write_json(404, {"ok": False, "error": "not_found"})

            def do_POST(self) -> None:
                if not self.path.startswith("/api/v1/command"):
                    self._write_json(404, {"ok": False, "error": "not_found"})
                    return
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(n) if n > 0 else b"{}"
                    cmd_obj = json.loads(raw.decode("utf-8"))
                    res = pipeline.handle_external_command(cmd_obj)
                    self._write_json(200 if res.get("ok") else 400, res)
                except Exception as exc:
                    self._write_json(400, {"ok": False, "error": str(exc)})

        self._httpd = ThreadingHTTPServer((self.http_host, self.http_port), _Handler)
        actual_http_port = int(self._httpd.server_address[1])

        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp_sock.bind((self.udp_cmd_host, self.udp_cmd_port))
        self._udp_sock.settimeout(0.2)
        actual_udp_port = int(self._udp_sock.getsockname()[1])

        self._running = True
        self._http_thread = threading.Thread(target=self._httpd.serve_forever, name="EdgeHTTPAPI", daemon=True)
        self._udp_thread = threading.Thread(target=self._udp_loop, name="EdgeUDPCmdAPI", daemon=True)
        self._http_thread.start()
        self._udp_thread.start()
        return actual_http_port, actual_udp_port

    def _udp_loop(self) -> None:
        assert self._udp_sock is not None
        while self._running:
            try:
                data, addr = self._udp_sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                cmd_obj = json.loads(data.decode("utf-8").strip())
                res = self.pipeline.handle_external_command(cmd_obj)
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            reply = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                self._udp_sock.sendto(reply, addr)
            except Exception:
                pass

    def stop(self) -> None:
        self._running = False
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._udp_sock is not None:
            try:
                self._udp_sock.close()
            except Exception:
                pass


def query_openai_compatible_vlm_grounding(
    frame_bgr: np.ndarray,
    api_base: str,
    api_key: str,
    model: str = "Qwen/Qwen2.5-VL-7B-Instruct",
    timeout_sec: float = 4.0,
) -> Optional[Dict[str, Any]]:
    """Asynchronous low-frequency (0.5 Hz) S2 VLM grounding call returning pixel bbox + view_label + readable.

    Never call this inside the 30Hz S1 loop; invoke from a background daemon thread or on target_lost / face-turn.
    """
    if not HAS_CV2:
        return None
    h, w, _ = frame_bgr.shape
    ok, jpg = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
    if not ok:
        return None
    b64 = base64.b64encode(jpg.tobytes()).decode("ascii")
    prompt = (
        "Locate the main product packaging box on the desk. "
        "Return strict JSON only: "
        '{"bbox_1000":[xmin,ymin,xmax,ymax],"view_label":"front_logo|right_texture|other","readable":true}'
    )
    payload = {
        "model": model,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }
    req = urllib.request.Request(
        f"{api_base.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    txt = body["choices"][0]["message"]["content"]
    parsed = json.loads(txt)
    b1000 = parsed.get("bbox_1000", [300, 250, 700, 750])
    x1 = int(round(float(b1000[0]) * w / 1000.0))
    y1 = int(round(float(b1000[1]) * h / 1000.0))
    x2 = int(round(float(b1000[2]) * w / 1000.0))
    y2 = int(round(float(b1000[3]) * h / 1000.0))
    return {
        "bbox": [x1, y1, max(16, x2 - x1), max(16, y2 - y1)],
        "view_label": str(parsed.get("view_label", "front_logo")),
        "readable": bool(parsed.get("readable", True)),
        "model": model,
    }


def stream_low_latency_ffmpeg_to_pipeline(
    source: str,
    pipeline: RealtimeEdgeVisionPipeline,
    width: int = 1280,
    height: int = 720,
    max_frames: int = 0,
    pace_fps: float = 0.0,
    on_frame: Optional[Callable[[int, np.ndarray], None]] = None,
) -> int:
    """Feed live H.264 socket / RTSP / camera / MP4 into `LatestFrameSlot` with 1-frame buffer cap."""
    is_file = os.path.isfile(source)
    eff_pace = pace_fps if pace_fps > 0 else (60.0 if is_file else 0.0)

    if HAS_CV2:
        src_arg: Any = int(source) if source.isdigit() else source
        cap = cv2.VideoCapture(src_arg)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        count = 0
        try:
            while True:
                t_f = time.perf_counter()
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if frame.shape[1] != width or frame.shape[0] != height:
                    frame = cv2.resize(frame, (width, height))
                seq = pipeline.push_frame(frame)
                count += 1
                if on_frame is not None:
                    on_frame(seq, frame)
                if 0 < max_frames <= count:
                    break
                if eff_pace > 0:
                    rem = (1.0 / eff_pace) - (time.perf_counter() - t_f)
                    if rem > 0:
                        time.sleep(rem)
        finally:
            cap.release()
        if count > 0:
            return count

    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-fflags",
        "nobuffer",
        "-i",
        source,
        "-vf",
        f"scale={width}:{height}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None
    nbytes = width * height * 3
    count = 0
    try:
        while True:
            t_f = time.perf_counter()
            raw = proc.stdout.read(nbytes)
            if len(raw) < nbytes:
                break
            frame = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3)).copy()
            seq = pipeline.push_frame(frame)
            count += 1
            if on_frame is not None:
                on_frame(seq, frame)
            if 0 < max_frames <= count:
                break
            if eff_pace > 0:
                rem = (1.0 / eff_pace) - (time.perf_counter() - t_f)
                if rem > 0:
                    time.sleep(rem)
    finally:
        proc.stdout.close()
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
    return count


def main() -> None:
    p = argparse.ArgumentParser(description="Zero-Lag 3-Thread Edge Vision + Bidirectional HTTP/UDP API Server")
    p.add_argument("--source", required=True, help="Live H.264 tcp://127.0.0.1:PORT, camera device, or MP4 path")
    p.add_argument("--task-id", default="20261216_B_EDGE_LIVE01")
    p.add_argument("--model-path", default="", help="Path to object_tracking_vittrack_2023sep.onnx (auto-downloads if empty)")
    p.add_argument("--http-host", default="127.0.0.1")
    p.add_argument("--http-port", type=int, default=8790)
    p.add_argument("--udp-cmd-port", type=int, default=9876)
    p.add_argument("--udp-target", default="", help="External actuator/agent host:port to push 30Hz servo_delta JSON")
    p.add_argument("--out-dir", default="", help="Optional directory to export tracking_frames.csv + agent_events.json + rlds_episode.jsonl")
    p.add_argument("--max-frames", type=int, default=0)
    args = p.parse_args()

    mpath = args.model_path or ensure_vittrack_model()
    udp_tgt: Optional[Tuple[str, int]] = None
    if args.udp_target and ":" in args.udp_target:
        h, prt = args.udp_target.rsplit(":", 1)
        udp_tgt = (h, int(prt))

    pipeline = RealtimeEdgeVisionPipeline(
        task_id=args.task_id,
        model_path=mpath,
        udp_target=udp_tgt,
    )
    api = ExternalCommandAPIServer(
        pipeline,
        http_host=args.http_host,
        http_port=args.http_port,
        udp_cmd_host=args.http_host,
        udp_cmd_port=args.udp_cmd_port,
    )
    pipeline.start_worker()
    hp, up = api.start()
    print(
        json.dumps(
            {
                "status": "listening",
                "backend": pipeline.tracker.backend_name,
                "http_api": f"http://{args.http_host}:{hp}/api/v1",
                "udp_cmd_port": up,
                "udp_telemetry_target": args.udp_target or None,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        stream_low_latency_ffmpeg_to_pipeline(args.source, pipeline, max_frames=args.max_frames)
        time.sleep(0.15)
        if args.out_dir:
            exported = pipeline.export_logs(args.out_dir)
            print(json.dumps({"status": "exported", **exported}, ensure_ascii=False), flush=True)
    finally:
        api.stop()
        pipeline.stop_worker()


if __name__ == "__main__":
    main()
