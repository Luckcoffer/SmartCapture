"""MiniCam v1.0 (7-endpoint HTTP capture app) client adapter, desktop `framing_ready` pre-gate,
occlusion anti-ID-switch appearance guard, and local protocol-accurate simulator server.

Aligns computation node / QA Studio (migrated to port :8788) with Liu Zhiyan's smartphone capture app
`MiniCam` (`com.recorder.minicam`, listening on `http://<phone_ip>:8765`):
  1. GET  /v1/health       - device model, SDK, permissions, camera/storage readiness, preview resolution
  2. GET  /v1/status       - current state (IDLE/ACCEPTED/RECORDING/FINALIZING/DONE/FAILED/UNCONFIRMED) + last receipt
  3. POST /v1/record/start - request_id idempotent start; 409 SEGMENT_EXISTS anti-overwrite; blocks if !framing_ready
  4. POST /v1/record/stop  - encoder finalize + DONE 3-condition verification (finalize_ok & bytes>0 & duration>0)
  5. GET  /v1/preview.jpg  - live preview frame + Task Book 3.2-02 lens-cover live-source verification
  6. GET  /v1/file         - pull raw MP4 with X-Clip-Sha256 / X-Clip-Duration / X-Clip-State + OpenCV decode audit
  7. GET  /v1/events       - tail JSONL device event stream
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from .mp4_decode_verifier import (
    estimate_target_center_in_frame,
    inject_tkhd_rotation_for_test,
    laplacian_variance,
    sha256_file,
    verify_mp4_clip,
)


ALLOWED_VIEWPOINT_ROLES = {"front_logo", "right_texture", "horizontal_pan", "reset_home"}


def validate_viewpoint_params(params: Optional[Dict[str, Any]], route: str = "desktop_B") -> Dict[str, Any]:
    """Validate physical viewpoint / gimbal angles (Task Book 7.2 invalid viewpoint immediate rejection)."""
    if not params:
        return {"valid": True, "reason": "default_viewpoint"}

    if params.get("forged_mobile_arrived") and route == "desktop_B":
        return {
            "valid": False,
            "error_code": "FORGED_DESKTOP_ARRIVAL_FORBIDDEN",
            "reason": "Desktop fixed-base route (desktop_B) forbids forging mobile move_to_viewpoint -> arrived.",
        }

    role = str(params.get("view_role", "front_logo")).strip()
    if role not in ALLOWED_VIEWPOINT_ROLES:
        return {
            "valid": False,
            "error_code": "INVALID_VIEWPOINT_LABEL",
            "reason": f"Unknown viewpoint role '{role}' (allowed: {sorted(ALLOWED_VIEWPOINT_ROLES)}).",
        }

    yaw = float(params.get("yaw_deg", 0.0))
    pitch = float(params.get("pitch_deg", 0.0))
    dist_cm = float(params.get("distance_cm", 35.0))

    if abs(yaw) > 95.0:
        return {
            "valid": False,
            "error_code": "YAW_OUT_OF_WORKSPACE",
            "reason": f"Requested yaw {yaw:.1f} deg exceeds safe mechanical limit [-95.0, +95.0] deg.",
        }
    if abs(pitch) > 45.0:
        return {
            "valid": False,
            "error_code": "PITCH_OUT_OF_WORKSPACE",
            "reason": f"Requested pitch {pitch:.1f} deg exceeds safe gimbal pitch limit [-45.0, +45.0] deg.",
        }
    if dist_cm < 12.0 or dist_cm > 150.0:
        return {
            "valid": False,
            "error_code": "DISTANCE_OUT_OF_FOCUS_RANGE",
            "reason": f"Requested working distance {dist_cm:.1f} cm outside [12.0, 150.0] cm.",
        }

    return {"valid": True, "view_role": role, "yaw_deg": yaw, "pitch_deg": pitch, "distance_cm": dist_cm}


def shannon_entropy_gray(gray: np.ndarray) -> float:
    """Compute grayscale image Shannon entropy (bits, [0, 8]) to detect covered-lens / blank frames."""
    hist = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()
    total = float(hist.sum())
    if total <= 0:
        return 0.0
    probs = hist[hist > 0] / total
    return float(-np.sum(probs * np.log2(probs)))


def inspect_preview_live_feed(jpeg_bytes: bytes, contract_size: Tuple[int, int] = (640, 360)) -> Dict[str, Any]:
    """Inspect `/v1/preview.jpg` for resolution contract alignment & Task Book 3.2-02 lens-cover verification."""
    if not jpeg_bytes:
        return {
            "decodable": False,
            "lens_covered": True,
            "error": "Empty preview JPEG payload",
        }
    arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return {
            "decodable": False,
            "lens_covered": True,
            "error": "Failed to decode preview JPEG",
        }

    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mean_luma = float(np.mean(gray))
    std_luma = float(np.std(gray))
    entropy_bits = shannon_entropy_gray(gray)
    sharpness = laplacian_variance(gray)

    # Covered lens exhibits near-black/uniform luminance, very low entropy (< 2.3 bits), and near-zero Laplacian sharpness
    lens_covered = bool((mean_luma < 22.0 and std_luma < 10.0) or (entropy_bits < 2.2 and sharpness < 8.0))
    vis, nx, ny, overexp = estimate_target_center_in_frame(img)
    in_center = bool(vis and not lens_covered and 0.20 <= nx <= 0.80 and 0.20 <= ny <= 0.80)

    return {
        "decodable": True,
        "width": w,
        "height": h,
        "contract_expected_size": f"{contract_size[0]}x{contract_size[1]}",
        "matches_contract_640x360": (w, h) == contract_size,
        "mean_luminance": round(mean_luma, 2),
        "std_luminance": round(std_luma, 2),
        "entropy_bits": round(entropy_bits, 3),
        "sharpness": round(sharpness, 2),
        "lens_covered": lens_covered,
        "target_visible": bool(vis and not lens_covered),
        "center_nx": nx,
        "center_ny": ny,
        "in_center_60x60": in_center,
        "overexposed_ratio": overexp,
        "frame_sha256_short": hashlib.sha256(jpeg_bytes).hexdigest()[:16],
    }


@dataclass
class FramingReadyGate:
    """Task Book 7.2 desktop `framing_ready` (`composition_ready`) gate.

    Requires `min_consecutive_frames` consecutive frames where target is visible inside central 60%x60%
    with sharpness >= `min_sharpness` and confidence >= `min_confidence` before `timeout_sec`.
    """

    min_consecutive_frames: int = 5
    min_sharpness: float = 45.0
    min_confidence: float = 0.55
    timeout_sec: float = 2.5
    consecutive_ok: int = 0
    total_evaluated: int = 0
    is_ready: bool = False
    state: str = "WAITING_FRAMING"
    history: List[Dict[str, Any]] = field(default_factory=list)

    def reset(self) -> None:
        self.consecutive_ok = 0
        self.total_evaluated = 0
        self.is_ready = False
        self.state = "WAITING_FRAMING"
        self.history.clear()

    def push_observation(
        self,
        *,
        visible: bool,
        nx: float,
        ny: float,
        sharpness: float,
        confidence: float = 0.90,
        timestamp_sec: Optional[float] = None,
    ) -> Dict[str, Any]:
        self.total_evaluated += 1
        in_box60 = bool(visible and 0.20 <= nx <= 0.80 and 0.20 <= ny <= 0.80)
        frame_ok = bool(
            in_box60
            and sharpness >= self.min_sharpness
            and confidence >= self.min_confidence
        )
        if frame_ok:
            self.consecutive_ok += 1
        else:
            self.consecutive_ok = 0

        if self.consecutive_ok >= self.min_consecutive_frames:
            self.is_ready = True
            self.state = "COMPOSITION_READY"

        rec = {
            "step": self.total_evaluated,
            "timestamp_sec": round(timestamp_sec if timestamp_sec is not None else time.monotonic(), 3),
            "visible": visible,
            "nx": round(nx, 4),
            "ny": round(ny, 4),
            "in_box60": in_box60,
            "sharpness": round(sharpness, 2),
            "confidence": round(confidence, 3),
            "consecutive_ok": self.consecutive_ok,
            "framing_ready": self.is_ready,
            "state": self.state,
        }
        self.history.append(rec)
        return rec

    def mark_timeout_unconfirmed(self) -> Dict[str, Any]:
        self.is_ready = False
        self.state = "UNCONFIRMED_TIMEOUT"
        return {
            "framing_ready": False,
            "state": self.state,
            "consecutive_ok": self.consecutive_ok,
            "required_consecutive": self.min_consecutive_frames,
            "total_evaluated": self.total_evaluated,
        }


class OcclusionAppearanceGuard:
    """Prevents gimbal wild swing and tracker ID-switching to nearby distractors (e.g. water cup) on occlusion."""

    def __init__(self, min_cosine_similarity: float = 0.82, min_conf: float = 0.50):
        self.min_cosine_similarity = min_cosine_similarity
        self.min_conf = min_conf
        self.template_vec: Optional[np.ndarray] = None
        self.state: str = "IDLE"
        self.blocked_switches: int = 0
        self.relock_count: int = 0

    @staticmethod
    def compute_embedding(crop_bgr: np.ndarray) -> np.ndarray:
        resized = cv2.resize(crop_bgr, (48, 48), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        h_hist = cv2.calcHist([hsv], [0], None, [16], [0, 180]).ravel()
        s_hist = cv2.calcHist([hsv], [1], None, [8], [0, 256]).ravel()
        v_hist = cv2.calcHist([hsv], [2], None, [8], [0, 256]).ravel()
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        ang = (np.rad2deg(np.arctan2(gy, gx)) + 180.0) % 180.0
        mag = np.hypot(gx, gy)
        e_hist, _ = np.histogram(ang, bins=8, range=(0.0, 180.0), weights=mag)
        vec = np.concatenate([h_hist, s_hist, v_hist, e_hist.astype(np.float32)]).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-6 else vec

    def lock_initial_target(self, crop_bgr: np.ndarray) -> None:
        self.template_vec = self.compute_embedding(crop_bgr)
        self.state = "TRACKING"

    def evaluate_candidate(
        self,
        *,
        visible: bool,
        confidence: float,
        candidate_crop_bgr: Optional[np.ndarray],
        dx_norm: float = 0.0,
        dy_norm: float = 0.0,
    ) -> Dict[str, Any]:
        if not visible or confidence < self.min_conf or candidate_crop_bgr is None or candidate_crop_bgr.size == 0:
            self.state = "OCCLUDED_HOLD"
            return {
                "state": "OCCLUDED_HOLD",
                "accepted_target": False,
                "cosine_similarity": 0.0,
                "servo_cmd": {"yaw_delta_deg": 0.0, "pitch_delta_deg": 0.0, "hold": True},
                "reason": "Target occluded or confidence below gate; gimbal holds position.",
            }

        cand_vec = self.compute_embedding(candidate_crop_bgr)
        if self.template_vec is None:
            self.template_vec = cand_vec
            self.state = "TRACKING"
            sim = 1.0
        else:
            sim = float(np.dot(self.template_vec, cand_vec))

        if sim < self.min_cosine_similarity:
            self.blocked_switches += 1
            self.state = "OCCLUDED_HOLD"
            return {
                "state": "OCCLUDED_HOLD",
                "accepted_target": False,
                "id_switch_blocked": True,
                "cosine_similarity": round(sim, 4),
                "servo_cmd": {"yaw_delta_deg": 0.0, "pitch_delta_deg": 0.0, "hold": True},
                "reason": (
                    f"Candidate appearance similarity {sim:.3f} < {self.min_cosine_similarity:.2f}; "
                    "rejected distractor object switch."
                ),
            }

        was_occluded = self.state == "OCCLUDED_HOLD"
        if was_occluded:
            self.relock_count += 1
        self.state = "TRACKING"
        # Deadzone +-5% normalized width
        eff_dx = 0.0 if abs(dx_norm) <= 0.05 else round(-dx_norm * 18.0, 3)
        eff_dy = 0.0 if abs(dy_norm) <= 0.05 else round(-dy_norm * 12.0, 3)
        return {
            "state": "TRACKING",
            "accepted_target": True,
            "id_switch_blocked": False,
            "relocked_from_occlusion": was_occluded,
            "cosine_similarity": round(sim, 4),
            "servo_cmd": {"yaw_delta_deg": eff_dx, "pitch_delta_deg": eff_dy, "hold": False},
        }


class MiniCamClient:
    """HTTP client adapter for Liu Zhiyan's `MiniCam` capture app (`http://<phone_ip>:8765`)."""

    def __init__(self, base_url: str = "http://127.0.0.1:8765", timeout_sec: float = 3.0):
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.record_start_calls: int = 0
        self.call_log: List[Dict[str, Any]] = []

    def _http_call(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        expect_binary: bool = False,
        timeout_override: Optional[float] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else None
        headers = {"Accept": "*/*"}
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        t0 = time.monotonic()
        timeout = timeout_override if timeout_override is not None else self.timeout_sec
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                entry = {
                    "method": method,
                    "path": path,
                    "http_status": resp.status,
                    "latency_ms": elapsed_ms,
                    "ok": True,
                }
                self.call_log.append(entry)
                if expect_binary:
                    return {
                        "ok": True,
                        "http_status": resp.status,
                        "latency_ms": elapsed_ms,
                        "headers": resp_headers,
                        "bytes": raw,
                    }
                text = raw.decode("utf-8", errors="replace").strip()
                parsed: Any
                try:
                    parsed = json.loads(text) if text else {}
                except json.JSONDecodeError:
                    # Support JSONL from /v1/events
                    parsed = [json.loads(line) for line in text.splitlines() if line.strip()]
                return {
                    "ok": True,
                    "http_status": resp.status,
                    "latency_ms": elapsed_ms,
                    "headers": resp_headers,
                    "data": parsed,
                }
        except urllib.error.HTTPError as err:
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            raw_err = err.read().decode("utf-8", errors="replace") if err.fp else ""
            try:
                err_json = json.loads(raw_err) if raw_err.strip() else {"error": err.reason}
            except Exception:
                err_json = {"error": raw_err or str(err.reason)}
            self.call_log.append(
                {
                    "method": method,
                    "path": path,
                    "http_status": err.code,
                    "latency_ms": elapsed_ms,
                    "ok": False,
                    "error": err_json,
                }
            )
            return {
                "ok": False,
                "http_status": err.code,
                "latency_ms": elapsed_ms,
                "headers": {k.lower(): v for k, v in (err.headers.items() if err.headers else [])},
                "data": err_json,
            }
        except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as exc:
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            self.call_log.append(
                {
                    "method": method,
                    "path": path,
                    "http_status": 0,
                    "latency_ms": elapsed_ms,
                    "ok": False,
                    "network_error": str(exc),
                }
            )
            return {
                "ok": False,
                "http_status": 0,
                "latency_ms": elapsed_ms,
                "network_disconnected": True,
                "error": str(exc),
                "data": {"state": "UNCONFIRMED", "error_code": "NETWORK_DISCONNECTED", "detail": str(exc)},
            }

    def get_health(self) -> Dict[str, Any]:
        return self._http_call("GET", "/v1/health")

    def get_status(self) -> Dict[str, Any]:
        return self._http_call("GET", "/v1/status")

    def get_preview(self) -> Dict[str, Any]:
        res = self._http_call("GET", "/v1/preview.jpg", expect_binary=True)
        if not res.get("ok"):
            return res
        inspection = inspect_preview_live_feed(res.get("bytes", b""))
        return {
            "ok": True,
            "http_status": res["http_status"],
            "latency_ms": res["latency_ms"],
            "headers": res["headers"],
            "byte_length": len(res.get("bytes", b"")),
            "inspection": inspection,
        }

    def start_record(
        self,
        *,
        task_id: str,
        segment_id: str,
        request_id: str,
        route: str = "desktop_B",
        framing_gate: Optional[FramingReadyGate] = None,
        viewpoint_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Guarded `/v1/record/start` enforcing viewpoint sanity + desktop `framing_ready` pre-gate."""
        vp_check = validate_viewpoint_params(viewpoint_params, route=route)
        if not vp_check["valid"]:
            return {
                "ok": False,
                "blocked_pre_gate": True,
                "record_start_sent": False,
                "state": "REJECTED_INVALID_VIEWPOINT",
                "error_code": vp_check["error_code"],
                "reason": vp_check["reason"],
            }

        if route == "desktop_B":
            if framing_gate is None or not framing_gate.is_ready:
                gate_state = framing_gate.state if framing_gate is not None else "MISSING_FRAMING_GATE"
                return {
                    "ok": False,
                    "blocked_pre_gate": True,
                    "record_start_sent": False,
                    "state": "UNCONFIRMED" if "TIMEOUT" in gate_state else "BLOCKED_NOT_FRAMING_READY",
                    "error_code": "FRAMING_NOT_READY",
                    "reason": (
                        f"Desktop route blocks /v1/record/start until target stabilizes in central 60% box "
                        f"(current gate state: {gate_state})."
                    ),
                }

        # Pre-check device health permissions (`MiniCam.apk` uses singular `permission: {camera: bool, audio: "not_requested"}`)
        health = self.get_health()
        if not health.get("ok"):
            return {
                "ok": False,
                "record_start_sent": False,
                "state": "UNCONFIRMED" if health.get("network_disconnected") else "ABORTED_HEALTH_FAIL",
                "error_code": "HEALTH_PROBE_FAILED",
                "health_response": health,
            }
        hdata = health.get("data") or {}
        perm_obj = hdata.get("permission") or hdata.get("permissions") or {}
        if perm_obj and (not perm_obj.get("camera", True) or not perm_obj.get("storage", True)):
            return {
                "ok": False,
                "record_start_sent": False,
                "state": "ABORTED_PERMISSION_DENIED",
                "error_code": "PERMISSION_DENIED",
                "health_response": hdata,
            }
        free_bytes = hdata.get("storage_free_bytes")
        if isinstance(free_bytes, (int, float)) and free_bytes < 50 * 1024 * 1024:
            return {
                "ok": False,
                "record_start_sent": False,
                "state": "ABORTED_STORAGE_LOW",
                "error_code": "STORAGE_LOW",
                "health_response": hdata,
            }

        self.record_start_calls += 1
        precond_str = (
            f"{route}:framing_ready:consecutive={framing_gate.consecutive_ok}"
            if framing_gate is not None
            else f"{route}:manual_or_mobile"
        )
        payload = {
            "request_id": request_id,
            "task_id": task_id,
            "segment_id": segment_id,
            "max_duration_ms": int((viewpoint_params or {}).get("max_duration_ms", 20000)),
            "precondition": precond_str,
        }
        res = self._http_call("POST", "/v1/record/start", json_body=payload)
        res["record_start_sent"] = True
        rdata = res.get("data") or {}
        fail_reason = str(rdata.get("fail_reason") or rdata.get("error") or "").strip()
        if fail_reason == "SEGMENT_EXISTS":
            res["state"] = "ABORTED_409_SEGMENT_EXISTS"
            res["error_code"] = "SEGMENT_EXISTS"
        elif fail_reason == "ALREADY_RECORDING":
            res["state"] = "ABORTED_409_ALREADY_RECORDING"
            res["error_code"] = "ALREADY_RECORDING"
        elif res.get("http_status") == 409:
            res["state"] = "ABORTED_409_SEGMENT_EXISTS"
            res["error_code"] = "SEGMENT_EXISTS"
        elif res.get("http_status") == 403 or fail_reason == "PERMISSION_DENIED":
            res["state"] = "ABORTED_PERMISSION_DENIED"
            res["error_code"] = "PERMISSION_DENIED"
        elif fail_reason in ("STORAGE_LOW", "CAMERA_NOT_BOUND", "INVALID_ARG"):
            res["state"] = f"ABORTED_{fail_reason}"
            res["error_code"] = fail_reason
        elif res.get("ok") and rdata.get("accepted", True):
            res["state"] = str(rdata.get("state", "RECORDING"))
        else:
            res["state"] = "UNCONFIRMED" if res.get("network_disconnected") else "START_FAILED"
        return res

    def stop_record(
        self,
        *,
        task_id: str,
        segment_id: str,
        request_id: str,
        timeout_sec: float = 6.0,
    ) -> Dict[str, Any]:
        """Invoke `/v1/record/stop` and enforce the DONE 3-condition rule (never fake DONE on disconnect)."""
        payload = {
            "task_id": task_id,
            "segment_id": segment_id,
            "request_id": request_id,
        }
        res = self._http_call("POST", "/v1/record/stop", json_body=payload, timeout_override=timeout_sec)
        if not res.get("ok"):
            res["state"] = "UNCONFIRMED" if res.get("network_disconnected") else "STOP_FAILED"
            res["done_three_conditions_met"] = False
            return res

        d = res.get("data") or {}
        reported_state = str(d.get("state", "UNKNOWN"))
        file_obj = d.get("file") if isinstance(d.get("file"), dict) else {}
        rec_obj = d.get("recorder") if isinstance(d.get("recorder"), dict) else {}

        # Support `MiniCam.apk` (`recorder-receipt/1.0` nested `file` + `recorder`) & flat schema fallback
        finalize_err = int(rec_obj.get("finalize_error_code", 0) or 0)
        decodable_flag = bool(file_obj.get("decodable", d.get("finalize_ok", reported_state == "DONE")))
        finalize_ok = bool(finalize_err == 0 and decodable_flag)
        size_bytes = int(file_obj.get("size_bytes", rec_obj.get("bytes", d.get("size_bytes", 0))) or 0)
        duration_ms = int(file_obj.get("duration_ms", rec_obj.get("duration_ms", d.get("duration_ms", 0))) or 0)
        three_cond_ok = bool(reported_state == "DONE" and finalize_ok and size_bytes > 0 and duration_ms > 0)

        res["state"] = "DONE" if three_cond_ok else ("FAILED_INCOMPLETE_DONE" if reported_state == "DONE" else reported_state)
        res["done_three_conditions_met"] = three_cond_ok
        return res

    def pull_and_verify_clip(
        self,
        *,
        task_id: str,
        segment_id: str,
        dst_path: str,
        min_sharpness: float = 45.0,
        min_center_hit_rate: float = 0.80,
        timeout_sec: float = 15.0,
    ) -> Dict[str, Any]:
        """Pull MP4 via `/v1/file`, check `X-Clip-Sha256` & `X-Clip-Duration` headers, and decode via OpenCV."""
        qs = urllib.parse.urlencode({"task_id": task_id, "segment_id": segment_id})
        res = self._http_call("GET", f"/v1/file?{qs}", expect_binary=True, timeout_override=timeout_sec)
        if not res.get("ok"):
            return {
                "ok": False,
                "http_status": res.get("http_status", 0),
                "state": "UNCONFIRMED" if res.get("network_disconnected") else "PULL_FAILED",
                "error": res.get("error") or res.get("data"),
            }

        os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
        raw_bytes = res.get("bytes", b"")
        with open(dst_path, "wb") as f:
            f.write(raw_bytes)

        hdrs = res.get("headers") or {}
        hdr_sha256 = str(hdrs.get("x-clip-sha256", "")).strip()
        hdr_dur_raw = str(hdrs.get("x-clip-duration-ms") or hdrs.get("x-clip-duration") or "").strip()
        hdr_state = str(hdrs.get("x-clip-state", "")).strip()

        expected_dur_sec: Optional[float] = None
        if hdr_dur_raw:
            try:
                val = float(hdr_dur_raw)
                expected_dur_sec = val / 1000.0 if ("ms" in hdrs or val > 120.0) else val
            except ValueError:
                expected_dur_sec = None

        decode_report = verify_mp4_clip(
            dst_path,
            expected_sha256=hdr_sha256,
            expected_duration_sec=expected_dur_sec,
            min_sharpness=min_sharpness,
            min_center_hit_rate=min_center_hit_rate,
        )
        return {
            "ok": bool(decode_report.get("overall_clip_pass")),
            "http_status": res["http_status"],
            "pull_latency_ms": res["latency_ms"],
            "saved_path": dst_path,
            "header_x_clip_sha256": hdr_sha256,
            "header_x_clip_duration": hdr_dur_raw,
            "header_x_clip_state": hdr_state,
            "decode_audit": decode_report,
        }

    def get_events(self, tail: int = 50, limit: Optional[int] = None) -> Dict[str, Any]:
        n = int(limit if limit is not None else tail)
        return self._http_call("GET", f"/v1/events?tail={n}")


# ---------------------------------------------------------------------------
# Protocol-accurate MiniCam v1.0 simulator server for `--mode sim` & CI tests
# ---------------------------------------------------------------------------


def synthesize_product_box_frame(
    width: int = 640,
    height: int = 360,
    box_center_norm: Tuple[float, float] = (0.50, 0.50),
    lens_covered: bool = False,
    distractor_cup_only: bool = False,
    frame_idx: int = 0,
) -> np.ndarray:
    """Render a crisp textured product box (or covered lens / distractor cup) for protocol testing."""
    if lens_covered:
        rng = np.random.default_rng(100 + frame_idx)
        return rng.integers(3, 10, size=(height, width, 3), dtype=np.uint8)

    img = np.full((height, width, 3), (218, 222, 226), dtype=np.uint8)
    if distractor_cup_only:
        cx, cy = int(width * box_center_norm[0]), int(height * box_center_norm[1])
        # Bright cyan cylindrical mug with completely different HSV & circular contour
        cv2.circle(img, (cx, cy), min(width, height) // 6, (230, 195, 20), -1)
        cv2.circle(img, (cx, cy), min(width, height) // 9, (245, 225, 90), 3)
        return img

    cx = int(width * box_center_norm[0])
    cy = int(height * box_center_norm[1])
    bw, bh = int(width * 0.28), int(height * 0.42)
    x0 = max(4, min(width - bw - 4, cx - bw // 2))
    y0 = max(4, min(height - bh - 4, cy - bh // 2))
    x1, y1 = x0 + bw, y0 + bh

    # Warm crimson/navy retail box with high-contrast checkerboard & barcode texture (Laplacian >> 45)
    cv2.rectangle(img, (x0, y0), (x1, y1), (42, 58, 178), -1)
    cv2.rectangle(img, (x0 + 8, y0 + 10), (x1 - 8, y0 + bh // 2), (242, 244, 248), -1)
    cv2.putText(
        img,
        "FEICHU-BOX",
        (x0 + 14, y0 + bh // 3),
        cv2.FONT_HERSHEY_SIMPLEX,
        max(0.45, width / 1100.0),
        (22, 28, 120),
        2,
    )
    # Fine barcode / texture stripes on lower half so sharpness & features are unmistakable
    step = max(4, bw // 22)
    for sx in range(x0 + 12, x1 - 12, step):
        if ((sx - x0) // step) % 2 == 0:
            cv2.rectangle(img, (sx, y0 + bh // 2 + 8), (sx + max(2, step // 2), y1 - 10), (25, 30, 35), -1)
        else:
            cv2.rectangle(img, (sx, y0 + bh // 2 + 8), (sx + max(2, step // 2), y1 - 10), (236, 236, 240), -1)
    return img


def write_synthetic_mp4(
    dst_path: str,
    *,
    width: int = 640,
    height: int = 360,
    fps: float = 30.0,
    num_frames: int = 45,
    tkhd_rotation_deg: int = 0,
    corrupt_mode: str = "none",
) -> Dict[str, Any]:
    """Generate a real MP4 clip on disk (or zero-byte / truncated-moov corrupt file for F05)."""
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    if corrupt_mode == "zero_bytes":
        with open(dst_path, "wb") as f:
            f.write(b"")
        return {"size_bytes": 0, "duration_ms": 0, "sha256": sha256_file(dst_path)}

    tmp_raw = dst_path + ".raw.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(tmp_raw, fourcc, fps, (width, height))
    for i in range(num_frames):
        shift = 0.03 * math.sin(i * 0.2)
        frm = synthesize_product_box_frame(width, height, (0.50 + shift, 0.50), frame_idx=i)
        writer.write(frm)
    writer.release()

    if corrupt_mode == "truncate_moov":
        with open(tmp_raw, "rb") as f:
            blob = f.read()
        # Write broken header missing moov/mdat structure
        with open(dst_path, "wb") as f:
            f.write(blob[:24] + b"\x00\x00\xff\xffBROKEN_MP4_STREAM")
        os.remove(tmp_raw)
        return {
            "size_bytes": os.path.getsize(dst_path),
            "duration_ms": int(round(num_frames / fps * 1000)),
            "sha256": sha256_file(dst_path),
        }

    if tkhd_rotation_deg in (90, 180, 270):
        inject_tkhd_rotation_for_test(tmp_raw, dst_path, rotation_deg=tkhd_rotation_deg)
        os.remove(tmp_raw)
    else:
        os.replace(tmp_raw, dst_path)

    return {
        "size_bytes": os.path.getsize(dst_path),
        "duration_ms": int(round(num_frames / fps * 1000)),
        "sha256": sha256_file(dst_path),
    }


class MiniCamSimServer:
    """In-process HTTP server implementing Liu Zhiyan's 7 `MiniCam` endpoints with fault-injection hooks."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, storage_dir: Optional[str] = None):
        self.host = host
        self.requested_port = port
        self.storage_dir = storage_dir or tempfile.mkdtemp(prefix="minicam_sim_")
        self._owns_storage = storage_dir is None
        self.lock = threading.Lock()

        # Configurable simulation flags
        self.camera_permission: bool = True
        self.storage_permission: bool = True
        self.preview_size: Tuple[int, int] = (320, 240)
        self.lens_covered: bool = False
        self.drop_on_stop: bool = False
        self.clip_corrupt_mode: str = "none"  # none | zero_bytes | truncate_moov
        self.tkhd_rotation_deg: int = 0

        self.state: str = "IDLE"
        self.active_record: Optional[Dict[str, Any]] = None
        self.segments: Dict[str, Dict[str, Any]] = {}  # key: f"{task_id}::{segment_id}"
        self.idempotent_requests: Dict[str, Dict[str, Any]] = {}
        self.events: List[Dict[str, Any]] = []

        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.bound_port: int = 0

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.bound_port}"

    def _log_event(self, event_type: str, **fields: Any) -> None:
        self.events.append(
            {
                "ts_ms": int(time.time() * 1000),
                "event": event_type,
                "state": self.state,
                **fields,
            }
        )

    def reset_faults(self) -> None:
        with self.lock:
            self.camera_permission = True
            self.storage_permission = True
            self.lens_covered = False
            self.drop_on_stop = False
            self.clip_corrupt_mode = "none"
            self.tkhd_rotation_deg = 0
            self.state = "IDLE"
            self.active_record = None

    def start(self) -> str:
        sim = self

        class Handler(BaseHTTPRequestHandler):
            def _send_json(self, code: int, body: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)

                if parsed.path == "/v1/health":
                    with sim.lock:
                        pw, ph = sim.preview_size
                        now_ep = int(time.time() * 1000)
                        now_mo = int(time.monotonic() * 1000)
                        self._send_json(
                            200,
                            {
                                "ok": sim.camera_permission and sim.storage_permission,
                                "device": {
                                    "brand": "XIAOMI",
                                    "model": "MiniCam-Sim (MI 9 parity)",
                                    "android": "11",
                                    "sdk": 30,
                                    "rom": "MIUI-Sim",
                                },
                                "app": {
                                    "version": "0.2.0",
                                    "interface_version": "1.0",
                                    "receipt_schema": "recorder-receipt/1.0",
                                },
                                "camera": {
                                    "id": "0",
                                    "facing": "back",
                                    "bound": sim.camera_permission,
                                    "preview": f"{pw}x{ph}",
                                },
                                "permission": {
                                    "camera": sim.camera_permission,
                                    "audio": "not_requested",
                                },
                                "state": sim.state,
                                "ip": sim.host,
                                "port": sim.bound_port,
                                "storage_free_bytes": 12480 * 1024 * 1024 if sim.storage_permission else 0,
                                "clock": {"epoch_ms": now_ep, "mono_ms": now_mo},
                            },
                        )
                    return

                if parsed.path == "/v1/status":
                    with sim.lock:
                        last_seg = list(sim.segments.values())[-1] if sim.segments else None
                        self._send_json(
                            200,
                            {
                                "state": sim.state,
                                "current": sim.active_record,
                                "last_receipt": last_seg,
                                "permission": {"camera": sim.camera_permission},
                                "storage_free_bytes": 12480 * 1024 * 1024,
                                "now_epoch_ms": int(time.time() * 1000),
                                "now_mono_ms": int(time.monotonic() * 1000),
                            },
                        )
                    return

                if parsed.path == "/v1/preview.jpg":
                    with sim.lock:
                        if not sim.camera_permission:
                            self._send_json(
                                403,
                                {
                                    "receipt_schema": "recorder-receipt/1.0",
                                    "accepted": False,
                                    "state": sim.state,
                                    "fail_reason": "PERMISSION_DENIED",
                                },
                            )
                            return
                        pw, ph = sim.preview_size
                        covered = sim.lens_covered
                        seq_no = len(sim.events) + 1
                    frm = synthesize_product_box_frame(pw, ph, lens_covered=covered, frame_idx=int(time.time() * 10))
                    ok, enc = cv2.imencode(".jpg", frm, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                    raw = enc.tobytes() if ok else b""
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-Frame-Mono-Ms", str(int(time.monotonic() * 1000)))
                    self.send_header("X-Frame-Epoch-Ms", str(int(time.time() * 1000)))
                    self.send_header("X-Frame-Width", str(pw))
                    self.send_header("X-Frame-Height", str(ph))
                    self.send_header("X-Frame-Seq", str(seq_no))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if parsed.path == "/v1/file":
                    task_id = qs.get("task_id", [""])[0]
                    segment_id = qs.get("segment_id", [""])[0]
                    key = f"{task_id}::{segment_id}"
                    with sim.lock:
                        seg = sim.segments.get(key)
                    if not seg or not os.path.isfile(seg["path"]):
                        self._send_json(404, {"error": "CLIP_NOT_FOUND", "key": key})
                        return
                    with open(seg["path"], "rb") as f:
                        blob = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(blob)))
                    self.send_header("X-Clip-Sha256", seg["sha256"])
                    self.send_header("X-Clip-Duration-Ms", str(seg["duration_ms"]))
                    self.send_header("X-Clip-State", seg["state"])
                    self.end_headers()
                    self.wfile.write(blob)
                    return

                if parsed.path == "/v1/events":
                    tail_n = int(qs.get("tail", qs.get("limit", ["200"]))[0])
                    with sim.lock:
                        tail = sim.events[-tail_n:]
                    jsonl = "\n".join(json.dumps(e, ensure_ascii=False) for e in tail).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(jsonl)))
                    self.end_headers()
                    self.wfile.write(jsonl)
                    return

                self._send_json(404, {"error": "NOT_FOUND", "path": parsed.path})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                length = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

                if parsed.path == "/v1/record/start":
                    task_id = str(body.get("task_id", "")).strip()
                    segment_id = str(body.get("segment_id", "seg01")).strip()
                    request_id = str(body.get("request_id", "")).strip()
                    seg_key = f"{task_id}::{segment_id}"

                    with sim.lock:
                        if not sim.camera_permission or not sim.storage_permission:
                            sim.state = "FAILED"
                            sim._log_event("START_REJECTED", task_id=task_id, segment_id=segment_id, detail="PERMISSION_DENIED")
                            self._send_json(
                                403,
                                {
                                    "receipt_schema": "recorder-receipt/1.0",
                                    "accepted": False,
                                    "state": "FAILED",
                                    "fail_reason": "PERMISSION_DENIED",
                                    "request_id": request_id,
                                    "task_id": task_id,
                                    "segment_id": segment_id,
                                    "now_epoch_ms": int(time.time() * 1000),
                                },
                            )
                            return

                        # 1. request_id idempotency: same request_id returns previous receipt without re-opening camera
                        if request_id and request_id in sim.idempotent_requests:
                            cached = dict(sim.idempotent_requests[request_id])
                            cached["idempotent_replay"] = True
                            self._send_json(200, cached)
                            return

                        # 2. Anti-overwrite: existing segment with a different request_id -> 409 SEGMENT_EXISTS
                        if seg_key in sim.segments or (
                            sim.active_record and sim.active_record.get("seg_key") == seg_key
                        ):
                            sim._log_event("START_REJECTED", task_id=task_id, segment_id=segment_id, detail="SEGMENT_EXISTS")
                            self._send_json(
                                409,
                                {
                                    "receipt_schema": "recorder-receipt/1.0",
                                    "accepted": False,
                                    "state": sim.state,
                                    "fail_reason": "SEGMENT_EXISTS",
                                    "request_id": request_id,
                                    "task_id": task_id,
                                    "segment_id": segment_id,
                                    "now_epoch_ms": int(time.time() * 1000),
                                },
                            )
                            return

                        now_ep = int(time.time() * 1000)
                        now_mo = int(time.monotonic() * 1000)
                        sim.state = "RECORDING"
                        receipt = {
                            "receipt_schema": "recorder-receipt/1.0",
                            "receipt_type": "start",
                            "request_id": request_id,
                            "task_id": task_id,
                            "segment_id": segment_id,
                            "accepted": True,
                            "state": "RECORDING",
                            "fail_reason": None,
                            "recv_epoch_ms": now_ep,
                            "recv_mono_ms": now_mo,
                            "recording_started_epoch_ms": now_ep + 6,
                            "recording_started_mono_ms": now_mo + 6,
                            "start_to_recording_ms": 6,
                            "max_duration_ms": int(body.get("max_duration_ms", 20000)),
                            "auto_stopped": False,
                            "precondition": body.get("precondition", ""),
                            "file": {"name": f"{task_id}__{segment_id}.mp4", "dir": "clips/"},
                            "app": {"version": "0.2.0", "interface_version": "1.0"},
                        }
                        sim.active_record = {**receipt, "seg_key": seg_key}
                        if request_id:
                            sim.idempotent_requests[request_id] = receipt
                        sim._log_event("REC_START", task_id=task_id, segment_id=segment_id, request_id=request_id)
                        self._send_json(200, receipt)
                    return

                if parsed.path == "/v1/record/stop":
                    if sim.drop_on_stop:
                        # Simulate abrupt Wi-Fi / socket drop mid-recording before sending any HTTP response
                        self.connection.close()
                        return

                    task_id = str(body.get("task_id", "")).strip()
                    segment_id = str(body.get("segment_id", "seg01")).strip()
                    request_id = str(body.get("request_id", "")).strip()
                    seg_key = f"{task_id}::{segment_id}"

                    with sim.lock:
                        if not sim.active_record or sim.active_record.get("seg_key") != seg_key:
                            self._send_json(400, {"error": "NO_ACTIVE_RECORDING", "state": sim.state})
                            return
                        sim.state = "FINALIZING"
                        corrupt_mode = sim.clip_corrupt_mode
                        rot_deg = sim.tkhd_rotation_deg

                    mp4_path = os.path.join(sim.storage_dir, f"{task_id}_{segment_id}.mp4")
                    clip_meta = write_synthetic_mp4(
                        mp4_path,
                        width=640,
                        height=360,
                        fps=30.0,
                        num_frames=66,  # 2.2s continuous crisp clip
                        tkhd_rotation_deg=rot_deg,
                        corrupt_mode=corrupt_mode,
                    )

                    with sim.lock:
                        now_ep = int(time.time() * 1000)
                        now_mo = int(time.monotonic() * 1000)
                        decodable_ok = clip_meta["size_bytes"] > 0 and corrupt_mode == "none"
                        sim.state = "IDLE"
                        seg_record = {
                            "receipt_schema": "recorder-receipt/1.0",
                            "receipt_type": "stop",
                            "request_id": request_id,
                            "task_id": task_id,
                            "segment_id": segment_id,
                            "accepted": True,
                            "state": "DONE" if clip_meta["size_bytes"] > 0 else "FAILED",
                            "fail_reason": None if clip_meta["size_bytes"] > 0 else "FILE_MISSING_OR_EMPTY",
                            "stop_to_done_ms": 185,
                            "auto_stopped": False,
                            "recorder": {
                                "duration_ms": clip_meta["duration_ms"],
                                "bytes": clip_meta["size_bytes"],
                                "finalize_error_code": 0 if clip_meta["size_bytes"] > 0 else 1,
                            },
                            "file": {
                                "name": f"{task_id}__{segment_id}.mp4",
                                "dir": "clips/",
                                "path": f"clips/{task_id}__{segment_id}.mp4",
                                "size_bytes": clip_meta["size_bytes"],
                                "sha256": clip_meta["sha256"],
                                "duration_ms": clip_meta["duration_ms"],
                                "decodable": clip_meta["size_bytes"] > 0,
                                "mtime_epoch_ms": now_ep,
                            },
                            "app": {"version": "0.2.0", "interface_version": "1.0"},
                            # Convenience internal fields for /v1/file simulator handler
                            "sha256": clip_meta["sha256"],
                            "duration_ms": clip_meta["duration_ms"],
                            "size_bytes": clip_meta["size_bytes"],
                            "path": mp4_path,
                        }
                        sim.segments[seg_key] = seg_record
                        sim.active_record = None
                        sim._log_event(
                            "REC_FINALIZE",
                            task_id=task_id,
                            segment_id=segment_id,
                            size_bytes=clip_meta["size_bytes"],
                            sha256=clip_meta["sha256"],
                            decodable=decodable_ok,
                        )
                        resp_payload = {
                            k: v for k, v in seg_record.items() if k not in ("path", "sha256", "duration_ms", "size_bytes")
                        }
                        self._send_json(200, resp_payload)
                    return

                self._send_json(404, {"error": "NOT_FOUND", "path": parsed.path})

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        self._httpd = ThreadingHTTPServer((self.host, self.requested_port), Handler)
        self.bound_port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._owns_storage and os.path.isdir(self.storage_dir):
            import shutil

            shutil.rmtree(self.storage_dir, ignore_errors=True)
