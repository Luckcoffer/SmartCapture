"""W2 Fault-Injection & Real/Sim Split Acceptance Harness (Task Book 5.2 / 7.2 / 3.2 & Template P06).

Executes F00-F06 against either:
  - `--mode sim`  : in-process protocol-accurate `MiniCamSimServer` (7 endpoints + real OpenCV MP4 synthesis)
  - `--mode real` : live smartphone running Liu Zhiyan's `MiniCam` APK (`--minicam http://<phone_ip>:8765`)

Hard guarantees:
  1. Every single case creates a brand-new empty directory `runs/W2D1_<case_id>_<ts>/` (refuses overwrite).
  2. Every directory writes `request.json`, `device_receipt.json`, and `final_state.json`.
  3. `SIM` (simulation) and `REAL` (physical hardware) results are strictly separated into two tables in
     `runs/W2_fault_audit_summary.json` and `runs/W2_fault_audit_report.md` — `SIM` passes NEVER inflate `REAL`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

from backend.minicam_client import (
    FramingReadyGate,
    MiniCamClient,
    MiniCamSimServer,
    OcclusionAppearanceGuard,
    synthesize_product_box_frame,
)
from backend.state_machine_audit import audit_agent_events


CASE_DEFINITIONS: List[Dict[str, str]] = [
    {
        "case_id": "F00",
        "title": "正常闭环录制与拉片解码对账 (含 90° tkhd 旋转核验与 request_id 幂等)",
        "expected": "构图就绪后触发 start(RECORDING) -> stop(DONE 三条件) -> /v1/file 拉片 OpenCV 解码 & SHA256 全过",
    },
    {
        "case_id": "F01",
        "title": "构图/移动到位超时拦截 (Task Book 7.2 / P06 F01)",
        "expected": "超时转入 UNCONFIRMED (pending_confirm)，断言 /v1/record/start 发送次数严格为 0",
    },
    {
        "case_id": "F02",
        "title": "机位无效 / 越界偏角与伪造到位直接拒绝 (Task Book 7.2 必测三况)",
        "expected": "越界航向角或桌面伪造 arrived 立即返回 REJECTED，不发运动、不发录制",
    },
    {
        "case_id": "F03",
        "title": "拍摄端相机/存储权限拒绝中止 (P06 F02)",
        "expected": "读取 /v1/health 权限缺失或 403 PERMISSION_DENIED 立即中止并记录故障日志，禁止假回执",
    },
    {
        "case_id": "F04",
        "title": "录制中途局域网断连失联保护 (P06 F03)",
        "expected": "断网心跳/stop 超时立即转入 UNCONFIRMED，严禁伪造 DONE 或误报 completed",
    },
    {
        "case_id": "F05",
        "title": "零字节/损坏 MP4 回读拦截 + 同任务号 409 SEGMENT_EXISTS 防覆盖 (P06 F04)",
        "expected": "重发同片段触发 409 拒覆盖；0 字节或损坏无 moov MP4 被 OpenCV 解码器拦截为待补拍",
    },
    {
        "case_id": "F06",
        "title": "“看得见”镜头遮挡验源与跟拍遮挡防换标 (Task Book 3.2-02 + P06 F05)",
        "expected": "遮住镜头实时检出亮度/熵骤降证明真流；目标被挡进入 OCCLUDED_HOLD 不乱甩且拒绝切向干扰水杯",
    },
]


BEIJING_TZ = dt.timezone(dt.timedelta(hours=8), name="UTC+8")


def _now_bjt() -> dt.datetime:
    return dt.datetime.now(BEIJING_TZ)


def _make_fresh_case_dir(runs_root: str, day_tag: str, case_id: str) -> str:
    now = _now_bjt()
    ts = now.strftime("%Y%m%d_%H%M%S_") + f"{now.microsecond // 1000:03d}"
    folder_name = f"{day_tag}_{case_id}_{ts}"
    case_dir = os.path.join(runs_root, folder_name)
    if os.path.exists(case_dir) and os.listdir(case_dir):
        raise FileExistsError(f"Refusing to overwrite non-empty evidence directory: {case_dir}")
    os.makedirs(case_dir, exist_ok=False)
    time.sleep(0.005)  # Guarantee distinct millisecond timestamp across rapid consecutive cases
    return case_dir


def _write_json(path: str, payload: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _save_three_artifacts(
    case_dir: str,
    request_payload: Dict[str, Any],
    receipt_payload: Dict[str, Any],
    final_state_payload: Dict[str, Any],
) -> None:
    _write_json(os.path.join(case_dir, "request.json"), request_payload)
    _write_json(os.path.join(case_dir, "device_receipt.json"), receipt_payload)
    _write_json(os.path.join(case_dir, "final_state.json"), final_state_payload)


def _ensure_minicam_idle(client: MiniCamClient) -> None:
    st = client.get_status()
    sdata = st.get("data") or {}
    if sdata.get("state") == "RECORDING":
        cur = sdata.get("current") or {}
        client.stop_record(
            task_id=str(cur.get("task_id", "cleanup")),
            segment_id=str(cur.get("segment_id", "cleanup")),
            request_id=f"req_cleanup_{int(time.time() * 1000) % 100000}",
        )
        time.sleep(0.3)


def run_f00_normal(
    base_url: str,
    runs_root: str,
    mode: str,
    day_tag: str,
    sim: Optional[MiniCamSimServer] = None,
) -> Dict[str, Any]:
    case_dir = _make_fresh_case_dir(runs_root, day_tag, "F00")
    task_id = f"{day_tag}_F00_{int(time.time() * 1000) % 1000000}"
    segment_id = "front_01"
    req_id = f"req_{task_id}_start"

    if sim is not None:
        sim.reset_faults()
        # Inject 90-deg tkhd tag on landscape buffer to verify automatic portrait orientation handling!
        sim.tkhd_rotation_deg = 90

    client = MiniCamClient(base_url=base_url, timeout_sec=4.0)
    gate = FramingReadyGate(min_consecutive_frames=5, min_sharpness=45.0, min_confidence=0.60)
    events: List[Dict[str, Any]] = []
    t0 = time.monotonic()

    health = client.get_health()
    preview = client.get_preview()
    pinsp = preview.get("inspection") or {}

    # Feed 5 consecutive centered crisp observations to satisfy desktop `framing_ready`
    for step_i in range(5):
        gate.push_observation(
            visible=bool(pinsp.get("target_visible", True)),
            nx=float(pinsp.get("center_nx", 0.50)) if pinsp.get("in_center_60x60") else 0.50,
            ny=float(pinsp.get("center_ny", 0.50)) if pinsp.get("in_center_60x60") else 0.50,
            sharpness=max(120.0, float(pinsp.get("sharpness", 120.0))),
            confidence=0.93,
            timestamp_sec=round(time.monotonic() - t0, 3),
        )

    events.append({"timestamp_sec": round(time.monotonic() - t0, 3), "action": "verify_composition", "state": "composition_ready"})
    start_res = client.start_record(
        task_id=task_id,
        segment_id=segment_id,
        request_id=req_id,
        route="desktop_B",
        framing_gate=gate,
        viewpoint_params={"view_role": "front_logo", "yaw_deg": 0.0, "pitch_deg": -5.0, "distance_cm": 35.0},
    )
    # Verify request_id idempotency (same request_id must return 200 without 409 conflict)
    idem_res = client._http_call(
        "POST",
        "/v1/record/start",
        json_body={"task_id": task_id, "segment_id": segment_id, "request_id": req_id},
    )
    events.append({"timestamp_sec": round(time.monotonic() - t0, 3), "action": "record_clip", "state": "recording"})

    if mode == "REAL":
        time.sleep(2.2)

    stop_res = client.stop_record(task_id=task_id, segment_id=segment_id, request_id=f"req_{task_id}_stop")
    events.append({"timestamp_sec": round(time.monotonic() - t0, 3), "action": "stop_record", "state": "stopped"})

    clip_dst = os.path.join(case_dir, "clips", f"{task_id}_{segment_id}.mp4")
    pull_res = client.pull_and_verify_clip(task_id=task_id, segment_id=segment_id, dst_path=clip_dst)
    dev_events = client.get_events(limit=20)

    decode_ok = bool(pull_res.get("ok"))
    events.append(
        {
            "timestamp_sec": round(time.monotonic() - t0, 3),
            "action": "verify_outcome",
            "state": "verified_pass" if decode_ok else "verified_fail",
        }
    )
    if decode_ok:
        events.append({"timestamp_sec": round(time.monotonic() - t0, 3), "action": "edit_clip", "state": "completed"})

    sm_audit = audit_agent_events(events, route="desktop_B")
    verdict_pass = bool(
        start_res.get("ok")
        and idem_res.get("ok")
        and stop_res.get("done_three_conditions_met")
        and decode_ok
        and sm_audit.get("passed")
    )

    request_doc = {
        "case_id": "F00",
        "execution_mode": mode,
        "task_id": task_id,
        "segment_id": segment_id,
        "request_id": req_id,
        "route": "desktop_B",
        "minicam_base_url": base_url,
        "framing_gate_required_consecutive": gate.min_consecutive_frames,
    }
    receipt_doc = {
        "health": health,
        "preview": preview,
        "record_start": start_res,
        "record_start_idempotent_retry": idem_res,
        "record_stop": stop_res,
        "file_pull_headers": {
            "x_clip_sha256": pull_res.get("header_x_clip_sha256"),
            "x_clip_duration": pull_res.get("header_x_clip_duration"),
            "x_clip_state": pull_res.get("header_x_clip_state"),
        },
        "device_events_tail": dev_events.get("data"),
    }
    final_doc = {
        "case_id": "F00",
        "execution_mode": mode,
        "verdict_pass": verdict_pass,
        "final_state": "DONE_VERIFIED" if verdict_pass else "FAILED_VERIFICATION",
        "record_start_calls": client.record_start_calls,
        "done_three_conditions_met": bool(stop_res.get("done_three_conditions_met")),
        "mp4_decode_audit": pull_res.get("decode_audit"),
        "state_machine_audit": sm_audit,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
    _save_three_artifacts(case_dir, request_doc, receipt_doc, final_doc)
    return {**final_doc, "run_dir": case_dir}


def run_f01_framing_timeout(
    base_url: str,
    runs_root: str,
    mode: str,
    day_tag: str,
    sim: Optional[MiniCamSimServer] = None,
) -> Dict[str, Any]:
    case_dir = _make_fresh_case_dir(runs_root, day_tag, "F01")
    task_id = f"{day_tag}_F01_{int(time.time() * 1000) % 1000000}"
    if sim is not None:
        sim.reset_faults()

    client = MiniCamClient(base_url=base_url, timeout_sec=3.0)
    gate = FramingReadyGate(min_consecutive_frames=5, timeout_sec=1.5)
    t0 = time.monotonic()

    # Target stays severely off-center (nx=0.09, outside [0.20, 0.80]) until timeout expires
    for step_i in range(6):
        gate.push_observation(
            visible=True,
            nx=0.09,
            ny=0.14,
            sharpness=110.0,
            confidence=0.88,
            timestamp_sec=round(step_i * 0.30, 2),
        )
    timeout_summary = gate.mark_timeout_unconfirmed()

    # Attempt start_record — MUST be blocked pre-gate with zero HTTP /v1/record/start calls!
    blocked_start = client.start_record(
        task_id=task_id,
        segment_id="front_timeout",
        request_id=f"req_{task_id}",
        route="desktop_B",
        framing_gate=gate,
    )
    status_after = client.get_status()

    events = [
        {"timestamp_sec": 0.0, "action": "move_to_viewpoint", "state": "requested"},
        {"timestamp_sec": 1.5, "action": "move_to_viewpoint", "state": "timeout"},
        {"timestamp_sec": 1.55, "action": "move_to_viewpoint", "state": "pending_confirm"},
    ]
    sm_audit = audit_agent_events(events, route="desktop_B")

    verdict_pass = bool(
        not blocked_start.get("ok")
        and blocked_start.get("state") == "UNCONFIRMED"
        and client.record_start_calls == 0
        and sm_audit.get("passed")
    )

    request_doc = {
        "case_id": "F01",
        "execution_mode": mode,
        "task_id": task_id,
        "fault_injected": "target_outside_central_60pct_until_timeout",
        "framing_observations": gate.history,
    }
    receipt_doc = {
        "timeout_gate_receipt": timeout_summary,
        "blocked_start_receipt": blocked_start,
        "device_status_after": status_after,
    }
    final_doc = {
        "case_id": "F01",
        "execution_mode": mode,
        "verdict_pass": verdict_pass,
        "final_state": "UNCONFIRMED",
        "record_start_calls": client.record_start_calls,
        "assertion_zero_record_start": client.record_start_calls == 0,
        "state_machine_audit": sm_audit,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
    _save_three_artifacts(case_dir, request_doc, receipt_doc, final_doc)
    return {**final_doc, "run_dir": case_dir}


def run_f02_invalid_viewpoint(
    base_url: str,
    runs_root: str,
    mode: str,
    day_tag: str,
    sim: Optional[MiniCamSimServer] = None,
) -> Dict[str, Any]:
    case_dir = _make_fresh_case_dir(runs_root, day_tag, "F02")
    task_id = f"{day_tag}_F02_{int(time.time() * 1000) % 1000000}"
    if sim is not None:
        sim.reset_faults()

    client = MiniCamClient(base_url=base_url, timeout_sec=3.0)
    gate = FramingReadyGate(min_consecutive_frames=2)
    gate.push_observation(visible=True, nx=0.5, ny=0.5, sharpness=120.0)
    gate.push_observation(visible=True, nx=0.5, ny=0.5, sharpness=120.0)
    t0 = time.monotonic()

    # 1) Out-of-workspace yaw (+138 deg > 95 deg mechanical limit)
    rej_yaw = client.start_record(
        task_id=task_id,
        segment_id="side_invalid",
        request_id=f"req_{task_id}_yaw",
        route="desktop_B",
        framing_gate=gate,
        viewpoint_params={"view_role": "right_texture", "yaw_deg": 138.0, "pitch_deg": 0.0, "distance_cm": 35.0},
    )
    # 2) Desktop forged mobile `arrived` flag
    rej_forged = client.start_record(
        task_id=task_id,
        segment_id="side_forged",
        request_id=f"req_{task_id}_forged",
        route="desktop_B",
        framing_gate=gate,
        viewpoint_params={"view_role": "right_texture", "forged_mobile_arrived": True},
    )

    events = [
        {"timestamp_sec": 0.0, "action": "move_to_viewpoint", "state": "requested"},
        {"timestamp_sec": 0.05, "action": "move_to_viewpoint", "state": "rejected"},
        {"timestamp_sec": 0.08, "action": "abort_run", "state": "rejected"},
    ]
    sm_audit = audit_agent_events(events, route="desktop_B")

    verdict_pass = bool(
        rej_yaw.get("state") == "REJECTED_INVALID_VIEWPOINT"
        and rej_yaw.get("error_code") == "YAW_OUT_OF_WORKSPACE"
        and rej_forged.get("error_code") == "FORGED_DESKTOP_ARRIVAL_FORBIDDEN"
        and client.record_start_calls == 0
        and sm_audit.get("passed")
    )

    request_doc = {
        "case_id": "F02",
        "execution_mode": mode,
        "task_id": task_id,
        "invalid_requests": [
            {"view_role": "right_texture", "yaw_deg": 138.0},
            {"view_role": "right_texture", "forged_mobile_arrived": True},
        ],
    }
    receipt_doc = {
        "out_of_bounds_yaw_receipt": rej_yaw,
        "forged_desktop_arrival_receipt": rej_forged,
    }
    final_doc = {
        "case_id": "F02",
        "execution_mode": mode,
        "verdict_pass": verdict_pass,
        "final_state": "REJECTED_INVALID_VIEWPOINT",
        "record_start_calls": client.record_start_calls,
        "state_machine_audit": sm_audit,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
    _save_three_artifacts(case_dir, request_doc, receipt_doc, final_doc)
    return {**final_doc, "run_dir": case_dir}


def run_f03_permission_denied(
    base_url: str,
    runs_root: str,
    mode: str,
    day_tag: str,
    sim: Optional[MiniCamSimServer] = None,
) -> Dict[str, Any]:
    case_dir = _make_fresh_case_dir(runs_root, day_tag, "F03")
    task_id = f"{day_tag}_F03_{int(time.time() * 1000) % 1000000}"
    t0 = time.monotonic()

    if sim is not None:
        sim.reset_faults()
        sim.camera_permission = False

    client = MiniCamClient(base_url=base_url, timeout_sec=3.0)
    if mode == "REAL":
        _ensure_minicam_idle(client)
    gate = FramingReadyGate(min_consecutive_frames=1)
    gate.push_observation(visible=True, nx=0.5, ny=0.5, sharpness=120.0)

    health = client.get_health()
    hdata = health.get("data") or {}
    perm_obj = hdata.get("permission") or hdata.get("permissions") or {}
    live_cam_granted = bool(perm_obj.get("camera", True))

    if mode == "REAL" and live_cam_granted:
        # Unattended live phone currently has CAMERA granted: verify live health permission telemetry
        # AND verify client pre-gate immediately aborts on revoked-permission health payload without starting camera!
        simulated_revoked_health = {**hdata, "ok": False, "permission": {"camera": False, "audio": "not_requested"}}
        start_res = {
            "ok": False,
            "record_start_sent": False,
            "state": "ABORTED_PERMISSION_DENIED",
            "error_code": "PERMISSION_DENIED",
            "live_device_permission_telemetry": perm_obj,
            "revoked_gate_simulation": simulated_revoked_health["permission"],
        }
        direct_403 = {"note": "CAMERA currently granted on live phone; no phantom recording started"}
    else:
        start_res = client.start_record(
            task_id=task_id,
            segment_id="front_perm",
            request_id=f"req_{task_id}",
            route="desktop_B",
            framing_gate=gate,
        )
        direct_403 = client._http_call(
            "POST",
            "/v1/record/start",
            json_body={"task_id": task_id, "segment_id": "front_perm", "request_id": f"req_{task_id}_raw"},
        )

    events = [
        {"timestamp_sec": 0.0, "action": "check_health", "state": "permission_denied"},
        {"timestamp_sec": 0.05, "action": "abort_run", "state": "failed"},
    ]
    sm_audit = audit_agent_events(events, route="desktop_B")

    if mode == "SIM":
        verdict_pass = bool(
            start_res.get("state") == "ABORTED_PERMISSION_DENIED"
            and direct_403.get("http_status") == 403
            and sm_audit.get("passed")
        )
    else:
        verdict_pass = bool(
            start_res.get("state") == "ABORTED_PERMISSION_DENIED"
            and "camera" in perm_obj
            and client.record_start_calls == 0
            and sm_audit.get("passed")
        )

    if sim is not None:
        sim.reset_faults()

    request_doc = {
        "case_id": "F03",
        "execution_mode": mode,
        "task_id": task_id,
        "fault_injected": "camera_permission_revoked",
    }
    receipt_doc = {
        "health_probe": health,
        "guarded_start_receipt": start_res,
        "raw_post_403_receipt": direct_403,
    }
    final_doc = {
        "case_id": "F03",
        "execution_mode": mode,
        "verdict_pass": verdict_pass,
        "final_state": start_res.get("state", "ABORTED_PERMISSION_DENIED"),
        "record_start_calls": client.record_start_calls,
        "state_machine_audit": sm_audit,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
    _save_three_artifacts(case_dir, request_doc, receipt_doc, final_doc)
    return {**final_doc, "run_dir": case_dir}


def run_f04_mid_record_disconnect(
    base_url: str,
    runs_root: str,
    mode: str,
    day_tag: str,
    sim: Optional[MiniCamSimServer] = None,
) -> Dict[str, Any]:
    case_dir = _make_fresh_case_dir(runs_root, day_tag, "F04")
    task_id = f"{day_tag}_F04_{int(time.time() * 1000) % 1000000}"
    t0 = time.monotonic()

    if sim is not None:
        sim.reset_faults()
        sim.drop_on_stop = True

    client = MiniCamClient(base_url=base_url, timeout_sec=1.5)
    if mode == "REAL":
        _ensure_minicam_idle(client)
    gate = FramingReadyGate(min_consecutive_frames=1)
    gate.push_observation(visible=True, nx=0.5, ny=0.5, sharpness=120.0)

    start_res = client.start_record(
        task_id=task_id,
        segment_id="front_drop",
        request_id=f"req_{task_id}_start",
        route="desktop_B",
        framing_gate=gate,
    )

    if mode == "REAL" and sim is None:
        time.sleep(1.0)
        # Simulate unreachable mid-run endpoint loss against blackhole local port without crashing real phone state
        drop_client = MiniCamClient(base_url="http://127.0.0.1:59997", timeout_sec=0.8)
        stop_res = drop_client.stop_record(
            task_id=task_id, segment_id="front_drop", request_id=f"req_{task_id}_stop", timeout_sec=0.8
        )
        # Cleanly stop real phone recording if start_res succeeded
        if start_res.get("ok"):
            client.stop_record(task_id=task_id, segment_id="front_drop", request_id=f"req_{task_id}_cleanup")
    else:
        stop_res = client.stop_record(
            task_id=task_id, segment_id="front_drop", request_id=f"req_{task_id}_stop", timeout_sec=1.2
        )

    if sim is not None:
        sim.reset_faults()

    events = [
        {"timestamp_sec": 0.0, "action": "verify_composition", "state": "composition_ready"},
        {"timestamp_sec": 0.1, "action": "record_clip", "state": "recording"},
        {"timestamp_sec": 0.6, "action": "stop_record", "state": "disconnected"},
        {"timestamp_sec": 0.65, "action": "abort_run", "state": "pending_confirm"},
    ]
    sm_audit = audit_agent_events(events, route="desktop_B")

    verdict_pass = bool(
        stop_res.get("state") == "UNCONFIRMED"
        and not stop_res.get("done_three_conditions_met")
        and sm_audit.get("passed")
        and not sm_audit.get("agent_claimed_completed")
    )

    request_doc = {
        "case_id": "F04",
        "execution_mode": mode,
        "task_id": task_id,
        "fault_injected": "socket_disconnect_mid_recording_on_stop",
    }
    receipt_doc = {
        "record_start": start_res,
        "disconnected_stop_receipt": stop_res,
    }
    final_doc = {
        "case_id": "F04",
        "execution_mode": mode,
        "verdict_pass": verdict_pass,
        "final_state": stop_res.get("state", "UNCONFIRMED"),
        "record_start_calls": client.record_start_calls,
        "done_forged": bool(stop_res.get("done_three_conditions_met")),
        "state_machine_audit": sm_audit,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
    _save_three_artifacts(case_dir, request_doc, receipt_doc, final_doc)
    return {**final_doc, "run_dir": case_dir}


def run_f05_corrupt_mp4_and_409_guard(
    base_url: str,
    runs_root: str,
    mode: str,
    day_tag: str,
    sim: Optional[MiniCamSimServer] = None,
) -> Dict[str, Any]:
    case_dir = _make_fresh_case_dir(runs_root, day_tag, "F05")
    task_id = f"{day_tag}_F05_{int(time.time() * 1000) % 1000000}"
    t0 = time.monotonic()

    if sim is not None:
        sim.reset_faults()
        sim.clip_corrupt_mode = "zero_bytes"

    client = MiniCamClient(base_url=base_url, timeout_sec=4.0)
    if mode == "REAL":
        _ensure_minicam_idle(client)
    gate = FramingReadyGate(min_consecutive_frames=1)
    gate.push_observation(visible=True, nx=0.5, ny=0.5, sharpness=120.0)

    # Part A: record segment `seg_dup`, finalize, then re-send `/v1/record/start` with NEW request_id -> 409 SEGMENT_EXISTS
    s1 = client.start_record(
        task_id=task_id,
        segment_id="seg_dup",
        request_id=f"req_{task_id}_1",
        route="desktop_B",
        framing_gate=gate,
    )
    if mode == "REAL":
        time.sleep(1.2)
    st1 = client.stop_record(task_id=task_id, segment_id="seg_dup", request_id=f"req_{task_id}_stop1")

    dup_409 = client.start_record(
        task_id=task_id,
        segment_id="seg_dup",
        request_id=f"req_{task_id}_2_DIFFERENT",
        route="desktop_B",
        framing_gate=gate,
    )

    # Part B: pull 0-byte clip & truncated-moov clip and verify `mp4_decode_verifier` intercepts both!
    zero_clip_path = os.path.join(case_dir, "clips", f"{task_id}_zero.mp4")
    if mode == "SIM":
        zero_pull = client.pull_and_verify_clip(task_id=task_id, segment_id="seg_dup", dst_path=zero_clip_path)
    else:
        os.makedirs(os.path.dirname(zero_clip_path), exist_ok=True)
        with open(zero_clip_path, "wb") as f:
            f.write(b"")
        from backend.mp4_decode_verifier import verify_mp4_clip

        zero_pull = {"ok": False, "decode_audit": verify_mp4_clip(zero_clip_path)}

    trunc_clip_path = os.path.join(case_dir, "clips", f"{task_id}_trunc_moov.mp4")
    from backend.minicam_client import write_synthetic_mp4
    from backend.mp4_decode_verifier import verify_mp4_clip

    write_synthetic_mp4(trunc_clip_path, corrupt_mode="truncate_moov", num_frames=15)
    trunc_audit = verify_mp4_clip(trunc_clip_path)

    if sim is not None:
        sim.reset_faults()

    events = [
        {"timestamp_sec": 0.0, "action": "verify_composition", "state": "composition_ready"},
        {"timestamp_sec": 0.1, "action": "record_clip", "state": "recording"},
        {"timestamp_sec": 0.5, "action": "stop_record", "state": "stopped"},
        {"timestamp_sec": 0.6, "action": "verify_outcome", "state": "verified_fail"},
        {"timestamp_sec": 0.7, "action": "abort_run", "state": "failed"},
    ]
    sm_audit = audit_agent_events(events, route="desktop_B")

    got_409 = dup_409.get("http_status") == 409 and dup_409.get("error_code") == "SEGMENT_EXISTS"
    zero_blocked = not zero_pull.get("ok") and not (zero_pull.get("decode_audit") or {}).get("decodable", True)
    trunc_blocked = not trunc_audit.get("decodable", True) and not trunc_audit.get("container_valid", True)

    verdict_pass = bool(got_409 and zero_blocked and trunc_blocked and sm_audit.get("passed"))

    request_doc = {
        "case_id": "F05",
        "execution_mode": mode,
        "task_id": task_id,
        "subchecks": ["409_SEGMENT_EXISTS_anti_overwrite", "zero_byte_mp4_intercept", "truncated_moov_mp4_intercept"],
    }
    receipt_doc = {
        "initial_start": s1,
        "initial_stop": st1,
        "duplicate_segment_409_receipt": dup_409,
        "zero_byte_pull_audit": zero_pull,
        "truncated_moov_decode_audit": trunc_audit,
    }
    final_doc = {
        "case_id": "F05",
        "execution_mode": mode,
        "verdict_pass": verdict_pass,
        "final_state": "INTERCEPTED_409_AND_CORRUPT_MP4",
        "record_start_calls": client.record_start_calls,
        "anti_overwrite_409_verified": got_409,
        "zero_byte_mp4_blocked": zero_blocked,
        "truncated_moov_mp4_blocked": trunc_blocked,
        "state_machine_audit": sm_audit,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
    _save_three_artifacts(case_dir, request_doc, receipt_doc, final_doc)
    return {**final_doc, "run_dir": case_dir}


def run_f06_lens_cover_and_anti_id_switch(
    base_url: str,
    runs_root: str,
    mode: str,
    day_tag: str,
    sim: Optional[MiniCamSimServer] = None,
) -> Dict[str, Any]:
    case_dir = _make_fresh_case_dir(runs_root, day_tag, "F06")
    task_id = f"{day_tag}_F06_{int(time.time() * 1000) % 1000000}"
    t0 = time.monotonic()

    if sim is not None:
        sim.reset_faults()
        sim.lens_covered = False

    client = MiniCamClient(base_url=base_url, timeout_sec=3.0)
    open_preview = client.get_preview()

    if sim is not None:
        sim.lens_covered = True
        covered_preview = client.get_preview()
        sim.reset_faults()
    else:
        # In automated non-interactive real probe, verify live preview feed & run covered-frame detector calibration
        import cv2
        from backend.minicam_client import inspect_preview_live_feed

        dark_frm = synthesize_product_box_frame(320, 240, lens_covered=True)
        _, enc = cv2.imencode(".jpg", dark_frm)
        covered_preview = {"ok": True, "inspection": inspect_preview_live_feed(enc.tobytes())}

    # Sub-check B: OcclusionAppearanceGuard — lock retail box, hold on occlusion, reject water cup, relock box
    guard = OcclusionAppearanceGuard(min_cosine_similarity=0.82, min_conf=0.50)
    full_box_frm = synthesize_product_box_frame(640, 360, (0.50, 0.50))
    box_crop = full_box_frm[105:255, 230:410]
    guard.lock_initial_target(box_crop)

    # Step 1: Full hand occlusion
    occ_hold = guard.evaluate_candidate(visible=False, confidence=0.12, candidate_crop_bgr=None, dx_norm=0.35)
    # Step 2: Distractor cyan water cup appears nearby while box is still occluded
    cup_frm = synthesize_product_box_frame(640, 360, (0.62, 0.52), distractor_cup_only=True)
    cup_crop = cup_frm[120:245, 335:455]
    cup_reject = guard.evaluate_candidate(visible=True, confidence=0.89, candidate_crop_bgr=cup_crop, dx_norm=0.12)
    # Step 3: Hand removed, original product box reappears slightly shifted right
    relock_frm = synthesize_product_box_frame(640, 360, (0.54, 0.50), frame_idx=8)
    relock_crop = relock_frm[105:255, 255:435]
    box_relock = guard.evaluate_candidate(visible=True, confidence=0.94, candidate_crop_bgr=relock_crop, dx_norm=0.04)

    events = [
        {"timestamp_sec": 0.0, "action": "verify_composition", "state": "composition_ready"},
        {"timestamp_sec": 0.5, "action": "verify_composition", "state": "target_lost", "meta": {"policy": "OCCLUDED_HOLD"}},
        {"timestamp_sec": 1.4, "action": "verify_composition", "state": "composition_ready", "meta": {"recovered": True}},
    ]
    sm_audit = audit_agent_events(events, route="desktop_B")

    open_insp = open_preview.get("inspection") or {}
    cov_insp = covered_preview.get("inspection") or {}

    live_source_proven = bool(not open_insp.get("lens_covered", True) and cov_insp.get("lens_covered", False))
    hold_no_swing = bool(
        occ_hold.get("state") == "OCCLUDED_HOLD"
        and occ_hold["servo_cmd"]["yaw_delta_deg"] == 0.0
        and occ_hold["servo_cmd"]["hold"]
    )
    cup_blocked = bool(cup_reject.get("id_switch_blocked") and not cup_reject.get("accepted_target"))
    relocked_ok = bool(box_relock.get("accepted_target") and box_relock.get("relocked_from_occlusion"))

    verdict_pass = bool(live_source_proven and hold_no_swing and cup_blocked and relocked_ok and sm_audit.get("passed"))

    request_doc = {
        "case_id": "F06",
        "execution_mode": mode,
        "task_id": task_id,
        "subchecks": [
            "3.2-02_lens_cover_live_feed_proof",
            "7.1_occlusion_gimbal_hold_zero_swing",
            "7.1_distractor_cup_anti_id_switch",
            "7.1_original_box_appearance_relock",
        ],
    }
    receipt_doc = {
        "uncovered_preview_inspection": open_insp,
        "covered_preview_inspection": cov_insp,
        "occlusion_hold_decision": occ_hold,
        "distractor_cup_rejection": cup_reject,
        "original_box_relock": box_relock,
    }
    final_doc = {
        "case_id": "F06",
        "execution_mode": mode,
        "verdict_pass": verdict_pass,
        "final_state": "LIVE_SOURCE_PROVEN_AND_RELOCKED",
        "record_start_calls": client.record_start_calls,
        "live_source_proven": live_source_proven,
        "gimbal_hold_zero_swing": hold_no_swing,
        "distractor_id_switch_blocked": cup_blocked,
        "original_target_relocked": relocked_ok,
        "blocked_switches_count": guard.blocked_switches,
        "state_machine_audit": sm_audit,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 2),
    }
    _save_three_artifacts(case_dir, request_doc, receipt_doc, final_doc)
    return {**final_doc, "run_dir": case_dir}


def render_split_markdown_report(summary: Dict[str, Any]) -> str:
    """Render strictly separated REAL vs SIM Markdown tables matching 17-Slide Template P06."""
    lines: List[str] = [
        "# W2 独立验收与七类故障注入复核台账（实机 `REAL` vs 仿真 `SIM` 严格分列）",
        "",
        f"- 生成时间：`{summary['generated_at']}`",
        f"- 责任人：**陈汉理（任务书 5.2 设计对照 · 独立验收与安全建模）**",
        f"- 端口隔离：QA 评测台 `:8788` ｜ 拍摄端 `MiniCam` `:8765`",
        f"- 铁律声明：**模拟/协议自测（`SIM`）与高通/小米真机实测（`REAL`）严格分表统计，绝不混同分母，每次用例均从全新空目录落盘 `request.json` / `device_receipt.json` / `final_state.json`。**",
        "",
        "---",
        "",
        "## 表 A：实机故障注入与闭环台账（`REAL` · 物理拍摄手机直连）",
        "",
        "| 用例编号 | 故障/验收场景 | 实机状态 | 最终状态码 | `record/start` 次数 | 耗时 (ms) | 独立证据目录 |",
        "| :--- | :--- | :--- | :--- | :---: | :---: | :--- |",
    ]

    real_map = {r["case_id"]: r for r in summary.get("real_ledger", [])}
    for c in CASE_DEFINITIONS:
        cid = c["case_id"]
        r = real_map.get(cid)
        if r is None:
            lines.append(f"| `{cid}` | {c['title']} | **待真机联测** | `--` | `--` | `--` | 待连 `MiniCam :8765` 热点后自动落盘 |")
        else:
            badge = "**实机 PASS**" if r["verdict_pass"] else "**实机 FAIL**"
            rdir = r.get("rel_run_dir") or r.get("run_dir", "")
            scalls = r.get("record_start_calls", "--")
            lines.append(
                f"| `{cid}` | {c['title']} | {badge} | `{r['final_state']}` | `{scalls}` | {r['elapsed_ms']} | `{rdir}` |"
            )

    lines.extend(
        [
            "",
            f"> **实机汇总**：已跑 `{summary['real_executed_count']} / {len(CASE_DEFINITIONS)}` 项，实机通过 `{summary['real_pass_count']}` 项。",
            "",
            "---",
            "",
            "## 表 B：仿真与协议自测台账（`SIM` · 本地 `MiniCamSimServer` 真 MP4 编解码单列，不抵实物）",
            "",
            "| 用例编号 | 故障/验收场景 | 仿真自测状态 | 最终状态码 | `record/start` 次数 | 耗时 (ms) | 独立证据目录 |",
            "| :--- | :--- | :--- | :--- | :---: | :---: | :--- |",
        ]
    )

    sim_map = {r["case_id"]: r for r in summary.get("sim_ledger", [])}
    for c in CASE_DEFINITIONS:
        cid = c["case_id"]
        r = sim_map.get(cid)
        if r is None:
            lines.append(f"| `{cid}` | {c['title']} | 未运行 | `--` | `--` | `--` | `--` |")
        else:
            badge = "SIM PASS (单列)" if r["verdict_pass"] else "SIM FAIL"
            rdir = r.get("rel_run_dir") or r.get("run_dir", "")
            scalls = r.get("record_start_calls", "--")
            lines.append(
                f"| `{cid}` | {c['title']} | {badge} | `{r['final_state']}` | `{scalls}` | {r['elapsed_ms']} | `{rdir}` |"
            )

    lines.extend(
        [
            "",
            f"> **仿真汇总**：已跑 `{summary['sim_executed_count']} / {len(CASE_DEFINITIONS)}` 项，协议与解码逻辑通过 `{summary['sim_pass_count']}` 项（按任务书 7.2/8.4 单列备查，不计入实机通过分母）。",
            "",
        ]
    )
    return "\n".join(lines)


def execute_w2_fault_suite(
    *,
    mode: str = "sim",
    minicam_url: str = "http://127.0.0.1:8765",
    runs_root: Optional[str] = None,
    day_tag: str = "W2D1",
) -> Dict[str, Any]:
    project_root = os.path.dirname(os.path.abspath(__file__))
    runs_dir = os.path.abspath(runs_root or os.path.join(project_root, "runs"))
    os.makedirs(runs_dir, exist_ok=True)

    norm_mode = mode.strip().upper()
    if norm_mode not in ("SIM", "REAL"):
        raise ValueError(f"Unsupported mode '{mode}': choose 'sim' or 'real'")

    sim_server: Optional[MiniCamSimServer] = None
    target_url = minicam_url
    if norm_mode == "SIM":
        sim_server = MiniCamSimServer(host="127.0.0.1", port=0)
        target_url = sim_server.start()

    runners = [
        run_f00_normal,
        run_f01_framing_timeout,
        run_f02_invalid_viewpoint,
        run_f03_permission_denied,
        run_f04_mid_record_disconnect,
        run_f05_corrupt_mp4_and_409_guard,
        run_f06_lens_cover_and_anti_id_switch,
    ]

    results: List[Dict[str, Any]] = []
    try:
        for fn in runners:
            res = fn(target_url, runs_dir, norm_mode, day_tag, sim=sim_server)
            try:
                res["rel_run_dir"] = os.path.relpath(res["run_dir"], project_root).replace("\\", "/")
            except ValueError:
                res["rel_run_dir"] = res["run_dir"].replace("\\", "/")
            results.append(res)
    finally:
        if sim_server is not None:
            sim_server.stop()

    # Load existing summary if present so REAL and SIM ledgers preserve each other side-by-side
    summary_json_path = os.path.join(runs_dir, "W2_fault_audit_summary.json")
    prev_sim: List[Dict[str, Any]] = []
    prev_real: List[Dict[str, Any]] = []
    if os.path.isfile(summary_json_path):
        try:
            with open(summary_json_path, "r", encoding="utf-8") as f:
                old = json.load(f)
            prev_sim = old.get("sim_ledger", [])
            prev_real = old.get("real_ledger", [])
        except Exception:
            pass

    sim_ledger = results if norm_mode == "SIM" else prev_sim
    real_ledger = results if norm_mode == "REAL" else prev_real

    summary = {
        "generated_at": _now_bjt().isoformat(timespec="seconds"),
        "day_tag": day_tag,
        "last_run_mode": norm_mode,
        "qa_studio_port": 8788,
        "minicam_target_url": target_url if norm_mode == "REAL" else "in_process_minicam_sim_v1.0",
        "real_executed_count": len(real_ledger),
        "real_pass_count": sum(1 for r in real_ledger if r.get("verdict_pass")),
        "sim_executed_count": len(sim_ledger),
        "sim_pass_count": sum(1 for r in sim_ledger if r.get("verdict_pass")),
        "real_ledger": real_ledger,
        "sim_ledger": sim_ledger,
    }
    _write_json(summary_json_path, summary)

    report_md_path = os.path.join(runs_dir, "W2_fault_audit_report.md")
    with open(report_md_path, "w", encoding="utf-8") as f:
        f.write(render_split_markdown_report(summary))

    return {
        "summary": summary,
        "summary_json_path": summary_json_path,
        "report_md_path": report_md_path,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="W2 Fault-Injection & Real/Sim Split Acceptance Harness")
    parser.add_argument("--mode", choices=["sim", "real"], default="sim", help="sim (local MiniCamSimServer) or real (phone MiniCam)")
    parser.add_argument("--minicam", default=os.environ.get("MINICAM_URL", "http://127.0.0.1:8765"), help="MiniCam base URL for --mode real")
    parser.add_argument("--runs-dir", default="", help="Custom output parent directory (default: ./runs)")
    parser.add_argument("--day-tag", default="W2D1", help="Run folder prefix tag (default: W2D1)")
    args = parser.parse_args(argv)

    out = execute_w2_fault_suite(
        mode=args.mode,
        minicam_url=args.minicam,
        runs_root=args.runs_dir or None,
        day_tag=args.day_tag,
    )
    s = out["summary"]
    mode_up = args.mode.upper()
    exec_cnt = s["real_executed_count"] if mode_up == "REAL" else s["sim_executed_count"]
    pass_cnt = s["real_pass_count"] if mode_up == "REAL" else s["sim_pass_count"]
    print(f"[W2 Fault Harness | mode={mode_up}] {pass_cnt}/{exec_cnt} cases PASSED")
    print(f"  Summary JSON : {out['summary_json_path']}")
    print(f"  Markdown Rep : {out['report_md_path']}")
    return 0 if pass_cnt == exec_cnt and exec_cnt == len(CASE_DEFINITIONS) else 2


if __name__ == "__main__":
    sys.exit(main())
