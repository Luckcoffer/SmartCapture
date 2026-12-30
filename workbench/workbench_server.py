#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双机通信机械臂 — 本机视觉工作台后端（仅 Python 标准库）。

复用 ../termux 下的 minicam_lib.py / esp_link.py / liveview.py / mock_minicam.py，
通过单一 MiniCamClient 会话统一调度实时预览、录制、拉片与 ESP32 通信（兼容 0.2.0 与 0.7.0+ 单会话）。

启动方式:
    python workbench_server.py --port 8899
"""

from __future__ import annotations

import argparse
import collections
import http.client
import json
import math
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

WORKBENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = WORKBENCH_DIR.parent
TERMUX_DIR = REPO_ROOT / "termux"
if not (TERMUX_DIR / "minicam_lib.py").exists():
    for _cand in (Path.home() / "minicam", WORKBENCH_DIR.parent):
        if (_cand / "minicam_lib.py").exists():
            TERMUX_DIR = _cand
            break
SMARTCAPTURE_EDGE = REPO_ROOT / "仓库" / "SmartCapture" / "edge"
RUNS_DIR = REPO_ROOT / "runs"
STATIC_DIR = WORKBENCH_DIR / "static"
CONFIG_PATH = WORKBENCH_DIR / "config.json"
TRAJ_PATH = WORKBENCH_DIR / "trajectories.json"
LIMITS_PATH = WORKBENCH_DIR / "arm_limits.json"
POSES_PATH = WORKBENCH_DIR / "saved_poses.json"
SIDE_PROFILE_PATH = WORKBENCH_DIR / "side_profile.json"
MARKED_OBJECTS_PATH = WORKBENCH_DIR / "marked_objects.json"
US_PER_DEG = 2000.0 / 270.0
# 已通过真机相机实测校准的手动控制方向：
# - 0 号底座 PWM ↑ -> 镜头向左转，故工作台点「右 (yaw>0)」需 PWM ↓ (乘 -1)
# - 3 号腕部 PWM ↑ -> 镜头抬头向上，故工作台点「上 (pitch>0)」需 PWM ↑ (乘 +1)
MANUAL_YAW_DIR = -1
MANUAL_PITCH_DIR = 1
DEFAULT_AXIS_LIMITS: Dict[str, List[int]] = {
    "0": [620, 2380],
    "1": [820, 2240],
    "2": [780, 2220],
    "3": [720, 1850],
    "4": [500, 2500],
    "5": [500, 2500],
}
AXIS_NAMES: Dict[int, str] = {
    0: "0号底座",
    1: "1号大臂",
    2: "2号小臂",
    3: "3号腕部",
    4: "4号滚转",
    5: "5号爪子",
}

if str(TERMUX_DIR) not in sys.path:
    sys.path.insert(0, str(TERMUX_DIR))
if SMARTCAPTURE_EDGE.is_dir() and str(SMARTCAPTURE_EDGE) not in sys.path:
    sys.path.insert(0, str(SMARTCAPTURE_EDGE))

import esp_link  # noqa: E402
import liveview  # noqa: E402
import minicam_lib  # noqa: E402
import mock_minicam  # noqa: E402

try:
    import cv2  # noqa: E402
    import numpy as np  # noqa: E402
    import multiview_depth  # noqa: E402
    import roi_marked_detector  # noqa: E402
except Exception:
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    multiview_depth = None  # type: ignore[assignment]
    roi_marked_detector = None  # type: ignore[assignment]


def now_ms() -> int:
    return int(time.time() * 1000)


def _local_ipv4_for(target_ip: str, port: int = 80) -> Optional[str]:
    if not target_ip or target_ip in ("127.0.0.1", "localhost"):
        return "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target_ip, int(port)))
            return s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        return None


def _subnet_mismatch_hint(target_ip: str, port: int) -> str:
    local_ip = _local_ipv4_for(target_ip, port)
    if not local_ip or local_ip.startswith("127.") or target_ip in ("127.0.0.1", "localhost"):
        return ""
    a = local_ip.split(".")
    b = target_ip.split(".")
    if len(a) == 4 and len(b) == 4 and a[:3] != b[:3]:
        return f"网段不一致：当前主机 IP 为 {local_ip}，目标为 {target_ip}（请切换到同一 Wi-Fi/热点，或在 USB 计算端手机 Termux 运行工作台并 adb forward）"
    return ""


def _send_udp_json(host: str, port: int, payload: Dict[str, Any], wait_reply_s: float = 0.25) -> Dict[str, Any]:
    """发送一条 UDP JSON 指令；若对端（如 esp32_udp_arm.py）回包则解析返回。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(max(0.05, float(wait_reply_s)))
    reply = None
    try:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sock.sendto(raw, (host, int(port)))
        if wait_reply_s > 0:
            try:
                data, _addr = sock.recvfrom(4096)
                reply = json.loads(data.decode("utf-8", "replace"))
            except (socket.timeout, TimeoutError, ValueError, OSError):
                reply = None
    finally:
        sock.close()
    return {"sent": payload, "reply": reply}


def _http_get_json(host: str, port: int, path: str, timeout: float = 2.0) -> Dict[str, Any]:
    t0 = time.monotonic()
    out: Dict[str, Any] = {
        "ok": False,
        "http_status": None,
        "rtt_ms": 0,
        "error": None,
        "error_detail": "",
        "data": None,
    }
    conn = http.client.HTTPConnection(host, int(port), timeout=float(timeout))
    try:
        conn.request("GET", path, headers={"Connection": "close", "Accept": "application/json"})
        resp = conn.getresponse()
        out["http_status"] = resp.status
        body = resp.read()
        try:
            out["data"] = json.loads(body.decode("utf-8"))
        except Exception:
            out["data"] = body.decode("utf-8", "replace")
        out["ok"] = resp.status == 200 and isinstance(out["data"], dict)
    except (socket.timeout, TimeoutError) as exc:
        out["error"], out["error_detail"] = "TIMEOUT", repr(exc)
    except ConnectionRefusedError as exc:
        out["error"], out["error_detail"] = "CONNECTION_REFUSED", repr(exc)
    except socket.gaierror as exc:
        out["error"], out["error_detail"] = "DNS_ERROR", repr(exc)
    except (BrokenPipeError, ConnectionResetError, http.client.RemoteDisconnected) as exc:
        out["error"], out["error_detail"] = "DISCONNECTED", repr(exc)
    except (OSError, http.client.HTTPException) as exc:
        out["error"], out["error_detail"] = "UNREACHABLE", repr(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    out["rtt_ms"] = int((time.monotonic() - t0) * 1000)
    return out


class WorkbenchState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.config: Dict[str, Any] = self._load_config()
        self.client: minicam_lib.MiniCamClient = self._make_client()

        # Live preview hub
        self.live_hub: Optional[liveview.LiveHub] = None
        self.live_thread: Optional[threading.Thread] = None
        self.last_snap_jpeg: Optional[bytes] = None
        self.last_snap_meta: Optional[Dict[str, Any]] = None

        # Background record_clip job
        self.record_job: Dict[str, Any] = {
            "running": False,
            "job_id": None,
            "task_id": None,
            "segment_id": None,
            "duration_ms": None,
            "started_ms": None,
            "finished_ms": None,
            "result": None,
            "error": None,
        }

        # Built-in Mock MiniCam server
        self.mock_server: Optional[mock_minicam.MockMiniCam] = None
        self.mock_meta: Dict[str, Any] = {"running": False}

        # ESP counters & tracking switch state
        self.esp_ping_seq = 1
        self.esp_servo_seq = 1
        self.esp_vision_seq = 1
        self.esp_tracking_enabled = True
        self.user_tracking_locked_off = False  # 用户主动点关闭跟随时强制锁定，禁止后台线程私自重新打开
        self._guard_stop_event = threading.Event()
        self._backtrack_stop_event = threading.Event()
        self.backtrack_status: Dict[str, Any] = {
            "enabled": True,
            "recovering": False,
            "last_event": "就绪（丢框自动沿历史轨迹回溯，防停滞/防猛冲）",
        }

        # 机械臂轨迹录制与重播
        self.trajectories: List[Dict[str, Any]] = self._load_trajectories()
        self.traj_rec: Dict[str, Any] = {
            "recording": False,
            "name": "",
            "started_ms": None,
            "events": [],
        }
        self.traj_play: Dict[str, Any] = {
            "playing": False,
            "traj_id": None,
            "name": "",
            "current_step": 0,
            "total_steps": 0,
            "error": None,
        }
        self._traj_stop_event = threading.Event()

        # 机械臂限位记录、禁区拦截与自动卡住探边
        self.limits: Dict[str, Any] = self._load_limits()
        self.last_real_pwm: List[Optional[int]] = [None, None, None, None, None, None]
        self.probe_state: Dict[str, Any] = {
            "running": False,
            "axis": None,
            "direction": "",
            "step": 0,
            "message": "空闲",
            "found": [],
            "error": None,
        }
        self._probe_stop_event = threading.Event()

        # 多视角多拍深度估计状态
        self.depth_views: List[Dict[str, Any]] = []
        self.depth_job: Dict[str, Any] = {
            "running": False,
            "message": "空闲（至少拍摄 2 张不同视角照片即可测距）",
            "run_name": None,
            "result": None,
            "error": None,
        }
        self._depth_stop_event = threading.Event()

        # 机械臂一键换面（含可持久化正侧面精调配置）& 自动正侧面连拍导出成片
        self.side_profile: Dict[str, Any] = self._load_side_profile()
        self.face_switch_job: Dict[str, Any] = {
            "running": False,
            "current_face": "front",
            "front_anchor_pwm": None,
            "front_centered": False,
            "side_centered": False,
            "aligning": False,
            "center_dx": None,
            "center_dy": None,
            "last_orbit": None,
            "message": "当前：正面基准（点击「正面识别」居中后自动录拍侧面；点击「侧面识别」到位后持续追踪至正中央）",
            "error": None,
        }
        self._face_stop_event = threading.Event()
        self.front_side_job: Dict[str, Any] = {
            "running": False,
            "stage": "idle",
            "message": "空闲",
            "run_name": None,
            "recording_active": False,
            "recorded_sec": 0.0,
            "recorded_frames": 0,
            "front_centered": False,
            "side_centered": False,
            "front_clip": None,
            "side_clip": None,
            "stream_clip": None,
            "final_clip": None,
            "phone_album": None,
            "encoder": None,
            "completed_at": None,
            "error": None,
        }
        self._front_side_stop_event = threading.Event()
        self._home_stop_event = threading.Event()
        self.home_job: Dict[str, Any] = {"running": False, "message": "空闲"}
        # 历史位姿面包屑轨迹栈（仅记录真实到达点并标记是否看见框，丢框时沿原路缓慢回退 1+4 步直至重现识别框）
        self._pose_history: List[Dict[str, Any]] = []
        self._last_visible_pwm: Optional[List[Optional[int]]] = None
        self._last_box_seen_mono: float = 0.0

        # 目标位姿记忆与任意位置一键直达（持久化到 saved_poses.json）
        self.saved_poses: List[Dict[str, Any]] = self._load_saved_poses()
        self.pose_goto_job: Dict[str, Any] = {
            "running": False,
            "pose_id": None,
            "name": "",
            "progress": 0,
            "total": 0,
            "message": "空闲（记录最终位置后，无论当前在哪都可一键直达）",
            "error": None,
        }
        self._pose_goto_stop_event = threading.Event()

        # 人为框选空间跟踪 + 模型核验框内是否含已标记物体（支持 K40 主通道 + 本机自动兜底）
        self.marked_registry = (
            roi_marked_detector.MarkedObjectRegistry(MARKED_OBJECTS_PATH)
            if roi_marked_detector is not None else None
        )
        self.local_roi_ctrl = (
            roi_marked_detector.ManualRoiController(
                self.marked_registry,
                vit_onnx_path=SMARTCAPTURE_EDGE / "models" / "vit.onnx",
            )
            if (roi_marked_detector is not None and self.marked_registry is not None) else None
        )
        self._local_yolo_model = None
        self._local_roi_thread: Optional[threading.Thread] = None
        self._local_roi_stop = threading.Event()
        self.local_roi_latest: Optional[Dict[str, Any]] = None
        self.roi_backend: str = "none"  # "k40" | "local_pc" | "none"
        self.roi_last_norm: Optional[List[float]] = None
        self.roi_follow_mode: str = "all_faces"  # "all_faces" | "front_face" | "top_face" | "side_face" | "object" | "space" | "marked_only"
        self.roi_only_marked: bool = False
        self.roi_last_inspect: Optional[Dict[str, Any]] = None
        self.roi_set_at: float = 0.0
        self.roi_ttl_s: float = 5.0

        # Activity logs
        self.logs: Deque[Dict[str, Any]] = collections.deque(maxlen=120)
        self.add_log("system", True, "视觉工作台已就绪（小米9惯量抑振 + 三面中心趋势 + 历史回溯守卫）", {"runs_dir": str(RUNS_DIR)})
        # 启动后台双守护线程：1) 跟随关闭强一致防回弹；2) 普通追踪丢框自动沿历史轨迹回溯不呆停
        threading.Thread(target=self._background_guard_loop, daemon=True).start()

    def _default_config(self) -> Dict[str, Any]:
        return {
            "minicam_host": os.environ.get("MINICAM_HOST", "127.0.0.1"),
            "minicam_port": int(os.environ.get("MINICAM_PORT", "8765")),
            "minicam_password": os.environ.get("MINICAM_PASSWORD", ""),
            "minicam_timeout": 5.0,
            "esp_host": os.environ.get("ESP_HOST", ""),
            "esp_port": int(os.environ.get("ESP_PORT", "8080")),
            "esp_udp_discover_port": 8766,
            "esp_udp_servo_port": 9876,
            "esp_udp_vision_port": 9000,
            "vision_url": os.environ.get("VISION_URL", "http://127.0.0.1:8091"),
            "local_save_dir": os.environ.get("SMARTCAPTURE_SAVE_DIR", str(Path.home() / "Videos" / "SmartCapture")),
        }

    def _load_config(self) -> Dict[str, Any]:
        cfg = self._default_config()
        if CONFIG_PATH.exists():
            try:
                saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    cfg.update(saved)
            except Exception:
                pass
        return cfg

    def _save_config(self) -> None:
        try:
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(
                json.dumps(self.config, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    # ------------------------------------------------------------------ 轨迹持久化 / 录制 / 重播

    def _load_trajectories(self) -> List[Dict[str, Any]]:
        if TRAJ_PATH.exists():
            try:
                data = json.loads(TRAJ_PATH.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
            except Exception:
                pass
        return []

    def _save_trajectories(self) -> None:
        try:
            TRAJ_PATH.parent.mkdir(parents=True, exist_ok=True)
            TRAJ_PATH.write_text(
                json.dumps(self.trajectories, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    # ------------------------------------------------------------------ 限位记录、拦截与自动卡住探边

    def _default_limits_doc(self) -> Dict[str, Any]:
        return {
            "enforce": True,
            "margin_pwm": 25,
            "pose_radius_pwm": 45,
            "axis_limits": {k: list(v) for k, v in DEFAULT_AXIS_LIMITS.items()},
            "limit_poses": [],
        }

    def _load_limits(self) -> Dict[str, Any]:
        doc = self._default_limits_doc()
        if LIMITS_PATH.exists():
            try:
                saved = json.loads(LIMITS_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if "enforce" in saved:
                        doc["enforce"] = bool(saved["enforce"])
                    if "margin_pwm" in saved:
                        doc["margin_pwm"] = max(0, min(150, int(saved["margin_pwm"])))
                    if "pose_radius_pwm" in saved:
                        doc["pose_radius_pwm"] = max(15, min(200, int(saved["pose_radius_pwm"])))
                    if isinstance(saved.get("axis_limits"), dict):
                        for k, pair in saved["axis_limits"].items():
                            if str(k) in doc["axis_limits"] and isinstance(pair, list) and len(pair) == 2:
                                lo = max(500, min(2500, int(pair[0])))
                                hi = max(500, min(2500, int(pair[1])))
                                if lo < hi:
                                    doc["axis_limits"][str(k)] = [lo, hi]
                    if isinstance(saved.get("limit_poses"), list):
                        doc["limit_poses"] = saved["limit_poses"]
            except Exception:
                pass
        return doc

    def _save_limits(self) -> None:
        try:
            LIMITS_PATH.parent.mkdir(parents=True, exist_ok=True)
            LIMITS_PATH.write_text(
                json.dumps(self.limits, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @staticmethod
    def _pwm_to_deg(p: Optional[int]) -> Optional[float]:
        if p is None:
            return None
        return round((float(p) - 1500.0) / US_PER_DEG, 1)

    def limits_state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "enforce": bool(self.limits.get("enforce", True)),
                "margin_pwm": int(self.limits.get("margin_pwm", 25)),
                "pose_radius_pwm": int(self.limits.get("pose_radius_pwm", 45)),
                "axis_limits": {k: list(v) for k, v in (self.limits.get("axis_limits") or {}).items()},
                "limit_poses": list(self.limits.get("limit_poses") or []),
                "last_real_pwm": list(self.last_real_pwm),
                "last_real_deg": [self._pwm_to_deg(x) for x in self.last_real_pwm],
                "probe": dict(self.probe_state),
                "file_path": str(LIMITS_PATH),
            }

    def _query_esp_real_pwm(self, host: str, udp_port: int, sync: bool = False) -> Optional[List[Optional[int]]]:
        res = _send_udp_json(host, udp_port, {"msg_type": "read_state", "sync": bool(sync)}, wait_reply_s=0.45)
        rep = res.get("reply")
        if isinstance(rep, dict) and rep.get("ok"):
            real = rep.get("real_pwm") or rep.get("cmd_pwm")
            if isinstance(real, list) and len(real) >= 5:
                out: List[Optional[int]] = [
                    (int(real[i]) if i < len(real) and real[i] is not None else None)
                    for i in range(6)
                ]
                with self.lock:
                    for i in range(6):
                        if out[i] is not None:
                            self.last_real_pwm[i] = out[i]
                return out
        return None

    def sync_limits_to_esp(self) -> Dict[str, Any]:
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if not host:
            return {"ok": False, "error": "NO_ESP_HOST", "message": "未配置 ESP32 IP"}
        with self.lock:
            lims = {k: list(v) for k, v in (self.limits.get("axis_limits") or {}).items()}
        res = _send_udp_json(host, udp_port, {"msg_type": "set_limits", "limits": lims, "persist": True}, wait_reply_s=0.5)
        rep = res.get("reply")
        ok = isinstance(rep, dict) and rep.get("ok") is True
        self.add_log("limits", ok, "已同步本地限位到 ESP32" + ("" if ok else "（ESP32 未回复，请先运行新版 esp32_udp_arm.py）"), rep or lims)
        return {"ok": ok, "udp_reply": rep, "limits": lims}

    def _check_axis_limit_guard(self, axis: int, cur_pwm: List[Optional[int]], delta_deg: float) -> Optional[str]:
        """检查本次单轴移动是否越过已记录的轴限位或位姿禁区；允许往安全区内部回退。"""
        with self.lock:
            if not self.limits.get("enforce", True):
                return None
            pair = (self.limits.get("axis_limits") or {}).get(str(axis))
            poses = list(self.limits.get("limit_poses") or [])
            default_r = int(self.limits.get("pose_radius_pwm", 45))

        cur_val = cur_pwm[axis] if (0 <= axis < len(cur_pwm)) else None
        if cur_val is None:
            return None
        delta_pwm = float(delta_deg) * US_PER_DEG
        target_pwm = cur_val + delta_pwm

        if pair and len(pair) == 2:
            lo, hi = int(pair[0]), int(pair[1])
            if delta_pwm < 0 and target_pwm < lo - 1:
                return f"{AXIS_NAMES.get(axis, f'{axis}号')} 已触及最小限位 {lo}us（当前 {cur_val}us），禁止继续向负方向移动"
            if delta_pwm > 0 and target_pwm > hi + 1:
                return f"{AXIS_NAMES.get(axis, f'{axis}号')} 已触及最大限位 {hi}us（当前 {cur_val}us），禁止继续向正方向移动"

        # 检查多轴极限禁区位姿（仅当目标位置更靠近禁区且进入半径内时拦截，远离禁区放行）
        for pose in poses:
            if pose.get("kind") != "manual_pose":
                continue
            pp = pose.get("pwm")
            if not isinstance(pp, list) or len(pp) < 4:
                continue
            radius = float(pose.get("radius_pwm") or default_r)
            cur_d2 = 0.0
            new_d2 = 0.0
            valid_dims = 0
            for i in range(4):
                if pp[i] is None or cur_pwm[i] is None:
                    continue
                valid_dims += 1
                c_i = float(cur_pwm[i])
                n_i = target_pwm if i == axis else c_i
                p_i = float(pp[i])
                cur_d2 += (c_i - p_i) ** 2
                new_d2 += (n_i - p_i) ** 2
            if valid_dims >= 3 and (new_d2 < radius * radius) and (new_d2 < cur_d2 - 4.0):
                return f"已触及记录的极限位姿禁区「{pose.get('name', pose.get('id'))}」，禁止继续靠近"
        return None

    def execute_axis_step(self, host: str, udp_port: int, http_port: int,
                          axis: int, delta_deg: float, time_ms: int = 350,
                          bypass_guard: bool = False, raw_bounds: bool = False,
                          fetch_http: bool = True) -> Dict[str, Any]:
        """单轴安全点动（支持 0~4 号任意轴），带本地限位和位姿禁区拦截。"""
        axis = int(axis)
        if not (0 <= axis <= 5):
            return {"ok": False, "reason": "invalid_axis", "message": f"无效轴号: {axis}"}

        real = self._query_esp_real_pwm(host, udp_port, sync=False)
        cur_snapshot = real if real is not None else list(self.last_real_pwm)
        if not bypass_guard:
            blocked_msg = self._check_axis_limit_guard(axis, cur_snapshot, delta_deg)
            if blocked_msg:
                self.add_log("limits", False, f"拦截越界移动: {blocked_msg}")
                return {
                    "ok": False,
                    "blocked": True,
                    "reason": "limit_blocked",
                    "message": blocked_msg,
                    "limits": self.limits_state(),
                }

        with self.lock:
            seq = self.esp_servo_seq
            self.esp_servo_seq += 1
        pkt: Dict[str, Any] = {
            "msg_type": "servo_axis",
            "seq": seq,
            "axis": axis,
            "delta_deg": round(max(-15.0, min(15.0, float(delta_deg))), 3),
            "time_ms": max(80, min(2000, int(time_ms))),
            "state": "TRACKING",
        }
        if raw_bounds:
            pkt["raw_bounds"] = True
        res = _send_udp_json(host, udp_port, pkt, wait_reply_s=0.4)
        rep = res.get("reply")
        ok = isinstance(rep, dict) and rep.get("ok") is True
        if ok and isinstance(rep.get("pwm"), list):
            with self.lock:
                for i in range(min(6, len(rep["pwm"]))):
                    if rep["pwm"][i] is not None:
                        self.last_real_pwm[i] = int(rep["pwm"][i])
        servo_state = _http_get_json(host, http_port, "/api/servo", timeout=1.0) if fetch_http else None
        return {
            "ok": ok,
            "axis": axis,
            "delta_deg": delta_deg,
            "udp_reply": rep,
            "servo": servo_state,
            "limits": self.limits_state(),
        }

    def record_limit_current(self, mode: str, axis: Optional[int] = None,
                             name: str = "", note: str = "",
                             margin_pwm: Optional[int] = None,
                             auto_sync: bool = True) -> Dict[str, Any]:
        """读取机械臂当前真实物理位置，记录为单轴最小/最大限位或完整极限位姿禁区并落盘。"""
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        real = self._query_esp_real_pwm(host, udp_port, sync=True)
        if not real or all(v is None for v in real[:5]):
            raise RuntimeError("无法读取机械臂真实位置（请确认 ESP32 在线且主电源已开）")

        with self.lock:
            margin = int(self.limits.get("margin_pwm", 25)) if margin_pwm is None else max(0, min(150, int(margin_pwm)))
            entry: Dict[str, Any] = {
                "id": uuid.uuid4().hex[:8],
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "pwm": list(real),
                "deg": [self._pwm_to_deg(x) for x in real],
                "note": note.strip(),
            }
            if mode in ("axis_min", "axis_max"):
                if axis is None or not (0 <= int(axis) <= 4):
                    raise ValueError("记录单轴限位必须指定轴号 0~4")
                ax = int(axis)
                val = real[ax]
                if val is None:
                    raise RuntimeError(f"无法读取 {AXIS_NAMES.get(ax, ax)} 的真实位置")
                lo, hi = self.limits["axis_limits"].get(str(ax), [550, 2450])
                if mode == "axis_min":
                    safe_lim = max(500, min(2480, int(val) + margin))
                    if safe_lim >= hi:
                        hi = min(2500, safe_lim + 60)
                    self.limits["axis_limits"][str(ax)] = [safe_lim, hi]
                    entry.update(
                        kind="manual_min",
                        axis=ax,
                        direction="min",
                        raw_pwm=int(val),
                        limit_pwm=safe_lim,
                        name=name.strip() or f"{AXIS_NAMES[ax]} 最小限位 ({safe_lim}us)",
                    )
                else:
                    safe_lim = max(520, min(2500, int(val) - margin))
                    if safe_lim <= lo:
                        lo = max(500, safe_lim - 60)
                    self.limits["axis_limits"][str(ax)] = [lo, safe_lim]
                    entry.update(
                        kind="manual_max",
                        axis=ax,
                        direction="max",
                        raw_pwm=int(val),
                        limit_pwm=safe_lim,
                        name=name.strip() or f"{AXIS_NAMES[ax]} 最大限位 ({safe_lim}us)",
                    )
            else:
                # 完整极限位姿禁区
                entry.update(
                    kind="manual_pose",
                    axis=None,
                    direction="pose",
                    radius_pwm=int(self.limits.get("pose_radius_pwm", 45)),
                    name=name.strip() or f"极限位姿_{time.strftime('%H%M%S')}",
                )
            self.limits["limit_poses"].insert(0, entry)
            self._save_limits()

        sync_res = self.sync_limits_to_esp() if (auto_sync and mode in ("axis_min", "axis_max")) else None
        self.add_log("limits", True, f"已记录限位「{entry['name']}」并保存到 arm_limits.json", entry)
        return {"ok": True, "recorded": entry, "sync": sync_res, "limits": self.limits_state()}

    def update_limits_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            if "enforce" in patch:
                self.limits["enforce"] = bool(patch["enforce"])
            if "margin_pwm" in patch:
                self.limits["margin_pwm"] = max(0, min(150, int(patch["margin_pwm"])))
            if "pose_radius_pwm" in patch:
                self.limits["pose_radius_pwm"] = max(15, min(200, int(patch["pose_radius_pwm"])))
            if isinstance(patch.get("axis_limits"), dict):
                for k, pair in patch["axis_limits"].items():
                    if str(k) in self.limits["axis_limits"] and isinstance(pair, list) and len(pair) == 2:
                        lo = max(500, min(2500, int(pair[0])))
                        hi = max(500, min(2500, int(pair[1])))
                        if lo < hi:
                            self.limits["axis_limits"][str(k)] = [lo, hi]
            self._save_limits()
        sync_res = self.sync_limits_to_esp() if bool(patch.get("sync_esp", True)) else None
        self.add_log("limits", True, "限位配置已更新并保存本地", {"enforce": self.limits["enforce"], "axis_limits": self.limits["axis_limits"]})
        return {"ok": True, "sync": sync_res, "limits": self.limits_state()}

    def delete_limit_pose(self, pose_id: str) -> Dict[str, Any]:
        with self.lock:
            self.limits["limit_poses"] = [p for p in self.limits["limit_poses"] if p.get("id") != pose_id]
            self._save_limits()
        self.add_log("limits", True, f"已删除限位记录 {pose_id}")
        return {"ok": True, "limits": self.limits_state()}

    def reset_limits(self) -> Dict[str, Any]:
        with self.lock:
            self.limits = self._default_limits_doc()
            self._save_limits()
        sync_res = self.sync_limits_to_esp()
        self.add_log("limits", True, "已恢复默认安全限位并同步到 ESP32")
        return {"ok": True, "sync": sync_res, "limits": self.limits_state()}

    def stop_limit_probe(self) -> Dict[str, Any]:
        self._probe_stop_event.set()
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if host:
            _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
        with self.lock:
            self.probe_state["running"] = False
            self.probe_state["message"] = "已手动停止探边"
        return {"ok": True, "limits": self.limits_state()}

    def start_limit_probe(self, axis: str = "0", direction: str = "both",
                          step_deg: float = 4.0, margin_pwm: Optional[int] = None) -> Dict[str, Any]:
        """
        自动自由运动探边（卡住检测）：
        让机械臂指定轴以小步长（默认 4°/360ms）缓慢运动，每步回读真实电位器位置 (#00xPRAD!)；
        一旦检测到机械卡住（连续 2 步实际位移 < 28% 期望位移，或跟踪滞后 >= 48us，或触及出厂边界），
        立刻急停 + 安全回退 margin_pwm + 自动保存限位到 arm_limits.json 并同步给 ESP32！
        """
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        if direction not in ("min", "max", "both"):
            raise ValueError("direction 必须为 min / max / both")
        step_deg = max(2.0, min(6.0, float(step_deg)))
        axes_to_probe = [0, 1, 2, 3] if str(axis) == "all" else [int(axis)]
        for ax in axes_to_probe:
            if not (0 <= ax <= 4):
                raise ValueError("轴号必须在 0~4 之间")

        with self.lock:
            if self.probe_state.get("running"):
                raise RuntimeError("自动探边正在运行中，请等待完成或先停止")
            if self.traj_play.get("playing"):
                raise RuntimeError("轨迹正在重播，请先停止重播")
            margin = int(self.limits.get("margin_pwm", 25)) if margin_pwm is None else max(10, min(120, int(margin_pwm)))
            self._probe_stop_event.clear()
            self.probe_state = {
                "running": True,
                "axis": axis,
                "direction": direction,
                "step": 0,
                "message": "准备开始自动探边（暂停视觉跟踪）...",
                "found": [],
                "error": None,
            }

        self.add_log("limits", True, f"启动自动卡住探边: axis={axis}, dir={direction}, step={step_deg}°")

        def _probe_worker() -> None:
            try:
                # 探边前暂停视觉跟踪，防止干扰
                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": False}, wait_reply_s=0.35)
                with self.lock:
                    self.esp_tracking_enabled = False
                dirs = ["min", "max"] if direction == "both" else [direction]
                expected_pwm = step_deg * US_PER_DEG

                for ax in axes_to_probe:
                    if self._probe_stop_event.is_set():
                        break
                    start_real_all = self._query_esp_real_pwm(host, udp_port, sync=True)
                    if not start_real_all or start_real_all[ax] is None:
                        raise RuntimeError(f"无法读取 {AXIS_NAMES[ax]} 真实位置，终止探边")
                    origin_pwm = int(start_real_all[ax])

                    for d_name in dirs:
                        if self._probe_stop_event.is_set():
                            break
                        sign = -1.0 if d_name == "min" else 1.0
                        stall_streak = 0
                        cur_real = self._query_esp_real_pwm(host, udp_port, sync=True)
                        if not cur_real or cur_real[ax] is None:
                            break
                        prev_pwm = int(cur_real[ax])
                        found_limit: Optional[int] = None
                        stall_reason = ""

                        for step_idx in range(1, 45):
                            if self._probe_stop_event.is_set():
                                break
                            with self.lock:
                                self.probe_state["step"] = step_idx
                                self.probe_state["message"] = (
                                    f"探测 {AXIS_NAMES[ax]} {'负向(Min)' if d_name == 'min' else '正向(Max)'} "
                                    f"第 {step_idx} 步（当前 {prev_pwm}us / {self._pwm_to_deg(prev_pwm)}°）"
                                )
                            # 发送小步长慢速试探指令
                            with self.lock:
                                seq = self.esp_servo_seq
                                self.esp_servo_seq += 1
                            res_mv = _send_udp_json(host, udp_port, {
                                "msg_type": "servo_axis",
                                "seq": seq,
                                "axis": ax,
                                "delta_deg": round(sign * step_deg, 2),
                                "time_ms": 360,
                                "state": "TRACKING",
                                "raw_bounds": True,
                            }, wait_reply_s=0.4)
                            rep_mv = res_mv.get("reply") or {}
                            cmd_target = rep_mv.get("axis_pwm")

                            if self._probe_stop_event.wait(0.46):
                                break

                            after_all = self._query_esp_real_pwm(host, udp_port, sync=False)
                            if not after_all or after_all[ax] is None:
                                _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                                raise RuntimeError(f"探边期间 {AXIS_NAMES[ax]} 回读丢失，已急停保护")
                            after_pwm = int(after_all[ax])
                            moved = abs(after_pwm - prev_pwm)
                            lag = abs(int(cmd_target) - after_pwm) if cmd_target is not None else 0

                            hit_hw_bound = (d_name == "min" and after_pwm <= 575) or (d_name == "max" and after_pwm >= 2425)
                            if moved < max(6.0, expected_pwm * 0.28):
                                stall_streak += 1
                            else:
                                stall_streak = 0

                            if hit_hw_bound or stall_streak >= 2 or lag >= 48:
                                # 立刻急停！
                                _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.25)
                                stall_reason = (
                                    "触及出厂边界" if hit_hw_bound
                                    else (f"检测到机械卡阻(滞后 {lag}us)" if lag >= 48 else f"连续 {stall_streak} 步无法继续移动(Δ={moved}us)")
                                )
                                # 立刻同步真实位置并安全回退 margin_pwm（防止舵机持续顶死发热）
                                self._query_esp_real_pwm(host, udp_port, sync=True)
                                backoff_deg = -sign * max(3.5, margin / US_PER_DEG)
                                _send_udp_json(host, udp_port, {
                                    "msg_type": "servo_axis",
                                    "axis": ax,
                                    "delta_deg": round(backoff_deg, 2),
                                    "time_ms": 400,
                                    "state": "TRACKING",
                                    "raw_bounds": True,
                                }, wait_reply_s=0.35)
                                self._probe_stop_event.wait(0.45)

                                safe_lim = (
                                    max(500, min(2450, after_pwm + margin))
                                    if d_name == "min"
                                    else max(550, min(2500, after_pwm - margin))
                                )
                                found_limit = safe_lim

                                with self.lock:
                                    lo, hi = self.limits["axis_limits"].get(str(ax), [550, 2450])
                                    if d_name == "min":
                                        lo = safe_lim
                                        if lo >= hi:
                                            hi = min(2500, lo + 60)
                                    else:
                                        hi = safe_lim
                                        if hi <= lo:
                                            lo = max(500, hi - 60)
                                    self.limits["axis_limits"][str(ax)] = [lo, hi]
                                    rec_entry = {
                                        "id": uuid.uuid4().hex[:8],
                                        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                        "kind": "auto_stall",
                                        "axis": ax,
                                        "direction": d_name,
                                        "raw_pwm": after_pwm,
                                        "limit_pwm": safe_lim,
                                        "pwm": list(after_all),
                                        "deg": [self._pwm_to_deg(x) for x in after_all],
                                        "name": f"{AXIS_NAMES[ax]} {'下限' if d_name == 'min' else '上限'}({safe_lim}us·自动探边)",
                                        "note": f"{stall_reason}，已自动回退 {margin}us 留安全余量",
                                    }
                                    self.limits["limit_poses"].insert(0, rec_entry)
                                    self._save_limits()
                                    self.probe_state["found"].append(rec_entry)
                                    self.probe_state["message"] = f"已捕获 {rec_entry['name']}：{stall_reason}"
                                self.add_log("limits", True, f"自动探边记录: {rec_entry['name']} ({stall_reason})", rec_entry)
                                break

                            prev_pwm = after_pwm

                        # 若要双向探测或下一轴，先平滑退回本轴起始位
                        if not self._probe_stop_event.is_set() and (len(dirs) > 1 or len(axes_to_probe) > 1):
                            now_all = self._query_esp_real_pwm(host, udp_port, sync=True)
                            if now_all and now_all[ax] is not None:
                                ret_deg = (origin_pwm - int(now_all[ax])) / US_PER_DEG
                                steps_ret = max(1, int(abs(ret_deg) / 8.0) + 1)
                                for _ in range(steps_ret):
                                    if self._probe_stop_event.is_set():
                                        break
                                    _send_udp_json(host, udp_port, {
                                        "msg_type": "servo_axis",
                                        "axis": ax,
                                        "delta_deg": round(ret_deg / steps_ret, 2),
                                        "time_ms": 380,
                                        "state": "TRACKING",
                                        "raw_bounds": True,
                                    }, wait_reply_s=0.35)
                                    self._probe_stop_event.wait(0.42)

                # 探边结束，自动同步最新限位到 ESP32
                self.sync_limits_to_esp()
                aborted = self._probe_stop_event.is_set()
                with self.lock:
                    cnt = len(self.probe_state.get("found") or [])
                    self.probe_state["message"] = (
                        f"已停止探边（本次记录 {cnt} 条限位）"
                        if aborted
                        else f"自动探边完成！共记录 {cnt} 条限位并同步到 ESP32"
                    )
            except Exception as exc:
                _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                with self.lock:
                    self.probe_state["error"] = repr(exc)
                    self.probe_state["message"] = f"探边异常（已急停）: {exc}"
                self.add_log("limits", False, f"自动探边异常: {exc}")
            finally:
                with self.lock:
                    self.probe_state["running"] = False

        threading.Thread(target=_probe_worker, daemon=True).start()
        return {"ok": True, "limits": self.limits_state()}

    def execute_axis_target(self, host: str, udp_port: int, http_port: int,
                            axis: int, target_pwm: Optional[float] = None,
                            target_deg: Optional[float] = None,
                            step_ms: int = 240, bypass_guard: bool = False) -> Dict[str, Any]:
        """滑块/目标角度直达控制（支持 0~5 号任意轴，超 12° 时自动安全分步移动，严格受限位保护）。"""
        axis = int(axis)
        if not (0 <= axis <= 5):
            return {"ok": False, "reason": "invalid_axis", "message": f"无效轴号: {axis}"}

        if target_pwm is None and target_deg is not None:
            target_pwm = 1500.0 + float(target_deg) * US_PER_DEG
        if target_pwm is None:
            return {"ok": False, "reason": "missing_target", "message": "缺少目标位置 target_pwm 或 target_deg"}

        real = self._query_esp_real_pwm(host, udp_port, sync=False)
        cur_snapshot = real if real is not None else list(self.last_real_pwm)
        cur_val = cur_snapshot[axis] if (cur_snapshot[axis] is not None) else 1500
        with self.lock:
            enforce = bool(self.limits.get("enforce", True))
            lo, hi = (self.limits.get("axis_limits") or {}).get(str(axis), [550, 2450])
        tgt = float(target_pwm)
        if enforce and not bypass_guard:
            tgt = max(float(lo), min(float(hi), tgt))
        else:
            tgt = max(500.0, min(2500.0, tgt))

        total_deg = (tgt - float(cur_val)) / US_PER_DEG
        if abs(total_deg) < 0.25:
            return {
                "ok": True,
                "axis": axis,
                "delta_deg": 0.0,
                "target_pwm": int(round(tgt)),
                "limits": self.limits_state(),
            }

        n_steps = max(1, int(math.ceil(abs(total_deg) / 12.0)))
        step_deg = total_deg / n_steps
        last_res: Dict[str, Any] = {"ok": False}
        for i in range(n_steps):
            last_res = self.execute_axis_step(
                host, udp_port, http_port,
                axis=axis,
                delta_deg=step_deg,
                time_ms=step_ms,
                bypass_guard=bypass_guard,
                fetch_http=(i + 1 == n_steps),
            )
            if not last_res.get("ok"):
                return last_res
            if i + 1 < n_steps:
                time.sleep(step_ms / 1000.0 * 0.72)
        last_res["target_pwm"] = int(round(tgt))
        return last_res

    def execute_manual_step(self, host: str, udp_port: int, http_port: int,
                            yaw: float, pitch: float, state: str = "TRACKING",
                            repeat: int = 1, time_ms: int = 250,
                            fetch_http: bool = True) -> Dict[str, Any]:
        """发送一次手动控制（优先 servo_axis 免疫 stale_seq，回退 servo_delta）。"""
        if state == "TRACKING" and (yaw != 0.0 or pitch != 0.0):
            self._clear_roi_on_motion("manual_step")
        sent_pkts = []
        last_reply = None
        used_mode = "servo_delta"

        if state == "TRACKING" and ((yaw != 0.0) ^ (pitch != 0.0)):
            axis = 0 if yaw != 0.0 else 3
            signed_step = (yaw * MANUAL_YAW_DIR) if yaw != 0.0 else (pitch * MANUAL_PITCH_DIR)
            delta_deg = max(-15.0, min(15.0, signed_step * repeat))
            # 本地限位与极限位姿禁区拦截检查
            real = self._query_esp_real_pwm(host, udp_port, sync=False)
            cur_snap = real if real is not None else list(self.last_real_pwm)
            blocked_msg = self._check_axis_limit_guard(axis, cur_snap, delta_deg)
            if blocked_msg:
                self.add_log("limits", False, f"已阻止越限移动: {blocked_msg}")
                return {
                    "ok": False,
                    "blocked": True,
                    "mode": "limit_guard",
                    "reason": blocked_msg,
                    "sent": [],
                    "udp_reply": None,
                    "servo": None,
                    "limits": self.limits_state(),
                }
            with self.lock:
                seq = self.esp_servo_seq
                self.esp_servo_seq += 1
            axis_pkt = {
                "msg_type": "servo_axis",
                "seq": seq,
                "axis": axis,
                "delta_deg": round(delta_deg, 3),
                "time_ms": time_ms,
                "state": "TRACKING",
            }
            res_axis = _send_udp_json(host, udp_port, axis_pkt, wait_reply_s=0.35)
            if isinstance(res_axis["reply"], dict) and res_axis["reply"].get("ok") is True:
                used_mode = "servo_axis"
                sent_pkts.append(axis_pkt)
                last_reply = res_axis["reply"]
                if isinstance(last_reply.get("pwm"), list):
                    with self.lock:
                        for i in range(min(6, len(last_reply["pwm"]))):
                            if last_reply["pwm"][i] is not None:
                                self.last_real_pwm[i] = int(last_reply["pwm"][i])

        if used_mode != "servo_axis":
            for i in range(repeat):
                with self.lock:
                    seq = max(self.esp_servo_seq, int(time.time() * 10) % 100000000)
                    self.esp_servo_seq = seq + 1
                pkt = {
                    "msg_type": "servo_delta",
                    "session_id": "workbench",
                    "seq": seq,
                    "ts_ms": now_ms(),
                    "dx_norm": round(yaw / 30.0, 4),
                    "dy_norm": round(pitch / 15.0, 4),
                    "yaw_delta_deg": round(yaw, 3),
                    "pitch_delta_deg": round(pitch, 3),
                    "time_ms": time_ms,
                    "in_box60": state == "TRACKING",
                    "conf": 0.95 if state == "TRACKING" else 0.0,
                    "state": state,
                }
                res_udp = _send_udp_json(host, udp_port, pkt, wait_reply_s=0.2 if i + 1 == repeat else 0.0)
                sent_pkts.append(pkt)
                if res_udp["reply"] is not None:
                    last_reply = res_udp["reply"]
                if i + 1 < repeat:
                    time.sleep(0.05)

        servo_state = _http_get_json(host, http_port, "/api/servo", timeout=1.0) if fetch_http else None
        reply_rejected = isinstance(last_reply, dict) and last_reply.get("ok") is False
        return {
            "ok": not reply_rejected,
            "mode": used_mode,
            "reason": last_reply.get("reason") if reply_rejected else None,
            "sent": sent_pkts,
            "udp_reply": last_reply,
            "servo": servo_state,
        }

    def record_traj_event(self, kind: str, **fields: Any) -> None:
        with self.lock:
            if not self.traj_rec.get("recording"):
                return
            t0 = self.traj_rec.get("started_ms") or now_ms()
            ev = {"t_ms": max(0, now_ms() - t0), "kind": kind}
            ev.update(fields)
            self.traj_rec["events"].append(ev)

    def traj_state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "recording": bool(self.traj_rec.get("recording")),
                "rec_name": self.traj_rec.get("name", ""),
                "rec_steps": len(self.traj_rec.get("events") or []),
                "playing": bool(self.traj_play.get("playing")),
                "play": dict(self.traj_play),
                "trajectories": [
                    {
                        "id": t["id"],
                        "name": t["name"],
                        "steps": len(t.get("events") or []),
                        "duration_ms": t.get("duration_ms", 0),
                        "created_at": t.get("created_at", ""),
                    }
                    for t in self.trajectories
                ],
            }

    def start_traj_record(self, name: str = "") -> Dict[str, Any]:
        with self.lock:
            if self.traj_play.get("playing"):
                raise RuntimeError("正在重播轨迹，请先停止重播")
            clean_name = name.strip() or f"轨迹_{time.strftime('%H%M%S')}"
            self.traj_rec = {
                "recording": True,
                "name": clean_name,
                "started_ms": now_ms(),
                "events": [],
            }
        self.add_log("traj", True, f"开始录制轨迹「{clean_name}」（请按上下左右/机位按钮）")
        return self.traj_state()

    def stop_traj_record(self, save: bool = True, name_override: str = "") -> Dict[str, Any]:
        with self.lock:
            if not self.traj_rec.get("recording"):
                return {"saved": None, "state": self.traj_state()}
            events = list(self.traj_rec.get("events") or [])
            name = name_override.strip() or self.traj_rec.get("name") or f"轨迹_{time.strftime('%H%M%S')}"
            self.traj_rec = {"recording": False, "name": "", "started_ms": None, "events": []}
            saved_item = None
            if save and events:
                # 归一化第一帧时间戳为 0ms，回放时立刻起步无多余空等
                t_first = events[0]["t_ms"]
                for ev in events:
                    ev["t_ms"] = max(0, int(ev["t_ms"]) - int(t_first))
                duration_ms = events[-1]["t_ms"]
                saved_item = {
                    "id": uuid.uuid4().hex[:8],
                    "name": name,
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "duration_ms": duration_ms,
                    "events": events,
                }
                self.trajectories.insert(0, saved_item)
                self._save_trajectories()
        if saved_item:
            self.add_log("traj", True, f"轨迹「{saved_item['name']}」已保存（共 {len(events)} 步，{saved_item['duration_ms']/1000:.1f}s）")
        else:
            self.add_log("traj", False, "轨迹录制已结束（未录到任何按键动作，未保存）")
        return {"saved": saved_item, "state": self.traj_state()}

    def delete_traj(self, traj_id: str) -> Dict[str, Any]:
        with self.lock:
            before = len(self.trajectories)
            self.trajectories = [t for t in self.trajectories if t.get("id") != traj_id]
            if len(self.trajectories) != before:
                self._save_trajectories()
        self.add_log("traj", True, f"已删除轨迹 {traj_id}")
        return self.traj_state()

    def stop_traj_play(self) -> Dict[str, Any]:
        self._traj_stop_event.set()
        with self.lock:
            self.traj_play["playing"] = False
        return self.traj_state()

    def play_traj(self, traj_id: str, speed: float = 1.0, home_first: bool = False) -> Dict[str, Any]:
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        http_port = int(self.config.get("esp_port") or 8080)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        speed = max(0.25, min(3.0, float(speed)))
        with self.lock:
            if self.traj_rec.get("recording"):
                raise RuntimeError("正在录制轨迹，请先停止录制")
            if self.traj_play.get("playing"):
                raise RuntimeError("当前已有轨迹正在重播")
            target = next((t for t in self.trajectories if t.get("id") == traj_id), None)
            if not target:
                raise ValueError("找不到该轨迹")
            events = list(target.get("events") or [])
            if not events:
                raise ValueError("该轨迹没有可重播的动作")
            self._traj_stop_event.clear()
            self.traj_play = {
                "playing": True,
                "traj_id": traj_id,
                "name": target["name"],
                "current_step": 0,
                "total_steps": len(events),
                "error": None,
            }

        self.add_log("traj", True, f"开始重播轨迹「{target['name']}」({len(events)} 步, {speed}x" + (", 先归零)" if home_first else ")"))

        def _runner() -> None:
            try:
                if home_first and not self._traj_stop_event.is_set():
                    _send_udp_json(host, udp_port, {"msg_type": "move_to_viewpoint", "viewpoint": "home", "time_ms": 1200}, wait_reply_s=0.5)
                    self._traj_stop_event.wait(1.6)

                prev_t = 0
                for idx, ev in enumerate(events):
                    if self._traj_stop_event.is_set():
                        break
                    dt_ms = max(0, int(ev.get("t_ms", 0)) - prev_t)
                    prev_t = int(ev.get("t_ms", 0))
                    # 限制单步最大等待不超过 4 秒，并按倍速缩放
                    wait_s = min(4.0, (dt_ms / 1000.0) / speed)
                    if idx > 0 and wait_s > 0.01:
                        if self._traj_stop_event.wait(wait_s):
                            break

                    with self.lock:
                        self.traj_play["current_step"] = idx + 1

                    kind = ev.get("kind")
                    if kind == "step":
                        t_ms = max(80, min(2000, int(int(ev.get("time_ms", 250)) / speed)))
                        self.execute_manual_step(
                            host, udp_port, http_port,
                            yaw=float(ev.get("yaw_delta_deg", 0.0)),
                            pitch=float(ev.get("pitch_delta_deg", 0.0)),
                            state=str(ev.get("state", "TRACKING")),
                            repeat=int(ev.get("repeat", 1)),
                            time_ms=t_ms,
                            fetch_http=False,
                        )
                    elif kind == "axis":
                        t_ms = max(80, min(2000, int(int(ev.get("time_ms", 280)) / speed)))
                        with self.lock:
                            seq = self.esp_servo_seq
                            self.esp_servo_seq += 1
                        _send_udp_json(host, udp_port, {
                            "msg_type": "servo_axis",
                            "seq": seq,
                            "axis": int(ev.get("axis", 1)),
                            "delta_deg": round(float(ev.get("delta_deg", 0.0)), 3),
                            "time_ms": t_ms,
                            "state": "TRACKING",
                        }, wait_reply_s=0.35)
                    elif kind == "viewpoint":
                        t_ms = max(300, min(5000, int(int(ev.get("time_ms", 1200)) / speed)))
                        _send_udp_json(host, udp_port, {
                            "msg_type": "move_to_viewpoint",
                            "viewpoint": str(ev.get("viewpoint", "home")),
                            "time_ms": t_ms,
                        }, wait_reply_s=0.45)
                        self._traj_stop_event.wait(t_ms / 1000.0 + 0.35)
                    elif kind == "stop":
                        _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)

                aborted = self._traj_stop_event.is_set()
                self.add_log("traj", True, f"轨迹「{target['name']}」" + ("已手动停止重播" if aborted else "重播完成"))
            except Exception as exc:
                with self.lock:
                    self.traj_play["error"] = repr(exc)
                self.add_log("traj", False, f"轨迹重播异常: {exc}")
            finally:
                with self.lock:
                    self.traj_play["playing"] = False

        threading.Thread(target=_runner, daemon=True).start()
        return self.traj_state()

    def _make_client(self) -> minicam_lib.MiniCamClient:
        pw = self.config.get("minicam_password") or None
        return minicam_lib.MiniCamClient(
            host=str(self.config.get("minicam_host") or "127.0.0.1"),
            port=int(self.config.get("minicam_port") or 8765),
            timeout=float(self.config.get("minicam_timeout") or 5.0),
            password=pw,
            device_name="PC 视觉工作台",
        )

    def add_log(self, category: str, ok: bool, message: str, detail: Any = None) -> Dict[str, Any]:
        entry = {
            "id": uuid.uuid4().hex[:8],
            "ts_ms": now_ms(),
            "time": time.strftime("%H:%M:%S"),
            "category": category,
            "ok": bool(ok),
            "message": message,
            "detail": detail,
        }
        with self.lock:
            self.logs.appendleft(entry)
        return entry

    def get_public_config(self) -> Dict[str, Any]:
        with self.lock:
            cfg = dict(self.config)
            cfg["has_token"] = bool(self.client.token)
            cfg["login_count"] = self.client.login_count
            cfg["device_id"] = self.client.device_id
            return cfg

    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            old_host = self.config.get("minicam_host")
            old_port = self.config.get("minicam_port")
            old_pw = self.config.get("minicam_password")

            for key in (
                "minicam_host",
                "minicam_port",
                "minicam_password",
                "minicam_timeout",
                "esp_host",
                "esp_port",
                "esp_udp_discover_port",
                "esp_udp_servo_port",
                "esp_udp_vision_port",
            ):
                if key in patch and patch[key] is not None:
                    val = patch[key]
                    if key in ("minicam_port", "esp_port", "esp_udp_discover_port",
                               "esp_udp_servo_port", "esp_udp_vision_port"):
                        self.config[key] = int(val)
                    elif key == "minicam_timeout":
                        self.config[key] = max(0.5, float(val))
                    else:
                        self.config[key] = str(val).strip()

            self._save_config()

            endpoint_changed = (
                old_host != self.config.get("minicam_host")
                or old_port != self.config.get("minicam_port")
                or old_pw != self.config.get("minicam_password")
            )
            if endpoint_changed:
                was_live = self.live_hub is not None and self.live_hub.running
                if was_live:
                    self.stop_live()
                self.client = self._make_client()
                if was_live:
                    self.start_live()
            else:
                self.client.timeout = float(self.config.get("minicam_timeout") or 5.0)

            self.add_log(
                "config",
                True,
                f"配置已更新 (MiniCam {self.config['minicam_host']}:{self.config['minicam_port']} | ESP {self.config['esp_host'] or '未设置'})",
            )
            return self.get_public_config()

    # ------------------------------------------------------------------ Live Preview

    def start_live(self, fps_cap: float = 15.0) -> Dict[str, Any]:
        with self.lock:
            if self.live_hub is not None and self.live_hub.running:
                return self.live_status()
            hub = liveview.LiveHub(
                self.client,
                fps_cap=fps_cap,
                status_timeout=2.0,
                link_lost_polls=3,
                stale_seconds=2.5,
            )
            th = threading.Thread(target=hub.run, daemon=True)
            self.live_hub = hub
            self.live_thread = th
            th.start()
            self.add_log("live", True, f"实时预览已启动 ({self.client.host}:{self.client.port})")
            return self.live_status()

    def stop_live(self) -> Dict[str, Any]:
        with self.lock:
            hub = self.live_hub
            th = self.live_thread
            self.live_hub = None
            self.live_thread = None
        if hub is not None:
            hub.stop()
        if th is not None:
            th.join(timeout=2.0)
        self.add_log("live", True, "实时预览已停止")
        return self.live_status()

    def live_status(self) -> Dict[str, Any]:
        with self.lock:
            hub = self.live_hub
            snap_meta = self.last_snap_meta
        if hub is None:
            return {
                "active": False,
                "ok": False,
                "running": False,
                "link_lost": False,
                "stale": False,
                "error": None,
                "frames": 0,
                "fps_recent": 0.0,
                "last_frame": snap_meta,
                "last_frame_age_ms": None,
            }
        st = hub.status()
        st["active"] = True
        return st

    def latest_frame(self):
        with self.lock:
            hub = self.live_hub
            snap_jpeg = self.last_snap_jpeg
            snap_meta = self.last_snap_meta
        if hub is not None:
            _, jpeg, meta = hub.latest()
            if jpeg:
                return jpeg, meta
        return snap_jpeg, snap_meta

    # ------------------------------------------------------------------ Mock MiniCam

    def start_mock(self, mode: str = "normal", port: int = 18765,
                   auth_password: Optional[str] = None, auto_connect: bool = True) -> Dict[str, Any]:
        with self.lock:
            if self.mock_server is not None:
                self.stop_mock()
            pw = auth_password.strip() if isinstance(auth_password, str) and auth_password.strip() else None
            try:
                srv = mock_minicam.MockMiniCam(
                    mode=mode,
                    host="127.0.0.1",
                    port=int(port),
                    auth_password=pw,
                )
            except OSError:
                srv = mock_minicam.MockMiniCam(
                    mode=mode,
                    host="127.0.0.1",
                    port=0,
                    auth_password=pw,
                )
            self.mock_server = srv
            self.mock_meta = {
                "running": True,
                "host": srv.host,
                "port": srv.port,
                "mode": mode,
                "auth_enabled": bool(pw),
            }
            self.add_log(
                "mock",
                True,
                f"Mock 拍摄端已启动 http://{srv.host}:{srv.port} (mode={mode}, auth={'0.7.0' if pw else '0.2.0'})",
                self.mock_meta,
            )
            if auto_connect:
                self.update_config({
                    "minicam_host": srv.host,
                    "minicam_port": srv.port,
                    "minicam_password": pw or "",
                })
            return dict(self.mock_meta)

    def stop_mock(self) -> Dict[str, Any]:
        with self.lock:
            srv = self.mock_server
            self.mock_server = None
            self.mock_meta = {"running": False}
        if srv is not None:
            srv.stop()
            self.add_log("mock", True, "Mock 拍摄端已停止")
        return {"running": False}

    # ------------------------------------------------------------------ Background record_clip

    @staticmethod
    def _find_adb_exe() -> Optional[str]:
        found = shutil.which("adb")
        if found:
            return found
        cands = [
            Path(r"C:\Users\liweimin\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe"),
            Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe",
        ]
        for c in cands:
            if c.is_file():
                return str(c)
        return None

    def sync_video_to_phone_album(self, local_mp4: Path, album_dir: str = "/sdcard/DCIM/SmartCapture") -> Dict[str, Any]:
        """自动通过 ADB 将拍摄成品 MP4 复制到已连接手机相册目录，并触发 Android MediaStore 立即刷新相册。"""
        if not local_mp4.is_file() or local_mp4.stat().st_size < 1000:
            return {"ok": False, "reason": "INVALID_FILE", "message": "视频文件不存在或为空"}
        adb = self._find_adb_exe()
        if not adb:
            return {"ok": False, "reason": "NO_ADB", "message": "未找到 adb.exe"}
        try:
            cp_dev = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=5)
            devs = [
                ln.split()[0]
                for ln in (cp_dev.stdout or "").splitlines()[1:]
                if ln.strip() and "\tdevice" in ln
            ]
            if not devs:
                return {"ok": False, "reason": "NO_PHONE_USB", "message": "未检测到 USB 连接的手机"}
            dev = devs[0]
            # 防止手机端同名覆盖，带时间戳命名
            stem = local_mp4.stem
            safe_name = f"{stem}.mp4" if any(ch.isdigit() for ch in stem[-6:]) else f"{stem}_{time.strftime('%H%M%S')}.mp4"
            remote_path = f"{album_dir.rstrip('/')}/{safe_name}"
            subprocess.run([adb, "-s", dev, "shell", "mkdir", "-p", album_dir], capture_output=True, text=True, timeout=6)
            cp_push = subprocess.run([adb, "-s", dev, "push", str(local_mp4), remote_path], capture_output=True, text=True, timeout=35)
            if cp_push.returncode != 0:
                err_txt = (cp_push.stderr or cp_push.stdout or "push failed").strip()
                self.add_log("album", False, f"复制到手机相册失败: {err_txt}")
                return {"ok": False, "reason": "PUSH_FAILED", "message": err_txt}
            # 触发 Android 10~14 媒体库立即扫描，无需重启手机相册即可立刻看到视频
            subprocess.run(
                [adb, "-s", dev, "shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{remote_path}"],
                capture_output=True, text=True, timeout=6,
            )
            subprocess.run(
                [adb, "-s", dev, "shell", "content", "call", "--uri", "content://media", "--method", "scan_volume", "--arg", "external_primary"],
                capture_output=True, text=True, timeout=8,
            )
            msg = f"📱 成品已自动复制到手机相册 ({dev}: {remote_path})"
            self.add_log("album", True, msg, {"device": dev, "remote_path": remote_path, "bytes": local_mp4.stat().st_size})
            return {"ok": True, "device": dev, "remote_path": remote_path, "filename": safe_name, "message": msg}
        except Exception as exc:
            self.add_log("album", False, f"复制手机相册异常: {exc}")
            return {"ok": False, "reason": "EXCEPTION", "message": str(exc)}

    def get_local_save_dir(self) -> Path:
        raw = str(self.config.get("local_save_dir") or "").strip()
        p = Path(raw) if raw else (Path.home() / "Videos" / "SmartCapture")
        try:
            p.mkdir(parents=True, exist_ok=True)
        except Exception:
            p = RUNS_DIR / "saved_videos"
            p.mkdir(parents=True, exist_ok=True)
        return p

    def set_local_save_dir(self, folder: str) -> Dict[str, Any]:
        raw = str(folder or "").strip().strip('"').strip("'")
        if not raw:
            raise ValueError("文件夹路径不能为空")
        p = Path(raw).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self.config["local_save_dir"] = str(p)
            self._save_config()
        self.add_log("save", True, f"本地默认保存文件夹已设为：{p}")
        return {"ok": True, "local_save_dir": str(p)}

    def pick_local_save_dir_dialog(self) -> Dict[str, Any]:
        """弹出 Windows 原生文件夹选择对话框，供用户在网页点击选择本地默认保存目录。"""
        cur_dir = str(self.get_local_save_dir())
        chosen = ""
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass
            chosen = filedialog.askdirectory(
                title="选择拍摄成品 MP4 本地默认保存文件夹",
                initialdir=cur_dir,
            ) or ""
            root.destroy()
        except Exception as exc:
            return {"ok": False, "error": f"无法打开系统文件夹弹窗({exc})，请在输入框手动填写路径后点保存", "local_save_dir": cur_dir}
        if not chosen:
            return {"ok": True, "canceled": True, "local_save_dir": cur_dir}
        return self.set_local_save_dir(chosen)

    def save_video_to_local_dir(self, src_mp4: Path, tag: str = "") -> Dict[str, Any]:
        """每次录制/导出完成后自动复制到用户选定的本地默认文件夹（永远带唯一时间戳不覆盖旧视频！）。"""
        if not src_mp4.is_file() or src_mp4.stat().st_size < 1000:
            return {"ok": False, "reason": "INVALID_FILE", "message": "视频文件不存在或为空"}
        try:
            dst_dir = self.get_local_save_dir()
            ts = time.strftime("%Y%m%d_%H%M%S")
            clean_tag = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in (tag or src_mp4.stem))[:36].strip("_") or "clip"
            base = f"SmartCapture_{ts}_{clean_tag}"
            dst = dst_dir / f"{base}.mp4"
            idx = 2
            while dst.exists():
                dst = dst_dir / f"{base}_{idx:02d}.mp4"
                idx += 1
            shutil.copy2(str(src_mp4), str(dst))
            msg = f"💾 成品已自动保存到本地文件夹：{dst}"
            self.add_log("save", True, msg, {"path": str(dst), "dir": str(dst_dir), "bytes": dst.stat().st_size})
            return {"ok": True, "path": str(dst), "dir": str(dst_dir), "filename": dst.name, "bytes": dst.stat().st_size, "message": msg}
        except Exception as exc:
            self.add_log("save", False, f"保存到本地默认文件夹失败: {exc}")
            return {"ok": False, "reason": "COPY_FAILED", "message": str(exc)}

    @staticmethod
    def _bump_segment_id(seg: str, attempt: int = 1) -> str:
        """遇到 409 SEGMENT_EXISTS 时自动安全递增片段号（s001 -> s002 -> ... -> sHHMMSS）。"""
        import re
        s = (seg or "s001").strip()
        m = re.match(r"^(.*?)(\d+)$", s)
        if m and attempt <= 14:
            prefix, digits = m.group(1), m.group(2)
            nxt = str(int(digits) + 1).zfill(len(digits))
            cand = f"{prefix}{nxt}"
            if len(cand) <= 16:
                return cand
        return f"s{time.strftime('%H%M%S')}"

    def start_record_job(self, task_id: str, segment_id: str, duration_ms: int,
                         use_ffprobe: bool = True) -> Dict[str, Any]:
        minicam_lib.validate_task_id(task_id)
        minicam_lib.validate_segment_id(segment_id)
        duration_ms = int(duration_ms)
        if not (minicam_lib.MIN_MAX_DURATION_MS <= duration_ms <= minicam_lib.MAX_MAX_DURATION_MS):
            raise ValueError(
                f"录制时长必须在 {minicam_lib.MIN_MAX_DURATION_MS}..{minicam_lib.MAX_MAX_DURATION_MS} ms 之间"
            )

        with self.lock:
            if self.record_job.get("running"):
                raise RuntimeError("当前已有录制任务正在运行，请等待完成")
            job_id = uuid.uuid4().hex[:8]
            run_dir = RUNS_DIR / minicam_lib.new_run_id("record")
            run_dir.mkdir(parents=True, exist_ok=True)
            self.record_job = {
                "running": True,
                "job_id": job_id,
                "task_id": task_id,
                "segment_id": segment_id,
                "duration_ms": duration_ms,
                "started_ms": now_ms(),
                "finished_ms": None,
                "run_dir": str(run_dir),
                "result": None,
                "error": None,
            }
            client = self.client

        # Mock 模式下不强求 ffprobe（假 mp4 不能真解码）
        is_mock = (
            self.mock_meta.get("running")
            and str(client.host) == str(self.mock_meta.get("host"))
            and int(client.port) == int(self.mock_meta.get("port"))
        )
        effective_ffprobe = False if is_mock else bool(use_ffprobe)

        self.add_log(
            "record",
            True,
            f"开始一键录制 task={task_id} segment={segment_id} ({duration_ms}ms)",
            {"job_id": job_id, "run_dir": str(run_dir), "ffprobe": effective_ffprobe},
        )

        def _worker() -> None:
            try:
                logger = minicam_lib.RunLogger(run_dir)
                cur_seg = segment_id
                summary: Dict[str, Any] = {}
                for attempt in range(1, 16):
                    summary = minicam_lib.record_clip(
                        client,
                        task_id,
                        cur_seg,
                        max_duration_ms=duration_ms,
                        stop_after_ms=duration_ms,
                        run_dir=run_dir,
                        logger=logger,
                        use_ffprobe=effective_ffprobe,
                    )
                    if summary.get("ok") or summary.get("fail_reason") != "SEGMENT_EXISTS":
                        break
                    next_seg = self._bump_segment_id(cur_seg, attempt)
                    self.add_log("record", True, f"片段 {cur_seg} 已存在 (409)，自动递增为 {next_seg} 重试录制")
                    cur_seg = next_seg
                    with self.lock:
                        self.record_job["segment_id"] = cur_seg

                # 录制成功后自动双通道保存：1) 手机相册 (/sdcard/DCIM/SmartCapture) + 2) 本地默认保存文件夹（绝不覆盖旧视频）
                ok = bool(summary.get("ok"))
                album_res = None
                local_res = None
                if ok and isinstance(summary.get("file"), dict) and summary["file"].get("path"):
                    clip_p = Path(summary["file"]["path"])
                    if clip_p.is_file():
                        local_res = self.save_video_to_local_dir(clip_p, tag=f"{task_id}_{cur_seg}")
                        album_res = self.sync_video_to_phone_album(clip_p)
                        summary["local_save"] = local_res
                        summary["phone_album"] = album_res
                        # 将双端保存结果同步写回 summary.json，历史列表立刻可见
                        try:
                            sp = run_dir / "summary.json"
                            if sp.exists():
                                sdoc = json.loads(sp.read_text(encoding="utf-8"))
                                sdoc["local_save"] = local_res
                                sdoc["phone_album"] = album_res
                                sp.write_text(json.dumps(sdoc, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception:
                            pass

                with self.lock:
                    self.record_job["running"] = False
                    self.record_job["finished_ms"] = now_ms()
                    self.record_job["segment_id"] = cur_seg
                    self.record_job["result"] = summary
                self.add_log(
                    "record",
                    ok,
                    f"一键录制{'成功' if ok else '失败'}: task={task_id}/{cur_seg} state={summary.get('state')} reason={summary.get('fail_reason') or 'OK'}",
                    {
                        "task_id": task_id,
                        "segment_id": cur_seg,
                        "state": summary.get("state"),
                        "fail_reason": summary.get("fail_reason"),
                        "file": summary.get("file"),
                        "local_save": local_res,
                        "phone_album": album_res,
                    },
                )
            except Exception as exc:
                with self.lock:
                    self.record_job["running"] = False
                    self.record_job["finished_ms"] = now_ms()
                    self.record_job["error"] = repr(exc)
                self.add_log("record", False, f"一键录制异常: {exc}")

        threading.Thread(target=_worker, daemon=True).start()
        return dict(self.record_job)

    # ------------------------------------------------------------------ Diagnostics & Reconnect

    def check_all_devices(self) -> Dict[str, Any]:
        """并发查询拍摄端 MiniCam、ESP32、实时预览流三路链路状态。"""
        results: Dict[str, Any] = {}

        def _check_minicam() -> None:
            r_h, h_data = self.client.health(timeout=2.5)
            h_body = r_h.json() if r_h.body else None
            fail_reason = h_body.get("fail_reason") if isinstance(h_body, dict) else None
            ok_h = bool(r_h.error is None and r_h.status == 200 and isinstance(h_data, dict) and h_data.get("ok") is True)
            st_data = None
            if ok_h:
                r_s, s_data = self.client.status(timeout=2.0)
                if r_s.error is None and r_s.status == 200 and isinstance(s_data, dict):
                    st_data = s_data
            hint = ""
            if not ok_h:
                if fail_reason == "AUTH_REQUIRED":
                    hint = "需要填写 0.7.0 管理员密码并点击登录/重连"
                elif fail_reason == "SESSION_REPLACED":
                    hint = "单会话被其他客户端顶掉，点击「一键重连自查」重新接管"
                elif r_h.error in ("CONNECTION_REFUSED", "TIMEOUT", "UNREACHABLE"):
                    sm = _subnet_mismatch_hint(self.client.host, self.client.port)
                    hint = sm or "无法连通拍摄端：确认 MiniCam 在前台亮屏、IP/端口正确且在同一局域网"
                else:
                    hint = fail_reason or r_h.error or f"HTTP {r_h.status}"
            results["minicam"] = {
                "ok": ok_h,
                "host": self.client.host,
                "port": self.client.port,
                "rtt_ms": r_h.elapsed_ms,
                "http_status": r_h.status,
                "error": r_h.error,
                "fail_reason": fail_reason,
                "has_token": bool(self.client.token),
                "state": (st_data or h_data or {}).get("state") if isinstance((st_data or h_data), dict) else None,
                "camera_bound": ((h_data or {}).get("camera") or {}).get("bound") if isinstance(h_data, dict) else None,
                "permission_camera": ((h_data or {}).get("permission") or {}).get("camera") if isinstance(h_data, dict) else None,
                "storage_free_bytes": (h_data or {}).get("storage_free_bytes") if isinstance(h_data, dict) else None,
                "model": ((h_data or {}).get("device") or {}).get("model") if isinstance(h_data, dict) else None,
                "app_version": ((h_data or {}).get("app") or {}).get("version") if isinstance(h_data, dict) else None,
                "hint": hint,
            }

        def _check_esp() -> None:
            host = str(self.config.get("esp_host") or "").strip()
            port = int(self.config.get("esp_port") or 8080)
            if not host:
                results["esp"] = {
                    "ok": False,
                    "configured": False,
                    "host": "",
                    "port": port,
                    "error": "NO_ESP_HOST",
                    "hint": "未配置 ESP32 IP，可点击「一键重连自查」自动 UDP 8766 发现",
                }
                return
            with self.lock:
                seq = self.esp_ping_seq
                self.esp_ping_seq += 1
            ping_res = esp_link.ping_once(host, port, seq=seq, timeout=2.0)
            servo_res = _http_get_json(host, port, "/api/servo", timeout=1.5) if ping_res.get("ok") else None
            vision_res = _http_get_json(host, port, "/api/vision", timeout=1.5) if ping_res.get("ok") else None
            resp = ping_res.get("resp") or {}
            hint = ""
            if not ping_res.get("ok"):
                sm = _subnet_mismatch_hint(host, port)
                hint = sm or f"ESP32 无响应 ({ping_res.get('fail_reason')})：确认已连入 2.4GHz 热点且 IP 未变化"
            results["esp"] = {
                "ok": bool(ping_res.get("ok")),
                "configured": True,
                "host": host,
                "port": port,
                "rtt_ms": ping_res.get("rtt_ms"),
                "rssi": resp.get("rssi"),
                "uptime_ms": resp.get("uptime_ms"),
                "free_heap": resp.get("free_heap"),
                "error": ping_res.get("fail_reason"),
                "servo_ok": bool(servo_res and servo_res.get("ok")),
                "servo": servo_res.get("data") if (servo_res and servo_res.get("ok")) else None,
                "vision_ok": bool(vision_res and vision_res.get("ok")),
                "vision": vision_res.get("data") if (vision_res and vision_res.get("ok")) else None,
                "hint": hint,
            }

        t1 = threading.Thread(target=_check_minicam, daemon=True)
        t2 = threading.Thread(target=_check_esp, daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=4.0)
        t2.join(timeout=4.0)

        live = self.live_status()
        results["live"] = {
            "active": bool(live.get("active")),
            "ok": bool(live.get("ok")),
            "fps_recent": live.get("fps_recent", 0.0),
            "last_frame_age_ms": live.get("last_frame_age_ms"),
            "error": live.get("error"),
            "hint": "" if live.get("ok") else ("预览未开启" if not live.get("active") else f"预览异常: {live.get('error') or '等待新帧'}"),
        }
        results["mock"] = dict(self.mock_meta)
        results["checked_at_ms"] = now_ms()
        return results

    def reconnect_and_selfcheck(self, discover_esp_s: float = 3.0) -> Dict[str, Any]:
        """一键重连自查：重建 MiniCam 会话(含0.7.0登录+预览校验)，自动发现/重连 ESP32，重启异常预览流。"""
        steps: List[Dict[str, Any]] = []

        # 1) MiniCam 重连与自查
        was_live = self.live_hub is not None and self.live_hub.running
        if was_live:
            self.stop_live()
        with self.lock:
            self.client = self._make_client()
            client = self.client

        if client.password:
            lr, ldata = client.login(password=client.password, timeout=3.0)
            login_ok = bool(lr.error is None and lr.status == 200 and isinstance(ldata, dict) and ldata.get("accepted"))
            steps.append({
                "device": "minicam",
                "step": "0.7.0 登录鉴权",
                "ok": login_ok,
                "detail": "登录成功" if login_ok else f"跳过或失败 ({(ldata or {}).get('fail_reason') or lr.error or lr.status})",
            })

        r_h, h_data = client.health(timeout=3.0)
        cam_ok = bool(r_h.error is None and r_h.status == 200 and isinstance(h_data, dict) and h_data.get("ok") is True)
        steps.append({
            "device": "minicam",
            "step": f"健康检查 {client.host}:{client.port}",
            "ok": cam_ok,
            "detail": f"在线 ({r_h.elapsed_ms}ms)" if cam_ok else f"失败 ({r_h.error or r_h.status})",
        })

        if cam_ok:
            r_p, jpeg, meta = client.preview(timeout=3.0)
            prev_ok = bool(r_p.error is None and r_p.status == 200 and jpeg)
            if prev_ok:
                with self.lock:
                    self.last_snap_jpeg = jpeg
                    self.last_snap_meta = meta
            steps.append({
                "device": "minicam",
                "step": "预览帧自检 (/v1/preview.jpg)",
                "ok": prev_ok,
                "detail": f"seq={meta.get('seq')} {meta.get('width')}x{meta.get('height')}" if prev_ok else f"无帧 ({r_p.error or r_p.status})",
            })
            if was_live:
                self.start_live()
                steps.append({"device": "live", "step": "恢复实时预览流", "ok": True, "detail": "已重启拉流"})

        # 2) ESP32 重连与自查（不通时自动 UDP 8766 发现新 IP）
        esp_host = str(self.config.get("esp_host") or "").strip()
        esp_port = int(self.config.get("esp_port") or 8080)
        esp_ok = False
        if esp_host:
            with self.lock:
                seq = self.esp_ping_seq
                self.esp_ping_seq += 1
            pr = esp_link.ping_once(esp_host, esp_port, seq=seq, timeout=2.0)
            esp_ok = bool(pr.get("ok"))
            steps.append({
                "device": "esp",
                "step": f"Ping 现有地址 {esp_host}:{esp_port}",
                "ok": esp_ok,
                "detail": f"在线 RTT={pr.get('rtt_ms')}ms" if esp_ok else f"失败 ({pr.get('fail_reason')})",
            })

        discovered_devs: List[Dict[str, Any]] = []
        if not esp_ok:
            udp_port = int(self.config.get("esp_udp_discover_port") or 8766)
            try:
                discovered_devs = esp_link.discover(udp_port=udp_port, duration_s=discover_esp_s, print_fn=lambda _s: None)
            except OSError as exc:
                steps.append({"device": "esp", "step": f"UDP {udp_port} 自动发现", "ok": False, "detail": str(exc)})
            if discovered_devs:
                first = discovered_devs[0]
                new_ip = first["ip"]
                new_port = int(first.get("port", 8080))
                self.update_config({"esp_host": new_ip, "esp_port": new_port})
                with self.lock:
                    seq = self.esp_ping_seq
                    self.esp_ping_seq += 1
                pr2 = esp_link.ping_once(new_ip, new_port, seq=seq, timeout=2.0)
                esp_ok = bool(pr2.get("ok"))
                steps.append({
                    "device": "esp",
                    "step": f"UDP 发现并重连 {new_ip}:{new_port}",
                    "ok": esp_ok,
                    "detail": f"已自动更新 IP 并连通 (RTT={pr2.get('rtt_ms')}ms)" if esp_ok else f"发现但 Ping 失败 ({pr2.get('fail_reason')})",
                })
            else:
                steps.append({
                    "device": "esp",
                    "step": f"UDP {udp_port} 自动发现",
                    "ok": False,
                    "detail": "未收到 esp_heartbeat 广播",
                })

        status = self.check_all_devices()
        overall_ok = bool(status["minicam"]["ok"] or status["esp"]["ok"])
        self.add_log(
            "diag",
            overall_ok,
            f"重连自查完成: MiniCam={'在线' if status['minicam']['ok'] else '离线'} | ESP32={'在线' if status['esp']['ok'] else '离线'}",
            {"steps": steps, "status": status},
        )
        return {
            "ok": True,
            "steps": steps,
            "status": status,
            "config": self.get_public_config(),
            "discovered_esp": discovered_devs,
        }

    # ------------------------------------------------------------------ 实时视觉检测代理 / 多拍深度 / 换面与正侧面连拍

    def fetch_live_vision(self) -> Dict[str, Any]:
        # 若正在使用本机兜底 ROI 框选跟踪线程，直接返回本机最新核验结果
        if self.roi_backend == "local_pc" and self.local_roi_latest is not None:
            return {"ok": True, "url": "local_pc", "backend": "local_pc", "data": dict(self.local_roi_latest)}
        url = str(self.config.get("vision_url") or "http://127.0.0.1:8091").strip().rstrip("/")
        if not url:
            return {"ok": False, "error": "NO_VISION_URL"}
        try:
            with urllib.request.urlopen(url + "/result.json", timeout=0.45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return {"ok": True, "url": url, "backend": "k40", "data": data}
        except Exception as exc:
            if self.local_roi_latest is not None:
                return {"ok": True, "url": "local_pc", "backend": "local_pc", "data": dict(self.local_roi_latest)}
            return {"ok": False, "url": url, "error": str(exc)}

    def _post_vision_json(self, sub_path: str, payload: Dict[str, Any], timeout: float = 1.5) -> Optional[Dict[str, Any]]:
        url = str(self.config.get("vision_url") or "http://127.0.0.1:8091").strip().rstrip("/")
        if not url:
            return None
        try:
            req = urllib.request.Request(
                url + sub_path,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def set_tracking_enabled(self, enable: bool, host: Optional[str] = None,
                             udp_port: Optional[int] = None, log: bool = True,
                             user_explicit: bool = False) -> Dict[str, Any]:
        """双端强一致跟随总开关：
        - user_explicit=True 关闭时：无条件立即拉低本地状态并上锁 (user_tracking_locked_off=True)，
          立刻中断换面/连拍/回溯/本机ROI 线程，对 K40 连续重试 3 次关闭源头 UDP 发包，
          对 ESP32 连续重试 5 次关闭接收 + 补发 2 次急停，彻底杜绝“关不掉或自动弹回”！
        - 内部自动线程在 user_tracking_locked_off=True 时禁止私自重开跟随。
        """
        enable = bool(enable)
        with self.lock:
            if enable and (not user_explicit) and self.user_tracking_locked_off:
                return {
                    "ok": False,
                    "blocked_by_user_off": True,
                    "enable": False,
                    "tracking_enabled": False,
                    "esp_ok": False,
                    "k40_ok": False,
                    "udp_reply": None,
                }
            if user_explicit:
                self.user_tracking_locked_off = (not enable)
            if not enable:
                self.esp_tracking_enabled = False

        if not enable and user_explicit:
            # 立刻打断所有可能重新触发跟踪的后台自动流程
            self._backtrack_stop_event.set()
            self._face_stop_event.set()
            self._front_side_stop_event.set()
            self._stop_local_roi_worker()
            with self.lock:
                if self.face_switch_job.get("running"):
                    self.face_switch_job["running"] = False
                    self.face_switch_job["aligning"] = False
                    self.face_switch_job["message"] = "已由「关闭跟随」强制停止"
                if self.front_side_job.get("running"):
                    self.front_side_job["running"] = False
                    self.front_side_job["recording_active"] = False
                    self.front_side_job["stage"] = "stopped"
                    self.front_side_job["message"] = "已由「关闭跟随」强制停止"

        esp_host = str(host or self.config.get("esp_host") or "").strip()
        esp_udp = int(udp_port or self.config.get("esp_udp_servo_port") or 9876)

        # 1) 强一致切换 K40 视觉端 UDP 发包源头（关闭时超时放宽并重试 3 次，防 YOLO 推理忙导致丢指令）
        k40_res = None
        k40_ok = False
        k40_tries = 3 if not enable else 2
        for _ in range(k40_tries):
            k40_res = self._post_vision_json("/vision/tracking", {"enable": enable}, timeout=1.4)
            if isinstance(k40_res, dict) and k40_res.get("ok") and bool(k40_res.get("tracking_enabled")) == enable:
                k40_ok = True
                break
            time.sleep(0.08)

        # 2) 向 ESP32 发送 tracking 开关（关闭时最多重试 5 次直到 ACK，并补发 2 次 stop 彻底刹停）
        esp_ok = False
        last_reply = None
        if esp_host:
            esp_tries = 5 if not enable else 3
            for _ in range(esp_tries):
                r = _send_udp_json(esp_host, esp_udp, {"msg_type": "tracking", "enable": enable}, wait_reply_s=0.35)
                rep = r.get("reply")
                if isinstance(rep, dict) and rep.get("ok") is True and bool(rep.get("enable")) == enable:
                    esp_ok = True
                    last_reply = rep
                    break
                time.sleep(0.05)
            if not enable:
                _send_udp_json(esp_host, esp_udp, {"msg_type": "stop"}, wait_reply_s=0.2)
                time.sleep(0.10)
                _send_udp_json(esp_host, esp_udp, {"msg_type": "stop"}, wait_reply_s=0.15)

        ok = (not enable) or esp_ok or k40_ok
        with self.lock:
            if not enable:
                self.esp_tracking_enabled = False
            elif ok:
                self.esp_tracking_enabled = True
        if log:
            detail_tag = f"ESP={'OK' if esp_ok else '无回包'} · K40={'OK' if k40_ok else '未连'}"
            self.add_log("esp", bool(esp_ok or k40_ok), f"跟随开关已{'开启' if enable else '彻底关闭'} ({detail_tag})", {"esp_reply": last_reply, "k40": k40_res})
        return {
            "ok": bool(ok),
            "enable": enable,
            "tracking_enabled": self.esp_tracking_enabled,
            "user_locked_off": self.user_tracking_locked_off,
            "esp_ok": esp_ok,
            "k40_ok": k40_ok,
            "udp_reply": last_reply,
        }

    def _background_guard_loop(self) -> None:
        """
        后台双守护循环：
        1) 跟随关闭强一致巡检：若用户关闭了跟随，每 1.5s 核查 K40/ESP32，若 K40 重启导致 udp_enabled 漂回 True 则立刻强制重新关闭！
        2) 普通视觉追踪丢框自动回溯：开启跟随且非换面/连拍独占期间，持续记录看见框的历史位姿；一旦丢框 >=1.3s，
           不再呆停不动，而是自动沿真实历史轨迹缓慢回溯（1+4 步直至重现识别框）并考虑小米 9 惯量阻尼等待！
        """
        last_off_enforce = 0.0
        last_crumb_poll = 0.0
        lost_since: Optional[float] = None
        auto_rounds = 0
        while not self._guard_stop_event.is_set():
            try:
                now_m = time.monotonic()
                with self.lock:
                    tr_on = bool(self.esp_tracking_enabled)
                    locked_off = bool(self.user_tracking_locked_off)
                    busy_other = bool(
                        self.face_switch_job.get("running")
                        or self.front_side_job.get("running")
                        or self.pose_goto_job.get("running")
                        or self.home_job.get("running")
                        or self.probe_state.get("running")
                        or self.traj_play.get("playing")
                        or self.depth_job.get("running")
                    )
                    bt_en = bool(self.backtrack_status.get("enabled", True))
                    host = str(self.config.get("esp_host") or "").strip()
                    udp_port = int(self.config.get("esp_udp_servo_port") or 9876)

                # 守护 1：关闭跟随强一致防回弹（防止 K40 重启后默认 udp_enabled=True 偷偷发包）
                if (not tr_on) and (now_m - last_off_enforce >= 1.6):
                    last_off_enforce = now_m
                    lost_since = None
                    auto_rounds = 0
                    try:
                        req = urllib.request.Request(self._vision_base_url() + "/vision/tracking", method="GET")
                        with urllib.request.urlopen(req, timeout=0.6) as resp:
                            kd = json.loads(resp.read().decode("utf-8"))
                        if isinstance(kd, dict) and kd.get("tracking_enabled") is True:
                            self._post_vision_json("/vision/tracking", {"enable": False}, timeout=1.0)
                            if host:
                                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": False}, wait_reply_s=0.2)
                                _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.15)
                    except Exception:
                        pass
                    self._guard_stop_event.wait(0.35)
                    continue

                # 守护 2：正常视觉追踪下记录真实历史轨迹，丢框 >=1.3s 自动沿原路回溯找回（绝不原地发呆）
                if tr_on and (not locked_off) and (not busy_other) and bt_en and host:
                    _, _, _, vis_now = self._is_vision_box_centered_now(center_tol=0.25)
                    if vis_now:
                        lost_since = None
                        auto_rounds = 0
                        self._last_box_seen_mono = now_m
                        if now_m - last_crumb_poll >= 0.85:
                            last_crumb_poll = now_m
                            cur_p = self._query_esp_real_pwm(host, udp_port, sync=False) or self.last_real_pwm
                            self._record_pose_history(cur_p, min_diff_us=16, box_visible=True, source="track")
                    else:
                        recently_seen = (self._last_box_seen_mono > 0.0) and ((now_m - self._last_box_seen_mono) <= 30.0)
                        if recently_seen and auto_rounds < 2:
                            if lost_since is None:
                                lost_since = now_m
                            elif (now_m - lost_since) >= 1.35:
                                auto_rounds += 1
                                self._backtrack_stop_event.clear()
                                with self.lock:
                                    self.backtrack_status["recovering"] = True
                                    self.backtrack_status["last_event"] = f"🔙 追踪丢框，正在沿历史轨迹第 {auto_rounds} 轮缓慢回溯找回…"
                                rec = self._recover_box_along_history(
                                    host, udp_port, self._backtrack_stop_event,
                                    progress_cb=lambda m: self._set_backtrack_msg(m),
                                )
                                with self.lock:
                                    self.backtrack_status["recovering"] = False
                                    if rec.get("recovered"):
                                        self.backtrack_status["last_event"] = f"✅ 历史轨迹回退 {rec.get('steps', 0)} 步重新找回识别框"
                                        auto_rounds = 0
                                        self._last_box_seen_mono = time.monotonic()
                                    else:
                                        self.backtrack_status["last_event"] = f"⚠️ 已沿历史轨迹回溯 {rec.get('steps', 0)} 步，等待目标重新入镜"
                                lost_since = time.monotonic()
                        else:
                            lost_since = None
                else:
                    lost_since = None
            except Exception:
                pass
            self._guard_stop_event.wait(0.32)

    def _set_backtrack_msg(self, msg: str) -> None:
        with self.lock:
            self.backtrack_status["last_event"] = msg

    def _sync_marked_to_k40(self) -> bool:
        if self.marked_registry is None:
            return False
        res = self._post_vision_json("/vision/marked/sync", {"items": self.marked_registry.list_public()}, timeout=2.0)
        return bool(isinstance(res, dict) and res.get("ok"))

    def _ensure_local_yolo_model(self):
        if self._local_yolo_model is not None:
            return self._local_yolo_model
        try:
            import yolo_vit  # noqa: E402
            old_cwd = os.getcwd()
            try:
                os.chdir(str(SMARTCAPTURE_EDGE))
                self._local_yolo_model = yolo_vit.ProductTracker()
            finally:
                os.chdir(old_cwd)
        except Exception:
            self._local_yolo_model = None
        return self._local_yolo_model

    def _stop_local_roi_worker(self) -> None:
        self._local_roi_stop.set()
        th = self._local_roi_thread
        self._local_roi_thread = None
        if th is not None and th.is_alive():
            th.join(timeout=1.2)
        if self.local_roi_ctrl is not None:
            self.local_roi_ctrl.clear_roi()
        self.local_roi_latest = None

    def _start_local_roi_worker(self, bbox_norm: List[float], only_follow_when_marked: bool,
                                follow_mode: str = "object") -> None:
        """当 K40 视觉服务未开启时，由本机 PC 自动运行框选跟踪 + carton.onnx 核验并直发 ESP32 UDP。"""
        if self.local_roi_ctrl is None:
            raise RuntimeError("本机未加载 roi_marked_detector 模块")
        self._stop_local_roi_worker()
        self._local_roi_stop.clear()
        self.local_roi_ctrl.set_roi_norm(
            bbox_norm,
            only_follow_when_marked=only_follow_when_marked,
            follow_mode=follow_mode,
        )
        self.roi_backend = "local_pc"

        def _loop() -> None:
            model = self._ensure_local_yolo_model()
            sess = "pcroi_" + uuid.uuid4().hex[:6]
            seq = 0
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                while not self._local_roi_stop.is_set():
                    try:
                        img, meta = self._grab_upright_frame()
                        h, w = img.shape[:2]
                        d = self.local_roi_ctrl.update(img, detector_model=model)
                        if d is None:
                            # 手动框超过 5 秒有效时间或开始运动后自动消失
                            self.local_roi_latest = None
                            self.roi_backend = "none"
                            self.roi_last_norm = None
                            self.roi_set_at = 0.0
                            break
                        seq += 1
                        d.update(seq=seq, width=w, height=h, rotation=meta.get("rotation") or 0,
                                 identity_state="confirmed" if d.get("lock_reason") == "locked" else "uncertain",
                                 result_age_ms=40)
                        self.local_roi_latest = dict(d)
                        host = str(self.config.get("esp_host") or "").strip()
                        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
                        if host and self.esp_tracking_enabled:
                            valid = bool(d.get("visible") and d.get("lock_reason") == "locked" and d.get("dx") is not None)
                            pkt = {
                                "type": "vision_feedback",
                                "version": 2,
                                "session_id": sess,
                                "seq": seq,
                                "visible": bool(d.get("visible")),
                                "identity_ok": valid,
                                "valid": valid,
                                "confidence": float(d.get("confidence") or 0.0),
                                "dx": d.get("dx") if valid else None,
                                "dy": d.get("dy") if valid else None,
                                "pose_valid": False,
                                "age_ms": 40,
                            }
                            sock.sendto(json.dumps(pkt, separators=(",", ":")).encode("utf-8"), (host, udp_port))
                    except Exception:
                        pass
                    self._local_roi_stop.wait(0.08)
            finally:
                sock.close()

        self._local_roi_thread = threading.Thread(target=_loop, daemon=True)
        self._local_roi_thread.start()

    def _render_roi_inspect_crop_b64(self, img: Any, roi_px: List[int], detections: List[Dict[str, Any]],
                                     cuboid_faces: Optional[List[Dict[str, Any]]] = None,
                                     face_centers: Optional[Dict[str, Any]] = None,
                                     face_transitions: Optional[List[Dict[str, Any]]] = None) -> str:
        """裁剪手动框选区域并绘制模型识别子框、三面多边形（正面/顶面/侧面）、各面几何中心追踪点及面间移动趋势箭头。"""
        if cv2 is None:
            return ""
        import base64
        h, w = img.shape[:2]
        rx, ry, rw, rh = [int(v) for v in roi_px]
        pad = max(8, min(rw, rh) // 8)
        x0, y0 = max(0, rx - pad), max(0, ry - pad)
        x1, y1 = min(w, rx + rw + pad), min(h, ry + rh + pad)
        crop = img[y0:y1, x0:x1].copy()
        sc = 1.0
        max_side = max(crop.shape[:2])
        if max_side < 220:
            sc = 220.0 / max(1, max_side)
            crop = cv2.resize(crop, (int(crop.shape[1] * sc), int(crop.shape[0] * sc)), interpolation=cv2.INTER_LINEAR)
        elif max_side > 360:
            sc = 360.0 / max_side
            crop = cv2.resize(crop, (int(crop.shape[1] * sc), int(crop.shape[0] * sc)), interpolation=cv2.INTER_AREA)

        def _tx(px: float, py: float) -> tuple[int, int]:
            return int(round((px - x0) * sc)), int(round((py - y0) * sc))

        cv2.rectangle(crop, _tx(rx, ry), _tx(rx + rw, ry + rh), (255, 215, 0), 1)
        f_bgr = {"front": (248, 189, 56), "top": (21, 204, 250), "left": (60, 146, 251), "right": (60, 146, 251), "side": (60, 146, 251)}
        f_tag = {"front": "F", "top": "T", "left": "S-L", "right": "S-R", "side": "S"}
        if cuboid_faces and np is not None:
            ov = crop.copy()
            for f in cuboid_faces:
                if not isinstance(f.get("corners_px"), list) or len(f["corners_px"]) != 4:
                    continue
                pts = np.array([_tx(pt[0], pt[1]) for pt in f["corners_px"]], dtype=np.int32)
                cv2.fillPoly(ov, [pts], f_bgr.get(f.get("name", "front"), (248, 189, 56)))
            cv2.addWeighted(ov, 0.22, crop, 0.78, 0, crop)
            for f in cuboid_faces:
                if not isinstance(f.get("corners_px"), list) or len(f["corners_px"]) != 4:
                    continue
                pts = np.array([_tx(pt[0], pt[1]) for pt in f["corners_px"]], dtype=np.int32)
                col = f_bgr.get(f.get("name", "front"), (248, 189, 56))
                cv2.polylines(crop, [pts], True, col, 2, cv2.LINE_AA)
        # 绘制正面/侧面/顶面几何中心追踪点
        if isinstance(face_centers, dict):
            for role in ("front", "side", "top"):
                c = face_centers.get(role)
                if not isinstance(c, dict) or not c.get("center_px"):
                    continue
                tc = _tx(c["center_px"][0], c["center_px"][1])
                col = f_bgr.get(c.get("name", role), f_bgr.get(role, (255, 220, 80)))
                if c.get("observed", True):
                    cv2.circle(crop, tc, 6, (0, 0, 0), 2, cv2.LINE_AA)
                    cv2.circle(crop, tc, 4, col, -1, cv2.LINE_AA)
                    cv2.drawMarker(crop, tc, (255, 255, 255), cv2.MARKER_CROSS, 11, 1, cv2.LINE_AA)
                else:
                    cv2.circle(crop, tc, 4, col, 1, cv2.LINE_AA)
                cv2.putText(crop, f_tag.get(c.get("name", role), role[:1].upper()), (tc[0] + 6, max(12, tc[1] - 4)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, col, 1, cv2.LINE_AA)
        # 绘制面中心移动趋势箭头
        if isinstance(face_transitions, list):
            for tr in face_transitions:
                fp, tp = tr.get("from_px"), tr.get("to_px")
                if not (fp and tp) or float(tr.get("dist_px", 0.0)) < 6.0:
                    continue
                p1, p2 = _tx(fp[0], fp[1]), _tx(tp[0], tp[1])
                acol = (0, 235, 255) if tr.get("to_role") == "top" else (80, 180, 255)
                if tr.get("observed_both"):
                    cv2.arrowedLine(crop, p1, p2, acol, 2, cv2.LINE_AA, tipLength=0.22)
                elif tr.get("from_role") == "front":
                    cv2.arrowedLine(crop, p1, p2, acol, 1, cv2.LINE_AA, tipLength=0.18)
        # 画模型检出的每个物体子框
        for idx, det in enumerate(detections):
            bx, by, bw, bh = det["bbox"]
            col = (50, 235, 88) if (det.get("marked_match") or idx == 0) else (60, 195, 255)
            p1, p2 = _tx(bx, by), _tx(bx + bw, by + bh)
            cv2.rectangle(crop, p1, p2, col, 2)
            tag = f"#{idx + 1} {int(float(det.get('confidence', 0)) * 100)}%"
            cv2.putText(crop, tag, (p1[0] + 3, max(14, p1[1] - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 1, cv2.LINE_AA)
        ok, enc = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 88])
        return base64.b64encode(enc.tobytes()).decode("ascii") if ok else ""

    def recognize_in_roi(self, bbox_norm: Optional[List[float]] = None) -> Dict[str, Any]:
        """立即对手动框选区域执行一次完整的本地模型推理（YOLO + 彩色盒 + 前景分割 + 三面中心趋势 + 已标记比对）。"""
        if self.local_roi_ctrl is None or roi_marked_detector is None:
            raise RuntimeError("本机未加载 roi_marked_detector 模块")
        bn = bbox_norm if (isinstance(bbox_norm, list) and len(bbox_norm) == 4) else self.roi_last_norm
        if not bn:
            raise ValueError("请先在画面上拖拽框选区域")
        img, _ = self._grab_upright_frame()
        h, w = img.shape[:2]
        roi_px = roi_marked_detector._clamp_box([bn[0] * w, bn[1] * h, bn[2] * w, bn[3] * h], w, h)
        if roi_px is None:
            raise ValueError("框选区域过小，请拉大一些")
        self.local_roi_ctrl.follow_mode = self.roi_follow_mode
        model = self._ensure_local_yolo_model()
        info = self.local_roi_ctrl.inspect_roi_for_marked(img, roi_px, detector_model=model)
        dets = info.get("roi_detections") or []
        cfaces = info.get("roi_cuboid_faces") or []
        fcenters = info.get("roi_face_centers") or {}
        ftrans = info.get("roi_face_transitions") or []
        info["crop_b64"] = self._render_roi_inspect_crop_b64(
            img, list(roi_px), dets, cuboid_faces=cfaces, face_centers=fcenters, face_transitions=ftrans
        )
        info["frame_size"] = [w, h]
        info["recognized_at"] = time.strftime("%H:%M:%S")
        self.roi_last_inspect = info
        self.add_log("roi", True, f"框选三面/物体识别完成 ({len(dets)}物, {info.get('roi_cuboid_summary', '-')})")
        return info

    def _clear_roi_on_motion(self, reason: str = "") -> None:
        """一旦机械臂开始运动，立刻撤掉画面中的手动框，不长期滞留画面。"""
        if self.roi_backend == "none" and self.roi_last_norm is None and self.roi_set_at <= 0.0:
            return
        self._stop_local_roi_worker()
        self._post_vision_json("/vision/roi", {"action": "clear"}, timeout=0.6)
        self.roi_backend = "none"
        self.roi_last_norm = None
        self.roi_set_at = 0.0

    def roi_marked_state(self) -> Dict[str, Any]:
        marked = self.marked_registry.list_public() if self.marked_registry else []
        # 5 秒有效时间到期自动消除手动框
        rem_s = 0.0
        if self.roi_set_at > 0.0:
            rem_s = max(0.0, self.roi_ttl_s - (time.monotonic() - self.roi_set_at))
            if rem_s <= 0.0:
                self._stop_local_roi_worker()
                self._post_vision_json("/vision/roi", {"action": "clear"}, timeout=0.6)
                self.roi_backend = "none"
                self.roi_last_norm = None
                self.roi_set_at = 0.0
        vis = self.fetch_live_vision()
        live_d = vis.get("data") if (vis.get("ok") and isinstance(vis.get("data"), dict)) else {}
        fallback = self.roi_last_inspect or {}
        use_live = bool(live_d.get("roi_mode"))
        # 若 K40 端已因开始运动或 5 秒超时自动清除手动框，则同步清理本地状态
        if self.roi_backend == "k40" and live_d and (not use_live) and self.roi_set_at > 0.0 and (time.monotonic() - self.roi_set_at) > 0.45:
            self.roi_backend = "none"
            self.roi_last_norm = None
            self.roi_set_at = 0.0
            rem_s = 0.0
        src_d = live_d if use_live else fallback
        live_dets = src_d.get("roi_detections") if isinstance(src_d.get("roi_detections"), list) else fallback.get("roi_detections", [])
        roi_active = bool(use_live or (self.roi_set_at > 0.0 and rem_s > 0.0))
        if use_live and live_d.get("roi_remaining_s") is not None:
            rem_s = float(live_d.get("roi_remaining_s") or 0.0)
        roi_info = {
            "roi_mode": roi_active,
            "roi_bbox": (src_d.get("roi_bbox") or fallback.get("roi_bbox")) if roi_active else None,
            "roi_remaining_s": round(rem_s, 1) if roi_active else 0.0,
            "roi_follow_mode": src_d.get("roi_follow_mode") or self.roi_follow_mode,
            "roi_only_follow_marked": bool(src_d.get("roi_only_follow_marked", self.roi_only_marked)),
            "roi_contains_marked": bool(src_d.get("roi_contains_marked", fallback.get("roi_contains_marked", False))),
            "roi_model_detected": bool(src_d.get("roi_model_detected", fallback.get("roi_model_detected", False))),
            "roi_model_conf": float(src_d.get("roi_model_conf") or fallback.get("roi_model_conf") or 0.0),
            "roi_model_bbox": src_d.get("roi_model_bbox") or fallback.get("roi_model_bbox"),
            "roi_matched_id": src_d.get("roi_matched_id") or fallback.get("roi_matched_id"),
            "roi_matched_name": src_d.get("roi_matched_name") or fallback.get("roi_matched_name"),
            "roi_match_score": float(src_d.get("roi_match_score") or fallback.get("roi_match_score") or 0.0),
            "roi_detections": live_dets,
            "roi_cuboid_faces": src_d.get("roi_cuboid_faces") or fallback.get("roi_cuboid_faces") or [],
            "roi_cuboid_summary": src_d.get("roi_cuboid_summary") or fallback.get("roi_cuboid_summary") or "",
            "roi_face_centers": src_d.get("roi_face_centers") or fallback.get("roi_face_centers") or {},
            "roi_face_transitions": src_d.get("roi_face_transitions") or fallback.get("roi_face_transitions") or [],
            "roi_transition_summary": src_d.get("roi_transition_summary") or fallback.get("roi_transition_summary") or "",
            "roi_front_bbox": src_d.get("roi_front_bbox") or fallback.get("roi_front_bbox"),
            "roi_top_bbox": src_d.get("roi_top_bbox") or fallback.get("roi_top_bbox"),
            "roi_side_bbox": src_d.get("roi_side_bbox") or fallback.get("roi_side_bbox"),
            "roi_verdict": src_d.get("roi_verdict") or fallback.get("roi_verdict") or ("INACTIVE" if not roi_active else "TRACKING"),
            "roi_verdict_text": src_d.get("roi_verdict_text") or fallback.get("roi_verdict_text") or "未框选（点「✏️ 手动框选识别」在画面拖拽即可识别，有效 5 秒且运动即自动消失）",
            "crop_b64": fallback.get("crop_b64") or "",
            "frame_size": (
                [live_d.get("width"), live_d.get("height")]
                if (use_live and live_d.get("width") and live_d.get("height") and isinstance(live_d.get("roi_detections"), list))
                else fallback.get("frame_size")
            ),
            "recognized_at": fallback.get("recognized_at") or "",
            "marked_count": len(marked),
        }
        return {
            "backend": self.roi_backend,
            "roi_norm": self.roi_last_norm,
            "follow_mode": self.roi_follow_mode,
            "tracking_enabled": self.esp_tracking_enabled,
            "roi": roi_info,
            "marked_objects": marked,
            "file_path": str(MARKED_OBJECTS_PATH),
        }

    def set_manual_roi(self, bbox_norm: List[float], only_follow_when_marked: bool = False,
                       auto_enable_tracking: bool = True,
                       follow_mode: Optional[str] = None, ttl_s: float = 5.0) -> Dict[str, Any]:
        if not isinstance(bbox_norm, list) or len(bbox_norm) != 4:
            raise ValueError("bbox_norm 必须为 [nx, ny, nw, nh]")
        bn = [round(max(0.0, min(1.0, float(v))), 4) for v in bbox_norm]
        if bn[2] < 0.03 or bn[3] < 0.03:
            raise ValueError("框选区域太小，请拉大一些")
        self.roi_last_norm = bn
        self.roi_ttl_s = max(1.0, min(15.0, float(ttl_s)))
        self.roi_set_at = time.monotonic()
        if follow_mode in ("all_faces", "front_face", "top_face", "side_face", "object", "space", "marked_only"):
            self.roi_follow_mode = follow_mode
        else:
            self.roi_follow_mode = "marked_only" if only_follow_when_marked else "all_faces"
        self.roi_only_marked = bool(only_follow_when_marked or self.roi_follow_mode == "marked_only")

        # 立即对当前手动框选区域做一次完整模型识别 + 三面几何中心/趋势标注放大图
        try:
            self.recognize_in_roi(bn)
        except Exception:
            pass

        # 尊重用户主动关闭跟随的锁定状态：仅当未主动锁关时才自动开启跟随
        if auto_enable_tracking and (not self.user_tracking_locked_off):
            self.set_tracking_enabled(True, log=False)

        # 优先同步已标记库并下发 ROI 给 K40 Pro 视觉服务（带 5 秒有效期）；若 K40 未连通则自动切换本机 PC 兜底
        self._sync_marked_to_k40()
        k40_res = self._post_vision_json("/vision/roi", {
            "action": "set",
            "bbox_norm": bn,
            "follow_mode": self.roi_follow_mode,
            "only_follow_when_marked": self.roi_only_marked,
            "ttl_s": self.roi_ttl_s,
        }, timeout=1.5)
        if isinstance(k40_res, dict) and k40_res.get("ok"):
            self._stop_local_roi_worker()
            self.roi_backend = "k40"
        else:
            self._start_local_roi_worker(bn, only_follow_when_marked=self.roi_only_marked, follow_mode=self.roi_follow_mode)
        self.roi_set_at = time.monotonic()

        self.add_log("roi", True, f"手动框选识别已启动 ({self.roi_backend}, 模式={self.roi_follow_mode}, 有效{self.roi_ttl_s:.0f}s) norm={bn}")
        return {"ok": True, **self.roi_marked_state()}

    def clear_manual_roi(self) -> Dict[str, Any]:
        self._stop_local_roi_worker()
        self._post_vision_json("/vision/roi", {"action": "clear"}, timeout=1.0)
        self.roi_backend = "none"
        self.roi_last_norm = None
        self.roi_last_inspect = None
        self.roi_set_at = 0.0
        self.add_log("roi", True, "已清除手动框选，恢复全局自动识别")
        return {"ok": True, **self.roi_marked_state()}

    def add_marked_object(self, name: str = "", bbox_norm: Optional[List[float]] = None, note: str = "") -> Dict[str, Any]:
        if self.marked_registry is None:
            raise RuntimeError("本机未加载 roi_marked_detector 模块（需要 OpenCV）")
        img, _ = self._grab_upright_frame()
        h, w = img.shape[:2]
        px_box = None
        if isinstance(bbox_norm, list) and len(bbox_norm) == 4:
            px_box = [float(bbox_norm[0]) * w, float(bbox_norm[1]) * h, float(bbox_norm[2]) * w, float(bbox_norm[3]) * h]
        elif self.roi_last_inspect and isinstance(self.roi_last_inspect.get("roi_model_bbox"), list):
            # 优先使用模型在手动框内精确识别抠出的物体子框，减少背景干扰！
            px_box = [float(v) for v in self.roi_last_inspect["roi_model_bbox"]]
        elif self.roi_last_norm:
            px_box = [float(self.roi_last_norm[0]) * w, float(self.roi_last_norm[1]) * h, float(self.roi_last_norm[2]) * w, float(self.roi_last_norm[3]) * h]
        else:
            vis = self.fetch_live_vision()
            d = vis.get("data") if (vis.get("ok") and isinstance(vis.get("data"), dict)) else {}
            b = d.get("roi_model_bbox") or d.get("roi_bbox") or d.get("bbox")
            if isinstance(b, list) and len(b) == 4 and d.get("width") and d.get("height"):
                px_box = [b[0] / d["width"] * w, b[1] / d["height"] * h, b[2] / d["width"] * w, b[3] / d["height"] * h]
        if not px_box:
            raise ValueError("请先在实时监视器画面上拖拽框选要标记的物体")
        item = self.marked_registry.add_from_frame(name, img, px_box, note=note)
        synced = self._sync_marked_to_k40()
        if self.local_roi_ctrl is not None:
            self.local_roi_ctrl.frame_cnt = 0
        if self.roi_last_norm:
            try:
                self.recognize_in_roi(self.roi_last_norm)
            except Exception:
                pass
        self.add_log("roi", True, f"已标记目标物体「{item['name']}」" + ("（已同步到 K40）" if synced else "（已存本地）"))
        return {"ok": True, "item": item, "synced_k40": synced, **self.roi_marked_state()}

    def delete_marked_object(self, obj_id: str) -> Dict[str, Any]:
        if self.marked_registry is not None:
            self.marked_registry.delete(obj_id)
            self._sync_marked_to_k40()
            if self.local_roi_ctrl is not None:
                self.local_roi_ctrl.frame_cnt = 0
        self.add_log("roi", True, f"已删除标记物体 {obj_id}")
        return {"ok": True, **self.roi_marked_state()}

    def clear_marked_objects(self) -> Dict[str, Any]:
        if self.marked_registry is not None:
            self.marked_registry.clear()
            self._sync_marked_to_k40()
            if self.local_roi_ctrl is not None:
                self.local_roi_ctrl.frame_cnt = 0
        self.add_log("roi", True, "已清空标记物体库")
        return {"ok": True, **self.roi_marked_state()}

    def _grab_upright_frame(self) -> tuple[Optional[Any], Dict[str, Any]]:
        """获取一张已按 rotation 摆正的 BGR 图像帧（优先复用实时预览流，否则主动调用 MiniCamClient.preview）。"""
        if cv2 is None or np is None:
            raise RuntimeError("本机未安装 OpenCV/NumPy，无法解码图像")
        jpeg, meta = self.latest_frame()
        if not jpeg:
            r, jpeg, meta = self.client.preview()
            if r.error or r.status != 200 or not jpeg:
                raise RuntimeError(f"无法获取拍摄端画面: {r.error or r.status}")
        arr = np.frombuffer(jpeg, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        if img is None:
            raise RuntimeError("预览 JPEG 解码失败")
        rot = int((meta or {}).get("rotation") or 0) % 360
        if rot == 90:
            img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
        elif rot == 180:
            img = cv2.rotate(img, cv2.ROTATE_180)
        elif rot == 270:
            img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
        return img, dict(meta or {})

    def depth_state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "available": multiview_depth is not None,
                "views": [
                    {
                        "id": v["id"],
                        "label": v["label"],
                        "captured_at": v["captured_at"],
                        "pwm": v["pwm"],
                        "angles_deg": v["angles_deg"],
                        "cam_pos_mm": v["cam_pos_mm"],
                        "bbox": v["bbox"],
                        "thumb": v["thumb"],
                    }
                    for v in self.depth_views
                ],
                "job": dict(self.depth_job),
            }

    def clear_depth_views(self) -> Dict[str, Any]:
        with self.lock:
            self.depth_views = []
            self.depth_job = {
                "running": False,
                "message": "已清空视角队列（请拍至少 2 张不同角度的照片）",
                "run_name": None,
                "result": None,
                "error": None,
            }
        self.add_log("depth", True, "已清空多拍测深队列")
        return self.depth_state()

    def stop_depth_scan(self) -> Dict[str, Any]:
        self._depth_stop_event.set()
        with self.lock:
            self.depth_job["running"] = False
            self.depth_job["message"] = "已停止自动多拍测深"
        return self.depth_state()

    def capture_depth_view(self, label: str = "") -> Dict[str, Any]:
        if multiview_depth is None:
            raise RuntimeError("multiview_depth 模块未加载（需要 OpenCV 与 NumPy）")
        img, meta = self._grab_upright_frame()
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        pwm = self._query_esp_real_pwm(host, udp_port, sync=False) if host else None
        vis = self.fetch_live_vision()
        bbox = None
        if vis.get("ok") and isinstance(vis.get("data"), dict) and vis["data"].get("visible"):
            b = vis["data"].get("bbox")
            if isinstance(b, list) and len(b) == 4:
                bbox = [float(x) for x in b]

        pose = multiview_depth.forward_kinematics_cam_pose(pwm)
        vid = uuid.uuid4().hex[:8]
        stage_dir = RUNS_DIR / "_depth_staging"
        stage_dir.mkdir(parents=True, exist_ok=True)
        img_name = f"view_{time.strftime('%H%M%S')}_{vid}.jpg"
        img_path = stage_dir / img_name
        cv2.imwrite(str(img_path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])

        idx_num = len(self.depth_views) + 1
        entry = {
            "id": vid,
            "label": label.strip() or f"视角{idx_num}",
            "captured_at": time.strftime("%H:%M:%S"),
            "image_path": str(img_path),
            "thumb": f"_depth_staging/{img_name}",
            "pwm": pwm,
            "angles_deg": pose["angles_deg"],
            "cam_pos_mm": [round(float(c), 1) for c in pose["pos_mm"]],
            "bbox": bbox,
            "meta": meta,
        }
        with self.lock:
            self.depth_views.append(entry)
            self.depth_job["message"] = f"已采集 {len(self.depth_views)} 张视角（{entry['label']} · 相机位置 {entry['cam_pos_mm']}mm）"
        self.add_log("depth", True, f"多拍测深已采集 {entry['label']} (共 {len(self.depth_views)} 张)", {"pwm": pwm, "cam_pos_mm": entry["cam_pos_mm"]})
        return {"ok": True, "view": entry, "depth": self.depth_state()}

    def compute_depth(self) -> Dict[str, Any]:
        if multiview_depth is None:
            raise RuntimeError("multiview_depth 模块未加载")
        with self.lock:
            views_snap = list(self.depth_views)
        if len(views_snap) < 2:
            raise ValueError("至少需要拍摄 2 张不同视角的照片才能估计深度")
        run_name = f"depth_{time.strftime('%Y%m%d_%H%M%S')}"
        out_dir = RUNS_DIR / run_name
        res = multiview_depth.estimate_multiview_depth(views_snap, out_dir=out_dir)
        if res.get("ok"):
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "depth_report.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            (out_dir / "summary.json").write_text(json.dumps({
                "ok": True,
                "state": "DEPTH_DONE",
                "task_id": run_name,
                "segment_id": f"{res['target_depth_cm']}cm",
                "depth": res,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            # 补充前端可访问相对路径
            rel_files = {k: f"{run_name}/{v}" for k, v in (res.get("files") or {}).items()}
            res["file_urls"] = rel_files
            with self.lock:
                self.depth_job["run_name"] = run_name
                self.depth_job["result"] = res
                self.depth_job["error"] = None
                self.depth_job["message"] = (
                    f"测距完成：目标约 {res['target_depth_cm']} cm (±{res['target_std_cm']}cm) · "
                    f"基线 {res['max_baseline_mm']}mm · 匹配 {res['points_count']} 点"
                )
            self.add_log("depth", True, self.depth_job["message"], res)
        else:
            with self.lock:
                self.depth_job["error"] = res.get("message") or res.get("error")
                self.depth_job["message"] = f"测距失败: {self.depth_job['error']}"
            self.add_log("depth", False, self.depth_job["message"], res)
        return {"ok": bool(res.get("ok")), "result": res, "depth": self.depth_state()}

    def start_depth_auto_scan(self, span_deg: float = 10.0, axis: int = 0) -> Dict[str, Any]:
        """自动让机械臂在当前位置附近安全连拍 3 视角（左/中/右），回位后立即计算绝对厘米深度！"""
        if multiview_depth is None:
            raise RuntimeError("multiview_depth 模块未加载")
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        http_port = int(self.config.get("esp_port") or 8080)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        span_deg = max(4.0, min(18.0, float(span_deg)))
        axis = int(axis)
        if axis not in (0, 1, 2):
            axis = 0

        with self.lock:
            if self.depth_job.get("running"):
                raise RuntimeError("正在执行自动多拍测深")
            self._depth_stop_event.clear()
            self.depth_views = []
            self.depth_job = {
                "running": True,
                "message": f"启动自动 3 视角连拍测深 ({AXIS_NAMES[axis]} ±{span_deg:.0f}°)…",
                "run_name": None,
                "result": None,
                "error": None,
            }

        def _scan_worker() -> None:
            moved_total = 0.0
            try:
                # 暂停视觉跟拍防干扰
                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": False}, wait_reply_s=0.35)
                with self.lock:
                    self.esp_tracking_enabled = False

                # 1) 拍中心基准视角
                with self.lock:
                    self.depth_job["message"] = "第 1/3 张：拍摄当前中心视角…"
                time.sleep(0.35)
                self.capture_depth_view("视角1(中)")
                if self._depth_stop_event.is_set():
                    return

                # 2) 向正方向安全移 span_deg 拍第 2 张
                with self.lock:
                    self.depth_job["message"] = f"第 2/3 张：{AXIS_NAMES[axis]} 移动 +{span_deg:.0f}° 并拍摄…"
                r1 = self.execute_axis_step(host, udp_port, http_port, axis=axis, delta_deg=+span_deg, time_ms=550, fetch_http=False)
                if r1.get("ok"):
                    moved_total += span_deg
                    time.sleep(0.75)
                    self.capture_depth_view(f"视角2(+{span_deg:.0f}°)")
                if self._depth_stop_event.is_set():
                    return

                # 3) 反向跨过中心移到 -span_deg 拍第 3 张（分两步保平稳）
                with self.lock:
                    self.depth_job["message"] = f"第 3/3 张：{AXIS_NAMES[axis]} 移动至 -{span_deg:.0f}° 并拍摄…"
                step_back = -(moved_total + span_deg)
                n_s = max(1, int(math.ceil(abs(step_back) / 10.0)))
                for _ in range(n_s):
                    if self._depth_stop_event.is_set():
                        return
                    rb = self.execute_axis_step(host, udp_port, http_port, axis=axis, delta_deg=step_back / n_s, time_ms=500, fetch_http=False)
                    if not rb.get("ok"):
                        break
                    moved_total += step_back / n_s
                    time.sleep(0.58)
                time.sleep(0.35)
                self.capture_depth_view(f"视角3(-{span_deg:.0f}°)")

                # 4) 平稳回到起点
                if abs(moved_total) >= 0.5 and not self._depth_stop_event.is_set():
                    with self.lock:
                        self.depth_job["message"] = "安全回位并计算多视角 3D 深度…"
                    ret_steps = max(1, int(math.ceil(abs(moved_total) / 10.0)))
                    for _ in range(ret_steps):
                        self.execute_axis_step(host, udp_port, http_port, axis=axis, delta_deg=-moved_total / ret_steps, time_ms=500, fetch_http=False)
                        time.sleep(0.55)

                if not self._depth_stop_event.is_set():
                    self.compute_depth()
            except Exception as exc:
                with self.lock:
                    self.depth_job["error"] = str(exc)
                    self.depth_job["message"] = f"自动多拍测深异常: {exc}"
                self.add_log("depth", False, f"自动多拍测深异常: {exc}")
            finally:
                with self.lock:
                    self.depth_job["running"] = False

        threading.Thread(target=_scan_worker, daemon=True).start()
        return {"ok": True, "depth": self.depth_state()}

    def _smooth_axis_moves(self, host: str, udp_port: int, http_port: int,
                           moves: List[tuple[int, float, int]], stop_ev: threading.Event) -> None:
        """按顺序安全分步执行多轴平滑动作（每步 <= 8°），任意时刻响应急停退出。"""
        for axis, total_deg, step_ms in moves:
            if stop_ev.is_set() or abs(total_deg) < 0.5:
                continue
            n = max(1, int(math.ceil(abs(total_deg) / 8.0)))
            step = total_deg / n
            for _ in range(n):
                if stop_ev.is_set():
                    return
                res = self.execute_axis_step(host, udp_port, http_port, axis=axis, delta_deg=step, time_ms=step_ms, fetch_http=False)
                if not res.get("ok"):
                    break
                if stop_ev.wait(step_ms / 1000.0 + 0.08):
                    return

    def _default_side_profile(self) -> Dict[str, Any]:
        """正侧面换面默认配置（实测 4号为镜头滚转 Roll，故 roll_deg 默认 0.0 保持画面水平不歪）。"""
        return {
            "mode": "orbit",          # "calibrated" (已标定正/侧面绝对机位) | "orbit" (相对当前正面绕拍)
            "side_dir": "right",      # "right" (绕到右侧面) | "left" (绕到左侧面)
            "orbit": {
                "yaw_deg": 28.0,      # 0号底座绕拍角度幅度（正值，方向由 side_dir 决定）
                "shoulder_deg": -22.0,# 1号大臂前伸幅度（负=前伸贴近侧面）
                "elbow_deg": -18.0,   # 2号小臂协同屈伸补偿
                "wrist_deg": 8.0,     # 3号腕部俯仰微调保持目标居中
                "roll_deg": 0.0,      # 4号镜头滚转补偿（0=水平不歪）
                "lift_deg": 10.0,     # 绕拍转向前的防撞微抬角
                "speed": 1.0,         # 过渡速度系数 0.4~2.0
                "auto_align_s": 1.8,  # 到达侧面后自动视觉居中微调秒数（0=不自动微调）
            },
            "calibrated_front_pwm": None,
            "calibrated_front_deg": None,
            "calibrated_front_at": None,
            "calibrated_side_pwm": None,
            "calibrated_side_deg": None,
            "calibrated_side_at": None,
        }

    def _load_side_profile(self) -> Dict[str, Any]:
        doc = self._default_side_profile()
        if SIDE_PROFILE_PATH.exists():
            try:
                saved = json.loads(SIDE_PROFILE_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if saved.get("mode") in ("calibrated", "orbit"):
                        doc["mode"] = saved["mode"]
                    if saved.get("side_dir") in ("right", "left"):
                        doc["side_dir"] = saved["side_dir"]
                    if isinstance(saved.get("orbit"), dict):
                        for k in doc["orbit"]:
                            if k in saved["orbit"] and saved["orbit"][k] is not None:
                                doc["orbit"][k] = float(saved["orbit"][k])
                    for k in ("calibrated_front_pwm", "calibrated_front_deg", "calibrated_front_at",
                              "calibrated_side_pwm", "calibrated_side_deg", "calibrated_side_at"):
                        if k in saved:
                            doc[k] = saved[k]
            except Exception:
                pass
        return doc

    def _save_side_profile(self) -> None:
        try:
            SIDE_PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
            SIDE_PROFILE_PATH.write_text(json.dumps(self.side_profile, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def side_profile_state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "profile": json.loads(json.dumps(self.side_profile)),
                "face_switch": dict(self.face_switch_job),
                "file_path": str(SIDE_PROFILE_PATH),
            }

    def update_side_profile(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            if patch.get("mode") in ("calibrated", "orbit"):
                self.side_profile["mode"] = patch["mode"]
            if patch.get("side_dir") in ("right", "left"):
                self.side_profile["side_dir"] = patch["side_dir"]
            orb = self.side_profile["orbit"]
            src_orb = patch.get("orbit") if isinstance(patch.get("orbit"), dict) else patch
            bounds = {
                "yaw_deg": (0.0, 90.0),
                "shoulder_deg": (-80.0, 80.0),
                "elbow_deg": (-85.0, 85.0),
                "wrist_deg": (-60.0, 60.0),
                "roll_deg": (-180.0, 180.0),
                "lift_deg": (0.0, 30.0),
                "speed": (0.4, 2.0),
                "auto_align_s": (0.0, 5.0),
            }
            for k, (lo, hi) in bounds.items():
                if k in src_orb and src_orb[k] is not None:
                    orb[k] = round(max(lo, min(hi, float(src_orb[k]))), 2)
            self._save_side_profile()
        self.add_log("esp", True, "正面→侧面机位参数已保存", self.side_profile)
        return {"ok": True, **self.side_profile_state()}

    def calibrate_side_profile(self, which: str) -> Dict[str, Any]:
        """将当前机械臂真实 5 轴位姿标定为专属「正面机位」或「侧面机位」，彻底替代写死的旧机位。"""
        which = str(which).strip().lower()
        if which in ("clear_front", "clear_side"):
            key = "front" if which == "clear_front" else "side"
            with self.lock:
                self.side_profile[f"calibrated_{key}_pwm"] = None
                self.side_profile[f"calibrated_{key}_deg"] = None
                self.side_profile[f"calibrated_{key}_at"] = None
                if not self.side_profile["calibrated_side_pwm"]:
                    self.side_profile["mode"] = "orbit"
                self._save_side_profile()
            self.add_log("esp", True, f"已清除自定义{'正面' if key == 'front' else '侧面'}机位标定")
            return {"ok": True, **self.side_profile_state()}

        if which not in ("front", "side"):
            raise ValueError("which 必须为 front / side / clear_front / clear_side")
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        real = self._query_esp_real_pwm(host, udp_port, sync=True)
        if not real or all(v is None for v in real[:5]):
            raise RuntimeError("无法读取机械臂真实位置（请确认 ESP32 在线且主电源已开）")
        degs = [self._pwm_to_deg(x) for x in real]
        now_s = time.strftime("%Y-%m-%d %H:%M:%S")
        with self.lock:
            self.side_profile[f"calibrated_{which}_pwm"] = list(real)
            self.side_profile[f"calibrated_{which}_deg"] = degs
            self.side_profile[f"calibrated_{which}_at"] = now_s
            if which == "side":
                self.side_profile["mode"] = "calibrated"
            self._save_side_profile()
        cn = "正面" if which == "front" else "侧面"
        self.add_log("esp", True, f"已标定并保存「{cn}机位」{degs[:5]}", {"pwm": real, "deg": degs})
        return {"ok": True, "which": which, **self.side_profile_state()}

    def _interp_axes_to_pwm(self, host: str, udp_port: int, cur_p: List[Optional[int]],
                            dst_p: List[Optional[int]], axes: List[int],
                            step_deg_max: float, speed: float, stop_ev: threading.Event,
                            progress_tick: Optional[Any] = None,
                            record_history: bool = True,
                            mi9_inertia: bool = True) -> bool:
        """
        考虑小米 9 (173g + 手机夹具 ≈ 240g, 转动惯量 J≈0.0215 kg·m²) 末端惯量的五阶最小加加速度 (Minimum-Jerk) 平滑轨迹：
        1) 先做安全限位校验；
        2) 当 mi9_inertia=True 时，采用五阶多项式 S 曲线 u(s) = 10s³ - 15s⁴ + 6s⁵（起止速度和加速度均为 0，零启停冲击），
           配合 2.2x 耗时重叠的原子 move_pose（兼容旧固件自动回退多轴齐发），从物理上抑制小米 9 的钟摆惯性晃动与来回振荡；
        3) 仅在机械臂**真实到达**节点后才记入 _pose_history（绝不预写入尚未到达的盲点目标），确保丢框回溯走真实历史轨迹！
        """
        diffs: Dict[int, float] = {}
        pose_pwm: List[Optional[int]] = [None] * 6
        for ax in axes:
            if ax < len(dst_p) and dst_p[ax] is not None and ax < len(cur_p) and cur_p[ax] is not None:
                d_deg = (float(dst_p[ax]) - float(cur_p[ax])) / US_PER_DEG
                if abs(d_deg) >= 0.35:
                    blocked = self._check_axis_limit_guard(ax, cur_p, d_deg)
                    if blocked:
                        raise RuntimeError(blocked)
                    diffs[ax] = d_deg
                    pose_pwm[ax] = int(dst_p[ax])
        if not diffs:
            return True

        self._clear_roi_on_motion("interp_move")
        start_snap = list(cur_p)
        if record_history:
            _, _, _, vis0 = self._is_vision_box_centered_now(center_tol=0.35)
            self._record_pose_history(start_snap, min_diff_us=14, box_visible=vis0, source="interp_start")
        max_deg = max(abs(v) for v in diffs.values())
        spd = max(0.35, min(1.8, float(speed)))
        # 小米 9 (240g) 惯量安全角速度限制：底座 0 号与大臂 1 号承受最大转动惯量，放慢加减速避免甩动手机
        has_heavy_axis = (0 in diffs) or (1 in diffs)
        if mi9_inertia:
            ms_per_deg = 56.0 if has_heavy_axis else 42.0
            base_ms = 620.0 if has_heavy_axis else 450.0
            total_ms = max(680, min(4800, int(round((max_deg * ms_per_deg + base_ms) / spd))))
        else:
            total_ms = max(480, min(3800, int(round((max_deg * 38.0 + 360.0) / spd))))

        # 细步距五阶最小加加速度 S 曲线 (10s³ - 15s⁴ + 6s⁵)：起止零加速度冲击，手机丝滑不晃！
        if mi9_inertia and max_deg >= 3.0:
            n_steps = max(4, min(22, int(round(total_ms / 155.0))))
            dt_ms = total_ms / float(n_steps)
            blend_ms = min(920, int(round(dt_ms * 2.25)))
            use_move_pose = True
            prev_u = 0.0
            for s_idx in range(1, n_steps + 1):
                if stop_ev.is_set():
                    _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                    return False
                s = s_idx / float(n_steps)
                # 五阶最小加加速度 (Minimum-Jerk) 多项式：u'(0)=u'(1)=0, u''(0)=u''(1)=0
                u = s * s * s * (10.0 + s * (-15.0 + 6.0 * s))
                du = u - prev_u
                prev_u = u
                step_t = blend_ms if s_idx < n_steps else max(280, int(round(dt_ms * 1.6)))
                step_pose: List[Optional[int]] = [None] * 6
                for ax, total_d in diffs.items():
                    tgt = int(round((start_snap[ax] or 1500) + total_d * u * US_PER_DEG))
                    step_pose[ax] = tgt
                    cur_p[ax] = tgt
                if use_move_pose:
                    rep = _send_udp_json(
                        host, udp_port,
                        {"msg_type": "move_pose", "pwm": step_pose, "time_ms": step_t},
                        wait_reply_s=0.06 if s_idx == 1 else 0.0,
                    ).get("reply")
                    if s_idx == 1 and isinstance(rep, dict) and rep.get("reason") == "unknown_msg_type":
                        use_move_pose = False
                if not use_move_pose:
                    for ax, total_d in diffs.items():
                        d_step = total_d * du
                        if abs(d_step) < 0.04:
                            continue
                        with self.lock:
                            seq = self.esp_servo_seq
                            self.esp_servo_seq += 1
                        _send_udp_json(host, udp_port, {
                            "msg_type": "servo_axis", "seq": seq, "axis": ax,
                            "delta_deg": round(d_step, 3), "time_ms": step_t, "state": "TRACKING",
                        }, wait_reply_s=0.0)
                with self.lock:
                    for ax in diffs:
                        if cur_p[ax] is not None:
                            self.last_real_pwm[ax] = int(cur_p[ax])
                if progress_tick:
                    progress_tick()
                if stop_ev.wait(dt_ms / 1000.0):
                    _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                    return False
                # 每 3 步记录一次真实到达的历史路径点，供丢框原路回溯
                if record_history and (s_idx % 3 == 0 or s_idx == n_steps):
                    _, _, _, vis_k = self._is_vision_box_centered_now(center_tol=0.35)
                    self._record_pose_history(cur_p, min_diff_us=16, box_visible=vis_k, source="interp")
            # 等末段惯性平稳消退，避免 173g 小米 9 弹性回弹
            if stop_ev.wait(0.26):
                return False
            return True

        # 小幅移动直接发一次原子 move_pose
        rep = _send_udp_json(
            host, udp_port,
            {"msg_type": "move_pose", "pwm": pose_pwm, "time_ms": total_ms},
            wait_reply_s=0.35,
        ).get("reply")

        if isinstance(rep, dict) and rep.get("ok") is True:
            wait_total = total_ms / 1000.0
            t0 = time.monotonic()
            while not stop_ev.is_set():
                rem = wait_total - (time.monotonic() - t0)
                if rem <= 0.0:
                    break
                if stop_ev.wait(min(0.10, rem)):
                    _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                    return False
            if stop_ev.is_set():
                return False
            for ax in diffs:
                cur_p[ax] = int(dst_p[ax])  # type: ignore[arg-type]
                with self.lock:
                    self.last_real_pwm[ax] = int(dst_p[ax])  # type: ignore[arg-type]
            if record_history:
                _, _, _, vis_end = self._is_vision_box_centered_now(center_tol=0.35)
                self._record_pose_history(cur_p, min_diff_us=16, box_visible=vis_end, source="interp_end")
            if progress_tick:
                progress_tick()
            return True

        # 兜底：兼容旧版 ESP32 固件，五阶 S 曲线多轴零等待齐发
        n_steps = max(3, int(math.ceil(max_deg / max(3.0, step_deg_max * 0.7))))
        dt_ms = max(120, min(260, int(round(total_ms / n_steps))))
        blend_ms = min(900, int(round(dt_ms * 2.2)))
        prev_u = 0.0
        for s_idx in range(1, n_steps + 1):
            if stop_ev.is_set():
                _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                return False
            s = s_idx / float(n_steps)
            u = s * s * s * (10.0 + s * (-15.0 + 6.0 * s))
            du = u - prev_u
            prev_u = u
            for ax, total_d in diffs.items():
                d_step = total_d * du
                if abs(d_step) < 0.04:
                    continue
                with self.lock:
                    seq = self.esp_servo_seq
                    self.esp_servo_seq += 1
                pkt = {
                    "msg_type": "servo_axis",
                    "seq": seq,
                    "axis": ax,
                    "delta_deg": round(d_step, 3),
                    "time_ms": blend_ms if s_idx < n_steps else max(240, int(round(dt_ms * 1.5))),
                    "state": "TRACKING",
                }
                _send_udp_json(host, udp_port, pkt, wait_reply_s=0.0)
                cur_p[ax] = int(round((cur_p[ax] or 1500) + d_step * US_PER_DEG))
            with self.lock:
                for ax in diffs:
                    if cur_p[ax] is not None:
                        self.last_real_pwm[ax] = int(cur_p[ax])
            if progress_tick:
                progress_tick()
            if stop_ev.wait(dt_ms / 1000.0):
                _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                return False
        if record_history:
            _, _, _, vis_end = self._is_vision_box_centered_now(center_tol=0.35)
            self._record_pose_history(cur_p, min_diff_us=16, box_visible=vis_end, source="interp_end")
        if stop_ev.wait(0.24):
            return False
        return True

    def _safe_move_to_pwm_pose(self, host: str, udp_port: int, dst_pwm: List[Optional[int]],
                               lift_deg: float, speed: float, stop_ev: threading.Event,
                               reverse_order: bool = False,
                               vision_guard: bool = False,
                               progress_cb=None) -> bool:
        """
        从任意当前位置以防撞平滑曲线安全过渡到目标 5 轴 PWM 位姿（充分考虑小米 9 173g 负载惯量）：
        - 换面期间采用五阶 Minimum-Jerk S 曲线低加减速运动，段末自动留 0.55~0.65s 惯性阻尼稳停，消除来回摆动；
        - 当 vision_guard=True（正面→侧面换面）时：将底座与五轴大行程拆分为带视觉守卫的分段圆弧，
          每段到达后实时检查识别框——若中途丢框，**立刻停止继续往前冲**，先等小米 9 惯性稳停，
          再沿真实历史轨迹自动缓慢回溯找回识别框！
        """
        cur = self._query_esp_real_pwm(host, udp_port, sync=True)
        if not cur or all(v is None for v in cur[:5]):
            raise RuntimeError("无法读取机械臂当前位置（请确认 ESP32 在线且主电源已开）")
        _, _, _, seen_at_start = self._is_vision_box_centered_now(center_tol=0.35)
        self._record_pose_history(cur, min_diff_us=10, box_visible=seen_at_start, source="safe_move_start")

        with self.lock:
            enforce = bool(self.limits.get("enforce", True))
            ax_lims = dict(self.limits.get("axis_limits") or {})
        safe_dst: List[Optional[int]] = [None] * 6
        for ax in range(6):
            if ax < len(dst_pwm) and dst_pwm[ax] is not None:
                val = int(dst_pwm[ax])
                if enforce and str(ax) in ax_lims:
                    val = max(int(ax_lims[str(ax)][0]), min(int(ax_lims[str(ax)][1]), val))
                safe_dst[ax] = val

        # 小米 9 (240g) 惯量安全限速：换面速度上限压到 0.85，杜绝甩手机引发框剧烈波动
        mi9_spd = min(float(speed), 0.85)
        yaw_diff = abs(((safe_dst[0] or 1500) - (cur[0] or 1500)) / US_PER_DEG) if (safe_dst[0] is not None and cur[0] is not None) else 0.0

        def _guarded_move(target_p: List[Optional[int]], axes_list: List[int], label_prefix: str, n_segs: int = 1) -> bool:
            if (not vision_guard) or n_segs <= 1:
                return self._interp_axes_to_pwm(host, udp_port, cur, target_p, axes_list, 6.5, mi9_spd, stop_ev, record_history=True, mi9_inertia=True)
            seg_start = list(cur)
            had_box = bool(seen_at_start)
            lost_segs = 0
            for k in range(1, n_segs + 1):
                if stop_ev.is_set():
                    return False
                frac = k / float(n_segs)
                sub_dst = list(cur)
                for ax in axes_list:
                    if seg_start[ax] is not None and target_p[ax] is not None:
                        sub_dst[ax] = int(round(seg_start[ax] + (target_p[ax] - seg_start[ax]) * frac))
                if progress_cb:
                    progress_cb(f"{label_prefix} ({k}/{n_segs} · 小米9惯量柔顺段)…")
                if not self._interp_axes_to_pwm(host, udp_port, cur, sub_dst, axes_list, 6.0, mi9_spd, stop_ev, record_history=True, mi9_inertia=True):
                    return False
                # 每段留 0.30s 给小米 9 惯量消振 + 视觉帧更新，防止带惯性冲出视野
                if stop_ev.wait(0.30):
                    return False
                _, _, _, vis_now = self._is_vision_box_centered_now(center_tol=0.35)
                if vis_now:
                    had_box = True
                    lost_segs = 0
                    self._record_pose_history(cur, min_diff_us=14, box_visible=True, source="arc_ok")
                elif had_box:
                    lost_segs += 1
                    # 再复核 0.45s，确认真丢框（而非单帧模糊）→ 立刻停止往前冲，沿历史轨迹回溯！
                    if stop_ev.wait(0.45):
                        return False
                    _, _, _, vis_recheck = self._is_vision_box_centered_now(center_tol=0.35)
                    if vis_recheck:
                        lost_segs = 0
                        self._record_pose_history(cur, min_diff_us=14, box_visible=True, source="arc_recheck")
                    else:
                        if progress_cb:
                            progress_cb("⚠️ 换面中途丢框！立即停止前冲，待小米9稳停后沿历史轨迹回溯找回…")
                        if stop_ev.wait(0.50):
                            return False
                        rec = self._recover_box_along_history(host, udp_port, stop_ev, progress_cb=progress_cb, reenable_tracking=False)
                        if stop_ev.is_set():
                            return False
                        cur_back = self._query_esp_real_pwm(host, udp_port, sync=True)
                        if cur_back:
                            for idx_i in range(6):
                                if cur_back[idx_i] is not None:
                                    cur[idx_i] = cur_back[idx_i]
                        # 找回框后不再盲目强行冲到失明终点，而是留在可见安全侧面交由视觉伺服平稳微调居中！
                        if rec.get("recovered"):
                            return True
                        if lost_segs >= 2:
                            return True
            return True

        # 1) 若水平转幅 > 12° 且设置了避障抬升，先柔和微抬 1 号大臂避开桌面/物体
        if lift_deg >= 2.0 and yaw_diff > 12.0 and cur[1] is not None:
            lift_target = int(round(cur[1] + lift_deg * US_PER_DEG))
            if enforce and "1" in ax_lims:
                lift_target = min(int(ax_lims["1"][1]), lift_target)
            if lift_target > cur[1] + 15:
                if progress_cb:
                    progress_cb("① 防撞微抬大臂（小米9惯量柔顺起步）…")
                mid_lift = list(cur)
                mid_lift[1] = lift_target
                if not self._interp_axes_to_pwm(host, udp_port, cur, mid_lift, [1], 6.0, mi9_spd, stop_ev, record_history=True, mi9_inertia=True):
                    return False

        # 2) 先平滑转底座到达目标方位（绕过物体外侧），开启 vision_guard 时分 3 段守卫防前冲
        if yaw_diff > 10.0 and safe_dst[0] is not None:
            if reverse_order:
                mid_retract = list(cur)
                if safe_dst[1] is not None and safe_dst[1] > (cur[1] or 1500):
                    mid_retract[1] = safe_dst[1]
                if safe_dst[2] is not None:
                    mid_retract[2] = int(round(0.5 * ((cur[2] or 1500) + safe_dst[2])))
                if progress_cb:
                    progress_cb("② 安全撤离侧面并转回正面方位…")
                if not self._interp_axes_to_pwm(host, udp_port, cur, mid_retract, [1, 2], 6.5, mi9_spd, stop_ev, record_history=True, mi9_inertia=True):
                    return False
            mid_yaw = list(cur)
            mid_yaw[0] = safe_dst[0]
            yaw_segs = max(2, min(4, int(math.ceil(yaw_diff / 10.0)))) if (vision_guard and not reverse_order) else 1
            if not _guarded_move(mid_yaw, [0], "② 底座圆弧绕行至侧面方位", n_segs=yaw_segs):
                return False

        # 3) 五轴同步平稳落位（视觉守卫模式分 3 段推进，避免一头冲丢框）
        rem_max = max(
            (abs(((safe_dst[i] or 1500) - (cur[i] or 1500)) / US_PER_DEG)
             for i in range(5) if safe_dst[i] is not None and cur[i] is not None),
            default=0.0,
        )
        final_segs = max(2, min(4, int(math.ceil(rem_max / 12.0)))) if (vision_guard and not reverse_order and rem_max > 14.0) else 1
        ok_fin = _guarded_move(safe_dst, [0, 1, 2, 3, 4], "③ 五轴同步平稳落位", n_segs=final_segs)
        if ok_fin and not stop_ev.is_set():
            # 关键：换面到位后强制停稳 0.65s 让 173g 小米 9 惯性摆动完全衰减，再开启视觉追踪，根治来回旋转振荡！
            if progress_cb:
                progress_cb("⏳ 小米9 (173g) 惯性阻尼稳停中 (0.65s)，防止视觉追逐余摆…")
            if stop_ev.wait(0.65):
                return False
        return ok_fin

    @staticmethod
    def _open_browser_h264_writer(out_mp4: Path, fps: float, size: tuple[int, int]) -> tuple[Any, str, Optional[Path]]:
        """
        使用纯 ASCII 临时路径调用 Windows MSMF 硬件 H.264 (avc1) 编码器，
        彻底解决 OpenCV CAP_MSMF 遇到中文目录名（双机通信机械臂）打开失败并误退回浏览器无法播放的 FMP4/mp4v 的问题！
        返回 (writer, encoder_name, tmp_ascii_path)；释放 writer 后将 tmp_ascii_path 移至 out_mp4。
        """
        import tempfile
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        if cv2 is None:
            raise RuntimeError("本机未安装 OpenCV，无法导出视频流")
        w = max(16, int(size[0]) - (int(size[0]) % 2))
        h = max(16, int(size[1]) - (int(size[1]) % 2))
        tmp_ascii = Path(tempfile.gettempdir()) / f"sc_h264_{uuid.uuid4().hex[:10]}.mp4"
        if hasattr(cv2, "CAP_MSMF"):
            wr = cv2.VideoWriter(str(tmp_ascii), cv2.CAP_MSMF, cv2.VideoWriter_fourcc(*"avc1"), float(fps), (w, h))
            if wr.isOpened():
                return wr, "msmf_h264", tmp_ascii
            wr.release()
            try:
                tmp_ascii.unlink(missing_ok=True)
            except Exception:
                pass
        wr2 = cv2.VideoWriter(str(tmp_ascii), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (w, h))
        if wr2.isOpened():
            return wr2, "opencv_mp4v", tmp_ascii
        wr2.release()
        raise RuntimeError("无法初始化 H.264 / MP4 视频编码器")

    def _start_live_stream_recorder(self, out_mp4: Path, fps: float = 12.0,
                                    on_tick: Optional[Any] = None) -> Dict[str, Any]:
        """后台持续抓取实时画面并按真实 1x 帧率编码为浏览器原生可播放的 H.264 MP4 视频流（纯 ASCII 临时文件写完原子落盘）。"""
        stop_ev = threading.Event()
        rec_state: Dict[str, Any] = {
            "stop_ev": stop_ev,
            "thread": None,
            "path": out_mp4,
            "fps": fps,
            "frames": 0,
            "duration_s": 0.0,
            "encoder": None,
            "error": None,
            "ok": False,
        }
        try:
            if not self.live_status().get("running"):
                self.start_live(fps_cap=max(15.0, fps))
        except Exception:
            pass

        def _rec_loop() -> None:
            writer = None
            tmp_ascii: Optional[Path] = None
            target_wh: Optional[tuple[int, int]] = None
            last_img = None
            t0 = time.monotonic()
            interval = 1.0 / max(4.0, float(fps))
            try:
                while not stop_ev.is_set():
                    loop_t0 = time.monotonic()
                    try:
                        img, _ = self._grab_upright_frame()
                        if img is not None:
                            last_img = img
                    except Exception:
                        pass
                    if last_img is not None:
                        if writer is None:
                            ih, iw = last_img.shape[:2]
                            ew = max(16, iw - (iw % 2))
                            eh = max(16, ih - (ih % 2))
                            target_wh = (ew, eh)
                            writer, enc_name, tmp_ascii = self._open_browser_h264_writer(out_mp4, fps, target_wh)
                            rec_state["encoder"] = enc_name
                        fr = last_img
                        if target_wh and (fr.shape[1], fr.shape[0]) != target_wh:
                            fr = cv2.resize(fr, target_wh)
                        writer.write(fr)
                        rec_state["frames"] += 1
                        rec_state["duration_s"] = round(time.monotonic() - t0, 1)
                        if on_tick is not None:
                            try:
                                on_tick(rec_state["frames"], rec_state["duration_s"])
                            except Exception:
                                pass
                    rem = interval - (time.monotonic() - loop_t0)
                    if rem > 0.005:
                        stop_ev.wait(rem)
            except Exception as exc:
                rec_state["error"] = str(exc)
            finally:
                if writer is not None:
                    try:
                        writer.release()
                    except Exception:
                        pass
                if tmp_ascii is not None and tmp_ascii.is_file():
                    try:
                        if tmp_ascii.stat().st_size > 1500 and rec_state["frames"] >= 5:
                            out_mp4.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(tmp_ascii), str(out_mp4))
                        else:
                            tmp_ascii.unlink(missing_ok=True)
                    except Exception as mv_exc:
                        rec_state["error"] = str(mv_exc)
                rec_state["duration_s"] = round(max(rec_state["duration_s"], time.monotonic() - t0), 1)
                rec_state["ok"] = bool(out_mp4.exists() and out_mp4.stat().st_size > 1500 and rec_state["frames"] >= 5)

        th = threading.Thread(target=_rec_loop, daemon=True)
        rec_state["thread"] = th
        th.start()
        return rec_state

    @staticmethod
    def _stop_live_stream_recorder(rec_state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not rec_state:
            return {"ok": False, "frames": 0, "duration_s": 0.0}
        rec_state["stop_ev"].set()
        th = rec_state.get("thread")
        if th is not None and th.is_alive():
            th.join(timeout=4.0)
        p: Path = rec_state["path"]
        return {
            "ok": bool(rec_state.get("ok")),
            "path": p,
            "bytes": p.stat().st_size if p.exists() else 0,
            "frames": int(rec_state.get("frames", 0)),
            "duration_s": float(rec_state.get("duration_s", 0.0)),
            "encoder": rec_state.get("encoder"),
            "error": rec_state.get("error"),
        }

    def _is_vision_box_centered_now(self, center_tol: float = 0.085) -> tuple[bool, Optional[float], Optional[float], bool]:
        """检查当前视觉帧是否识别到盒子且已位于画面正中央。返回 (centered, dx, dy, visible)。"""
        vis = self.fetch_live_vision()
        if not vis.get("ok") or not isinstance(vis.get("data"), dict):
            return False, None, None, False
        d = vis["data"]
        age_ms = d.get("result_age_ms")
        if age_ms is not None and float(age_ms) > 3000.0:
            return False, None, None, False
        visible = bool(d.get("visible"))
        dx = d.get("dx")
        dy = d.get("dy")
        if (not visible) or dx is None or dy is None:
            return False, None, None, False
        fdx, fdy = float(dx), float(dy)
        centered = (abs(fdx) <= center_tol) and (abs(fdy) <= center_tol)
        return centered, fdx, fdy, True

    def _record_pose_history(self, pwm: Optional[Sequence[Optional[int]]], min_diff_us: int = 18,
                             box_visible: bool = False, source: str = "move") -> None:
        """记录机械臂真实到达的历史路径点（最多保留最近 60 个节点），标记 box_visible 并保存最近可见锚点。"""
        if not pwm or len(pwm) < 5 or all(v is None for v in pwm[:4]):
            return
        snap: List[Optional[int]] = [int(pwm[i]) if (i < len(pwm) and pwm[i] is not None) else None for i in range(6)]
        with self.lock:
            if box_visible:
                self._last_visible_pwm = list(snap)
            if self._pose_history:
                prev_entry = self._pose_history[-1]
                prev = prev_entry["pwm"] if isinstance(prev_entry, dict) else prev_entry
                max_d = max(
                    abs(snap[i] - prev[i])
                    for i in range(5)
                    if snap[i] is not None and prev[i] is not None
                ) if any(snap[i] is not None and prev[i] is not None for i in range(5)) else 999
                if max_d < min_diff_us:
                    if box_visible and isinstance(prev_entry, dict):
                        prev_entry["box_visible"] = True
                    return
            self._pose_history.append({
                "pwm": snap,
                "box_visible": bool(box_visible),
                "source": source,
                "ts": time.monotonic(),
            })
            if len(self._pose_history) > 60:
                self._pose_history = self._pose_history[-60:]

    def _record_interp_breadcrumbs(self, start_p: List[Optional[int]], end_p: List[Optional[int]], n_pts: int = 4) -> None:
        """兼容保留接口：仅记录起点真实位置，避免提前写入未到达的盲点终点污染历史回溯栈。"""
        self._record_pose_history(start_p, min_diff_us=12, box_visible=False, source="crumb_start")

    def _move_to_history_pose(self, host: str, udp_port: int, target_pwm: List[Optional[int]],
                              stop_ev: threading.Event, speed: float = 0.48) -> bool:
        """以小米 9 惯量适配的五阶最小加加速度慢速轨迹沿原路移动到指定历史位姿节点（不污染历史栈）。"""
        cur = self._query_esp_real_pwm(host, udp_port, sync=True)
        if not cur or all(v is None for v in cur[:4]):
            return False
        return self._interp_axes_to_pwm(
            host, udp_port, cur, target_pwm, [0, 1, 2, 3, 4],
            step_deg_max=5.0, speed=max(0.38, min(0.65, float(speed))),
            stop_ev=stop_ev, record_history=False, mi9_inertia=True,
        )

    def _recover_box_along_history(self, host: str, udp_port: int, stop_ev: threading.Event,
                                   progress_cb: Optional[Any] = None,
                                   reenable_tracking: bool = True) -> Dict[str, Any]:
        """
        找不到识别框时的两阶段沿原路回溯找回策略（防呆停 + 防前冲 + 兼顾小米 9 173g 惯性消振）：
        1) 立即停掉盲目推力，先慢慢沿真实历史轨迹退回 1 个历史步骤，等 0.60s 惯性稳停后检查识别框；
        2) 若仍然找不到框，继续沿历史轨迹再往前逐个退最多 4 个步骤；
        3) 若退满 1+4 步仍未见框且存在“最后一次明确看到框的位姿 _last_visible_pwm”，直接平滑退回该安全可见锚点；
        4) 若仍未见框，用柔和后收动作拉大视野。每退一步都检查——一旦重现识别框立即停退并平稳恢复追踪！
        """
        self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)
        steps_done = 0
        max_total_steps = 5

        for idx in range(1, max_total_steps + 1):
            if stop_ev.is_set() or self.user_tracking_locked_off:
                return {"recovered": False, "steps": steps_done}

            hist_target: Optional[List[Optional[int]]] = None
            with self.lock:
                if len(self._pose_history) >= 2:
                    self._pose_history.pop()
                    top_item = self._pose_history[-1]
                    hist_target = list(top_item["pwm"] if isinstance(top_item, dict) else top_item)
                elif len(self._pose_history) == 1:
                    top_item = self._pose_history.pop()
                    hist_target = list(top_item["pwm"] if isinstance(top_item, dict) else top_item)

            if hist_target is not None:
                phase_txt = (
                    "🔙 丢框防前冲：先沿历史轨迹缓慢退回上 1 步…"
                    if idx == 1
                    else f"🔙 仍未见框，继续沿历史轨迹往前退第 {idx - 1}/4 步…"
                )
                if progress_cb:
                    progress_cb(phase_txt)
                ok_mv = self._move_to_history_pose(host, udp_port, hist_target, stop_ev, speed=0.46)
            else:
                phase_txt = f"🔙 历史栈已空，柔和后收大臂拉大视野 ({idx}/{max_total_steps})…"
                ok_mv = self._step_back_recover_box(host, udp_port, stop_ev, idx, max_total_steps, progress_cb=lambda _m: progress_cb(phase_txt) if progress_cb else None)

            if stop_ev.is_set() or self.user_tracking_locked_off:
                return {"recovered": False, "steps": steps_done}
            if ok_mv:
                steps_done += 1

            # 退后停稳 0.60s 让小米 9 停止晃动后再检 3 帧，一旦出框立即停退！
            if stop_ev.wait(0.60):
                return {"recovered": False, "steps": steps_done}
            for _ in range(3):
                _, _, _, vis_now = self._is_vision_box_centered_now(center_tol=0.20)
                if vis_now:
                    if reenable_tracking and (not self.user_tracking_locked_off):
                        self.set_tracking_enabled(True, host=host, udp_port=udp_port, log=False)
                    if progress_cb:
                        progress_cb(f"✅ 沿历史轨迹回溯 {steps_done} 步重新找回识别框！平稳恢复寻路居中…")
                    self.add_log("esp", True, f"丢框沿历史轨迹回溯 {steps_done} 步找回识别框")
                    return {"recovered": True, "steps": steps_done}
                if stop_ev.wait(0.16):
                    return {"recovered": False, "steps": steps_done}

        # 兜底：退满 1+4 步仍无框时，回到最后一次明确看到框的 _last_visible_pwm
        with self.lock:
            anchor_vis = list(self._last_visible_pwm) if self._last_visible_pwm else None
        if anchor_vis and (not stop_ev.is_set()) and (not self.user_tracking_locked_off):
            if progress_cb:
                progress_cb("🔙 回退 1+4 步仍未见框，正在平滑退回「末次可见框历史锚点」…")
            ok_anc = self._move_to_history_pose(host, udp_port, anchor_vis, stop_ev, speed=0.45)
            if ok_anc:
                steps_done += 1
            if not stop_ev.wait(0.65):
                _, _, _, vis_anc = self._is_vision_box_centered_now(center_tol=0.22)
                if vis_anc:
                    if reenable_tracking and (not self.user_tracking_locked_off):
                        self.set_tracking_enabled(True, host=host, udp_port=udp_port, log=False)
                    if progress_cb:
                        progress_cb("✅ 已退回末次可见锚点并重获识别框！重新平稳寻路…")
                    self.add_log("esp", True, "丢框退回末次可见历史锚点成功找回识别框")
                    return {"recovered": True, "steps": steps_done}

        if reenable_tracking and (not self.user_tracking_locked_off):
            self.set_tracking_enabled(True, host=host, udp_port=udp_port, log=False)
        return {"recovered": False, "steps": steps_done}

    def _step_back_recover_box(self, host: str, udp_port: int, stop_ev: threading.Event,
                               step_idx: int, max_steps: int,
                               progress_cb: Optional[Any] = None) -> bool:
        """拍摄/追踪中识别框突然消失时的自动微退找回策略：1号大臂微收 +4.5°、2号小臂 -2.5°、3号腕部 -2.0° 柔和退后拉大视野。"""
        if stop_ev.is_set():
            return False
        cur = self._query_esp_real_pwm(host, udp_port, sync=True)
        if not cur or all(v is None for v in cur[:4]):
            return False
        with self.lock:
            enforce = bool(self.limits.get("enforce", True))
            ax_lims = dict(self.limits.get("axis_limits") or {})
        # 1号 PWM↑ 为后收退后，2号 PWM↓ 为抬高保持机位水平，3号 PWM↓ 轻微俯仰补偿保持镜头对准盒子
        back_deltas = {1: 4.5, 2: -2.5, 3: -2.0}
        dst: List[Optional[int]] = list(cur)
        moved_any = False
        for ax, deg in back_deltas.items():
            if cur[ax] is None:
                continue
            tgt = int(round(cur[ax] + deg * US_PER_DEG))
            if enforce and str(ax) in ax_lims:
                lo, hi = int(ax_lims[str(ax)][0]), int(ax_lims[str(ax)][1])
                tgt = max(lo, min(hi, tgt))
            else:
                tgt = max(550, min(2450, tgt))
            if abs(tgt - cur[ax]) >= 6:
                dst[ax] = tgt
                moved_any = True
        if not moved_any:
            return False
        if progress_cb:
            progress_cb(f"🔙 识别框消失，机械臂自动缓慢微退找回目标 ({step_idx}/{max_steps})…")
        self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)
        ok = self._interp_axes_to_pwm(host, udp_port, cur, dst, [1, 2, 3], 6.0, 0.75, stop_ev)
        if not ok or stop_ev.is_set():
            return False
        self.set_tracking_enabled(True, host=host, udp_port=udp_port, log=False)
        # 留 0.45s 给画面稳定并让识别模型重新出框
        stop_ev.wait(0.45)
        return True

    def stop_gentle_home(self) -> None:
        self._home_stop_event.set()
        with self.lock:
            self.home_job["running"] = False

    def gentle_home(self, host: str, udp_port: int, total_ms: int = 4200) -> Dict[str, Any]:
        """挂载手机专用平缓两段 S 曲线归零：消除回零猛冲与手机惯性晃动（随时可被急停中断）。"""
        self._clear_roi_on_motion("gentle_home")
        self.stop_face_switch()
        self.stop_pose_goto()
        self._home_stop_event.clear()

        # 实测安全归零位姿（1号 +81° 为后收直立，非前伸）
        home_deg = [0.0, 81.0, -0.7, -81.0, 0.0, 0.0]
        home_pwm: List[Optional[int]] = [int(round(1500.0 + d * US_PER_DEG)) for d in home_deg]
        with self.lock:
            enforce = bool(self.limits.get("enforce", True))
            ax_lims = dict(self.limits.get("axis_limits") or {})
            if enforce:
                for ax in range(6):
                    if str(ax) in ax_lims and home_pwm[ax] is not None:
                        lo, hi = int(ax_lims[str(ax)][0]), int(ax_lims[str(ax)][1])
                        home_pwm[ax] = max(lo, min(hi, int(home_pwm[ax])))
            self.home_job = {"running": True, "message": "正在执行挂手机平缓归零（两段柔顺慢速 S 曲线）…"}

        def _smooth_stage(cur_p: List[Optional[int]], dst_p: List[Optional[int]], axes: List[int], stage_ms: int) -> bool:
            """余弦 S 曲线平滑分段驱动（每步 140ms、2.3x 重叠插补），起止零加速度冲击，手机丝滑无甩动！"""
            diffs: Dict[int, float] = {}
            for ax in axes:
                if cur_p[ax] is not None and dst_p[ax] is not None:
                    d_deg = (float(dst_p[ax]) - float(cur_p[ax])) / US_PER_DEG
                    if abs(d_deg) >= 0.4:
                        diffs[ax] = d_deg
            if not diffs:
                return True
            max_deg = max(abs(v) for v in diffs.values())
            # 限制最大角速度 <= 24°/s，挂载大手机框时极度平缓
            dur_ms = max(stage_ms, min(4200, int(round(max_deg * 44.0 + 750.0))))
            n_steps = max(8, min(24, int(round(dur_ms / 145.0))))
            dt_ms = dur_ms / n_steps
            blend_ms = min(850, int(round(dt_ms * 2.3)))
            start_p = list(cur_p)
            for s_idx in range(1, n_steps + 1):
                if self._home_stop_event.is_set():
                    _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                    return False
                # 余弦 S 曲线：起速为 0、中段匀速柔和、末段减速为 0
                u = 0.5 * (1.0 - math.cos(math.pi * s_idx / n_steps))
                pose_pwm: List[Optional[int]] = [None] * 6
                for ax, total_d in diffs.items():
                    tgt = int(round((start_p[ax] or 1500) + total_d * u * US_PER_DEG))
                    pose_pwm[ax] = tgt
                    cur_p[ax] = tgt
                step_t = blend_ms if s_idx < n_steps else max(280, int(round(dt_ms * 1.6)))
                rep = _send_udp_json(host, udp_port, {"msg_type": "move_pose", "pwm": pose_pwm, "time_ms": step_t}, wait_reply_s=0.05).get("reply")
                if isinstance(rep, dict) and rep.get("reason") == "unknown_msg_type":
                    # 兼容旧版 ESP32 固件：零等待齐发单轴增量
                    prev_u = 0.5 * (1.0 - math.cos(math.pi * (s_idx - 1) / n_steps))
                    du = u - prev_u
                    for ax, total_d in diffs.items():
                        with self.lock:
                            seq = self.esp_servo_seq
                            self.esp_servo_seq += 1
                        _send_udp_json(host, udp_port, {
                            "msg_type": "servo_axis", "seq": seq, "axis": ax,
                            "delta_deg": round(total_d * du, 3), "time_ms": step_t, "state": "TRACKING",
                        }, wait_reply_s=0.0)
                with self.lock:
                    for ax in diffs:
                        if cur_p[ax] is not None:
                            self.last_real_pwm[ax] = int(cur_p[ax])
                if self._home_stop_event.wait(dt_ms / 1000.0):
                    _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
                    return False
            self._home_stop_event.wait(0.22)
            return True

        def _home_worker() -> None:
            try:
                self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)
                cur = self._query_esp_real_pwm(host, udp_port, sync=True)
                if not cur or all(v is None for v in cur[:4]):
                    # 若回读失败则安全回退到 ESP32 慢速 4000ms 归零指令
                    _send_udp_json(host, udp_port, {"msg_type": "move_to_viewpoint", "viewpoint": "home", "time_ms": max(3800, total_ms)}, wait_reply_s=0.5)
                    return
                # 第 1 段：极其平缓地先收大臂 (1号) 和腕部 (3号) 离开桌面，不撞物体也不甩手机
                s1_ms = max(1800, int(total_ms * 0.52))
                if not _smooth_stage(cur, home_pwm, [1, 3], s1_ms):
                    return
                # 第 2 段：极其平缓地回正底座 (0号)、小臂 (2号) 和滚转 (4号)
                s2_ms = max(1600, int(total_ms * 0.48))
                if not _smooth_stage(cur, home_pwm, [0, 2, 4], s2_ms):
                    return
                self._query_esp_real_pwm(host, udp_port, sync=True)
                self.add_log("esp", True, "✅ 挂手机平缓 S 曲线归零完成（无猛冲）")
            except Exception as exc:
                self.add_log("esp", False, f"平缓归零异常: {exc}")
            finally:
                with self.lock:
                    self.home_job = {"running": False, "message": "已完成平缓归零"}

        threading.Thread(target=_home_worker, daemon=True).start()
        return {"ok": True, "mode": "gentle_scurve_home", "message": "正在执行挂手机防猛冲平缓归零（约 4~5 秒，两段 S 曲线）…"}

    def _wait_for_box_centered(self, host: str, udp_port: int, stop_ev: threading.Event,
                               stage_label: str = "侧面", max_wait_s: float = 14.0,
                               center_tol: float = 0.16, stable_needed: int = 3,
                               min_wait_s: float = 0.45,
                               enable_backoff: bool = True, max_backoff_steps: int = 5,
                               progress_cb: Optional[Any] = None) -> Dict[str, Any]:
        """开启视觉追踪，持续追踪识别到的盒子直到位于视觉正中央；若识别框消失持续 1.2s 则自动缓慢微退直到重新出框！"""
        self.set_tracking_enabled(True, host=host, udp_port=udp_port, log=False)
        t0 = time.monotonic()
        streak = 0
        lost_since: Optional[float] = None
        recover_rounds = 0
        last_dx: Optional[float] = None
        last_dy: Optional[float] = None
        ever_visible = False
        last_crumb_t = 0.0

        while not stop_ev.is_set():
            elapsed = time.monotonic() - t0
            centered, dx, dy, visible = self._is_vision_box_centered_now(center_tol=center_tol)
            if visible:
                ever_visible = True
                lost_since = None
                last_dx, last_dy = dx, dy
                # 每 0.9s 记录一次“仍看见框”的真实机械臂位姿到历史路径栈
                if time.monotonic() - last_crumb_t >= 0.9:
                    last_crumb_t = time.monotonic()
                    self._record_pose_history(self.last_real_pwm, min_diff_us=18)
                with self.lock:
                    self.face_switch_job["center_dx"] = round(dx, 3) if dx is not None else None
                    self.face_switch_job["center_dy"] = round(dy, 3) if dy is not None else None
                if centered and elapsed >= min_wait_s:
                    streak += 1
                else:
                    streak = 0
                if progress_cb:
                    progress_cb(
                        f"🎯 {stage_label}视觉持续追踪盒子至正中央… "
                        f"Δx={dx*100:+.1f}% Δy={dy*100:+.1f}% (居中稳帧 {streak}/{stable_needed})"
                    )
                if streak >= stable_needed:
                    return {
                        "centered": True,
                        "visible": True,
                        "dx": last_dx,
                        "dy": last_dy,
                        "backoff_steps": recover_rounds,
                        "elapsed_s": round(elapsed, 2),
                    }
            else:
                streak = 0
                now_m = time.monotonic()
                if lost_since is None:
                    lost_since = now_m
                lost_dur = now_m - lost_since
                if enable_backoff and lost_dur >= 1.1 and recover_rounds < 2:
                    recover_rounds += 1
                    rec_r = self._recover_box_along_history(host, udp_port, stop_ev, progress_cb=progress_cb)
                    lost_since = time.monotonic()
                    if rec_r.get("recovered"):
                        # 找回框后重置静置计时并延长寻找时间，让机械臂平滑重新调整路径居中！
                        max_wait_s = min(35.0, max_wait_s + 8.0)
                        continue
                if progress_cb:
                    progress_cb(f"🔎 {stage_label}搜索识别框中… ({elapsed:.1f}s/{max_wait_s:.0f}s · 历史回退第{recover_rounds}轮)")

            if elapsed >= max_wait_s:
                break
            if stop_ev.wait(0.18):
                break

        return {
            "centered": False,
            "visible": ever_visible,
            "dx": last_dx,
            "dy": last_dy,
            "backoff_steps": recover_rounds,
            "elapsed_s": round(time.monotonic() - t0, 2),
        }

    def stop_face_switch(self) -> Dict[str, Any]:
        self._face_stop_event.set()
        self._front_side_stop_event.set()
        with self.lock:
            if self.face_switch_job.get("running"):
                self.face_switch_job["running"] = False
                self.face_switch_job["aligning"] = False
                self.face_switch_job["message"] = "已手动停止换面/居中追踪"
        return self.side_profile_state()

    def start_face_switch(self, target: str = "side", mode: Optional[str] = None,
                          side_dir: Optional[str] = None,
                          orbit_override: Optional[Dict[str, Any]] = None,
                          resume_tracking: Optional[bool] = None,
                          align_until_center: bool = True,
                          auto_side_when_centered: bool = False,
                          auto_record_if_front_centered: bool = False,
                          front_sec: float = 4.0,
                          side_sec: float = 4.0,
                          return_front_after: bool = False) -> Dict[str, Any]:
        """
        正侧面智能切换与居中追踪：
        1) 切换至侧面 (target='side')：
           - 若此前已点击正面且正面已居中、且开启 auto_record_if_front_centered，则立刻启动「录流→转侧面→侧面追踪居中→导出视频流加载到网页」；
           - 否则安全圆弧绕到侧面；运动完之后若视觉追踪原本处于开启状态（或 align_until_center=True），
             继续持续追踪识别到的盒子直到盒子处于视觉正中央，并保持视觉追踪状态不被误关！
        2) 点击正面 (target='front')：
           - 若开启 auto_side_when_centered=True，则自动进入全自动流水线：
             正面机位视觉追踪至正中央 → 识别准的瞬间自动启动记录和导出视频流 → 正面稳拍 →
             自动启动侧面机位拍摄动作 → 侧面继续追踪盒子至视觉正中央 → 停止并导出 H.264 MP4 加载到网页端！
           - 若关闭 auto_side_when_centered，则仅安全退回正面并居中对准。
        """
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        target = "front" if str(target).lower() == "front" else "side"

        # 合并前端最新精调参数
        with self.lock:
            prof = json.loads(json.dumps(self.side_profile))
            if mode in ("calibrated", "orbit"):
                prof["mode"] = mode
            if side_dir in ("right", "left"):
                prof["side_dir"] = side_dir
            if isinstance(orbit_override, dict):
                for k, v in orbit_override.items():
                    if k in prof["orbit"] and v is not None:
                        prof["orbit"][k] = float(v)
            self.side_profile = prof
            self._save_side_profile()
            was_front_centered = bool(self.face_switch_job.get("front_centered"))
            cur_face = str(self.face_switch_job.get("current_face") or "front")

        # 场景 A：先点「正面」且开启「正面居中后自动录片并切侧面」 -> 直接启动完整正→侧自动居中录导流水线
        if target == "front" and auto_side_when_centered:
            wf_res = self.start_front_side_workflow(
                task_id=f"auto_{time.strftime('%H%M%S')}",
                front_sec=front_sec,
                side_sec=side_sec,
                side_mode=prof["mode"],
                side_dir=prof["side_dir"],
                wait_front_center=True,
                move_to_front_first=(cur_face == "side"),
                return_front_after=return_front_after,
            )
            return {"ok": True, "auto_workflow": True, "workflow": wf_res.get("workflow"), **self.side_profile_state()}

        # 场景 B：先点过正面且正面已居中（允许合理构图误差 ±18%），再点「侧面识别」并启用自动录流 -> 直接启动录流+侧面拍摄
        if target == "side" and auto_record_if_front_centered and cur_face == "front":
            centered_now, _, _, _ = self._is_vision_box_centered_now(center_tol=0.18)
            if was_front_centered or centered_now:
                wf_res = self.start_front_side_workflow(
                    task_id=f"side_{time.strftime('%H%M%S')}",
                    front_sec=max(2.0, min(front_sec, 3.0)),
                    side_sec=side_sec,
                    side_mode=prof["mode"],
                    side_dir=prof["side_dir"],
                    wait_front_center=(not centered_now),
                    move_to_front_first=False,
                    return_front_after=return_front_after,
                )
                return {"ok": True, "auto_workflow": True, "workflow": wf_res.get("workflow"), **self.side_profile_state()}

        with self.lock:
            if self.face_switch_job.get("running") or self.front_side_job.get("running"):
                raise RuntimeError("正在换面或自动连拍中，请稍候或先点停止")
            self._face_stop_event.clear()
            self.face_switch_job["running"] = True
            self.face_switch_job["aligning"] = False
            self.face_switch_job["error"] = None
            self.face_switch_job["message"] = f"正在安全换面 → {'侧面' if target == 'side' else '正面'}…"
            front_anchor = list(self.face_switch_job["front_anchor_pwm"]) if self.face_switch_job.get("front_anchor_pwm") else None

        def _set_msg(txt: str) -> None:
            with self.lock:
                self.face_switch_job["message"] = txt

        def _worker() -> None:
            prev_tracking = bool(self.esp_tracking_enabled)
            try:
                self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)

                orb = prof["orbit"]
                speed = float(orb.get("speed", 1.0))
                lift_deg = float(orb.get("lift_deg", 10.0))
                auto_align_s = float(orb.get("auto_align_s", 1.8))
                use_calibrated = (
                    prof["mode"] == "calibrated"
                    and (
                        (target == "side" and isinstance(prof.get("calibrated_side_pwm"), list))
                        or (target == "front" and isinstance(prof.get("calibrated_front_pwm"), list))
                    )
                )

                if use_calibrated:
                    dst_pwm = prof["calibrated_side_pwm"] if target == "side" else prof["calibrated_front_pwm"]
                    if target == "side" and not front_anchor:
                        cur_start = self._query_esp_real_pwm(host, udp_port, sync=True)
                        if cur_start:
                            with self.lock:
                                self.face_switch_job["front_anchor_pwm"] = list(cur_start)
                    ok = self._safe_move_to_pwm_pose(
                        host, udp_port, dst_pwm, lift_deg=lift_deg, speed=speed,
                        stop_ev=self._face_stop_event, reverse_order=(target == "front"),
                        vision_guard=(target == "side"),
                        progress_cb=_set_msg,
                    )
                    if not ok:
                        return
                elif target == "side":
                    cur_start = self._query_esp_real_pwm(host, udp_port, sync=True)
                    if not cur_start or all(v is None for v in cur_start[:5]):
                        raise RuntimeError("无法读取当前正面位置，请确认 ESP32 在线")
                    with self.lock:
                        self.face_switch_job["front_anchor_pwm"] = list(cur_start)
                    yaw_signed = -abs(float(orb["yaw_deg"])) if prof["side_dir"] == "right" else abs(float(orb["yaw_deg"]))
                    deltas = [
                        yaw_signed,
                        float(orb["shoulder_deg"]),
                        float(orb["elbow_deg"]),
                        float(orb["wrist_deg"]),
                        float(orb["roll_deg"]),
                        0.0,
                    ]
                    dst_pwm = [
                        (int(round(cur_start[i] + deltas[i] * US_PER_DEG)) if cur_start[i] is not None else None)
                        for i in range(6)
                    ]
                    ok = self._safe_move_to_pwm_pose(
                        host, udp_port, dst_pwm, lift_deg=lift_deg, speed=speed,
                        stop_ev=self._face_stop_event, reverse_order=False,
                        vision_guard=True,
                        progress_cb=_set_msg,
                    )
                    if not ok:
                        return
                else:
                    dst_front = front_anchor or prof.get("calibrated_front_pwm")
                    if isinstance(dst_front, list):
                        ok = self._safe_move_to_pwm_pose(
                            host, udp_port, dst_front, lift_deg=lift_deg, speed=speed,
                            stop_ev=self._face_stop_event, reverse_order=True,
                            progress_cb=_set_msg,
                        )
                        if not ok:
                            return
                    else:
                        _send_udp_json(host, udp_port, {"msg_type": "move_to_viewpoint", "viewpoint": "front", "time_ms": 1400}, wait_reply_s=0.5)
                        if self._face_stop_event.wait(1.7):
                            return

                if not self._face_stop_event.is_set():
                    # 运动完之后：如果原本开着视觉识别/跟随（或开启了自动居中），持续追踪识别到的盒子一直到视觉正中央！
                    final_track = prev_tracking if (resume_tracking is None) else bool(resume_tracking)
                    should_center = bool(final_track or (target == "side" and align_until_center and auto_align_s > 0.1))
                    center_res: Optional[Dict[str, Any]] = None
                    if should_center:
                        with self.lock:
                            self.face_switch_job["aligning"] = True
                        max_w = max(12.0, auto_align_s * 4.0) if final_track else max(6.0, auto_align_s * 2.5)
                        center_res = self._wait_for_box_centered(
                            host, udp_port, self._face_stop_event,
                            stage_label="侧面" if target == "side" else "正面",
                            max_wait_s=max_w,
                            center_tol=0.16 if target == "side" else 0.18,
                            stable_needed=3,
                            progress_cb=_set_msg,
                        )
                        with self.lock:
                            self.face_switch_job["aligning"] = False
                        if self._face_stop_event.is_set():
                            return
                        # 若原本开着视觉跟随，则保持持续追踪（不关掉）；若原本关闭跟随，居中完成后再恢复关闭
                        if not final_track:
                            self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)
                    else:
                        self.set_tracking_enabled(final_track, host=host, udp_port=udp_port, log=False)

                    self._query_esp_real_pwm(host, udp_port, sync=True)
                    is_centered = bool(center_res and center_res.get("centered"))
                    with self.lock:
                        self.face_switch_job["current_face"] = target
                        if target == "front":
                            self.face_switch_job["front_centered"] = is_centered
                        else:
                            self.face_switch_job["side_centered"] = is_centered
                        if target == "side":
                            if is_centered:
                                dx_s = f"{center_res['dx']*100:+.1f}%" if center_res and center_res.get("dx") is not None else "0%"
                                dy_s = f"{center_res['dy']*100:+.1f}%" if center_res and center_res.get("dy") is not None else "0%"
                                self.face_switch_job["message"] = (
                                    f"✅ 侧面已到达并追踪盒子至视觉正中央 (Δx={dx_s}, Δy={dy_s})"
                                    + (" · 持续视觉追踪中" if final_track else "")
                                )
                            elif should_center:
                                self.face_switch_job["message"] = (
                                    f"⚠️ 已到达{'右侧面' if prof['side_dir'] == 'right' else '左侧面'}，视觉追踪已达等待上限（"
                                    + ("继续保持视觉追踪中）" if final_track else "可点「设为侧面」或手动微调）")
                                )
                            else:
                                self.face_switch_job["message"] = f"✅ 已平稳转至{'右侧面' if prof['side_dir'] == 'right' else '左侧面'}视角"
                        else:
                            self.face_switch_job["message"] = (
                                "✅ 正面已追踪盒子至正中央（点「🔄 侧面识别」即可自动录拍侧面）"
                                if is_centered
                                else "✅ 已安全退回正面视角"
                            )
                    self.add_log("esp", True, f"正侧面换面完成 → {'侧面' if target == 'side' else '正面'} (centered={is_centered}, track={final_track})")
            except Exception as exc:
                with self.lock:
                    self.face_switch_job["error"] = str(exc)
                    self.face_switch_job["message"] = f"❌ 换面失败: {exc}"
                self.add_log("esp", False, f"换面失败: {exc}")
            finally:
                with self.lock:
                    self.face_switch_job["running"] = False
                    self.face_switch_job["aligning"] = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, **self.side_profile_state()}

    @staticmethod
    def _concat_mp4_files(clips: List[Path], out_mp4: Path) -> str:
        """拼接多段 MP4：优先使用 ffmpeg，无 ffmpeg 时优先 Windows MSMF H.264 (avc1) 保证浏览器直接可播。"""
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        ff = shutil.which("ffmpeg")
        if ff:
            lst = out_mp4.parent / "concat_list.txt"
            lst.write_text("\n".join(f"file '{c.resolve().as_posix()}'" for c in clips) + "\n", encoding="utf-8")
            cmd = [ff, "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out_mp4)]
            cp = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if cp.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 1000:
                return "ffmpeg_copy"
            cmd2 = [ff, "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(out_mp4)]
            cp2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=120)
            if cp2.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 1000:
                return "ffmpeg_reencode"

        if cv2 is None:
            raise RuntimeError("未找到 ffmpeg 且本机缺少 OpenCV，无法拼接导出视频")
        writer = None
        tmp_ascii: Optional[Path] = None
        target_size = None
        enc_name = "opencv_mp4v"
        try:
            for clip in clips:
                cap = cv2.VideoCapture(str(clip))
                fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
                if fps < 5.0 or fps > 120.0:
                    fps = 25.0
                while True:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    if writer is None:
                        h, w = frame.shape[:2]
                        ew, eh = max(16, w - (w % 2)), max(16, h - (h % 2))
                        target_size = (ew, eh)
                        writer, enc_name, tmp_ascii = WorkbenchState._open_browser_h264_writer(out_mp4, fps, target_size)
                    if target_size and (frame.shape[1], frame.shape[0]) != target_size:
                        frame = cv2.resize(frame, target_size)
                    writer.write(frame)
                cap.release()
        finally:
            if writer is not None:
                writer.release()
            if tmp_ascii is not None and tmp_ascii.is_file():
                if tmp_ascii.stat().st_size > 1000:
                    shutil.move(str(tmp_ascii), str(out_mp4))
                else:
                    tmp_ascii.unlink(missing_ok=True)
        if not out_mp4.exists() or out_mp4.stat().st_size < 1000:
            raise RuntimeError("OpenCV 导出拼接 MP4 失败")
        return enc_name

    def stop_front_side_workflow(self) -> Dict[str, Any]:
        self._front_side_stop_event.set()
        self._face_stop_event.set()
        with self.lock:
            self.front_side_job["running"] = False
            self.front_side_job["recording_active"] = False
            self.front_side_job["stage"] = "stopped"
            self.front_side_job["message"] = "已手动停止正侧面连拍流程"
        return dict(self.front_side_job)

    def start_front_side_workflow(self, task_id: str = "", front_sec: float = 4.0,
                                  side_sec: float = 4.0, side_mode: str = "orbit",
                                  yaw_deg: float = -26.0, cam_yaw_deg: float = 14.0,
                                  side_dir: Optional[str] = None,
                                  wait_front_center: bool = True,
                                  move_to_front_first: bool = False,
                                  return_front_after: bool = False) -> Dict[str, Any]:
        """
        全自动正→侧视觉居中连拍 + 自动视频流记录与 H.264 导出加载到网页端：
        ① 正面机位追踪盒子直到位于视觉正中央；
        ② 正面识别准的瞬间，立刻自动启动连续视频流记录（工作台实时 H.264 视频流 + MiniCam 原片双保险）；
        ③ 正面稳拍 front_sec 秒后，自动触发侧面机位安全圆弧拍摄动作；
        ④ 到达侧面机位后，继续开启视觉追踪识别到的盒子，一直追踪到盒子处于视觉正中央；
        ⑤ 侧面稳拍 side_sec 秒后，停止录制、自动导出 H.264 MP4 并加载到网页端播放器！
        """
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        task_id = task_id.strip() or f"fs_{time.strftime('%Y%m%d_%H%M%S')}"
        front_s = max(1.5, min(20.0, float(front_sec)))
        side_s = max(1.5, min(20.0, float(side_sec)))

        with self.lock:
            self.user_tracking_locked_off = False
            if self.front_side_job.get("running") or self.face_switch_job.get("running"):
                raise RuntimeError("正侧面自动连拍或换面任务正在运行")
            self._front_side_stop_event.clear()
            self._face_stop_event.clear()
            run_name = f"front_side_{time.strftime('%Y%m%d_%H%M%S')}"
            self.front_side_job = {
                "running": True,
                "stage": "front_align",
                "message": "① 正面机位准备中，启动视觉追踪使盒子居中…",
                "run_name": run_name,
                "recording_active": False,
                "recorded_sec": 0.0,
                "recorded_frames": 0,
                "front_centered": False,
                "side_centered": False,
                "front_clip": None,
                "side_clip": None,
                "stream_clip": None,
                "final_clip": None,
                "encoder": None,
                "completed_at": None,
                "error": None,
            }

        def _set_wf(stage: str, msg: str) -> None:
            with self.lock:
                self.front_side_job["stage"] = stage
                self.front_side_job["message"] = msg
                self.face_switch_job["message"] = msg

        def _wf() -> None:
            run_dir = RUNS_DIR / run_name
            run_dir.mkdir(parents=True, exist_ok=True)
            prev_tracking = bool(self.esp_tracking_enabled)
            stream_rec: Optional[Dict[str, Any]] = None
            minicam_started = False
            minicam_seg = f"f{time.strftime('%H%M%S')}"
            try:
                with self.lock:
                    prof = json.loads(json.dumps(self.side_profile))
                    if side_dir in ("right", "left"):
                        prof["side_dir"] = side_dir
                    if side_mode in ("calibrated", "orbit"):
                        prof["mode"] = side_mode
                    front_anchor = list(self.face_switch_job["front_anchor_pwm"]) if self.face_switch_job.get("front_anchor_pwm") else None
                orb = prof["orbit"]
                speed = float(orb.get("speed", 1.0))
                lift_deg = float(orb.get("lift_deg", 10.0))

                # 0) 如果当前在侧面且要求先回正面，先安全退回正面
                if move_to_front_first:
                    dst_front = front_anchor or prof.get("calibrated_front_pwm")
                    if isinstance(dst_front, list):
                        _set_wf("front_move", "⓪ 正在安全退回正面机位…")
                        self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)
                        if not self._safe_move_to_pwm_pose(
                            host, udp_port, dst_front, lift_deg=lift_deg, speed=speed,
                            stop_ev=self._front_side_stop_event, reverse_order=True,
                            progress_cb=lambda m: _set_wf("front_move", m),
                        ):
                            return

                # 1) 第一步：识别正面并进入合理构图容差（±18% 即视为对准，无需苛求零误差死抠），再稳满 5.0 秒即可果断转侧面！
                stable_req_s = max(5.0, float(front_s))
                if wait_front_center:
                    _set_wf("front_align", "① 第一步：正面识别与构图对准中（±18% 容差内即可锁定）…")
                    fc = self._wait_for_box_centered(
                        host, udp_port, self._front_side_stop_event,
                        stage_label="正面",
                        max_wait_s=14.0,
                        center_tol=0.18,
                        stable_needed=2,
                        progress_cb=lambda m: _set_wf("front_align", f"① {m}"),
                    )
                    if self._front_side_stop_event.is_set():
                        return
                    with self.lock:
                        self.front_side_job["front_centered"] = bool(fc.get("centered"))
                        self.face_switch_job["front_centered"] = bool(fc.get("centered"))
                        self.face_switch_job["current_face"] = "front"
                else:
                    with self.lock:
                        self.front_side_job["front_centered"] = True
                        self.face_switch_job["front_centered"] = True

                # 2) 正面识别准的瞬间 -> 立刻启动视频流录制，并进入「正面连续稳定 5 秒」硬门槛（满 5 秒后才允许开始移动！）
                stream_mp4 = run_dir / f"stream_{task_id}.mp4"

                def _on_rec_tick(nf: int, dur: float) -> None:
                    with self.lock:
                        self.front_side_job["recorded_frames"] = nf
                        self.front_side_job["recorded_sec"] = dur

                stream_rec = self._start_live_stream_recorder(stream_mp4, fps=12.0, on_tick=_on_rec_tick)
                with self.lock:
                    self.front_side_job["recording_active"] = True

                try:
                    max_rec_ms = int(min(60000, (stable_req_s + side_s + 28.0) * 1000))
                    _, _, r_st, d_st = self.client.start(task_id, minicam_seg, max_duration_ms=max_rec_ms)
                    minicam_started = bool(r_st.error is None and r_st.status == 200 and isinstance(d_st, dict) and d_st.get("accepted"))
                except Exception:
                    minicam_started = False

                # 正面稳定 5 秒计时器：仅在持续识别到正面/物体且偏离不大时累计，丢框 >=1.1s 自动清零并沿原路回退找回
                self.set_tracking_enabled(True, host=host, udp_port=udp_port, log=False)
                stable_acc = 0.0
                last_tick = time.monotonic()
                rf_lost_at: Optional[float] = None
                rf_back_cnt = 0
                wait_cap_t0 = time.monotonic()
                while not self._front_side_stop_event.is_set():
                    now_m = time.monotonic()
                    dt = now_m - last_tick
                    last_tick = now_m
                    centered_ok, dx_v, dy_v, vis_now = self._is_vision_box_centered_now(center_tol=0.22)
                    if vis_now and centered_ok:
                        rf_lost_at = None
                        stable_acc += dt
                        self._record_pose_history(self.last_real_pwm, min_diff_us=18, box_visible=True, source="front_stable")
                        _set_wf(
                            "front_stable",
                            f"② 正面识别稳定中：{min(stable_acc, stable_req_s):.1f}s / {stable_req_s:.1f}s"
                            f"（Δx={dx_v*100:+.1f}% Δy={dy_v*100:+.1f}% · 容差±22%，满 {stable_req_s:.0f} 秒自动转侧面）",
                        )
                        if stable_acc >= stable_req_s:
                            break
                    elif vis_now:
                        # 仍在画面内但偏移略大：暂停累计，等待视觉追踪拉回正中央
                        rf_lost_at = None
                        _set_wf(
                            "front_stable",
                            f"② 正面微调居中中 ({stable_acc:.1f}s / {stable_req_s:.1f}s · Δx={dx_v*100:+.1f}% Δy={dy_v*100:+.1f}%)…",
                        )
                    else:
                        if rf_lost_at is None:
                            rf_lost_at = now_m
                        elif (now_m - rf_lost_at) >= 1.1:
                            # 丢框超时 -> 重置稳定计时并沿原路历史步骤缓慢回退找回！
                            stable_acc = 0.0
                            if rf_back_cnt < 2:
                                rf_back_cnt += 1
                                self._recover_box_along_history(
                                    host, udp_port, self._front_side_stop_event,
                                    progress_cb=lambda m: _set_wf("front_stable", f"② {m}"),
                                )
                            rf_lost_at = time.monotonic()
                            last_tick = time.monotonic()
                    if (now_m - wait_cap_t0) >= max(28.0, stable_req_s + 22.0):
                        break
                    if self._front_side_stop_event.wait(0.18):
                        return

                # 正面稳定满 5 秒后，记录此刻精确五轴锚点，再正式开始向侧面移动！
                front_anchor = self._query_esp_real_pwm(host, udp_port, sync=True) or front_anchor
                if front_anchor:
                    with self.lock:
                        self.face_switch_job["front_anchor_pwm"] = list(front_anchor)
                    self._record_pose_history(front_anchor, min_diff_us=10)

                # 3) 正面已稳定满 5 秒 -> 正式启动侧面机位安全圆弧绕拍（带视觉守卫 + 小米9惯量柔顺段，丢框绝不盲目往前冲！）
                _set_wf("switch_side", f"③ 正面已稳定满 {stable_req_s:.0f} 秒！开始小米9惯量柔顺圆弧移动至侧面机位…")
                self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)
                if prof["mode"] == "calibrated" and isinstance(prof.get("calibrated_side_pwm"), list):
                    ok_s = self._safe_move_to_pwm_pose(
                        host, udp_port, prof["calibrated_side_pwm"], lift_deg=lift_deg, speed=speed,
                        stop_ev=self._front_side_stop_event, reverse_order=False,
                        vision_guard=True,
                        progress_cb=lambda m: _set_wf("switch_side", f"③ {m}"),
                    )
                    if not ok_s:
                        return
                else:
                    yaw_signed = -abs(float(orb["yaw_deg"])) if prof["side_dir"] == "right" else abs(float(orb["yaw_deg"]))
                    deltas = [yaw_signed, float(orb["shoulder_deg"]), float(orb["elbow_deg"]), float(orb["wrist_deg"]), float(orb["roll_deg"]), 0.0]
                    if front_anchor and any(v is not None for v in front_anchor[:5]):
                        dst_side = [(int(round(front_anchor[i] + deltas[i] * US_PER_DEG)) if front_anchor[i] is not None else None) for i in range(6)]
                        ok_s = self._safe_move_to_pwm_pose(
                            host, udp_port, dst_side, lift_deg=lift_deg, speed=speed,
                            stop_ev=self._front_side_stop_event, reverse_order=False,
                            vision_guard=True,
                            progress_cb=lambda m: _set_wf("switch_side", f"③ {m}"),
                        )
                        if not ok_s:
                            return
                if self._front_side_stop_event.is_set():
                    return

                # 4) 侧面机位运动完之后：继续开启视觉识别追踪盒子直到进入合理居中容差（±16% 即可稳拍停录，丢框自动历史回溯！）
                _set_wf("align_side", "④ 已到侧面机位，追踪盒子进入构图中心（±16% 容差即可定格停拍，丢框自动历史回溯）…")
                sc = self._wait_for_box_centered(
                    host, udp_port, self._front_side_stop_event,
                    stage_label="侧面",
                    max_wait_s=max(14.0, float(orb.get("auto_align_s", 1.8)) * 4.5),
                    center_tol=0.16,
                    stable_needed=3,
                    enable_backoff=True,
                    max_backoff_steps=5,
                    progress_cb=lambda m: _set_wf("align_side", f"④ {m}"),
                )
                if self._front_side_stop_event.is_set():
                    return
                with self.lock:
                    self.front_side_job["side_centered"] = bool(sc.get("centered"))
                    self.face_switch_job["side_centered"] = bool(sc.get("centered"))
                    self.face_switch_job["current_face"] = "side"

                # 5) 侧面已对准视觉正中央！稳拍 0.6s 定格清晰尾帧后立刻自动停止拍摄记录并导出！
                _set_wf("export", "⑤ 侧面已对准正中央，自动停止录制并导出视频流 & 复制到手机相册…")
                if self._front_side_stop_event.wait(0.6):
                    return
                rec_info = self._stop_live_stream_recorder(stream_rec)
                stream_rec = None
                with self.lock:
                    self.front_side_job["recording_active"] = False

                final_rel: Optional[str] = None
                final_abs: Optional[Path] = None
                stream_rel: Optional[str] = f"{run_name}/{stream_mp4.name}" if rec_info.get("ok") else None
                encoder_used = rec_info.get("encoder") or "stream_h264"

                if minicam_started:
                    try:
                        self.client.stop(task_id, minicam_seg)
                        time.sleep(0.35)
                        mc_mp4 = run_dir / f"minicam_{task_id}.mp4"
                        f_res = self.client.fetch_file(task_id, minicam_seg, mc_mp4, use_ffprobe=False)
                        if f_res.get("ok") and mc_mp4.exists() and mc_mp4.stat().st_size > 10000:
                            final_rel = f"{run_name}/{mc_mp4.name}"
                            final_abs = mc_mp4
                            encoder_used = "minicam_h264"
                    except Exception:
                        pass

                if final_rel is None:
                    if stream_rel is not None:
                        final_rel = stream_rel
                        final_abs = stream_mp4
                    else:
                        raise RuntimeError("未能捕获有效视频帧（请确认实时预览或 MiniCam 在线）")

                # 6) 自动双通道默认保存：同时保存到用户选定的本地默认文件夹 + 复制到手机相册 (/sdcard/DCIM/SmartCapture/)！
                local_res = self.save_video_to_local_dir(final_abs, tag=f"front_side_{task_id}") if (final_abs and final_abs.is_file()) else None
                album_res = self.sync_video_to_phone_album(final_abs) if (final_abs and final_abs.is_file()) else None

                # 7) 可选拍完自动退回正面；默认留在已居中的侧面继续保持视觉追踪（若之前开着追踪）
                if return_front_after:
                    ret_pwm = front_anchor or prof.get("calibrated_front_pwm")
                    if isinstance(ret_pwm, list):
                        self.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False)
                        self._safe_move_to_pwm_pose(
                            host, udp_port, ret_pwm, lift_deg=lift_deg, speed=speed,
                            stop_ev=self._front_side_stop_event, reverse_order=True,
                        )
                        with self.lock:
                            self.face_switch_job["current_face"] = "front"
                self.set_tracking_enabled(True if prev_tracking else False, host=host, udp_port=udp_port, log=False)

                done_ts = time.strftime("%H:%M:%S")
                (run_dir / "summary.json").write_text(json.dumps({
                    "ok": True,
                    "state": "FRONT_SIDE_DONE",
                    "task_id": task_id,
                    "segment_id": "front_to_side",
                    "encoder": encoder_used,
                    "final_clip": final_rel,
                    "stream_clip": stream_rel,
                    "local_save": local_res,
                    "phone_album": album_res,
                    "duration_s": rec_info.get("duration_s"),
                    "frames": rec_info.get("frames"),
                    "front_centered": self.front_side_job.get("front_centered"),
                    "side_centered": self.front_side_job.get("side_centered"),
                }, ensure_ascii=False, indent=2), encoding="utf-8")

                loc_tag = f" · 💾 已存本地({local_res['filename']})" if (local_res and local_res.get("ok")) else ""
                alb_tag = " · 📱 已存手机相册" if (album_res and album_res.get("ok")) else ""
                msg_ok = (
                    f"✅ 侧面已居中自动停拍！已导出 ({rec_info.get('duration_s', 0):.1f}s / {encoder_used}){loc_tag}{alb_tag}"
                )
                with self.lock:
                    self.front_side_job.update(
                        stage="done",
                        final_clip=final_rel,
                        stream_clip=stream_rel,
                        local_save=local_res,
                        phone_album=album_res,
                        encoder=encoder_used,
                        completed_at=done_ts,
                        message=msg_ok,
                    )
                    self.face_switch_job["message"] = msg_ok
                self.add_log("workflow", True, msg_ok, {"final_clip": final_rel, "local_save": local_res, "phone_album": album_res, "encoder": encoder_used})
            except Exception as exc:
                if stream_rec is not None:
                    self._stop_live_stream_recorder(stream_rec)
                if minicam_started:
                    try:
                        self.client.stop(task_id, minicam_seg)
                    except Exception:
                        pass
                with self.lock:
                    self.front_side_job.update(
                        stage="error",
                        recording_active=False,
                        error=str(exc),
                        message=f"❌ 正侧面自动拍摄失败: {exc}",
                    )
                    self.face_switch_job["message"] = f"❌ 正侧面自动拍摄失败: {exc}"
                self.add_log("workflow", False, f"正侧面自动拍摄失败: {exc}")
            finally:
                # 关键：即使用户中途点「停止流程 / 关闭跟随 / 归零」提前退出，也必须正确关闭编码器写出 moov 头，
                # 并将已录好的有效 H.264 视频自动保存到本地文件夹与手机相册，绝不留下无法播放的半截坏文件！
                if stream_rec is not None:
                    rec_early = self._stop_live_stream_recorder(stream_rec)
                    stream_rec = None
                    if minicam_started:
                        try:
                            self.client.stop(task_id, minicam_seg)
                        except Exception:
                            pass
                        minicam_started = False
                    if rec_early.get("ok") and isinstance(rec_early.get("path"), Path) and rec_early["path"].is_file():
                        ep: Path = rec_early["path"]
                        e_rel = f"{run_name}/{ep.name}"
                        e_loc = self.save_video_to_local_dir(ep, tag=f"partial_{task_id}")
                        e_alb = self.sync_video_to_phone_album(ep)
                        try:
                            (run_dir / "summary.json").write_text(json.dumps({
                                "ok": True,
                                "state": "STOPPED_SAVED",
                                "task_id": task_id,
                                "segment_id": "partial_saved",
                                "encoder": rec_early.get("encoder") or "msmf_h264",
                                "final_clip": e_rel,
                                "stream_clip": e_rel,
                                "local_save": e_loc,
                                "phone_album": e_alb,
                                "duration_s": rec_early.get("duration_s"),
                                "frames": rec_early.get("frames"),
                            }, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception:
                            pass
                        with self.lock:
                            self.front_side_job.update(
                                final_clip=e_rel,
                                stream_clip=e_rel,
                                local_save=e_loc,
                                phone_album=e_alb,
                                encoder=rec_early.get("encoder") or "msmf_h264",
                                completed_at=time.strftime("%H:%M:%S"),
                                message=f"⏹ 已停止并封存有效视频 ({rec_early.get('duration_s', 0):.1f}s H.264)"
                                        + (" · 💾已存本地" if (e_loc and e_loc.get("ok")) else "")
                                        + (" · 📱已存相册" if (e_alb and e_alb.get("ok")) else ""),
                            )
                elif minicam_started:
                    try:
                        self.client.stop(task_id, minicam_seg)
                    except Exception:
                        pass
                with self.lock:
                    self.front_side_job["running"] = False
                    self.front_side_job["recording_active"] = False

        threading.Thread(target=_wf, daemon=True).start()
        return {"ok": True, "workflow": dict(self.front_side_job)}

    # ------------------------------------------------------------------ 目标位姿记录与任意位置一键直达

    def _load_saved_poses(self) -> List[Dict[str, Any]]:
        if POSES_PATH.exists():
            try:
                data = json.loads(POSES_PATH.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
            except Exception:
                pass
        return []

    def _save_saved_poses(self) -> None:
        try:
            POSES_PATH.parent.mkdir(parents=True, exist_ok=True)
            POSES_PATH.write_text(json.dumps(self.saved_poses, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def poses_state(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "poses": list(self.saved_poses),
                "goto": dict(self.pose_goto_job),
                "file_path": str(POSES_PATH),
            }

    def record_target_pose(self, name: str = "", note: str = "", overwrite_id: str = "") -> Dict[str, Any]:
        """读取机械臂当前 0~5 轴真实物理位置，记为可随时一键直达的目标最终位置并落盘。"""
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        real = self._query_esp_real_pwm(host, udp_port, sync=True)
        if not real or all(v is None for v in real[:5]):
            raise RuntimeError("无法读取机械臂当前真实位置（请确认 ESP32 在线且主电源已开）")
        degs = [self._pwm_to_deg(x) for x in real]
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")

        with self.lock:
            if overwrite_id:
                existing = next((p for p in self.saved_poses if p.get("id") == overwrite_id), None)
                if existing is not None:
                    existing["pwm"] = list(real)
                    existing["deg"] = degs
                    existing["updated_at"] = now_str
                    if name.strip():
                        existing["name"] = name.strip()
                    if note.strip():
                        existing["note"] = note.strip()
                    self._save_saved_poses()
                    saved = dict(existing)
                    self.add_log("pose", True, f"已更新目标最终位置「{saved['name']}」", saved)
                    return {"ok": True, "pose": saved, "state": self.poses_state()}

            clean_name = name.strip() or f"最终位置_{time.strftime('%H%M%S')}"
            entry = {
                "id": uuid.uuid4().hex[:8],
                "name": clean_name,
                "note": note.strip(),
                "created_at": now_str,
                "pwm": list(real),
                "deg": degs,
            }
            self.saved_poses.insert(0, entry)
            self._save_saved_poses()
        self.add_log("pose", True, f"已记录目标最终位置「{entry['name']}」并保存到 saved_poses.json", entry)
        return {"ok": True, "pose": entry, "state": self.poses_state()}

    def delete_target_pose(self, pose_id: str) -> Dict[str, Any]:
        with self.lock:
            self.saved_poses = [p for p in self.saved_poses if p.get("id") != pose_id]
            self._save_saved_poses()
        self.add_log("pose", True, f"已删除目标位姿 {pose_id}")
        return {"ok": True, "state": self.poses_state()}

    def stop_pose_goto(self) -> Dict[str, Any]:
        self._pose_goto_stop_event.set()
        with self.lock:
            if self.pose_goto_job.get("running"):
                self.pose_goto_job["running"] = False
                self.pose_goto_job["message"] = "已停止直达移动"
        return self.poses_state()

    def goto_target_pose(self, pose_id: str, safe_lift: bool = True, speed: float = 1.0) -> Dict[str, Any]:
        """不管机械臂当前在什么位置，多轴平滑插值直达已记录的目标最终位置（大角度转底座时可选自动微抬防撞）。"""
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        http_port = int(self.config.get("esp_port") or 8080)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        speed = max(0.4, min(2.0, float(speed)))
        with self.lock:
            if self.pose_goto_job.get("running"):
                raise RuntimeError("正在前往目标位置，请等待完成或先点击急停")
            target = next((p for p in self.saved_poses if p.get("id") == pose_id), None)
            if not target:
                raise ValueError("找不到该已记录的目标位置")
            target_pwm = list(target.get("pwm") or [])
            pose_name = str(target.get("name") or pose_id)
            self._pose_goto_stop_event.clear()
            self.pose_goto_job = {
                "running": True,
                "pose_id": pose_id,
                "name": pose_name,
                "progress": 0,
                "total": 1,
                "message": f"正在规划路径前往「{pose_name}」…",
                "error": None,
            }

        def _interp_to(cur_p: List[Optional[int]], dst_p: List[Optional[int]], axes: List[int], step_deg_max: float) -> bool:
            """直接复用多轴原子同步平滑轨迹 _interp_axes_to_pwm，消除锯齿抖动。"""
            with self.lock:
                self.pose_goto_job["total"] = int(self.pose_goto_job.get("total", 0)) + 1

            def _tick() -> None:
                with self.lock:
                    self.pose_goto_job["progress"] = int(self.pose_goto_job.get("progress", 0)) + 1

            return self._interp_axes_to_pwm(
                host, udp_port, cur_p, dst_p, axes, step_deg_max, speed, self._pose_goto_stop_event,
                progress_tick=_tick,
            )

        def _goto_worker() -> None:
            try:
                # 1) 暂停视觉跟拍防中途打断
                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": False}, wait_reply_s=0.35)
                with self.lock:
                    self.esp_tracking_enabled = False

                # 2) 读取当前 0~5 轴真实物理位置并同步 ESP32 cur_pwm
                cur = self._query_esp_real_pwm(host, udp_port, sync=True)
                if not cur or all(v is None for v in cur[:5]):
                    raise RuntimeError("无法读取机械臂当前位置（请确认 ESP32 在线且舵机已通电）")

                # 补齐目标中被限位约束的安全范围
                safe_dst: List[Optional[int]] = [None] * 6
                with self.lock:
                    enforce = bool(self.limits.get("enforce", True))
                    ax_lims = dict(self.limits.get("axis_limits") or {})
                for ax in range(6):
                    if ax < len(target_pwm) and target_pwm[ax] is not None:
                        val = int(target_pwm[ax])
                        if enforce and str(ax) in ax_lims:
                            lo, hi = int(ax_lims[str(ax)][0]), int(ax_lims[str(ax)][1])
                            val = max(lo, min(hi, val))
                        safe_dst[ax] = val

                # 3) 判断是否需要大角度转底座防撞微抬（1号大臂处于较低前伸位且 0号转幅 > 18°）
                yaw_diff_deg = abs(((safe_dst[0] or 1500) - (cur[0] or 1500)) / US_PER_DEG) if (safe_dst[0] is not None and cur[0] is not None) else 0.0
                need_lift = bool(
                    safe_lift
                    and yaw_diff_deg > 18.0
                    and cur[1] is not None
                    and safe_dst[1] is not None
                    and min(cur[1], safe_dst[1]) < 1850
                )
                with self.lock:
                    self.pose_goto_job["total"] = 0
                    self.pose_goto_job["progress"] = 0

                if need_lift:
                    lift_pwm = min(2100, max(cur[1] + 150, 1900))
                    if enforce and "1" in ax_lims:
                        lift_pwm = min(int(ax_lims["1"][1]), lift_pwm)
                    mid1 = list(cur)
                    mid1[1] = lift_pwm
                    with self.lock:
                        self.pose_goto_job["message"] = f"① 防撞微抬大臂，准备转向「{pose_name}」…"
                    if not _interp_to(cur, mid1, [1], step_deg_max=9.0):
                        return
                    mid2 = list(cur)
                    mid2[0] = safe_dst[0]
                    if safe_dst[4] is not None:
                        mid2[4] = safe_dst[4]
                    with self.lock:
                        self.pose_goto_job["message"] = f"② 底座平滑转向「{pose_name}」方位…"
                    if not _interp_to(cur, mid2, [0, 4], step_deg_max=9.5):
                        return

                # 4) 全轴平滑直达最终目标位姿（0~5号所有有记录的轴）
                with self.lock:
                    self.pose_goto_job["message"] = f"正在平滑直达「{pose_name}」…"
                if not _interp_to(cur, safe_dst, [0, 1, 2, 3, 4, 5], step_deg_max=9.5):
                    return

                time.sleep(0.25)
                final_real = self._query_esp_real_pwm(host, udp_port, sync=True)
                with self.lock:
                    self.pose_goto_job["message"] = f"✅ 已精准到达「{pose_name}」"
                self.add_log("pose", True, f"机械臂已直达目标位置「{pose_name}」", {"target_pwm": safe_dst, "final_real_pwm": final_real})
            except Exception as exc:
                with self.lock:
                    self.pose_goto_job["error"] = str(exc)
                    self.pose_goto_job["message"] = f"❌ 直达失败: {exc}"
                self.add_log("pose", False, f"直达目标位置「{pose_name}」失败: {exc}")
            finally:
                with self.lock:
                    self.pose_goto_job["running"] = False

        threading.Thread(target=_goto_worker, daemon=True).start()
        return {"ok": True, "state": self.poses_state()}

    # ------------------------------------------------------------------ Runs browser

    def list_runs(self, limit: int = 200) -> List[Dict[str, Any]]:
        """列出全部历史录制与成片记录（绝不覆盖/截断旧视频：保留所有含 MP4 的录制记录 + 最近非视频记录）。"""
        if not RUNS_DIR.exists():
            return []
        video_entries: List[Dict[str, Any]] = []
        other_entries: List[Dict[str, Any]] = []
        dirs = [p for p in RUNS_DIR.iterdir() if p.is_dir()]
        dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for d in dirs:
            st = d.stat()
            item: Dict[str, Any] = {
                "name": d.name,
                "mtime_ms": int(st.st_mtime * 1000),
                "time_str": time.strftime("%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                "ok": None,
                "state": None,
                "fail_reason": None,
                "task_id": None,
                "segment_id": None,
                "clip": None,
                "clip_bytes": 0,
                "duration_s": None,
                "encoder": None,
                "local_save_path": None,
                "phone_album_path": None,
                "preview": None,
                "has_summary": (d / "summary.json").exists(),
            }
            summary_path = d / "summary.json"
            if summary_path.exists():
                try:
                    s = json.loads(summary_path.read_text(encoding="utf-8"))
                    item["ok"] = s.get("ok")
                    item["state"] = s.get("state")
                    item["fail_reason"] = s.get("fail_reason")
                    item["task_id"] = s.get("task_id")
                    item["segment_id"] = s.get("segment_id")
                    item["duration_s"] = s.get("duration_s")
                    item["encoder"] = s.get("encoder")
                    if isinstance(s.get("local_save"), dict) and s["local_save"].get("ok"):
                        item["local_save_path"] = s["local_save"].get("path")
                    if isinstance(s.get("phone_album"), dict) and s["phone_album"].get("ok"):
                        item["phone_album_path"] = s["phone_album"].get("remote_path")
                    if s.get("final_clip") and (RUNS_DIR / str(s["final_clip"])).is_file():
                        fc = RUNS_DIR / str(s["final_clip"])
                        item["clip"] = str(s["final_clip"])
                        item["clip_bytes"] = fc.stat().st_size
                except Exception:
                    pass
            if not item["clip"]:
                mp4s = sorted(d.glob("*.mp4"), key=lambda p: p.stat().st_size, reverse=True)
                for mp4 in mp4s:
                    if mp4.stat().st_size >= 1000:
                        item["clip"] = f"{d.name}/{mp4.name}"
                        item["clip_bytes"] = mp4.stat().st_size
                        break
            for jpg in d.glob("*.jpg"):
                item["preview"] = f"{d.name}/{jpg.name}"
                break
            if item["clip"]:
                video_entries.append(item)
            elif len(other_entries) < 40:
                other_entries.append(item)
        # 保留全部含 MP4 的历史录制 + 最近 40 条快照/诊断，按最新时间统一排序，确保历史视频永远不被挤掉！
        merged = video_entries + other_entries
        merged.sort(key=lambda x: x["mtime_ms"], reverse=True)
        return merged[:max(limit, len(video_entries))]


class WorkbenchHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    @property
    def st(self) -> WorkbenchState:
        return self.server.wb_state  # type: ignore[attr-defined]

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _send_bytes(self, code: int, data: bytes, ctype: str,
                    extra_headers: Optional[Dict[str, str]] = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except Exception:
            pass

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send_bytes(code, body, "application/json; charset=utf-8")

    def _serve_static(self, rel_path: str) -> None:
        if rel_path in ("", "/"):
            rel_path = "index.html"
        rel_path = rel_path.lstrip("/")
        target = (STATIC_DIR / rel_path).resolve()
        try:
            target.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self._send_json(403, {"ok": False, "error": "FORBIDDEN"})
            return
        if not target.is_file():
            self._send_json(404, {"ok": False, "error": "NOT_FOUND"})
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send_bytes(200, target.read_bytes(), ctype)

    # ------------------------------------------------------------------ GET

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        if path == "/api/diagnostics/status":
            res = self.st.check_all_devices()
            self.st.add_log(
                "diag",
                bool(res["minicam"]["ok"] or res["esp"]["ok"]),
                f"设备状态查询: MiniCam={'在线' if res['minicam']['ok'] else '离线'} | ESP32={'在线' if res['esp']['ok'] else '离线'}",
                res,
            )
            self._send_json(200, {"ok": True, "status": res})
            return

        if path == "/api/state":
            self._send_json(200, {
                "ok": True,
                "config": self.st.get_public_config(),
                "live": self.st.live_status(),
                "mock": dict(self.st.mock_meta),
                "record_job": dict(self.st.record_job),
                "tracking_enabled": self.st.esp_tracking_enabled,
                "trajectory": self.st.traj_state(),
                "limits": self.st.limits_state(),
                "depth": self.st.depth_state(),
                "face_switch": dict(self.st.face_switch_job),
                "side_profile": self.st.side_profile_state()["profile"],
                "front_side": dict(self.st.front_side_job),
                "poses": self.st.poses_state(),
                "roi": self.st.roi_marked_state(),
                "backtrack": dict(self.st.backtrack_status),
                "local_save_dir": str(self.st.get_local_save_dir()),
                "server_time_ms": now_ms(),
            })
            return

        if path == "/api/roi/state":
            self._send_json(200, {"ok": True, **self.st.roi_marked_state()})
            return

        if path == "/api/side_profile":
            self._send_json(200, {"ok": True, **self.st.side_profile_state()})
            return

        if path == "/api/poses":
            self._send_json(200, {"ok": True, **self.st.poses_state()})
            return

        if path == "/api/vision/live":
            self._send_json(200, self.st.fetch_live_vision())
            return

        if path == "/api/depth/state":
            self._send_json(200, {"ok": True, **self.st.depth_state()})
            return

        if path == "/api/workflow/front_side/status":
            sp = self.st.side_profile_state()
            self._send_json(200, {
                "ok": True,
                "workflow": dict(self.st.front_side_job),
                "face_switch": sp["face_switch"],
                "profile": sp["profile"],
                "tracking_enabled": self.st.esp_tracking_enabled,
            })
            return

        if path == "/api/limits":
            self._send_json(200, {"ok": True, **self.st.limits_state()})
            return

        if path == "/api/trajectories":
            self._send_json(200, {"ok": True, **self.st.traj_state()})
            return

        if path == "/api/logs":
            with self.st.lock:
                logs = list(self.st.logs)
            self._send_json(200, {"ok": True, "logs": logs})
            return

        if path == "/api/runs":
            runs = self.st.list_runs()
            videos = [r for r in runs if r.get("clip")]
            self._send_json(200, {
                "ok": True,
                "runs": runs,
                "videos": videos,
                "video_count": len(videos),
                "local_save_dir": str(self.st.get_local_save_dir()),
            })
            return

        if path == "/api/runs/file":
            rel = (qs.get("path") or [""])[0]
            target = (RUNS_DIR / rel).resolve()
            try:
                target.relative_to(RUNS_DIR.resolve())
            except ValueError:
                self._send_json(403, {"ok": False, "error": "FORBIDDEN"})
                return
            if not target.is_file():
                self._send_json(404, {"ok": False, "error": "NOT_FOUND"})
                return
            ctype, _ = mimetypes.guess_type(str(target))
            if not ctype:
                ctype = "video/mp4" if target.suffix.lower() == ".mp4" else "application/octet-stream"
            if ctype == "application/json" or ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            raw = target.read_bytes()
            total = len(raw)
            range_hdr = self.headers.get("Range")
            if range_hdr and range_hdr.startswith("bytes="):
                try:
                    spec = range_hdr[6:].split(",")[0].strip()
                    p_start, p_end = spec.split("-", 1)
                    start = int(p_start) if p_start else 0
                    end = int(p_end) if p_end else total - 1
                    start = max(0, min(start, total - 1))
                    end = max(start, min(end, total - 1))
                    chunk = raw[start : end + 1]
                    self._send_bytes(
                        206,
                        chunk,
                        ctype,
                        {
                            "Accept-Ranges": "bytes",
                            "Content-Range": f"bytes {start}-{end}/{total}",
                        },
                    )
                    return
                except Exception:
                    pass
            self._send_bytes(200, raw, ctype, {"Accept-Ranges": "bytes"})
            return

        if path == "/api/live/status":
            self._send_json(200, self.st.live_status())
            return

        if path == "/api/live/frame.jpg":
            jpeg, meta = self.st.latest_frame()
            if not jpeg:
                self._send_json(503, {"ok": False, "fail_reason": "NO_FRAME"})
                return
            extra = {}
            if meta:
                for hdr, key in (("X-Frame-Seq", "seq"), ("X-Frame-Rotation", "rotation"),
                                 ("X-Frame-Width", "width"), ("X-Frame-Height", "height")):
                    if meta.get(key) is not None:
                        extra[hdr] = str(meta[key])
            self._send_bytes(200, jpeg, "image/jpeg", extra)
            return

        if path == "/api/minicam/health":
            r, data = self.st.client.health()
            ok = r.error is None and r.status == 200 and isinstance(data, dict) and data.get("ok") is True
            body = r.json() if r.body else None
            fail_reason = body.get("fail_reason") if isinstance(body, dict) else None
            res = {
                "ok": ok,
                "http_status": r.status,
                "error": r.error,
                "error_detail": r.error_detail,
                "fail_reason": fail_reason,
                "elapsed_ms": r.elapsed_ms,
                "health": data,
                "has_token": bool(self.st.client.token),
            }
            self.st.add_log(
                "minicam",
                ok,
                f"Health {'在线' if ok else '失败'} ({r.elapsed_ms}ms) {fail_reason or r.error or ''}".strip(),
                data if ok else res,
            )
            self._send_json(200, res)
            return

        if path == "/api/minicam/status":
            r, data = self.st.client.status()
            ok = r.error is None and r.status == 200 and isinstance(data, dict)
            body = r.json() if r.body else None
            fail_reason = body.get("fail_reason") if isinstance(body, dict) else None
            res = {
                "ok": ok,
                "http_status": r.status,
                "error": r.error,
                "error_detail": r.error_detail,
                "fail_reason": fail_reason,
                "elapsed_ms": r.elapsed_ms,
                "status": data,
                "has_token": bool(self.st.client.token),
            }
            self._send_json(200, res)
            return

        if path == "/api/minicam/events":
            tail = int((qs.get("tail") or ["100"])[0])
            r, text = self.st.client.events(tail=tail)
            ok = r.error is None and r.status == 200
            lines = [ln for ln in text.splitlines() if ln.strip()] if ok else []
            self.st.add_log("minicam", ok, f"拉取拍摄端事件日志 ({len(lines)} 条)")
            self._send_json(200, {
                "ok": ok,
                "http_status": r.status,
                "error": r.error,
                "lines": lines,
                "text": text,
            })
            return

        if path == "/api/minicam/record/job":
            with self.st.lock:
                job = dict(self.st.record_job)
            self._send_json(200, {"ok": True, "job": job})
            return

        if path == "/api/mock/status":
            self._send_json(200, {"ok": True, "mock": dict(self.st.mock_meta)})
            return

        if path in ("/api/esp/status", "/api/esp/servo", "/api/esp/vision"):
            host = self.st.config.get("esp_host")
            port = int(self.st.config.get("esp_port") or 8080)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            ep = path.replace("/api/esp/", "/api/")
            res = _http_get_json(host, port, ep, timeout=2.0)
            self._send_json(200, res)
            return

        self._send_json(404, {"ok": False, "error": "UNKNOWN_API"})

    # ------------------------------------------------------------------ POST

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json()

        if path == "/api/diagnostics/reconnect":
            dur = max(1.5, min(6.0, float(body.get("discover_esp_s", 3.0))))
            res = self.st.reconnect_and_selfcheck(discover_esp_s=dur)
            self._send_json(200, res)
            return

        if path == "/api/config":
            try:
                cfg = self.st.update_config(body)
                self._send_json(200, {"ok": True, "config": cfg})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/live/start":
            fps = float(body.get("fps_cap", 15.0))
            self._send_json(200, {"ok": True, "live": self.st.start_live(fps_cap=fps)})
            return

        if path == "/api/live/stop":
            self._send_json(200, {"ok": True, "live": self.st.stop_live()})
            return

        if path == "/api/minicam/login":
            pw = body.get("password")
            r, data = self.st.client.login(password=pw if pw is not None else self.st.client.password)
            ok = bool(r.error is None and r.status == 200 and isinstance(data, dict) and data.get("accepted"))
            self.st.add_log("auth", ok, f"拍摄端登录{'成功' if ok else '失败'}", data or {"error": r.error, "status": r.status})
            self._send_json(200, {
                "ok": ok,
                "http_status": r.status,
                "error": r.error,
                "data": data,
                "has_token": bool(self.st.client.token),
            })
            return

        if path == "/api/minicam/logout":
            r = self.st.client.logout()
            ok = r.error is None and r.status == 200
            self.st.add_log("auth", ok, f"拍摄端登出{'成功' if ok else '完成'}")
            self._send_json(200, {"ok": ok, "http_status": r.status, "error": r.error,
                                  "has_token": bool(self.st.client.token)})
            return

        if path == "/api/minicam/preview/snap":
            r, jpeg, meta = self.st.client.preview()
            ok = r.status == 200 and r.error is None and bool(jpeg)
            saved_rel = None
            if ok:
                run_dir = RUNS_DIR / minicam_lib.new_run_id("preview")
                run_dir.mkdir(parents=True, exist_ok=True)
                out_file = run_dir / "preview.jpg"
                out_file.write_bytes(jpeg)
                saved_rel = f"{run_dir.name}/preview.jpg"
                with self.st.lock:
                    self.st.last_snap_jpeg = jpeg
                    self.st.last_snap_meta = meta
            self.st.add_log(
                "minicam",
                ok,
                f"抓取单帧预览{'成功' if ok else '失败'} (seq={meta.get('seq')})",
                {"saved": saved_rel, **meta} if ok else {"error": r.error, "status": r.status},
            )
            self._send_json(200, {
                "ok": ok,
                "http_status": r.status,
                "error": r.error,
                "frame": meta,
                "saved": saved_rel,
            })
            return

        if path == "/api/minicam/start":
            task_id = str(body.get("task_id", "")).strip()
            segment_id = str(body.get("segment_id", "")).strip()
            max_ms = int(body.get("max_duration_ms", 20000))
            cur_seg = segment_id
            rid, r, data = "", None, None
            try:
                for attempt in range(1, 16):
                    rid, _, r, data = self.st.client.start(task_id, cur_seg, max_duration_ms=max_ms)
                    fail_r = (data.get("fail_reason") if isinstance(data, dict) else None)
                    if r.status == 409 or fail_r == "SEGMENT_EXISTS":
                        cur_seg = self.st._bump_segment_id(cur_seg, attempt)
                        continue
                    break
            except ValueError as exc:
                self._send_json(400, {"ok": False, "fail_reason": "INVALID_ARG", "detail": str(exc)})
                return
            ok = bool(r is not None and r.error is None and r.status == 200 and isinstance(data, dict)
                      and data.get("accepted") is True and data.get("state") == "RECORDING")
            self.st.add_log(
                "minicam",
                ok,
                f"手动开始录制 {'成功' if ok else '失败'} ({task_id}/{cur_seg})",
                data or {"error": r.error if r else None, "http_status": r.status if r else None},
            )
            self._send_json(200, {
                "ok": ok,
                "used_segment_id": cur_seg,
                "request_id": rid,
                "http_status": r.status if r else None,
                "error": r.error if r else None,
                "receipt": data,
            })
            return

        if path == "/api/minicam/stop":
            task_id = str(body.get("task_id", "")).strip()
            segment_id = str(body.get("segment_id", "")).strip()
            try:
                rid, req_body, r, data = self.st.client.stop(task_id, segment_id)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "fail_reason": "INVALID_ARG", "detail": str(exc)})
                return
            ok = bool(r.error is None and r.status == 200 and isinstance(data, dict)
                      and data.get("state") in ("DONE", "FAILED"))
            self.st.add_log(
                "minicam",
                ok,
                f"手动停止录制 {'成功' if ok else '失败'} ({task_id}/{segment_id})",
                data or {"error": r.error, "http_status": r.status},
            )
            self._send_json(200, {
                "ok": ok,
                "request_id": rid,
                "http_status": r.status,
                "error": r.error,
                "receipt": data,
            })
            return

        if path == "/api/minicam/fetch":
            task_id = str(body.get("task_id", "")).strip()
            segment_id = str(body.get("segment_id", "")).strip()
            run_dir = RUNS_DIR / minicam_lib.new_run_id("fetch")
            run_dir.mkdir(parents=True, exist_ok=True)
            dest = run_dir / f"{segment_id}.mp4"
            is_mock = (
                self.st.mock_meta.get("running")
                and str(self.st.client.host) == str(self.st.mock_meta.get("host"))
                and int(self.st.client.port) == int(self.st.mock_meta.get("port"))
            )
            try:
                result = self.st.client.fetch_file(task_id, segment_id, dest, use_ffprobe=not is_mock)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "fail_reason": "INVALID_ARG", "detail": str(exc)})
                return
            ok = bool(result.get("ok"))
            local_res = self.st.save_video_to_local_dir(dest, tag=f"fetch_{task_id}_{segment_id}") if (ok and dest.is_file()) else None
            album_res = self.st.sync_video_to_phone_album(dest) if (ok and dest.is_file()) else None
            if ok:
                try:
                    (run_dir / "summary.json").write_text(json.dumps({
                        "ok": True,
                        "state": "FETCHED",
                        "task_id": task_id,
                        "segment_id": segment_id,
                        "final_clip": f"{run_dir.name}/{segment_id}.mp4",
                        "local_save": local_res,
                        "phone_album": album_res,
                    }, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
            self.st.add_log(
                "minicam",
                ok,
                f"拉取原片 {'成功' if ok else '失败'} ({task_id}/{segment_id})"
                + (" · 已存本地文件夹" if (local_res and local_res.get("ok")) else "")
                + (" · 已存手机相册" if (album_res and album_res.get("ok")) else ""),
                result,
            )
            self._send_json(200, {
                "ok": ok,
                "file": result,
                "local_save": local_res,
                "phone_album": album_res,
                "clip_url": f"/api/runs/file?path={urllib.parse.quote(f'{run_dir.name}/{segment_id}.mp4')}" if ok else None,
            })
            return

        if path == "/api/save_dir/pick":
            res_p = self.st.pick_local_save_dir_dialog()
            self._send_json(200, res_p)
            return

        if path == "/api/save_dir/set":
            try:
                res_s = self.st.set_local_save_dir(str(body.get("local_save_dir") or body.get("path") or ""))
                self._send_json(200, res_s)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/save_dir/open":
            try:
                d = self.st.get_local_save_dir()
                if os.name == "nt":
                    os.startfile(str(d))  # type: ignore[attr-defined]
                self._send_json(200, {"ok": True, "local_save_dir": str(d)})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/runs/push_album":
            rel = str(body.get("path") or "").strip()
            target = (RUNS_DIR / rel).resolve()
            try:
                target.relative_to(RUNS_DIR.resolve())
            except ValueError:
                self._send_json(403, {"ok": False, "error": "FORBIDDEN"})
                return
            if not target.is_file():
                self._send_json(404, {"ok": False, "error": "NOT_FOUND"})
                return
            res_alb = self.st.sync_video_to_phone_album(target)
            self._send_json(200, res_alb)
            return

        if path == "/api/minicam/record":
            task_id = str(body.get("task_id", "")).strip()
            segment_id = str(body.get("segment_id", "")).strip()
            duration_ms = int(body.get("duration_ms", 10000))
            use_ffprobe = bool(body.get("use_ffprobe", True))
            try:
                job = self.st.start_record_job(task_id, segment_id, duration_ms, use_ffprobe=use_ffprobe)
                self._send_json(200, {"ok": True, "job": job})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/mock/start":
            mode = str(body.get("mode", "normal"))
            port = int(body.get("port", 18765))
            pw = body.get("auth_password")
            auto_connect = bool(body.get("auto_connect", True))
            meta = self.st.start_mock(mode=mode, port=port, auth_password=pw, auto_connect=auto_connect)
            self._send_json(200, {"ok": True, "mock": meta, "config": self.st.get_public_config()})
            return

        if path == "/api/mock/stop":
            meta = self.st.stop_mock()
            self._send_json(200, {"ok": True, "mock": meta})
            return

        if path == "/api/esp/discover":
            udp_port = int(body.get("udp_port", self.st.config.get("esp_udp_discover_port", 8766)))
            duration = max(1.0, min(10.0, float(body.get("duration", 3.5))))
            try:
                devs = esp_link.discover(udp_port=udp_port, duration_s=duration, print_fn=lambda _s: None)
                self.st.add_log("esp", bool(devs), f"UDP {udp_port} 发现完成，找到 {len(devs)} 台 ESP", devs)
                self._send_json(200, {"ok": True, "devices": devs})
            except OSError as exc:
                self.st.add_log("esp", False, f"UDP 发现失败: {exc}")
                self._send_json(200, {"ok": False, "error": str(exc), "devices": []})
            return

        if path == "/api/esp/ping":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            port = int(body.get("port") or self.st.config.get("esp_port") or 8080)
            count = max(1, min(10, int(body.get("count", 1))))
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST"})
                return
            results = []
            for i in range(count):
                with self.st.lock:
                    seq = self.st.esp_ping_seq
                    self.st.esp_ping_seq += 1
                res = esp_link.ping_once(host, port, seq=seq, timeout=2.0)
                results.append(res)
                if i + 1 < count:
                    time.sleep(0.25)
            ok_cnt = sum(1 for x in results if x.get("ok"))
            avg_rtt = round(sum(x["rtt_ms"] for x in results if x.get("ok")) / ok_cnt, 1) if ok_cnt else None
            self.st.add_log(
                "esp",
                ok_cnt == count,
                f"ESP Ping {ok_cnt}/{count} 成功 (avg {avg_rtt}ms)" if ok_cnt else f"ESP Ping 失败 ({results[-1].get('fail_reason')})",
                results[-1],
            )
            self._send_json(200, {"ok": ok_cnt == count, "sent": count, "received": ok_cnt,
                                  "avg_rtt_ms": avg_rtt, "results": results})
            return

        if path == "/api/trajectories/record/start":
            try:
                st = self.st.start_traj_record(str(body.get("name", "")))
                self._send_json(200, {"ok": True, **st})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/trajectories/record/stop":
            res = self.st.stop_traj_record(
                save=bool(body.get("save", True)),
                name_override=str(body.get("name", "")),
            )
            self._send_json(200, {"ok": True, "saved": res["saved"], **res["state"]})
            return

        if path == "/api/trajectories/play":
            try:
                st = self.st.play_traj(
                    traj_id=str(body.get("id", "")),
                    speed=float(body.get("speed", 1.0)),
                    home_first=bool(body.get("home_first", False)),
                )
                self._send_json(200, {"ok": True, **st})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/trajectories/stop":
            st = self.st.stop_traj_play()
            self._send_json(200, {"ok": True, **st})
            return

        if path == "/api/trajectories/delete":
            st = self.st.delete_traj(str(body.get("id", "")))
            self._send_json(200, {"ok": True, **st})
            return

        if path == "/api/esp/roll360":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            action = str(body.get("action", "unlock")).lower()
            if action == "unlock":
                # 放开 4 号滚转软限位至完整硬件量程 [500, 2500] 并同步 ESP32 闪存
                res_u = self.st.update_limits_settings({"axis_limits": {"4": [500, 2500]}, "sync_esp": True})
                self._send_json(200, {"ok": True, "action": "unlock", **res_u})
                return
            if action == "goto_deg":
                deg = max(-180.0, min(180.0, float(body.get("deg", 0.0))))
                # 按满量程 500..2500 映射 -180..+180°（保证 -180°=500, 0°=1500, +180°=2500 全行程直达）
                tgt_pwm = int(round(1500.0 + (deg / 180.0) * 1000.0))
                res = self.st.execute_axis_target(host, udp_port, http_port, axis=4, target_pwm=tgt_pwm, step_ms=int(body.get("time_ms", 260)))
                self.st.add_log("esp", bool(res.get("ok")), f"4号滚转直达 {deg:+.0f}° ({tgt_pwm}us)")
                self._send_json(200, res)
                return
            if action in ("spin360", "spin_stop", "position"):
                pkt = {
                    "msg_type": "servo_mode",
                    "axis": 4,
                    "mode": action,
                    "pwm": int(body.get("pwm", 1500)),
                    "time_ms": int(body.get("time_ms", 0)),
                }
                r = _send_udp_json(host, udp_port, pkt, wait_reply_s=0.4)
                rep = r.get("reply")
                ok = isinstance(rep, dict) and rep.get("ok") is True
                self.st.add_log("esp", ok, f"4号 360° 模式切换 [{action}]" + ("" if ok else "（请确保 ESP32 运行最新版 esp32_udp_arm.py）"), rep)
                self._send_json(200, {"ok": ok, "udp_reply": rep})
                return
            self._send_json(400, {"ok": False, "error": "unknown roll360 action"})
            return

        if path == "/api/esp/axis":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            axis = int(body.get("axis", 0))
            label = str(body.get("label") or AXIS_NAMES.get(axis, f"{axis}号轴"))
            bypass = bool(body.get("bypass_guard", False))
            if body.get("target_pwm") is not None or body.get("target_deg") is not None:
                res = self.st.execute_axis_target(
                    host, udp_port, http_port,
                    axis=axis,
                    target_pwm=body.get("target_pwm"),
                    target_deg=body.get("target_deg"),
                    step_ms=int(body.get("time_ms", 260)),
                    bypass_guard=bypass,
                )
            else:
                delta_deg = float(body.get("delta_deg", 0.0))
                time_ms = int(body.get("time_ms", 280))
                res = self.st.execute_axis_step(
                    host, udp_port, http_port,
                    axis=axis,
                    delta_deg=delta_deg,
                    time_ms=time_ms,
                    bypass_guard=bypass,
                )
                if res.get("ok"):
                    self.st.record_traj_event("axis", axis=axis, delta_deg=round(delta_deg, 3), time_ms=time_ms)
            if not body.get("quiet", False) and not res.get("blocked"):
                detail_val = f"目标 {res.get('target_pwm')}us" if res.get("target_pwm") is not None else f"{float(body.get('delta_deg', 0.0)):+.1f}°"
                self.st.add_log(
                    "esp",
                    bool(res.get("ok")),
                    f"单轴控制 [{label}] {detail_val}" + ("" if res.get("ok") else "（无回包或被拒绝）"),
                    {"udp_reply": res.get("udp_reply")},
                )
            res["trajectory"] = self.st.traj_state()
            self._send_json(200, res)
            return

        if path == "/api/side_profile/update":
            try:
                res = self.st.update_side_profile(body)
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/side_profile/calibrate":
            try:
                res = self.st.calibrate_side_profile(str(body.get("which", "")))
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/esp/switch_face/stop":
            self._send_json(200, {"ok": True, **self.st.stop_face_switch()})
            return

        if path == "/api/esp/switch_face":
            try:
                res = self.st.start_face_switch(
                    target=str(body.get("target", "side")),
                    mode=body.get("mode"),
                    side_dir=body.get("side_dir"),
                    orbit_override=body.get("orbit"),
                    resume_tracking=body.get("resume_tracking"),
                    align_until_center=bool(body.get("align_until_center", True)),
                    auto_side_when_centered=bool(body.get("auto_side_when_centered", False)),
                    auto_record_if_front_centered=bool(body.get("auto_record_if_front_centered", False)),
                    front_sec=float(body.get("front_sec", 4.0)),
                    side_sec=float(body.get("side_sec", 4.0)),
                    return_front_after=bool(body.get("return_front_after", False)),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/workflow/front_side/start":
            try:
                res = self.st.start_front_side_workflow(
                    task_id=str(body.get("task_id", "")),
                    front_sec=float(body.get("front_sec", 4.0)),
                    side_sec=float(body.get("side_sec", 4.0)),
                    side_mode=str(body.get("side_mode", "orbit")),
                    yaw_deg=float(body.get("yaw_deg", -26.0)),
                    cam_yaw_deg=float(body.get("cam_yaw_deg", 14.0)),
                    side_dir=body.get("side_dir"),
                    wait_front_center=bool(body.get("wait_front_center", True)),
                    move_to_front_first=bool(body.get("move_to_front_first", False)),
                    return_front_after=bool(body.get("return_front_after", False)),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/workflow/front_side/stop":
            self._send_json(200, {"ok": True, "workflow": self.st.stop_front_side_workflow()})
            return

        if path == "/api/depth/capture":
            try:
                res = self.st.capture_depth_view(label=str(body.get("label", "")))
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/depth/compute":
            try:
                res = self.st.compute_depth()
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/depth/auto_scan":
            try:
                res = self.st.start_depth_auto_scan(
                    span_deg=float(body.get("span_deg", 10.0)),
                    axis=int(body.get("axis", 0)),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/depth/stop":
            self._send_json(200, {"ok": True, "depth": self.st.stop_depth_scan()})
            return

        if path == "/api/depth/clear":
            self._send_json(200, {"ok": True, "depth": self.st.clear_depth_views()})
            return

        if path == "/api/poses/record":
            try:
                res = self.st.record_target_pose(
                    name=str(body.get("name", "")),
                    note=str(body.get("note", "")),
                    overwrite_id=str(body.get("overwrite_id", "")),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/poses/goto":
            try:
                res = self.st.goto_target_pose(
                    pose_id=str(body.get("id", "")),
                    safe_lift=bool(body.get("safe_lift", True)),
                    speed=float(body.get("speed", 1.0)),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/poses/stop":
            self._send_json(200, {"ok": True, "state": self.st.stop_pose_goto()})
            return

        if path == "/api/poses/delete":
            self._send_json(200, self.st.delete_target_pose(str(body.get("id", ""))))
            return

        if path == "/api/roi/set":
            try:
                res = self.st.set_manual_roi(
                    bbox_norm=body.get("bbox_norm"),
                    only_follow_when_marked=bool(body.get("only_follow_when_marked", False)),
                    auto_enable_tracking=bool(body.get("auto_enable_tracking", True)),
                    follow_mode=body.get("follow_mode"),
                    ttl_s=float(body.get("ttl_s", 5.0)),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/roi/recognize":
            try:
                info = self.st.recognize_in_roi(bbox_norm=body.get("bbox_norm"))
                self._send_json(200, {"ok": True, "inspect": info, **self.st.roi_marked_state()})
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/roi/clear":
            self._send_json(200, self.st.clear_manual_roi())
            return

        if path == "/api/marked/add":
            try:
                res = self.st.add_marked_object(
                    name=str(body.get("name", "")),
                    bbox_norm=body.get("bbox_norm"),
                    note=str(body.get("note", "")),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/marked/delete":
            self._send_json(200, self.st.delete_marked_object(str(body.get("id", ""))))
            return

        if path == "/api/marked/clear":
            self._send_json(200, self.st.clear_marked_objects())
            return

        if path == "/api/limits/record":
            try:
                res = self.st.record_limit_current(
                    mode=str(body.get("mode", "pose")),
                    axis=body.get("axis"),
                    name=str(body.get("name", "")),
                    note=str(body.get("note", "")),
                    margin_pwm=body.get("margin_pwm"),
                    auto_sync=bool(body.get("auto_sync", True)),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/limits/update":
            try:
                res = self.st.update_limits_settings(body)
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/limits/delete":
            res = self.st.delete_limit_pose(str(body.get("id", "")))
            self._send_json(200, res)
            return

        if path == "/api/limits/reset":
            res = self.st.reset_limits()
            self._send_json(200, res)
            return

        if path == "/api/limits/sync":
            res = self.st.sync_limits_to_esp()
            self._send_json(200, res)
            return

        if path == "/api/limits/probe/start":
            try:
                res = self.st.start_limit_probe(
                    axis=str(body.get("axis", "0")),
                    direction=str(body.get("direction", "both")),
                    step_deg=float(body.get("step_deg", 4.0)),
                    margin_pwm=body.get("margin_pwm"),
                )
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            return

        if path == "/api/limits/probe/stop":
            res = self.st.stop_limit_probe()
            self._send_json(200, res)
            return

        if path == "/api/esp/servo_delta":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            yaw = float(body.get("yaw_delta_deg", 0.0))
            pitch = float(body.get("pitch_delta_deg", 0.0))
            state = str(body.get("state", "TRACKING"))
            repeat = max(1, min(15, int(body.get("repeat", 1))))
            time_ms = max(80, min(2000, int(body.get("time_ms", 250))))

            res = self.st.execute_manual_step(host, udp_port, http_port, yaw, pitch, state, repeat, time_ms, fetch_http=True)
            if state == "TRACKING" and (yaw != 0.0 or pitch != 0.0):
                self.st.record_traj_event(
                    "step",
                    yaw_delta_deg=yaw,
                    pitch_delta_deg=pitch,
                    repeat=repeat,
                    time_ms=time_ms,
                    state=state,
                )

            if not body.get("quiet", False):
                msg_text = (
                    f"手动控制被拒绝 ({res['reason']})"
                    if not res["ok"]
                    else f"手动控制 [{res['mode']}] (左右={yaw * (repeat if res['mode'] == 'servo_axis' else 1):+.1f}°, 上下={pitch * (repeat if res['mode'] == 'servo_axis' else 1):+.1f}°)"
                )
                self.st.add_log(
                    "esp",
                    res["ok"],
                    msg_text,
                    {"mode": res["mode"], "last_packet": res["sent"][-1] if res["sent"] else None,
                     "udp_reply": res["udp_reply"], "esp_servo": (res["servo"] or {}).get("data")},
                )
            res["trajectory"] = self.st.traj_state()
            self._send_json(200, res)
            return

        if path == "/api/esp/tracking":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            enable = bool(body.get("enable", False))
            res_t = self.st.set_tracking_enabled(enable, host=host, udp_port=udp_port, log=True, user_explicit=True)
            self._send_json(200, res_t)
            return

        if path == "/api/esp/torque":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            enable = bool(body.get("enable", True))
            res_udp = _send_udp_json(host, udp_port, {"msg_type": "torque", "enable": enable}, wait_reply_s=0.4)
            ok = isinstance(res_udp["reply"], dict) and res_udp["reply"].get("ok") is True
            self.st.add_log("esp", ok, f"舵机{'恢复锁紧' if enable else '卸力放松'}" + ("成功" if ok else "（无回包）"), res_udp["reply"])
            self._send_json(200, {"ok": ok, "enable": enable, "udp_reply": res_udp["reply"]})
            return

        if path == "/api/esp/zero":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            time_ms = max(600, min(6000, int(body.get("time_ms", 2200))))
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            # 立刻打断当前自动任务并直发 ESP32 归零指令（不走多余限位/回读阻塞，点击即刻平顺回零）
            self.st.stop_traj_play()
            self.st.stop_limit_probe()
            self.st.stop_face_switch()
            self.st.stop_front_side_workflow()
            self.st.stop_pose_goto()
            self.st.stop_gentle_home()
            self.st._clear_roi_on_motion("zero")
            self.st.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False, user_explicit=True)

            vp_pkt = {"msg_type": "move_to_viewpoint", "viewpoint": "home", "time_ms": time_ms}
            res_udp = _send_udp_json(host, udp_port, vp_pkt, wait_reply_s=0.55)
            reply = res_udp["reply"]
            mode_used = "move_to_viewpoint"
            steps_sent = 0
            # 若未收到回包（如运行旧版 heartbeat 固件），回退到分步归零
            if not (isinstance(reply, dict) and reply.get("ok") is True):
                mode_used = "servo_delta_zero"
                cur = _http_get_json(host, http_port, "/api/servo", timeout=1.5)
                if cur.get("ok") and isinstance(cur.get("data"), dict):
                    tdeg = cur["data"].get("target_deg") or {}
                    pan = float(tdeg.get("pan") or 0.0)
                    tilt = float(tdeg.get("tilt") or 0.0)
                    max_step = max(0.5, min(2.0, float((cur["data"].get("limits_deg") or {}).get("max_step") or 2.0)))
                    for _ in range(25):
                        if abs(pan) <= 0.05 and abs(tilt) <= 0.05:
                            break
                        dyaw = max(-max_step, min(max_step, -pan))
                        dpitch = max(-max_step, min(max_step, -tilt))
                        with self.st.lock:
                            seq = self.st.esp_servo_seq
                            self.st.esp_servo_seq += 1
                        pkt = {
                            "msg_type": "servo_delta", "seq": seq, "ts_ms": now_ms(),
                            "dx_norm": 0.0, "dy_norm": 0.0,
                            "yaw_delta_deg": round(dyaw, 3), "pitch_delta_deg": round(dpitch, 3),
                            "in_box60": True, "conf": 1.0, "state": "TRACKING",
                        }
                        _send_udp_json(host, udp_port, pkt, wait_reply_s=0.0)
                        pan += dyaw
                        tilt += dpitch
                        steps_sent += 1
                        time.sleep(0.035)
            servo_state = _http_get_json(host, http_port, "/api/servo", timeout=1.2)
            self.st.record_traj_event("viewpoint", viewpoint="home", time_ms=time_ms)
            self.st.add_log(
                "esp", True,
                f"一键归零指令已立刻下发 ({mode_used}, {time_ms}ms)",
                {"udp_reply": reply, "servo": servo_state.get("data")},
            )
            self._send_json(200, {
                "ok": True,
                "mode": mode_used,
                "steps_sent": steps_sent,
                "tracking_enabled": False,
                "udp_reply": reply,
                "servo": servo_state,
            })
            return

        if path == "/api/esp/viewpoint":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            vp = str(body.get("viewpoint", "home")).strip().lower()
            time_ms = max(600, min(6000, int(body.get("time_ms", 2200 if vp == "home" else 1400))))
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            # 正面/侧面机位走工作台安全圆弧换面与已标定正侧面配置，彻底替代旧写死硬冲角度！
            if vp in ("front", "side") and not body.get("legacy_esp_vp", False):
                try:
                    res_fs = self.st.start_face_switch(target=vp)
                    self._send_json(200, {"ok": True, "viewpoint": vp, "via_face_switch": True, **res_fs})
                except Exception as exc:
                    self._send_json(200, {"ok": False, "error": str(exc), "message": str(exc)})
                return
            pkt = {"msg_type": "move_to_viewpoint", "viewpoint": vp, "time_ms": time_ms}
            res_udp = _send_udp_json(host, udp_port, pkt, wait_reply_s=0.35)
            servo_state = _http_get_json(host, http_port, "/api/servo", timeout=1.2)
            self.st.record_traj_event("viewpoint", viewpoint=vp, time_ms=time_ms)
            self.st.add_log("esp", True, f"切换固定机位: {vp} ({time_ms}ms)", {"udp_reply": res_udp["reply"]})
            self._send_json(200, {"ok": True, "viewpoint": vp, "udp_reply": res_udp["reply"], "servo": servo_state})
            return

        if path == "/api/esp/stop":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            self.st.stop_traj_play()
            self.st.stop_limit_probe()
            self.st.stop_depth_scan()
            self.st.stop_front_side_workflow()
            self.st.stop_pose_goto()
            self.st.stop_gentle_home()
            self.st.set_tracking_enabled(False, host=host, udp_port=udp_port, log=False, user_explicit=True)
            self.st.record_traj_event("stop")
            res_stop = _send_udp_json(host, udp_port, {"msg_type": "stop"}, wait_reply_s=0.2)
            with self.st.lock:
                seq = self.st.esp_servo_seq
                self.st.esp_servo_seq += 1
            hold_pkt = {
                "msg_type": "servo_delta",
                "seq": seq,
                "ts_ms": now_ms(),
                "dx_norm": 0.0,
                "dy_norm": 0.0,
                "yaw_delta_deg": 0.0,
                "pitch_delta_deg": 0.0,
                "in_box60": False,
                "conf": 0.0,
                "state": "OCCLUDED_HOLD",
            }
            _send_udp_json(host, udp_port, hold_pkt, wait_reply_s=0.0)
            servo_state = _http_get_json(host, http_port, "/api/servo", timeout=1.0)
            self.st.add_log("esp", True, "急停 / HOLD 指令已发送（并已关闭跟随开关）", {"udp_reply": res_stop["reply"]})
            self._send_json(200, {"ok": True, "tracking_enabled": self.st.esp_tracking_enabled, "udp_reply": res_stop["reply"], "servo": servo_state})
            return

        if path == "/api/esp/read_state":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            res_udp = _send_udp_json(host, udp_port, {"msg_type": "read_state", "sync": False}, wait_reply_s=0.4)
            rep = res_udp["reply"]
            ok = isinstance(rep, dict) and rep.get("ok") is True
            if ok:
                real = rep.get("real_pwm") or rep.get("cmd_pwm")
                if isinstance(real, list):
                    with self.st.lock:
                        for i in range(min(6, len(real))):
                            if real[i] is not None:
                                self.st.last_real_pwm[i] = int(real[i])
            self.st.add_log("esp", ok, "读取机械臂真实电机角度" + ("成功" if ok else "（无回包）"), rep)
            self._send_json(200, {"ok": ok, "udp_reply": rep, "limits": self.st.limits_state()})
            return

        if path == "/api/esp/vision_test":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_vision_port") or 9000)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST"})
                return
            with self.st.lock:
                seq = self.st.esp_vision_seq
                self.st.esp_vision_seq += 1
            pkt = {
                "type": "vision_feedback",
                "version": 2,
                "task_id": str(body.get("task_id", "T001")),
                "session_id": "wb1",
                "target_id": str(body.get("target_id", "BOX01")),
                "seq": seq,
                "observation_id": f"wb1-{seq}",
                "dx": float(body.get("dx", 0.03)),
                "dy": float(body.get("dy", -0.02)),
                "Roll": float(body.get("Roll", 0.0)),
                "Pitch": float(body.get("Pitch", 2.5)),
                "Yaw": float(body.get("Yaw", -1.5)),
                "area_ratio": float(body.get("area_ratio", 0.125)),
                "visible": True,
                "identity_ok": True,
                "confidence": 0.94,
                "clipped": False,
                "valid": True,
                "pose_valid": True,
                "age_ms": 35,
            }
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.sendto(json.dumps(pkt, separators=(",", ":")).encode("utf-8"), (host, udp_port))
            finally:
                sock.close()
            time.sleep(0.04)
            vision_state = _http_get_json(host, http_port, "/api/vision", timeout=1.5)
            self.st.add_log("esp", True, f"UDP 9000 发送 vision_feedback v2 测试包 (seq={seq})", pkt)
            self._send_json(200, {"ok": True, "packet": pkt, "vision": vision_state})
            return

        self._send_json(404, {"ok": False, "error": "UNKNOWN_API"})


class _WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="双机通信机械臂 — 本机视觉工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8899, help="监听端口（默认 8899）")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args(argv)

    state = WorkbenchState()
    httpd = _WorkbenchServer((args.host, int(args.port)), WorkbenchHandler)
    httpd.wb_state = state  # type: ignore[attr-defined]
    url = f"http://{args.host}:{httpd.server_address[1]}/"
    print(f"视觉工作台已启动: {url}", flush=True)
    if args.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\n正在关闭工作台...", flush=True)
    finally:
        state.stop_live()
        state.stop_mock()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
