"""Two-minute (125s) autonomous closed-loop soak test & anti-hang watchdog verifier.

Continuously exercises:
1. Live HTTP REST External Command API (`POST /api/external/command` with real base64 JPEG frames);
2. Live VitTrack-ONNX + Laplacian 60%x60% visual tracking & proportional servo delta generation;
3. Outbound UDP ESP32 actuator dispatch (`POST /api/external/dispatch`) including simulated packet-drop
   timeout (`FLT-10` non-blocking recovery check);
4. Periodic live USB ADB health & temperature checks against connected Redmi Note 14 Pro+ (`faa986f0`);
5. Watchdog thread sampling loop latency & memory usage every second to detect any freeze/deadlock.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import socket
import threading
import time
import tracemalloc
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from typing import Any, Dict, List

import cv2
import numpy as np

from .server import make_handler


def _http_json(url: str, payload: Dict[str, Any] | None = None, timeout: float = 3.0) -> Dict[str, Any]:
    if payload is None:
        req = urllib.request.Request(url, method="GET")
    else:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _render_live_frame_b64(step: int, width: int = 640, height: int = 360) -> tuple[str, str]:
    t = step * 0.10
    phase_cycle = t % 16.0
    is_side = phase_cycle >= 8.0
    vlabel = "right_texture" if is_side else "front_logo"

    img = np.full((height, width, 3), (235, 227, 211), dtype=np.uint8)
    cx = int(width * (0.50 + 0.13 * math.sin(t * 0.85)))
    cy = int(height * (0.50 + 0.08 * math.cos(t * 0.65)))
    bw, bh = 156, 114
    x0, y0 = cx - bw // 2, cy - bh // 2
    cv2.rectangle(img, (x0, y0), (x0 + bw, y0 + bh), (64, 96, 168), -1)
    cv2.rectangle(img, (x0, y0), (x0 + bw, y0 + bh), (24, 24, 22), 2)
    cv2.rectangle(img, (x0 + 14, y0 + 16), (x0 + bw - 14, y0 + 50), (250, 246, 238), -1)
    cv2.putText(
        img,
        "LOGO-309" if not is_side else "SIDE-25D",
        (x0 + 22, y0 + 40),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (22, 22, 20),
        2,
    )
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
    assert ok
    return base64.b64encode(buf.tobytes()).decode("ascii"), vlabel


def run_soak_test(duration_sec: float = 125.0, http_port: int = 18765, udp_port: int = 19876) -> Dict[str, Any]:
    studio_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sample_root = os.path.join(studio_root, "sample_runs")
    static_dir = os.path.join(studio_root, "frontend", "dist")

    tracemalloc.start()

    # 1. Start live QA Studio + External Bridge HTTP server in background daemon thread
    handler = make_handler(studio_root, sample_root, static_dir)
    httpd = ThreadingHTTPServer(("127.0.0.1", http_port), handler)
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    # 2. Start simulated ESP32 UDP actuator responder (intentionally drops every 250th packet to test timeout safety!)
    udp_stop = threading.Event()
    udp_stats = {"received": 0, "dropped_intentionally": 0}

    def _udp_actuator_loop() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", udp_port))
            s.settimeout(0.25)
            while not udp_stop.is_set():
                try:
                    data, addr = s.recvfrom(4096)
                    udp_stats["received"] += 1
                    if udp_stats["received"] % 250 == 0:
                        udp_stats["dropped_intentionally"] += 1
                        continue  # simulate ESP32 packet loss to verify non-blocking timeout!
                    msg = json.loads(data.decode("utf-8", errors="ignore"))
                    ack = json.dumps({"ack": True, "seq": msg.get("seq", 0)}).encode("utf-8")
                    s.sendto(ack, addr)
                except socket.timeout:
                    continue
                except Exception:
                    continue

    udp_thread = threading.Thread(target=_udp_actuator_loop, daemon=True)
    udp_thread.start()

    base_url = f"http://127.0.0.1:{http_port}"
    start_wall = time.perf_counter()
    last_iter_ts = start_wall
    hang_detected = False
    max_watchdog_gap_ms = 0.0
    watchdog_stop = threading.Event()

    def _watchdog() -> None:
        nonlocal hang_detected, max_watchdog_gap_ms
        while not watchdog_stop.is_set():
            gap_ms = (time.perf_counter() - last_iter_ts) * 1000.0
            if gap_ms > max_watchdog_gap_ms:
                max_watchdog_gap_ms = gap_ms
            if gap_ms > 4500.0:
                hang_detected = True
            time.sleep(0.20)

    wd_thread = threading.Thread(target=_watchdog, daemon=True)
    wd_thread.start()

    timeline_samples: List[Dict[str, Any]] = []
    redmi_heartbeats: List[Dict[str, Any]] = []
    cycle_latencies_ms: List[float] = []
    errors: List[str] = []
    timeout_recoveries = 0
    episodes_completed = 0
    step = 0
    next_sample_sec = 0.0
    next_adb_sec = 0.0

    try:
        # Reset bridge session cleanly
        _http_json(f"{base_url}/api/external/command", {"action": "reset_session", "route": "desktop_B", "task_id": "20261228_B_SOAK001"})

        while (time.perf_counter() - start_wall) < duration_sec:
            c0 = time.perf_counter()
            last_iter_ts = c0
            elapsed = c0 - start_wall

            try:
                b64_jpg, vlabel = _render_live_frame_b64(step)
                # Step-by-step closed-loop cycle: verify_composition -> record -> stop -> fetch -> verify_outcome -> edit
                phase_mod = step % 20
                if phase_mod == 0:
                    ep_id = f"20261228_B_SOAK{episodes_completed + 1:03d}"
                    _http_json(f"{base_url}/api/external/command", {"action": "reset_session", "route": "desktop_B", "task_id": ep_id})
                    cmd_res = _http_json(
                        f"{base_url}/api/external/command",
                        {
                            "action": "verify_composition",
                            "route": "desktop_B",
                            "task_id": ep_id,
                            "params": {"view_label": "front_logo", **({"init_roi": [242, 123, 156, 114]} if step == 0 else {})},
                            "frame_jpeg_b64": b64_jpg,
                        },
                    )
                elif phase_mod == 2:
                    cmd_res = _http_json(f"{base_url}/api/external/command", {"action": "record_clip", "params": {"view_role": "front_logo"}})
                elif phase_mod == 8:
                    cmd_res = _http_json(f"{base_url}/api/external/command", {"action": "stop_record", "params": {"view_role": "front_logo"}})
                    _http_json(f"{base_url}/api/external/command", {"action": "fetch_clip", "params": {"view_role": "front_logo"}})
                    _http_json(f"{base_url}/api/external/command", {"action": "verify_outcome", "params": {"view_role": "front_logo", "readable_sec": 3.6}})
                elif phase_mod == 10:
                    cmd_res = _http_json(
                        f"{base_url}/api/external/command",
                        {"action": "verify_composition", "params": {"view_label": "right_texture"}, "frame_jpeg_b64": b64_jpg},
                    )
                elif phase_mod == 11:
                    cmd_res = _http_json(f"{base_url}/api/external/command", {"action": "record_clip", "params": {"view_role": "right_texture"}})
                elif phase_mod == 17:
                    cmd_res = _http_json(f"{base_url}/api/external/command", {"action": "stop_record", "params": {"view_role": "right_texture"}})
                    _http_json(f"{base_url}/api/external/command", {"action": "fetch_clip", "params": {"view_role": "right_texture"}})
                    _http_json(f"{base_url}/api/external/command", {"action": "verify_outcome", "params": {"view_role": "right_texture", "readable_sec": 3.4}})
                elif phase_mod == 19:
                    cmd_res = _http_json(f"{base_url}/api/external/command", {"action": "edit_clip"})
                    if cmd_res.get("receipt_state") == "completed":
                        episodes_completed += 1
                else:
                    cmd_res = _http_json(
                        f"{base_url}/api/external/command",
                        {"action": "track_frame", "params": {"view_label": vlabel}, "frame_jpeg_b64": b64_jpg},
                    )

                servo = (cmd_res.get("vision") or {}).get("servo_command_deg") or {"yaw_delta": 0.0, "pitch_delta": 0.0}
                disp_res = _http_json(
                    f"{base_url}/api/external/dispatch",
                    {
                        "target": f"udp://127.0.0.1:{udp_port}",
                        "await_ack": True,
                        "timeout_ms": 180,
                        "command": {"cmd": "servo_delta", "seq": step, **servo},
                    },
                )
                if disp_res.get("status") == "serial_timeout":
                    # Recover cleanly via verify_composition re-confirmation!
                    _http_json(
                        f"{base_url}/api/external/command",
                        {"action": "verify_composition", "params": {"view_label": vlabel}, "frame_jpeg_b64": b64_jpg},
                    )
                    timeout_recoveries += 1

                # Periodic Redmi Note 14 Pro+ live ADB check every 20s
                if elapsed >= next_adb_sec:
                    next_adb_sec = elapsed + 20.0
                    adb_res = _http_json(
                        f"{base_url}/api/external/dispatch",
                        {"target": "adb://faa986f0/ping", "timeout_ms": 2200, "command": {"cmd": "health"}},
                        timeout=4.0,
                    )
                    redmi_heartbeats.append(
                        {
                            "elapsed_sec": round(elapsed, 1),
                            "status": adb_res.get("status"),
                            "latency_ms": adb_res.get("latency_ms"),
                            "device": adb_res.get("response"),
                        }
                    )

                # Record 10s telemetry snapshot
                if elapsed >= next_sample_sec:
                    next_sample_sec = elapsed + 10.0
                    cur_mem, peak_mem = tracemalloc.get_traced_memory()
                    telem = _http_json(f"{base_url}/api/external/telemetry")
                    timeline_samples.append(
                        {
                            "elapsed_sec": round(elapsed, 1),
                            "step": step,
                            "episodes_completed": episodes_completed,
                            "frames_processed": telem["counters"]["frames_processed"],
                            "commands_received": telem["counters"]["commands_received"],
                            "vision_p95_ms": telem["latency_ms"]["vision_p95"],
                            "traced_ram_mb": round(cur_mem / (1024 * 1024), 2),
                            "peak_ram_mb": round(peak_mem / (1024 * 1024), 2),
                            "max_watchdog_gap_ms": round(max_watchdog_gap_ms, 2),
                            "contract_clean": telem["live_contract_audit_passed"],
                        }
                    )
                    print(
                        f"[SOAK t={elapsed:5.1f}s] steps={step} eps={episodes_completed} "
                        f"frames={telem['counters']['frames_processed']} vision_p95={telem['latency_ms']['vision_p95']}ms "
                        f"ram={cur_mem/(1024*1024):.2f}MB max_gap={max_watchdog_gap_ms:.1f}ms clean={telem['live_contract_audit_passed']}",
                        flush=True,
                    )
            except Exception as exc:
                errors.append(f"step {step} @ {elapsed:.1f}s: {exc}")

            cycle_dt = (time.perf_counter() - c0) * 1000.0
            cycle_latencies_ms.append(cycle_dt)
            last_iter_ts = time.perf_counter()
            step += 1

            # Pace at ~12-15 Hz so we run ~1,500+ full HTTP+Vision+UDP cycles over 125 seconds
            sleep_s = max(0.005, 0.075 - (cycle_dt / 1000.0))
            time.sleep(sleep_s)

        final_telem = _http_json(f"{base_url}/api/external/telemetry?adb=1", timeout=5.0)
        rlds_export = _http_json(f"{base_url}/api/external/export?format=rlds", timeout=5.0)
        step_export = _http_json(f"{base_url}/api/external/export?format=step_json", timeout=5.0)
    finally:
        watchdog_stop.set()
        udp_stop.set()
        httpd.shutdown()
        httpd.server_close()
        cur_mem_end, peak_mem_end = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    total_wall = round(time.perf_counter() - start_wall, 2)
    s_lat = sorted(cycle_latencies_ms)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target_duration_sec": duration_sec,
        "actual_duration_sec": total_wall,
        "hang_or_deadlock_detected": hang_detected,
        "max_watchdog_gap_ms": round(max_watchdog_gap_ms, 2),
        "total_cycles_executed": step,
        "closed_loop_episodes_completed": episodes_completed,
        "udp_packets_received": udp_stats["received"],
        "udp_intentional_drops_recovered": timeout_recoveries,
        "error_count": len(errors),
        "errors": errors[:10],
        "cycle_latency_ms": {
            "p50": round(s_lat[len(s_lat) // 2], 2) if s_lat else 0.0,
            "p95": round(s_lat[int(len(s_lat) * 0.95)], 2) if s_lat else 0.0,
            "p99": round(s_lat[int(len(s_lat) * 0.99)], 2) if s_lat else 0.0,
        },
        "memory_mb": {
            "final_traced_mb": round(cur_mem_end / (1024 * 1024), 2),
            "peak_traced_mb": round(peak_mem_end / (1024 * 1024), 2),
        },
        "final_telemetry": final_telem,
        "redmi_adb_heartbeats": redmi_heartbeats,
        "timeline_10s_snapshots": timeline_samples,
        "sample_rlds_step": rlds_export["steps"][-1] if rlds_export.get("steps") else None,
        "sample_step_json_event": step_export["agent_events"][-1] if step_export.get("agent_events") else None,
    }

    out_file = os.path.join(sample_root, "two_minute_soak_report.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f"Soak report saved to {out_file} (hang_detected={hang_detected}, cycles={step}, duration={total_wall}s)")
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Run 2-minute continuous anti-hang soak test.")
    p.add_argument("--duration-sec", type=float, default=125.0)
    args = p.parse_args()
    run_soak_test(duration_sec=args.duration_sec)
