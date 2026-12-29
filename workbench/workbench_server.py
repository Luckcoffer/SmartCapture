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
    "4": [1100, 1900],
    "5": [1100, 1900],
}
AXIS_NAMES: Dict[int, str] = {
    0: "0号底座",
    1: "1号大臂",
    2: "2号小臂",
    3: "3号腕部",
    4: "4号末端",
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
except Exception:
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    multiview_depth = None  # type: ignore[assignment]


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

        # 机械臂一键换面 & 自动正侧面连拍导出成片
        self.face_switch_job: Dict[str, Any] = {
            "running": False,
            "current_face": "front",
            "last_orbit": None,
            "message": "当前：正面基准",
            "error": None,
        }
        self._face_stop_event = threading.Event()
        self.front_side_job: Dict[str, Any] = {
            "running": False,
            "stage": "idle",
            "message": "空闲",
            "run_name": None,
            "front_clip": None,
            "side_clip": None,
            "final_clip": None,
            "error": None,
        }
        self._front_side_stop_event = threading.Event()

        # Activity logs
        self.logs: Deque[Dict[str, Any]] = collections.deque(maxlen=120)
        self.add_log("system", True, "视觉工作台已就绪", {"runs_dir": str(RUNS_DIR)})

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
            tgt = max(520.0, min(2480.0, tgt))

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
                summary = minicam_lib.record_clip(
                    client,
                    task_id,
                    segment_id,
                    max_duration_ms=duration_ms,
                    stop_after_ms=duration_ms,
                    run_dir=run_dir,
                    logger=logger,
                    use_ffprobe=effective_ffprobe,
                )
                with self.lock:
                    self.record_job["running"] = False
                    self.record_job["finished_ms"] = now_ms()
                    self.record_job["result"] = summary
                ok = bool(summary.get("ok"))
                self.add_log(
                    "record",
                    ok,
                    f"一键录制{'成功' if ok else '失败'}: state={summary.get('state')} reason={summary.get('fail_reason') or 'OK'}",
                    {
                        "task_id": task_id,
                        "segment_id": segment_id,
                        "state": summary.get("state"),
                        "fail_reason": summary.get("fail_reason"),
                        "file": summary.get("file"),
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
        url = str(self.config.get("vision_url") or "http://127.0.0.1:8091").strip().rstrip("/")
        if not url:
            return {"ok": False, "error": "NO_VISION_URL"}
        try:
            with urllib.request.urlopen(url + "/result.json", timeout=0.45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return {"ok": True, "url": url, "data": data}
        except Exception as exc:
            return {"ok": False, "url": url, "error": str(exc)}

    def _grab_upright_frame(self) -> tuple[Optional[Any], Dict[str, Any]]:
        """获取一张已按 rotation 摆正的 BGR 图像帧（优先复用实时预览流，否则主动 snap）。"""
        if cv2 is None or np is None:
            raise RuntimeError("本机未安装 OpenCV/NumPy，无法解码图像")
        jpeg, meta = self.latest_frame()
        if not jpeg:
            r, frame_obj = self.client.preview_snap()
            if r.error or r.status != 200 or not frame_obj or not frame_obj.jpeg:
                raise RuntimeError(f"无法获取拍摄端画面: {r.error or r.status}")
            jpeg = frame_obj.jpeg
            meta = {
                "seq": frame_obj.seq,
                "rotation": frame_obj.rotation,
                "width": frame_obj.width,
                "height": frame_obj.height,
            }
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

    def start_face_switch(self, target: str = "side", mode: str = "orbit",
                          yaw_deg: float = -26.0, shoulder_deg: float = -6.0,
                          elbow_deg: float = 5.0, wrist_deg: float = -3.0,
                          cam_yaw_deg: float = 14.0, resume_tracking: bool = True) -> Dict[str, Any]:
        """一键五轴协同换面（正面 ↔ 侧面）：绕拍换面或切预设侧面机位，保护大手机框。"""
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        http_port = int(self.config.get("esp_port") or 8080)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        target = "front" if str(target).lower() == "front" else "side"
        with self.lock:
            if self.face_switch_job.get("running"):
                raise RuntimeError("正在换面运动中，请稍候")
            self._face_stop_event.clear()
            self.face_switch_job["running"] = True
            self.face_switch_job["error"] = None
            self.face_switch_job["message"] = f"正在五轴平滑换面 → {'侧面' if target == 'side' else '正面'}…"
            prev_orbit = self.face_switch_job.get("last_orbit")

        def _worker() -> None:
            try:
                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": False}, wait_reply_s=0.35)
                with self.lock:
                    self.esp_tracking_enabled = False
                if mode == "viewpoint":
                    _send_udp_json(host, udp_port, {"msg_type": "move_to_viewpoint", "viewpoint": target, "time_ms": 1500}, wait_reply_s=0.5)
                    self._face_stop_event.wait(1.9)
                elif target == "side":
                    moves = [
                        (1, +4.0, 420),
                        (0, float(yaw_deg), 500),
                        (4, float(cam_yaw_deg), 450),
                        (1, float(shoulder_deg) - 4.0, 480),
                        (2, float(elbow_deg), 480),
                        (3, float(wrist_deg), 420),
                    ]
                    self._smooth_axis_moves(host, udp_port, http_port, moves, self._face_stop_event)
                    with self.lock:
                        self.face_switch_job["last_orbit"] = {
                            "yaw_deg": float(yaw_deg),
                            "shoulder_deg": float(shoulder_deg),
                            "elbow_deg": float(elbow_deg),
                            "wrist_deg": float(wrist_deg),
                            "cam_yaw_deg": float(cam_yaw_deg),
                        }
                else:
                    orb = prev_orbit or {
                        "yaw_deg": float(yaw_deg),
                        "shoulder_deg": float(shoulder_deg),
                        "elbow_deg": float(elbow_deg),
                        "wrist_deg": float(wrist_deg),
                        "cam_yaw_deg": float(cam_yaw_deg),
                    }
                    moves = [
                        (3, -orb["wrist_deg"], 420),
                        (2, -orb["elbow_deg"], 480),
                        (1, -orb["shoulder_deg"], 480),
                        (4, -orb["cam_yaw_deg"], 450),
                        (0, -orb["yaw_deg"], 500),
                    ]
                    self._smooth_axis_moves(host, udp_port, http_port, moves, self._face_stop_event)
                if not self._face_stop_event.is_set():
                    if resume_tracking:
                        _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": True}, wait_reply_s=0.35)
                        with self.lock:
                            self.esp_tracking_enabled = True
                    with self.lock:
                        self.face_switch_job["current_face"] = target
                        self.face_switch_job["message"] = f"已切换至{'侧面' if target == 'side' else '正面'}视角"
                    self.add_log("esp", True, f"五轴协同换面完成 → {'侧面' if target == 'side' else '正面'}")
            except Exception as exc:
                with self.lock:
                    self.face_switch_job["error"] = str(exc)
                    self.face_switch_job["message"] = f"换面异常: {exc}"
                self.add_log("esp", False, f"换面异常: {exc}")
            finally:
                with self.lock:
                    self.face_switch_job["running"] = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "face_switch": dict(self.face_switch_job)}

    @staticmethod
    def _concat_mp4_files(clips: List[Path], out_mp4: Path) -> str:
        """拼接多段 MP4：优先使用 ffmpeg，无 ffmpeg 时自动回退 OpenCV VideoWriter 导出。"""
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
        target_size = None
        try:
            for clip in clips:
                cap = cv2.VideoCapture(str(clip))
                fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                if fps < 5.0 or fps > 120.0:
                    fps = 30.0
                while True:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    if writer is None:
                        h, w = frame.shape[:2]
                        target_size = (w, h)
                        writer = cv2.VideoWriter(str(out_mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, target_size)
                    elif (frame.shape[1], frame.shape[0]) != target_size:
                        frame = cv2.resize(frame, target_size)
                    writer.write(frame)
                cap.release()
        finally:
            if writer is not None:
                writer.release()
        if not out_mp4.exists() or out_mp4.stat().st_size < 1000:
            raise RuntimeError("OpenCV 导出拼接 MP4 失败")
        return "opencv_mp4v"

    def stop_front_side_workflow(self) -> Dict[str, Any]:
        self._front_side_stop_event.set()
        self._face_stop_event.set()
        with self.lock:
            self.front_side_job["running"] = False
            self.front_side_job["stage"] = "stopped"
            self.front_side_job["message"] = "已手动停止正侧面连拍流程"
        return dict(self.front_side_job)

    def start_front_side_workflow(self, task_id: str = "", front_sec: float = 4.0,
                                  side_sec: float = 4.0, side_mode: str = "orbit",
                                  yaw_deg: float = -26.0, cam_yaw_deg: float = 14.0) -> Dict[str, Any]:
        """一键自动正侧面连拍 + 五轴换面 + 拼接导出成片 MP4。"""
        host = str(self.config.get("esp_host") or "").strip()
        udp_port = int(self.config.get("esp_udp_servo_port") or 9876)
        http_port = int(self.config.get("esp_port") or 8080)
        if not host:
            raise ValueError("请先填写或发现 ESP32 IP")
        task_id = task_id.strip() or f"fs_{time.strftime('%Y%m%d_%H%M%S')}"
        front_ms = max(2500, min(20000, int(float(front_sec) * 1000)))
        side_ms = max(2500, min(20000, int(float(side_sec) * 1000)))

        with self.lock:
            if self.front_side_job.get("running"):
                raise RuntimeError("正侧面自动连拍任务正在运行")
            self._front_side_stop_event.clear()
            self.front_side_job = {
                "running": True,
                "stage": "init",
                "message": "准备开始正侧面自动连拍…",
                "run_name": f"front_side_{time.strftime('%Y%m%d_%H%M%S')}",
                "front_clip": None,
                "side_clip": None,
                "final_clip": None,
                "error": None,
            }
            run_name = self.front_side_job["run_name"]

        def _wf() -> None:
            run_dir = RUNS_DIR / run_name
            run_dir.mkdir(parents=True, exist_ok=True)
            try:
                # 1) 暂停追踪并录制正面
                with self.lock:
                    self.front_side_job.update(stage="record_front", message=f"① 正在录制正面原片 ({front_ms/1000:.1f}s)…")
                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": False}, wait_reply_s=0.35)
                time.sleep(0.3)
                r_front = self.client.record_clip(task_id=task_id, segment_id="front", duration_ms=front_ms, out_dir=run_dir / "front")
                if not r_front.get("ok"):
                    raise RuntimeError(f"正面录制失败: {r_front.get('fail_reason') or r_front.get('detail')}")
                front_path = Path(r_front["file"]["path"])
                with self.lock:
                    self.front_side_job["front_clip"] = f"{run_name}/front/{front_path.name}"
                if self._front_side_stop_event.is_set():
                    return

                # 2) 五轴平滑换面到侧面
                with self.lock:
                    self.front_side_job.update(stage="switch_side", message="② 机械臂五轴平滑换面 → 侧面…")
                if side_mode == "viewpoint":
                    _send_udp_json(host, udp_port, {"msg_type": "move_to_viewpoint", "viewpoint": "side", "time_ms": 1500}, wait_reply_s=0.5)
                    self._front_side_stop_event.wait(2.0)
                else:
                    self._smooth_axis_moves(
                        host, udp_port, http_port,
                        [(1, +4.0, 420), (0, float(yaw_deg), 500), (4, float(cam_yaw_deg), 450),
                         (1, -10.0, 480), (2, +5.0, 480), (3, -3.0, 420)],
                        self._front_side_stop_event,
                    )
                if self._front_side_stop_event.is_set():
                    return

                # 3) 短暂开启视觉跟踪自动对准侧面，再暂停稳拍
                with self.lock:
                    self.front_side_job.update(stage="align_side", message="③ 视觉自动对准侧面中 (2.5s)…")
                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": True}, wait_reply_s=0.35)
                if self._front_side_stop_event.wait(2.5):
                    return
                _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": False}, wait_reply_s=0.35)
                time.sleep(0.35)

                # 4) 录制侧面
                with self.lock:
                    self.front_side_job.update(stage="record_side", message=f"④ 正在录制侧面原片 ({side_ms/1000:.1f}s)…")
                r_side = self.client.record_clip(task_id=task_id, segment_id="side", duration_ms=side_ms, out_dir=run_dir / "side")
                if not r_side.get("ok"):
                    raise RuntimeError(f"侧面录制失败: {r_side.get('fail_reason') or r_side.get('detail')}")
                side_path = Path(r_side["file"]["path"])
                with self.lock:
                    self.front_side_job["side_clip"] = f"{run_name}/side/{side_path.name}"

                # 5) 安全退回正面并拼接导出成片
                with self.lock:
                    self.front_side_job.update(stage="export", message="⑤ 机械臂安全回位 & 拼接导出正侧面成片 MP4…")
                if side_mode == "viewpoint":
                    _send_udp_json(host, udp_port, {"msg_type": "move_to_viewpoint", "viewpoint": "front", "time_ms": 1500}, wait_reply_s=0.5)
                else:
                    self._smooth_axis_moves(
                        host, udp_port, http_port,
                        [(3, +3.0, 420), (2, -5.0, 480), (1, +6.0, 480), (4, -float(cam_yaw_deg), 450), (0, -float(yaw_deg), 500)],
                        self._front_side_stop_event,
                    )

                final_mp4 = run_dir / f"final_{task_id}.mp4"
                enc_mode = self._concat_mp4_files([front_path, side_path], final_mp4)
                (run_dir / "summary.json").write_text(json.dumps({
                    "ok": True,
                    "state": "FRONT_SIDE_DONE",
                    "task_id": task_id,
                    "segment_id": "front+side",
                    "encoder": enc_mode,
                    "front": str(front_path),
                    "side": str(side_path),
                    "final": str(final_mp4),
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                with self.lock:
                    self.front_side_job.update(
                        stage="done",
                        final_clip=f"{run_name}/{final_mp4.name}",
                        message=f"✅ 正侧面连拍成片已导出 ({final_mp4.name}, {enc_mode})",
                    )
                self.add_log("workflow", True, f"正侧面连拍完成并导出 {final_mp4.name}", {"final": str(final_mp4), "encoder": enc_mode})
            except Exception as exc:
                with self.lock:
                    self.front_side_job.update(stage="error", error=str(exc), message=f"❌ 正侧面连拍失败: {exc}")
                self.add_log("workflow", False, f"正侧面连拍失败: {exc}")
            finally:
                with self.lock:
                    self.front_side_job["running"] = False

        threading.Thread(target=_wf, daemon=True).start()
        return {"ok": True, "workflow": dict(self.front_side_job)}

    # ------------------------------------------------------------------ Runs browser

    def list_runs(self, limit: int = 30) -> List[Dict[str, Any]]:
        if not RUNS_DIR.exists():
            return []
        entries = []
        dirs = [p for p in RUNS_DIR.iterdir() if p.is_dir()]
        dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for d in dirs[:limit]:
            item: Dict[str, Any] = {
                "name": d.name,
                "mtime_ms": int(d.stat().st_mtime * 1000),
                "ok": None,
                "state": None,
                "fail_reason": None,
                "task_id": None,
                "segment_id": None,
                "clip": None,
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
                except Exception:
                    pass
            for mp4 in d.glob("*.mp4"):
                item["clip"] = f"{d.name}/{mp4.name}"
                item["clip_bytes"] = mp4.stat().st_size
                break
            for jpg in d.glob("*.jpg"):
                item["preview"] = f"{d.name}/{jpg.name}"
                break
            entries.append(item)
        return entries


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
                "front_side": dict(self.st.front_side_job),
                "server_time_ms": now_ms(),
            })
            return

        if path == "/api/vision/live":
            self._send_json(200, self.st.fetch_live_vision())
            return

        if path == "/api/depth/state":
            self._send_json(200, {"ok": True, **self.st.depth_state()})
            return

        if path == "/api/workflow/front_side/status":
            self._send_json(200, {
                "ok": True,
                "workflow": dict(self.st.front_side_job),
                "face_switch": dict(self.st.face_switch_job),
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
            self._send_json(200, {"ok": True, "runs": self.st.list_runs()})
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
                ctype = "application/octet-stream"
            if ctype == "application/json" or ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            self._send_bytes(200, target.read_bytes(), ctype)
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
            try:
                rid, req_body, r, data = self.st.client.start(task_id, segment_id, max_duration_ms=max_ms)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "fail_reason": "INVALID_ARG", "detail": str(exc)})
                return
            ok = bool(r.error is None and r.status == 200 and isinstance(data, dict)
                      and data.get("accepted") is True and data.get("state") == "RECORDING")
            self.st.add_log(
                "minicam",
                ok,
                f"手动开始录制 {'成功' if ok else '失败'} ({task_id}/{segment_id})",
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
            self.st.add_log(
                "minicam",
                ok,
                f"拉取原片 {'成功' if ok else '失败'} ({task_id}/{segment_id})",
                result,
            )
            self._send_json(200, {
                "ok": ok,
                "file": result,
                "clip_url": f"/api/runs/file?path={urllib.parse.quote(f'{run_dir.name}/{segment_id}.mp4')}" if ok else None,
            })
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

        if path == "/api/esp/switch_face":
            try:
                res = self.st.start_face_switch(
                    target=str(body.get("target", "side")),
                    mode=str(body.get("mode", "orbit")),
                    yaw_deg=float(body.get("yaw_deg", -26.0)),
                    shoulder_deg=float(body.get("shoulder_deg", -6.0)),
                    elbow_deg=float(body.get("elbow_deg", 5.0)),
                    wrist_deg=float(body.get("wrist_deg", -3.0)),
                    cam_yaw_deg=float(body.get("cam_yaw_deg", 14.0)),
                    resume_tracking=bool(body.get("resume_tracking", True)),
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
            res_udp = _send_udp_json(host, udp_port, {"msg_type": "tracking", "enable": enable}, wait_reply_s=0.4)
            ok = isinstance(res_udp["reply"], dict) and res_udp["reply"].get("ok") is True
            if ok:
                with self.st.lock:
                    self.st.esp_tracking_enabled = enable
            self.st.add_log("esp", ok, f"视觉跟踪已{'开启' if enable else '关闭'}" + ("" if ok else "（ESP32 无回包）"), res_udp["reply"])
            self._send_json(200, {
                "ok": ok,
                "enable": enable,
                "tracking_enabled": self.st.esp_tracking_enabled,
                "udp_reply": res_udp["reply"],
            })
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
            time_ms = max(300, min(5000, int(body.get("time_ms", 1200))))
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
                return
            # 1) 优先发送 esp32_udp_arm.py 的安全归零指令 move_to_viewpoint(home)
            vp_pkt = {"msg_type": "move_to_viewpoint", "viewpoint": "home", "time_ms": time_ms}
            res_udp = _send_udp_json(host, udp_port, vp_pkt, wait_reply_s=0.55)
            reply = res_udp["reply"]
            mode_used = "move_to_viewpoint"
            steps_sent = 0
            # 2) 若未收到回包（如运行 esp/heartbeat 固件），则自动按 /api/servo 当前目标角分步归零到 (0, 0)
            if not (isinstance(reply, dict) and reply.get("ok") is True):
                mode_used = "servo_delta_zero"
                cur = _http_get_json(host, http_port, "/api/servo", timeout=1.5)
                if cur.get("ok") and isinstance(cur.get("data"), dict):
                    tdeg = cur["data"].get("target_deg") or {}
                    pan = float(tdeg.get("pan") or 0.0)
                    tilt = float(tdeg.get("tilt") or 0.0)
                    max_step = float((cur["data"].get("limits_deg") or {}).get("max_step") or 2.0)
                    max_step = max(0.5, min(2.0, max_step))
                    for _ in range(25):
                        if abs(pan) <= 0.05 and abs(tilt) <= 0.05:
                            break
                        dyaw = max(-max_step, min(max_step, -pan))
                        dpitch = max(-max_step, min(max_step, -tilt))
                        with self.st.lock:
                            seq = self.st.esp_servo_seq
                            self.st.esp_servo_seq += 1
                        pkt = {
                            "msg_type": "servo_delta",
                            "seq": seq,
                            "ts_ms": now_ms(),
                            "dx_norm": 0.0,
                            "dy_norm": 0.0,
                            "yaw_delta_deg": round(dyaw, 3),
                            "pitch_delta_deg": round(dpitch, 3),
                            "in_box60": True,
                            "conf": 1.0,
                            "state": "TRACKING",
                        }
                        _send_udp_json(host, udp_port, pkt, wait_reply_s=0.0)
                        pan += dyaw
                        tilt += dpitch
                        steps_sent += 1
                        time.sleep(0.035)
            servo_state = _http_get_json(host, http_port, "/api/servo", timeout=1.5)
            self.st.record_traj_event("viewpoint", viewpoint="home", time_ms=time_ms)
            self.st.add_log(
                "esp",
                True,
                f"机械臂/云台归零指令已发送 ({mode_used}" + (f", {steps_sent} 步)" if steps_sent else ")"),
                {"udp_reply": reply, "servo": servo_state.get("data")},
            )
            self._send_json(200, {
                "ok": True,
                "mode": mode_used,
                "steps_sent": steps_sent,
                "udp_reply": reply,
                "servo": servo_state,
            })
            return

        if path == "/api/esp/viewpoint":
            host = str(body.get("host") or self.st.config.get("esp_host") or "").strip()
            udp_port = int(body.get("udp_port") or self.st.config.get("esp_udp_servo_port") or 9876)
            http_port = int(body.get("http_port") or self.st.config.get("esp_port") or 8080)
            vp = str(body.get("viewpoint", "home")).strip().lower()
            time_ms = max(300, min(5000, int(body.get("time_ms", 1200))))
            if not host:
                self._send_json(200, {"ok": False, "error": "NO_ESP_HOST", "message": "请先填写或发现 ESP32 IP"})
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
            self.st.add_log("esp", True, "急停 / HOLD 指令已发送", {"udp_reply": res_stop["reply"]})
            self._send_json(200, {"ok": True, "udp_reply": res_stop["reply"], "servo": servo_state})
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
