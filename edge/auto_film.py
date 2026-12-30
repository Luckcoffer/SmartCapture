#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全自动正侧面商品拍摄与成片导出调度器（运行于 K40 Pro Termux）
================================================================================
完整闭环流程：
  1. [WAIT_AND_ALIGN] 监听本机视觉服务 (http://127.0.0.1:8091/result.json)，
     配合 ESP32 实时多关节视觉追踪将目标盒拉到画面中心；
     利用四角点 (face_corners_px) 与商品框 (bbox) 判断当前对准的面是正面 (front) 还是侧面 (side)，
     并检查正对对称度、居中度与清晰度，稳定满足阈值后自动进入拍摄。
  2. [RECORD_FACE_1] 暂停微调防抖动，调用 MiniCam 真机录像并校验回执与 SHA-256，下载第 1 面原片。
  3. [SWITCH_TO_FACE_2] 机械臂以安全分步平滑运镜（每步 <= 8°，不猛扭末端大手机框）切换到第 2 面视角
     （或按 --side-mode=wait_turn 等待人工转盒），开启视觉追踪自动居中对准第 2 面并判别面型。
  4. [RECORD_FACE_2] 暂停微调防抖动，调用 MiniCam 录制第 2 面原片并校验下载。
  5. [RETURN & PRODUCE] 机械臂安全回位，自动按“正面 → 侧面”顺序调用 edge_pipeline.py produce
     进行清晰段滑动窗口选段 + ffmpeg 裁剪拼接，导出最终可播放视频 final_<task_id>.mp4 并同步到
     /sdcard/Download/SmartCapture/。
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ==================== 1. 拍摄面几何分析与正/侧面判断 ====================
def _dist(p1: List[float], p2: List[float]) -> float:
    return math.hypot(float(p2[0]) - float(p1[0]), float(p2[1]) - float(p1[1]))


def analyze_face_observation(
    obs: Dict[str, Any],
    front_aspect_min: float = 0.50,
    align_tol: float = 0.12,
    min_sharp: float = 20.0,
    min_area: float = 0.015,
    min_sym: float = 0.72,
) -> Dict[str, Any]:
    """
    从视觉观测 JSON 中提取当前拍摄面的几何特征并判断正/侧面及对准状态。
    返回字典包含:
      - visible, confirmed, centered, sharp_ok, area_ok, face_aligned
      - has_quad, face_w, face_h, aspect, lr_sym, tb_sym, skew_side, tilt_deg
      - face_label ("front" | "side" | "unknown")
    """
    visible = bool(obs.get("visible")) and (obs.get("bbox") is not None)
    age = obs.get("result_age_ms")
    fresh = (age is not None) and (age < 400)
    confirmed = visible and fresh and (obs.get("identity_state") == "confirmed")

    dx = obs.get("dx")
    dy = obs.get("dy")
    sharp = float(obs.get("laplacian_var") or 0.0)
    area = float(obs.get("area_ratio") or 0.0)
    tilt = obs.get("tilt_deg")

    if not visible:
        return {
            "visible": False,
            "confirmed": False,
            "centered": False,
            "sharp_ok": False,
            "area_ok": False,
            "face_aligned": False,
            "has_quad": False,
            "face_w": 0.0,
            "face_h": 0.0,
            "aspect": 0.0,
            "lr_sym": 0.0,
            "tb_sym": 0.0,
            "skew_side": None,
            "tilt_deg": None,
            "face_label": "unknown",
            "dx": dx,
            "dy": dy,
            "sharp": sharp,
            "area_ratio": area,
        }

    corners = obs.get("face_corners_px")
    has_quad = isinstance(corners, list) and len(corners) == 4
    if has_quad:
        tl, tr, br, bl = corners
        w_top = _dist(tl, tr)
        w_bot = _dist(bl, br)
        h_left = _dist(tl, bl)
        h_right = _dist(tr, br)
        face_w = 0.5 * (w_top + w_bot)
        face_h = 0.5 * (h_left + h_right)
        lr_sym = min(h_left, h_right) / max(h_left, h_right, 1e-6)
        tb_sym = min(w_top, w_bot) / max(w_top, w_bot, 1e-6)
        skew_side = "left" if h_left > h_right * 1.04 else ("right" if h_right > h_left * 1.04 else "level")
    else:
        _, _, bw, bh = obs["bbox"]
        face_w = float(bw)
        face_h = float(bh)
        lr_sym = 1.0
        tb_sym = 1.0
        skew_side = "level"

    aspect = face_w / max(face_h, 1.0)
    centered = (dx is not None) and (dy is not None) and (abs(float(dx)) <= align_tol) and (abs(float(dy)) <= align_tol)
    sharp_ok = sharp >= min_sharp
    area_ok = area >= min_area
    sym_ok = (not has_quad) or (lr_sym >= min_sym)

    # 基于面宽高比初步区分正面（较宽）与侧面（较窄）；若画面同时存在姿态 Yaw 则辅助参考
    yaw_deg = obs.get("Yaw")
    face_label = "front" if aspect >= front_aspect_min else "side"
    if isinstance(yaw_deg, (int, float)) and abs(yaw_deg) >= 35.0:
        face_label = "side"

    face_aligned = bool(confirmed and centered and sharp_ok and area_ok and sym_ok)
    return {
        "visible": True,
        "confirmed": confirmed,
        "centered": centered,
        "sharp_ok": sharp_ok,
        "area_ok": area_ok,
        "face_aligned": face_aligned,
        "has_quad": has_quad,
        "face_w": round(face_w, 2),
        "face_h": round(face_h, 2),
        "aspect": round(aspect, 4),
        "lr_sym": round(lr_sym, 4),
        "tb_sym": round(tb_sym, 4),
        "skew_side": skew_side,
        "tilt_deg": tilt,
        "face_label": face_label,
        "dx": dx,
        "dy": dy,
        "sharp": round(sharp, 2),
        "area_ratio": round(area, 5),
    }


def assign_front_and_side(
    face1: Dict[str, Any],
    clip1: Path,
    face2: Dict[str, Any],
    clip2: Path,
    keep_order: bool = False,
) -> Tuple[Path, Path, str]:
    """
    根据两段拍摄面的几何特征自动确认哪一段是正面、哪一段是侧面，
    确保最终导出视频严格按“正面 → 侧面”顺序拼接。
    """
    if keep_order:
        return clip1, clip2, "keep_capture_order (clip1=front, clip2=side)"

    l1 = face1.get("face_label", "unknown")
    l2 = face2.get("face_label", "unknown")
    a1 = float(face1.get("aspect") or 0.0)
    a2 = float(face2.get("aspect") or 0.0)
    ar1 = float(face1.get("area_ratio") or 0.0)
    ar2 = float(face2.get("area_ratio") or 0.0)

    # 仅当第 1 面明确偏窄(side)且第 2 面明确更宽(front)时交换顺序
    if l1 == "side" and l2 == "front" and a2 > a1 * 1.15:
        return clip2, clip1, f"auto_swapped (clip2 wider aspect {a2:.2f} > {a1:.2f}; clip2=front, clip1=side)"
    if a1 > 0 and a2 > a1 * 1.35 and ar2 > ar1 * 1.15:
        return clip2, clip1, f"auto_swapped_by_geometry (clip2 aspect={a2:.2f}, area={ar2:.3f} > clip1)"
    return clip1, clip2, f"capture_order (clip1=front aspect={a1:.2f}, clip2=side aspect={a2:.2f})"


# ==================== 2. ESP32 UDP 安全控制客户端 ====================
class ArmController:
    """与 ESP32 (UDP 9876) 通信，所有多轴切换采用小步长慢速安全移动（保护末端大手机框）。"""

    def __init__(self, host: str, port: int = 9876, dry_run: bool = False):
        self.addr = (host, int(port))
        self.dry_run = dry_run
        self.seq = int(time.time() * 100)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(2.0)

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass

    def send(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self.seq = max(self.seq + 1, int(time.time() * 100))
        msg = dict(payload, seq=self.seq)
        if self.dry_run:
            print(f"[ARM dry-run] -> {msg}", flush=True)
            return {"ok": True, "dry_run": True, "real_pwm": [1500, 2000, 1550, 950, 1500, None]}
        data = json.dumps(msg).encode("utf-8")
        for attempt in range(2):
            self.sock.sendto(data, self.addr)
            try:
                resp, _ = self.sock.recvfrom(4096)
                return json.loads(resp.decode("utf-8", errors="replace"))
            except socket.timeout:
                if attempt == 1:
                    return {"ok": False, "error": "udp_timeout"}
        return {"ok": False, "error": "udp_timeout"}

    def set_tracking(self, enable: bool) -> Dict[str, Any]:
        return self.send({"msg_type": "tracking", "enable": bool(enable)})

    def stop(self) -> Dict[str, Any]:
        return self.send({"msg_type": "stop"})

    def read_state(self, sync: bool = True) -> Dict[str, Any]:
        return self.send({"msg_type": "read_state", "sync": bool(sync)})

    def move_axis_smooth(
        self, axis: int, total_deg: float, max_step_deg: float = 8.0, step_ms: int = 550
    ) -> List[Dict[str, Any]]:
        """把较大的单轴转角拆成每步 <= max_step_deg 的缓慢平滑步进，保护大手机框。"""
        replies: List[Dict[str, Any]] = []
        if abs(total_deg) < 0.5:
            return replies
        n_steps = max(1, int(math.ceil(abs(total_deg) / max_step_deg)))
        step = total_deg / n_steps
        for i in range(n_steps):
            r = self.send({
                "msg_type": "servo_axis",
                "axis": int(axis),
                "delta_deg": round(step, 2),
                "time_ms": int(step_ms),
                "state": "TRACKING",
            })
            replies.append(r)
            if not self.dry_run:
                time.sleep(step_ms / 1000.0 + 0.08)
        return replies

    def move_to_viewpoint(self, vp: str, time_ms: int = 1500) -> Dict[str, Any]:
        r = self.send({"msg_type": "move_to_viewpoint", "viewpoint": vp, "time_ms": int(time_ms)})
        if not self.dry_run:
            total = int(r.get("total_ms") or time_ms)
            time.sleep(total / 1000.0 + 0.4)
        return r

    def orbit_to_side(
        self,
        yaw_deg: float = -28.0,
        shoulder_deg: float = -8.0,
        elbow_deg: float = 6.0,
        wrist_deg: float = -4.0,
        cam_yaw_deg: float = 16.0,
    ) -> List[Dict[str, Any]]:
        """
        五轴协同安全绕拍换面（0底座 + 1大臂 + 2小臂 + 3腕部 + 4末端温和内扣）：
        1. 先略抬 1 号大臂 (+4°) 避障 → 分步缓慢转 0 号底座绕到侧面；
        2. 同步轻柔内扣 4 号末端（每步 <= 6°），使镜头始终对准商品侧面而不转丢目标；
        3. 1/2/3 号协同微调高度与俯仰角，平稳停靠在侧面拍摄机位。
        """
        log: List[Dict[str, Any]] = []
        print(
            f"[ARM] 五轴协同绕拍换面: yaw={yaw_deg:+.1f}°, sh={shoulder_deg:+.1f}°, "
            f"el={elbow_deg:+.1f}°, wr={wrist_deg:+.1f}°, cam4={cam_yaw_deg:+.1f}°",
            flush=True,
        )
        if abs(yaw_deg) >= 12.0:
            log.extend(self.move_axis_smooth(1, +4.0, max_step_deg=6.0, step_ms=450))
        log.extend(self.move_axis_smooth(0, yaw_deg, max_step_deg=8.0, step_ms=520))
        if abs(cam_yaw_deg) >= 1.0:
            log.extend(self.move_axis_smooth(4, cam_yaw_deg, max_step_deg=6.0, step_ms=480))
        net_sh = shoulder_deg - (4.0 if abs(yaw_deg) >= 12.0 else 0.0)
        if abs(net_sh) >= 1.0:
            log.extend(self.move_axis_smooth(1, net_sh, max_step_deg=6.0, step_ms=500))
        if abs(elbow_deg) >= 1.0:
            log.extend(self.move_axis_smooth(2, elbow_deg, max_step_deg=6.0, step_ms=500))
        if abs(wrist_deg) >= 1.0:
            log.extend(self.move_axis_smooth(3, wrist_deg, max_step_deg=5.0, step_ms=450))
        return log

    def return_from_side(
        self,
        yaw_deg: float = -28.0,
        shoulder_deg: float = -8.0,
        elbow_deg: float = 6.0,
        wrist_deg: float = -4.0,
        cam_yaw_deg: float = 16.0,
    ) -> List[Dict[str, Any]]:
        """与 orbit_to_side 严格逆序安全退回正面（先收 3/2/1/4，再转回 0 号底座，绝不横扫撞盒）。"""
        log: List[Dict[str, Any]] = []
        print("[ARM] 五轴安全逆序退回正面基准位...", flush=True)
        if abs(wrist_deg) >= 1.0:
            log.extend(self.move_axis_smooth(3, -wrist_deg, max_step_deg=5.0, step_ms=450))
        if abs(elbow_deg) >= 1.0:
            log.extend(self.move_axis_smooth(2, -elbow_deg, max_step_deg=6.0, step_ms=500))
        if abs(shoulder_deg) >= 1.0:
            log.extend(self.move_axis_smooth(1, -shoulder_deg, max_step_deg=6.0, step_ms=500))
        if abs(cam_yaw_deg) >= 1.0:
            log.extend(self.move_axis_smooth(4, -cam_yaw_deg, max_step_deg=6.0, step_ms=480))
        log.extend(self.move_axis_smooth(0, -yaw_deg, max_step_deg=8.0, step_ms=520))
        return log


# ==================== 3. 视觉轮询与对准等待 ====================
def fetch_vision(vision_url: str, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    try:
        with urllib.request.urlopen(vision_url.rstrip("/") + "/result.json", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def wait_for_face_alignment(
    vision_url: str,
    stage_name: str,
    hold_s: float = 1.2,
    timeout_s: float = 25.0,
    front_aspect_min: float = 0.50,
    align_tol: float = 0.12,
    min_sharp: float = 20.0,
    require_aspect_diff_from: Optional[float] = None,
    allow_visible_fallback_at_timeout: bool = False,
) -> Tuple[bool, Dict[str, Any]]:
    """
    等待视觉锁定盒子并稳定对准一个拍摄面。
    - 连续满足 face_aligned 达到 hold_s 秒即返回 (True, 汇总面特征)。
    - 若 require_aspect_diff_from 给定（wait_turn 模式），要求新面宽高比相对首面变化 >= 15% 或经过短暂转动。
    """
    t0 = time.monotonic()
    aligned_since: Optional[float] = None
    samples: List[Dict[str, Any]] = []
    last_print = 0.0
    last_good: Optional[Dict[str, Any]] = None

    while time.monotonic() - t0 < timeout_s:
        obs = fetch_vision(vision_url)
        now = time.monotonic()
        if obs is None:
            aligned_since = None
            samples.clear()
            if now - last_print >= 1.5:
                print(f"[{stage_name}] 无法连接本机视觉服务 {vision_url}/result.json，重试中...", flush=True)
                last_print = now
            time.sleep(0.15)
            continue

        info = analyze_face_observation(
            obs,
            front_aspect_min=front_aspect_min,
            align_tol=align_tol,
            min_sharp=min_sharp,
        )
        if info["visible"] and info["confirmed"]:
            last_good = info

        diff_ok = True
        if require_aspect_diff_from is not None and info["aspect"] > 0:
            ratio = info["aspect"] / max(require_aspect_diff_from, 1e-6)
            diff_ok = (ratio <= 0.85) or (ratio >= 1.18)

        if info["face_aligned"] and diff_ok:
            if aligned_since is None:
                aligned_since = now
            samples.append(info)
            held = now - aligned_since
            if held >= hold_s and len(samples) >= 3:
                # 汇总稳定期中位数特征
                med_aspect = sorted(s["aspect"] for s in samples)[len(samples) // 2]
                med_area = sorted(s["area_ratio"] for s in samples)[len(samples) // 2]
                med_sym = sorted(s["lr_sym"] for s in samples)[len(samples) // 2]
                med_sharp = sorted(s["sharp"] for s in samples)[len(samples) // 2]
                summary = dict(samples[-1])
                summary.update(
                    aspect=round(med_aspect, 4),
                    area_ratio=round(med_area, 5),
                    lr_sym=round(med_sym, 4),
                    sharp=round(med_sharp, 2),
                    face_label="front" if med_aspect >= front_aspect_min else "side",
                    held_s=round(held, 2),
                    sample_count=len(samples),
                )
                print(
                    f"[{stage_name}] 对准成功！判定面={summary['face_label']} "
                    f"宽高比={summary['aspect']:.2f} 正对度={summary['lr_sym']:.2f} "
                    f"dx={summary['dx']:+.3f} dy={summary['dy']:+.3f} 清晰度={summary['sharp']:.1f}",
                    flush=True,
                )
                return True, summary
        else:
            aligned_since = None
            samples.clear()

        if now - last_print >= 1.0:
            if info["visible"]:
                held_str = f"{now - aligned_since:.1f}/{hold_s:.1f}s" if aligned_since else "0.0s"
                print(
                    f"[{stage_name}] 跟拍对准中: face={info['face_label']} aspect={info['aspect']:.2f} "
                    f"sym={info['lr_sym']:.2f} dx={info['dx'] or 0:+.3f} dy={info['dy'] or 0:+.3f} "
                    f"sharp={info['sharp']:.0f} quad={info['has_quad']} hold={held_str}",
                    flush=True,
                )
            else:
                print(f"[{stage_name}] 搜索商品盒中... (已等待 {now - t0:.1f}s)", flush=True)
            last_print = now
        time.sleep(0.08)

    if allow_visible_fallback_at_timeout and last_good is not None:
        print(
            f"[{stage_name}] 对准超时({timeout_s:.1f}s)，目标已可见(face={last_good['face_label']}, "
            f"dx={last_good['dx']}, dy={last_good['dy']})，按降级继续拍摄。",
            flush=True,
        )
        return True, dict(last_good, fallback_timeout=True)

    return False, (last_good or {"visible": False, "face_label": "unknown", "aspect": 0.0, "area_ratio": 0.0})


# ==================== 4. MiniCam 录制 + 原片回收 + 剪辑导出 ====================
def record_one_face(
    camera_host: str,
    camera_port: int,
    camera_password: Optional[str],
    task_id: str,
    segment_id: str,
    duration_s: float,
    out_dir: Path,
    dry_run: bool = False,
) -> Tuple[Path, Dict[str, Any]]:
    """调用 minicam_lib.record_clip 真实录制并校验下载 MP4 原片。"""
    seg_dir = out_dir / f"rec_{segment_id}"
    seg_dir.mkdir(parents=True, exist_ok=True)
    if dry_run:
        fake = seg_dir / f"{segment_id}.mp4"
        fake.write_bytes(b"dry-run-mp4")
        print(f"[CAM dry-run] 模拟录制 {segment_id} ({duration_s}s) -> {fake}", flush=True)
        return fake, {"ok": True, "dry_run": True, "duration_ms": int(duration_s * 1000)}

    # 确保可导入 ~/minicam/minicam_lib.py
    minicam_dir = Path.home() / "minicam"
    if minicam_dir.is_dir() and str(minicam_dir) not in sys.path:
        sys.path.insert(0, str(minicam_dir))
    from minicam_lib import MiniCamClient, record_clip

    client = MiniCamClient(camera_host, int(camera_port), timeout=5.0, password=camera_password)
    print(f"[CAM] 开始真机录制 {segment_id}（时长 {duration_s:.1f}s，拍摄端 {camera_host}:{camera_port}）...", flush=True)
    summary = record_clip(
        client,
        task_id=task_id,
        segment_id=segment_id,
        run_dir=seg_dir,
        stop_after_ms=int(round(duration_s * 1000)),
        max_duration_ms=int(round((duration_s + 8.0) * 1000)),
        use_ffprobe=True,
    )
    if not summary.get("ok"):
        raise RuntimeError(
            f"MiniCam 录制 {segment_id} 失败: state={summary.get('state')} "
            f"fail_reason={summary.get('fail_reason')} detail={summary.get('error_detail')}"
        )
    mp4_path = seg_dir / f"{segment_id}.mp4"
    if not mp4_path.is_file() or mp4_path.stat().st_size == 0:
        raise RuntimeError(f"录制完成但未找到有效原片文件: {mp4_path}")
    print(
        f"[CAM] {segment_id} 录制并回收校验通过: {mp4_path.name} "
        f"({mp4_path.stat().st_size / 1024 / 1024:.2f} MB)",
        flush=True,
    )
    return mp4_path, summary


def run_produce_and_export(
    task_id: str,
    front_raw: Path,
    side_raw: Path,
    out_dir: Path,
    clip_seconds: float,
    clear_threshold: float,
    use_yolo: bool,
    export_dir: Optional[Path],
    dry_run: bool = False,
) -> Tuple[Path, Optional[Path]]:
    """调用 edge_pipeline.py produce 自动选清晰段、ffmpeg 拼接导出最终 MP4，并复制到导出目录。"""
    final_mp4 = out_dir / f"final_{task_id}.mp4"
    if dry_run:
        final_mp4.write_bytes(b"dry-run-final-mp4")
        print(f"[EXPORT dry-run] 模拟成片导出 -> {final_mp4}", flush=True)
        return final_mp4, None

    pipeline_py = Path(__file__).resolve().with_name("edge_pipeline.py")
    cmd = [
        sys.executable,
        str(pipeline_py),
        "produce",
        "--task-id", task_id,
        "--front", str(front_raw),
        "--side", str(side_raw),
        "--out-dir", str(out_dir),
        "--clip-seconds", str(clip_seconds),
        "--clear-threshold", str(clear_threshold),
    ]
    if use_yolo:
        cmd.append("--yolo")

    print(f"[EXPORT] 正在自动分析清晰度并剪辑导出成片（{'YOLO+VitTrack' if use_yolo else 'FastS1'} + ffmpeg）...", flush=True)
    res = subprocess.run(cmd, check=False)
    if res.returncode != 0 or not final_mp4.is_file():
        raise RuntimeError(f"edge_pipeline.py produce 执行失败 (exit={res.returncode})")

    copied: Optional[Path] = None
    if export_dir is not None:
        try:
            export_dir.mkdir(parents=True, exist_ok=True)
            copied = export_dir / final_mp4.name
            shutil.copy2(final_mp4, copied)
            print(f"[EXPORT] 成片已同步导出到: {copied}", flush=True)
        except OSError as exc:
            print(f"[WARN] 复制成片到 {export_dir} 失败（原目录成片已保存）: {exc}", flush=True)
            copied = None

    return final_mp4, copied


# ==================== 5. 主状态机入口 ====================
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="商品盒正侧面自动识别对准、连续拍摄与成片导出调度器")
    p.add_argument("--camera-host", default="10.220.165.26", help="拍摄端 MiniCam IP（默认 10.220.165.26）")
    p.add_argument("--camera-port", type=int, default=8765, help="拍摄端端口（默认 8765）")
    p.add_argument("--camera-password", default=None, help="MiniCam 0.7+ 密码（0.2.0 留空）")
    p.add_argument("--esp32", default="10.220.165.209:9876", help="ESP32 UDP 地址 IP:PORT")
    p.add_argument("--vision-url", default="http://127.0.0.1:8091", help="本机视觉服务地址")
    p.add_argument("--task-id", default="", help="任务编号（默认自动生成 AUTO_时间戳）")
    p.add_argument("--out-root", default=str(Path.home() / "filming_robot_yolo" / "runs" / "auto"), help="输出根目录")
    p.add_argument("--export-dir", default="/sdcard/Download/SmartCapture", help="成片自动同步导出目录（空串跳过）")

    p.add_argument("--front-sec", type=float, default=6.0, help="第 1 面录制时长（秒，默认 6.0）")
    p.add_argument("--side-sec", type=float, default=6.0, help="第 2 面录制时长（秒，默认 6.0）")
    p.add_argument("--clip-sec", type=float, default=5.5, help="每面最终裁剪保留时长（秒，默认 5.5 -> 成片约 11s）")
    p.add_argument("--clear-threshold", type=float, default=20.0, help="清晰度 Laplacian 阈值")
    p.add_argument("--fast-edit", action="store_true", help="剪辑选段使用极速 FastS1（不跑逐帧 YOLO，成片快 5 倍）")

    p.add_argument("--front-aspect-min", type=float, default=0.50, help="判定为正面的最小面宽高比（默认 0.50）")
    p.add_argument("--align-hold", type=float, default=1.2, help="对准稳定触发时长（秒，默认 1.2）")
    p.add_argument("--align-tol", type=float, default=0.12, help="对准居中容差 |dx|,|dy|（默认 0.12）")
    p.add_argument("--align-timeout", type=float, default=30.0, help="等待首面对准超时（秒）")
    p.add_argument("--side-align-timeout", type=float, default=8.0, help="切侧面后重新对准超时（秒）")

    p.add_argument(
        "--side-mode",
        choices=("auto", "orbit", "viewpoint", "wait_turn"),
        default="auto",
        help="切到第 2 面的方式：auto/orbit=机械臂安全绕拍并视觉居中；viewpoint=切预设 side 机位；wait_turn=等转盒露出侧面",
    )
    p.add_argument("--side-yaw-deg", type=float, default=-28.0, help="auto/orbit 模式 0 号底座安全绕拍角度（度）")
    p.add_argument("--side-shoulder-deg", type=float, default=-8.0, help="auto/orbit 模式 1 号大臂微调角度（度）")
    p.add_argument("--side-elbow-deg", type=float, default=6.0, help="auto/orbit 模式 2 号小臂微调角度（度）")
    p.add_argument("--return-after", choices=("anchor", "home", "none"), default="anchor", help="拍完后机械臂复位策略")
    p.add_argument("--keep-order", action="store_true", help="严格按拍摄顺序拼接，不按宽窄面自动排正面->侧面")
    p.add_argument("--dry-run", action="store_true", help="离线空跑联调模式（不驱动真机、不真录）")
    return p


def parse_host_port(spec: str) -> Tuple[str, int]:
    host, port = spec.rsplit(":", 1)
    return host.strip(), int(port)


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    task_id = args.task_id.strip() or time.strftime("AUTO_%Y%m%d_%H%M%S")
    out_dir = Path(args.out_root).expanduser() / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    export_dir = Path(args.export_dir) if args.export_dir else None

    esp_host, esp_port = parse_host_port(args.esp32)
    arm = ArmController(esp_host, esp_port, dry_run=args.dry_run)

    report: Dict[str, Any] = {
        "task_id": task_id,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "config": vars(args),
        "stages": [],
        "ok": False,
    }

    def log_stage(name: str, detail: Dict[str, Any]) -> None:
        report["stages"].append({"ts": time.strftime("%H:%M:%S"), "stage": name, **detail})

    try:
        print(f"================ 自动正侧面拍摄任务 {task_id} ================", flush=True)
        print(f"[INIT] 视觉: {args.vision_url} | 拍摄端: {args.camera_host}:{args.camera_port} | 机械臂: {esp_host}:{esp_port}", flush=True)

        # ---------- 阶段 1：开启视觉跟拍，等待识别并稳定对准第 1 个面 ----------
        arm.set_tracking(True)
        ok1, face1 = wait_for_face_alignment(
            args.vision_url,
            stage_name="FACE_1_ALIGN",
            hold_s=args.align_hold,
            timeout_s=args.align_timeout,
            front_aspect_min=args.front_aspect_min,
            align_tol=args.align_tol,
        )
        if not ok1:
            raise RuntimeError("等待第 1 个面对准超时，未检测到稳定居中的商品盒。")
        anchor_state = arm.read_state(sync=True)
        log_stage("face1_aligned", {"face": face1, "arm_state": anchor_state})

        # ---------- 阶段 2：锁稳姿态，录制第 1 个面 ----------
        arm.set_tracking(False)
        arm.stop()
        time.sleep(0.25)
        seg1_name = f"{face1['face_label']}_01"
        clip1_dl, rec1 = record_one_face(
            args.camera_host, args.camera_port, args.camera_password,
            task_id, seg1_name, args.front_sec, out_dir, dry_run=args.dry_run,
        )
        log_stage("face1_recorded", {"segment": seg1_name, "file": str(clip1_dl), "ok": rec1.get("ok")})

        # ---------- 阶段 3：切换到第 2 个面（侧面）并重新视觉对准 ----------
        orbit_moved = False
        if args.side_mode in ("auto", "orbit"):
            orbit_log = arm.orbit_to_side(
                yaw_deg=args.side_yaw_deg,
                shoulder_deg=args.side_shoulder_deg,
                elbow_deg=args.side_elbow_deg,
            )
            orbit_moved = True
            log_stage("arm_orbit_to_side", {"steps": len(orbit_log)})
            arm.set_tracking(True)
            ok2, face2 = wait_for_face_alignment(
                args.vision_url,
                stage_name="FACE_2_ALIGN",
                hold_s=min(args.align_hold, 1.0),
                timeout_s=args.side_align_timeout,
                front_aspect_min=args.front_aspect_min,
                align_tol=max(args.align_tol, 0.16),
                allow_visible_fallback_at_timeout=True,
            )
        elif args.side_mode == "viewpoint":
            vp_res = arm.move_to_viewpoint("side", time_ms=1500)
            log_stage("arm_viewpoint_side", {"reply": vp_res})
            arm.set_tracking(True)
            ok2, face2 = wait_for_face_alignment(
                args.vision_url,
                stage_name="FACE_2_ALIGN",
                hold_s=min(args.align_hold, 1.0),
                timeout_s=args.side_align_timeout,
                front_aspect_min=args.front_aspect_min,
                align_tol=max(args.align_tol, 0.16),
                allow_visible_fallback_at_timeout=True,
            )
        else:  # wait_turn
            print("[FACE_2_ALIGN] 桌面转盒模式：请转动商品盒露出另一个面，系统将自动识别并开拍...", flush=True)
            arm.set_tracking(True)
            ok2, face2 = wait_for_face_alignment(
                args.vision_url,
                stage_name="FACE_2_ALIGN",
                hold_s=args.align_hold,
                timeout_s=max(args.align_timeout, 20.0),
                front_aspect_min=args.front_aspect_min,
                align_tol=args.align_tol,
                require_aspect_diff_from=face1.get("aspect"),
                allow_visible_fallback_at_timeout=False,
            )

        if not ok2:
            print("[WARN] 第 2 面未能重新视觉锁定，仍继续在当前侧面机位录制以保留素材。", flush=True)
        side_state = arm.read_state(sync=True)
        log_stage("face2_aligned", {"ok": ok2, "face": face2, "arm_state": side_state})

        # ---------- 阶段 4：锁稳姿态，录制第 2 个面 ----------
        arm.set_tracking(False)
        arm.stop()
        time.sleep(0.25)
        seg2_name = "side_01" if face1["face_label"] == "front" else "front_01"
        clip2_dl, rec2 = record_one_face(
            args.camera_host, args.camera_port, args.camera_password,
            task_id, seg2_name, args.side_sec, out_dir, dry_run=args.dry_run,
        )
        log_stage("face2_recorded", {"segment": seg2_name, "file": str(clip2_dl), "ok": rec2.get("ok")})

        # ---------- 阶段 5：机械臂安全回位 ----------
        if args.return_after == "home":
            arm.move_to_viewpoint("home", time_ms=1500)
        elif args.return_after == "anchor" and orbit_moved:
            arm.return_from_side(
                yaw_deg=args.side_yaw_deg,
                shoulder_deg=args.side_shoulder_deg,
                elbow_deg=args.side_elbow_deg,
            )
        arm.set_tracking(True)

        # ---------- 阶段 6：按“正面 → 侧面”顺序归档原片并自动剪辑导出视频 ----------
        front_src, side_src, order_note = assign_front_and_side(
            face1, clip1_dl, face2, clip2_dl, keep_order=args.keep_order
        )
        front_raw = out_dir / "front_raw.mp4"
        side_raw = out_dir / "side_raw.mp4"
        shutil.copy2(front_src, front_raw)
        shutil.copy2(side_src, side_raw)
        print(f"[ORDER] {order_note}", flush=True)

        final_mp4, exported_mp4 = run_produce_and_export(
            task_id=task_id,
            front_raw=front_raw,
            side_raw=side_raw,
            out_dir=out_dir,
            clip_seconds=args.clip_sec,
            clear_threshold=args.clear_threshold,
            use_yolo=(not args.fast_edit),
            export_dir=export_dir,
            dry_run=args.dry_run,
        )

        report.update(
            ok=True,
            order_note=order_note,
            front_raw=str(front_raw),
            side_raw=str(side_raw),
            final_video=str(final_mp4),
            exported_video=str(exported_mp4) if exported_mp4 else None,
            finished_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        print(f"\n[DONE] 全自动正侧面拍摄与导出完成！\n  成片路径: {final_mp4}", flush=True)
        if exported_mp4:
            print(f"  手机下载目录副本: {exported_mp4}", flush=True)
        return 0
    except KeyboardInterrupt:
        print("\n[ABORT] 用户中断，已紧急停止机械臂。", flush=True)
        report["error"] = "KeyboardInterrupt"
        arm.stop()
        arm.set_tracking(False)
        return 130
    except Exception as exc:
        print(f"\n[ERROR] 拍摄流程失败: {exc}", flush=True)
        report["error"] = str(exc)
        arm.stop()
        return 1
    finally:
        report_path = out_dir / f"workflow_report_{task_id}.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[REPORT] {report_path}", flush=True)
        arm.close()


if __name__ == "__main__":
    raise SystemExit(main())
