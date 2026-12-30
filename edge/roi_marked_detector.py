#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
人为框选空间跟踪 + 模型核验框内是否含有已标记物体 (K40 Pro 与 PC 工作台共享模块)
================================================================================
核心能力：
  1. MarkedObjectRegistry：
     - 支持把任意框选区域标记为“已标记物体”，提取 HSV 联合直方图 + 灰度纹理模式 +
       ORB 局部特征描述子 + 参考缩略图并持久化到 JSON，支持 PC ↔ K40 跨端 JSON 同步。
  2. ManualRoiController：
     - 接收控制端鼠标拖拽的归一化选框 bbox_norm = [nx, ny, nw, nh]；
     - 使用 VitTrack (cv2.TrackerVit_create，失败自动降级光流/模板跟踪) 持续跟随人为框选的空间，
       输出实时 dx/dy 驱动 ESP32 机械臂跟随该框选空间运动；
     - 同步在框选空间内部运行 carton.onnx (YOLO) 模型 + 多尺度模板定位 + ORB/HSV 特征比对，
       实时判断“框中是否含有标记过的物体”，并输出精确物体子框、匹配名称、模型置信度与相似度！
"""

from __future__ import annotations

import base64
import json
import math
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

if __package__:
    from .box_tracker import position, _iou
    from . import face_pose as _face_pose
else:
    from box_tracker import position, _iou
    try:
        import face_pose as _face_pose
    except Exception:
        _face_pose = None


def _clamp_box(box: Sequence[float], w: int, h: int) -> Optional[Tuple[int, int, int, int]]:
    x = max(0, min(w - 2, int(round(box[0]))))
    y = max(0, min(h - 2, int(round(box[1]))))
    x2 = max(x + 2, min(w, int(round(box[0] + box[2]))))
    y2 = max(y + 2, min(h, int(round(box[1] + box[3]))))
    bw, bh = x2 - x, y2 - y
    if bw < 8 or bh < 8:
        return None
    return (x, y, bw, bh)


def describe_color_cn(bgr_crop: np.ndarray) -> str:
    """提取目标物体核心区域的中文主色描述（支持单色与多色包装）。"""
    if bgr_crop is None or bgr_crop.size == 0 or min(bgr_crop.shape[:2]) < 6:
        return "未知"
    ch, cw = bgr_crop.shape[:2]
    mx, my = int(cw * 0.14), int(ch * 0.14)
    core = bgr_crop[my:max(my + 4, ch - my), mx:max(mx + 4, cw - mx)]
    small = cv2.resize(core, (24, 24), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    sat_mask = (S >= 52) & (V >= 45)
    sat_ratio = float(sat_mask.mean())
    if sat_ratio < 0.16:
        mv = float(V.mean())
        if mv < 68:
            return "黑色"
        if mv > 185:
            return "白色"
        return "灰色"
    # 统计彩色色相区间
    h_vals = H[sat_mask]
    v_vals = V[sat_mask]
    bins = [
        ("红色", ((h_vals < 9) | (h_vals >= 170))),
        ("棕色", ((h_vals >= 9) & (h_vals < 22) & (v_vals < 155))),
        ("橙色", ((h_vals >= 9) & (h_vals < 22) & (v_vals >= 155))),
        ("黄色", ((h_vals >= 22) & (h_vals < 35))),
        ("绿色", ((h_vals >= 35) & (h_vals < 80))),
        ("青色", ((h_vals >= 80) & (h_vals < 102))),
        ("蓝色", ((h_vals >= 102) & (h_vals < 132))),
        ("紫色", ((h_vals >= 132) & (h_vals < 170))),
    ]
    ranked = sorted(((name, float(m.mean())) for name, m in bins), key=lambda x: x[1], reverse=True)
    top1, r1 = ranked[0]
    top2, r2 = ranked[1]
    if r2 >= 0.22 and r1 < 0.65:
        return f"多色({top1}/{top2})"
    return top1


def _extract_salient_foreground_in_roi(roi_bgr: np.ndarray) -> List[Tuple[Tuple[int, int, int, int], float]]:
    """
    当框内物体不是传统纸箱（如水杯、手机、彩色盒、配件等）时，
    结合边缘背景色差（Lab 颜色距离）+ 边缘轮廓提取框内最显著的前景物体精确边界框。
    空白纯色墙/桌面（前景与边框色差 < 22）会被自动拒绝，不会误报空区域。
    """
    rh, rw = roi_bgr.shape[:2]
    if min(rh, rw) < 20:
        return []
    lab = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    # 采样框四周边缘 3px 作为局部背景色参考
    b_top = lab[:3, :, :].reshape(-1, 3)
    b_bot = lab[-3:, :, :].reshape(-1, 3)
    b_lft = lab[:, :3, :].reshape(-1, 3)
    b_rgt = lab[:, -3:, :].reshape(-1, 3)
    border_px = np.vstack([b_top, b_bot, b_lft, b_rgt])
    bg_med = np.median(border_px, axis=0)
    dist = np.linalg.norm(lab - bg_med[None, None, :], axis=2)
    p90 = float(np.percentile(dist, 90))
    if p90 < 20.0:
        return []  # 框内几乎是均匀纯色背景（如白墙/空桌面）
    thr = max(16.0, min(38.0, 0.48 * p90))
    mask = (dist >= thr).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8), iterations=2)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out: List[Tuple[Tuple[int, int, int, int], float]] = []
    roi_area = float(rw * rh)
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:4]:
        x, y, bw, bh = cv2.boundingRect(c)
        ar = (bw * bh) / max(1.0, roi_area)
        if min(bw, bh) < 12 or ar < 0.05 or ar > 0.96:
            continue
        fill = float(cv2.contourArea(c)) / max(1.0, float(bw * bh))
        if fill < 0.35:
            continue
        mean_d = float(dist[y:y+bh, x:x+bw].mean())
        if mean_d < 18.0:
            continue
        conf = round(float(min(0.76, 0.30 + min(0.32, (mean_d - 16.0) / 85.0) + 0.14 * fill)), 3)
        out.append(((x, y, bw, bh), conf))
    return out


def _extract_signature(bgr_crop: np.ndarray) -> Dict[str, Any]:
    """提取光照与视角鲁棒的物体外观签名：HSV 直方图 + 灰度结构模式 + ORB 局部特征。"""
    ch, cw = bgr_crop.shape[:2]
    # 略内缩 8% 减少背景边缘污染（若裁剪太小则保留原图）
    mx = int(cw * 0.08) if cw >= 28 else 0
    my = int(ch * 0.08) if ch >= 28 else 0
    core = bgr_crop[my:max(my + 6, ch - my), mx:max(mx + 6, cw - mx)]
    small = cv2.resize(core, (64, 64), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    # 弱饱和像素色相归 0，防灰白背景噪点干扰
    hsv_clean = hsv.copy()
    hsv_clean[:, :, 0][hsv_clean[:, :, 1] < 36] = 0
    hist = cv2.calcHist([hsv_clean], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256]).astype(np.float32)
    hist_sum = float(hist.sum()) + 1e-6
    hist_sqrt = np.sqrt(hist / hist_sum).ravel()

    gray_full = cv2.cvtColor(bgr_crop, cv2.COLOR_BGR2GRAY)
    gray16 = cv2.resize(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (16, 16), interpolation=cv2.INTER_AREA).astype(np.float32)
    pat = gray16 - float(gray16.mean())
    pat_norm = float(np.linalg.norm(pat))
    pat = (pat / pat_norm).ravel() if pat_norm > 1e-5 else np.zeros(256, dtype=np.float32)

    # ORB 局部关键点（放大到合理尺寸以获取足够关键点）
    orb_img = gray_full
    if min(orb_img.shape[:2]) < 48:
        scale = 64.0 / max(1, min(orb_img.shape[:2]))
        orb_img = cv2.resize(orb_img, (max(48, int(cw * scale)), max(48, int(ch * scale))), interpolation=cv2.INTER_LINEAR)
    elif max(orb_img.shape[:2]) > 220:
        scale = 220.0 / max(orb_img.shape[:2])
        orb_img = cv2.resize(orb_img, (max(32, int(cw * scale)), max(32, int(ch * scale))), interpolation=cv2.INTER_AREA)
    orb = cv2.ORB_create(nfeatures=240, fastThreshold=8)
    kps, desc = orb.detectAndCompute(orb_img, None)

    tmpl_gray = cv2.resize(gray_full, (48, max(20, min(72, int(round(48 * ch / max(1, cw)))))), interpolation=cv2.INTER_AREA)

    return {
        "hist_sqrt": hist_sqrt,
        "pattern": pat,
        "aspect": float(cw) / max(1.0, float(ch)),
        "orb_desc": desc,
        "orb_count": 0 if desc is None else int(len(desc)),
        "tmpl_gray": tmpl_gray,
        "crop_small": small,
    }


def _compare_signatures(ref_sig: Dict[str, Any], cand_sig: Dict[str, Any]) -> Tuple[float, Dict[str, float]]:
    """计算两个物体外观签名的综合匹配分 [0, 1]，融合 HSV Bhattacharyya + 灰度纹理 + ORB 关键点 + 形状。"""
    # 1. HSV Bhattacharyya 系数 (0..1)
    hsv_sim = float(np.clip(np.dot(ref_sig["hist_sqrt"], cand_sig["hist_sqrt"]), 0.0, 1.0))

    # 2. 归一化灰度结构相关性
    pat_corr = float(np.clip(np.dot(ref_sig["pattern"], cand_sig["pattern"]), 0.0, 1.0))

    # 3. 宽高比一致性（允许旋转/轻微视角变化）
    r1, r2 = ref_sig["aspect"], cand_sig["aspect"]
    shape_sim = min(r1 / max(r2, 1e-4), r2 / max(r1, 1e-4))
    shape_sim = float(np.clip(shape_sim, 0.0, 1.0))

    # 4. ORB 局部关键点匹配率
    d1, d2 = ref_sig.get("orb_desc"), cand_sig.get("orb_desc")
    orb_sim = 0.0
    has_orb = (d1 is not None and d2 is not None and len(d1) >= 6 and len(d2) >= 6)
    if has_orb:
        bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        try:
            pairs = bf.knnMatch(d1, d2, k=2)
            good = 0
            for pair in pairs:
                if len(pair) == 2 and pair[0].distance < 0.78 * pair[1].distance and pair[0].distance < 58:
                    good += 1
            denom = max(8, min(len(d1), len(d2)))
            orb_sim = float(min(1.0, (good / denom) * 2.2))
        except Exception:
            has_orb = False

    if has_orb:
        total = 0.48 * hsv_sim + 0.18 * pat_corr + 0.24 * orb_sim + 0.10 * shape_sim
    else:
        total = 0.64 * hsv_sim + 0.22 * pat_corr + 0.14 * shape_sim

    # 如果 HSV 色彩严重不符 (<0.42)，强惩罚防止不同颜色物体误匹配
    if hsv_sim < 0.42:
        total *= (hsv_sim / 0.42)

    return round(float(np.clip(total, 0.0, 1.0)), 4), {
        "hsv": round(hsv_sim, 3),
        "pattern": round(pat_corr, 3),
        "orb": round(orb_sim, 3),
        "shape": round(shape_sim, 3),
    }


class MarkedObjectRegistry:
    """管理用户标记过的目标物体库，支持 JSON + Base64 缩略图持久化与 PC↔K40 同步。"""

    def __init__(self, store_path: Optional[Path] = None):
        self.store_path = Path(store_path) if store_path else None
        self.items: List[Dict[str, Any]] = []
        self._sigs: Dict[str, Dict[str, Any]] = {}
        if self.store_path and self.store_path.exists():
            self.load()

    def _decode_thumb_and_cache(self, item: Dict[str, Any]) -> None:
        b64 = item.get("thumb_b64")
        if not b64:
            return
        try:
            raw = base64.b64decode(b64)
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if img is not None and img.size > 0:
                self._sigs[item["id"]] = _extract_signature(img)
        except Exception:
            pass

    def load(self) -> None:
        if not self.store_path or not self.store_path.exists():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self.items = data
                self._sigs.clear()
                for it in self.items:
                    self._decode_thumb_and_cache(it)
        except Exception:
            pass

    def save(self) -> None:
        if not self.store_path:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            self.store_path.write_text(json.dumps(self.items, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def add_from_frame(self, name: str, frame: np.ndarray, bbox: Sequence[float],
                       note: str = "") -> Dict[str, Any]:
        h, w = frame.shape[:2]
        box = _clamp_box(bbox, w, h)
        if box is None:
            raise ValueError("框选区域过小，无法标记物体")
        x, y, bw, bh = box
        crop = frame[y:y+bh, x:x+bw]
        # 缩放到最大边 160px 保存为轻量参考图（兼顾特征精度与 JSON 同步速度）
        max_side = max(bw, bh)
        if max_side > 160:
            sc = 160.0 / max_side
            crop_save = cv2.resize(crop, (max(16, int(bw * sc)), max(16, int(bh * sc))), interpolation=cv2.INTER_AREA)
        else:
            crop_save = crop.copy()
        ok, enc = cv2.imencode(".jpg", crop_save, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if not ok:
            raise RuntimeError("参考图编码失败")
        b64 = base64.b64encode(enc.tobytes()).decode("ascii")
        oid = uuid.uuid4().hex[:8]
        clean_name = (name or "").strip() or f"标记物体_{time.strftime('%H%M%S')}"
        item = {
            "id": oid,
            "name": clean_name,
            "note": (note or "").strip(),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "src_bbox": [x, y, bw, bh],
            "src_size": [w, h],
            "thumb_b64": b64,
        }
        self.items.insert(0, item)
        self._sigs[oid] = _extract_signature(crop_save)
        self.save()
        return item

    def replace_all(self, items: List[Dict[str, Any]]) -> None:
        clean: List[Dict[str, Any]] = []
        self._sigs.clear()
        for it in items:
            if isinstance(it, dict) and it.get("id") and it.get("thumb_b64"):
                clean.append(dict(it))
                self._decode_thumb_and_cache(it)
        self.items = clean
        self.save()

    def delete(self, obj_id: str) -> bool:
        before = len(self.items)
        self.items = [it for it in self.items if it.get("id") != obj_id]
        self._sigs.pop(obj_id, None)
        if len(self.items) != before:
            self.save()
            return True
        return False

    def clear(self) -> None:
        self.items = []
        self._sigs.clear()
        self.save()

    def list_public(self) -> List[Dict[str, Any]]:
        return [dict(it) for it in self.items]

    def match_crop(self, bgr_crop: np.ndarray) -> Optional[Dict[str, Any]]:
        if not self.items or bgr_crop is None or min(bgr_crop.shape[:2]) < 10:
            return None
        cand_sig = _extract_signature(bgr_crop)
        best: Optional[Dict[str, Any]] = None
        for it in self.items:
            ref_sig = self._sigs.get(it["id"])
            if ref_sig is None:
                continue
            score, breakdown = _compare_signatures(ref_sig, cand_sig)
            if best is None or score > best["score"]:
                best = {
                    "id": it["id"],
                    "name": it["name"],
                    "score": score,
                    "breakdown": breakdown,
                }
        return best

    def locate_in_roi(self, roi_bgr: np.ndarray) -> List[Tuple[Tuple[int, int, int, int], Dict[str, Any]]]:
        """在较大的人工框选空间内，通过多尺度模板匹配定位可能存在的已标记物体子框。"""
        out: List[Tuple[Tuple[int, int, int, int], Dict[str, Any]]] = []
        rh, rw = roi_bgr.shape[:2]
        if not self.items or min(rh, rw) < 20:
            return out
        roi_gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
        for it in self.items[:6]:
            ref_sig = self._sigs.get(it["id"])
            if ref_sig is None:
                continue
            tmpl = ref_sig["tmpl_gray"]
            th0, tw0 = tmpl.shape[:2]
            best_val = -1.0
            best_rect = None
            for scale in (0.65, 0.9, 1.2, 1.6):
                tw, th = int(round(tw0 * scale)), int(round(th0 * scale))
                if tw < 14 or th < 14 or tw >= rw - 2 or th >= rh - 2:
                    continue
                t_scaled = cv2.resize(tmpl, (tw, th), interpolation=cv2.INTER_AREA)
                res = cv2.matchTemplate(roi_gray, t_scaled, cv2.TM_CCOEFF_NORMED)
                _, max_v, _, max_loc = cv2.minMaxLoc(res)
                if max_v > best_val:
                    best_val = float(max_v)
                    best_rect = (int(max_loc[0]), int(max_loc[1]), tw, th)
            if best_rect is not None and best_val >= 0.42:
                rx, ry, rbw, rbh = best_rect
                sub = roi_bgr[ry:ry+rbh, rx:rx+rbw]
                if min(sub.shape[:2]) >= 12:
                    cand_sig = _extract_signature(sub)
                    score, breakdown = _compare_signatures(ref_sig, cand_sig)
                    out.append((best_rect, {"id": it["id"], "name": it["name"], "score": score, "breakdown": breakdown, "tmpl_corr": round(best_val, 3)}))
        return out


class ManualRoiController:
    """人为框选空间跟踪 + 模型检测框内是否含有已标记物体控制器。"""

    def __init__(self, registry: MarkedObjectRegistry, vit_onnx_path: Optional[Path] = None):
        self.registry = registry
        self.vit_onnx_path = Path(vit_onnx_path) if vit_onnx_path else None
        self.active: bool = False
        self.pending_norm: Optional[Tuple[float, float, float, float]] = None
        self.only_follow_when_marked: bool = False
        self.follow_mode: str = "front_face"  # "front_face"(识别并锁定正面) | "object"(锁定物体) | "space"(跟随选框) | "marked_only"
        self.tracker = None
        self.cur_box: Optional[Tuple[int, int, int, int]] = None
        self.filtered: Optional[np.ndarray] = None
        self.prev_gray: Optional[np.ndarray] = None
        self.size: Optional[Tuple[int, int]] = None
        self.frame_cnt: int = 0
        self.ttl_s: float = 5.0
        self.created_at: float = 0.0
        self.init_center: Optional[Tuple[float, float]] = None
        self.init_small_gray: Optional[np.ndarray] = None
        self.last_verify: Dict[str, Any] = self._empty_verify()

    @staticmethod
    def _empty_verify() -> Dict[str, Any]:
        return {
            "roi_mode": False,
            "roi_bbox": None,
            "roi_follow_mode": "object",
            "roi_only_follow_marked": False,
            "roi_remaining_s": 0.0,
            "roi_contains_marked": False,
            "roi_model_detected": False,
            "roi_model_conf": 0.0,
            "roi_model_bbox": None,
            "roi_matched_id": None,
            "roi_matched_name": None,
            "roi_match_score": 0.0,
            "roi_detections": [],
            "roi_cuboid_faces": [],
            "roi_cuboid_summary": "",
            "roi_face_centers": {},
            "roi_face_transitions": [],
            "roi_transition_summary": "",
            "roi_front_bbox": None,
            "roi_top_bbox": None,
            "roi_side_bbox": None,
            "roi_verdict": "INACTIVE",
            "roi_verdict_text": "自动全局识别模式",
            "marked_count": 0,
        }

    def set_roi_norm(self, bbox_norm: Sequence[float], only_follow_when_marked: bool = False,
                     follow_mode: Optional[str] = None, ttl_s: float = 5.0) -> Dict[str, Any]:
        nx = max(0.0, min(0.95, float(bbox_norm[0])))
        ny = max(0.0, min(0.95, float(bbox_norm[1])))
        nw = max(0.04, min(1.0 - nx, float(bbox_norm[2])))
        nh = max(0.04, min(1.0 - ny, float(bbox_norm[3])))
        self.active = True
        self.pending_norm = (nx, ny, nw, nh)
        self.ttl_s = max(1.0, float(ttl_s))
        self.created_at = time.monotonic()
        self.init_center = None
        self.init_small_gray = None
        if follow_mode in ("front_face", "top_face", "side_face", "all_faces", "object", "space", "marked_only"):
            self.follow_mode = follow_mode
        else:
            self.follow_mode = "marked_only" if only_follow_when_marked else "all_faces"
        self.only_follow_when_marked = bool(only_follow_when_marked or self.follow_mode == "marked_only")
        self.tracker = None
        self.cur_box = None
        self.filtered = None
        self.prev_gray = None
        self.frame_cnt = 0
        return self.status()

    def clear_roi(self) -> Dict[str, Any]:
        self.active = False
        self.pending_norm = None
        self.created_at = 0.0
        self.init_center = None
        self.init_small_gray = None
        self.tracker = None
        self.cur_box = None
        self.filtered = None
        self.prev_gray = None
        self.last_verify = self._empty_verify()
        self.last_verify["marked_count"] = len(self.registry.items)
        return self.status()

    def status(self) -> Dict[str, Any]:
        rem = 0.0
        if self.active and self.created_at > 0:
            rem = max(0.0, self.ttl_s - (time.monotonic() - self.created_at))
            if rem <= 0.0:
                self.active = False
                self.pending_norm = None
                self.cur_box = None
                self.created_at = 0.0
                self.last_verify = self._empty_verify()
        out = dict(self.last_verify)
        out["roi_mode"] = self.active
        out["roi_follow_mode"] = self.follow_mode
        out["roi_only_follow_marked"] = self.only_follow_when_marked
        out["roi_remaining_s"] = round(rem, 1)
        out["marked_count"] = len(self.registry.items)
        if self.active and self.cur_box is not None:
            out["roi_bbox"] = list(self.cur_box)
        else:
            out["roi_bbox"] = None
        return out

    def _init_tracker(self, frame: np.ndarray, box: Tuple[int, int, int, int], detector_model=None) -> None:
        self.tracker = None
        try:
            if detector_model is not None and hasattr(detector_model, "vit"):
                tr = cv2.TrackerVit_create(detector_model.vit)
                tr.init(frame, box)
                self.tracker = tr
                return
            if self.vit_onnx_path and self.vit_onnx_path.is_file():
                params = cv2.TrackerVit_Params()
                # OpenCV Windows 不支持含非 ASCII 绝对路径时使用相对路径
                try:
                    params.net = os.path.relpath(self.vit_onnx_path)
                except ValueError:
                    params.net = str(self.vit_onnx_path)
                tr = cv2.TrackerVit_create(params)
                tr.init(frame, box)
                self.tracker = tr
        except Exception:
            self.tracker = None

    @staticmethod
    def _flow_track(prev_gray: np.ndarray, gray: np.ndarray, box: Tuple[int, int, int, int]) -> Tuple[Tuple[int, int, int, int], float]:
        """无 VitTrack 或 VitTrack 置信低时的轻量光流位移兜底跟踪。"""
        h, w = gray.shape[:2]
        x, y, bw, bh = box
        roi = prev_gray[y:y+bh, x:x+bw]
        if min(roi.shape[:2]) < 10:
            return box, 0.5
        pts = cv2.goodFeaturesToTrack(roi, 40, 0.015, max(3, min(bw, bh) // 10))
        if pts is None or len(pts) < 5:
            return box, 0.5
        pts = pts + np.float32([x, y])
        dst, ok, err = cv2.calcOpticalFlowPyrLK(prev_gray, gray, pts, None, winSize=(15, 15), maxLevel=2)
        valid = (ok[:, 0] > 0) & (err[:, 0] < 20)
        if int(valid.sum()) < 4:
            return box, 0.5
        shift = np.median((dst[valid] - pts[valid])[:, 0], axis=0)
        nx = max(0, min(w - bw, int(round(x + float(shift[0])))))
        ny = max(0, min(h - bh, int(round(y + float(shift[1])))))
        return (nx, ny, bw, bh), min(0.85, float(valid.sum()) / len(pts))

    def inspect_roi_for_marked(self, frame: np.ndarray, roi_box: Tuple[int, int, int, int],
                               detector_model=None) -> Dict[str, Any]:
        """
        核心核验：在手动框选区域 roi_box 内运行多层模型识别（YOLO carton.onnx + 彩色盒检测 +
        显著前景分割 + 已标记物体模板/ORB比对），返回框内全部识别物体清单 roi_detections[] 与综合判定。
        """
        h, w = frame.shape[:2]
        rx, ry, rw, rh = roi_box
        pad_x, pad_y = max(4, rw // 12), max(4, rh // 12)
        x0, y0 = max(0, rx - pad_x), max(0, ry - pad_y)
        x1, y1 = min(w, rx + rw + pad_x), min(h, ry + rh + pad_y)
        roi_crop = frame[y0:y1, x0:x1]
        roi_area = float(max(1, rw * rh))

        # raw_dets 元素: (bbox_global, source, conf, priority_bonus)
        raw_dets: List[Tuple[Tuple[int, int, int, int], str, float, float]] = []

        # 1) 在框选区域内部运行 YOLOv8n 商品盒识别模型 (carton.onnx)
        if detector_model is not None and hasattr(detector_model, "candidates") and min(roi_crop.shape[:2]) >= 16:
            orig_thr = getattr(detector_model, "threshold", 0.16)
            try:
                detector_model.threshold = min(orig_thr, 0.14)
                for (cx, cy, cbw, cbh), prob in detector_model.candidates(roi_crop):
                    gb = _clamp_box((x0 + cx, y0 + cy, cbw, cbh), w, h)
                    if gb is None:
                        continue
                    gx, gy = gb[0] + gb[2] * 0.5, gb[1] + gb[3] * 0.5
                    if rx <= gx <= rx + rw and ry <= gy <= ry + rh:
                        raw_dets.append((gb, "yolo", float(prob), 0.30))
            except Exception:
                pass
            finally:
                detector_model.threshold = orig_thr
            # 2) 补充彩色高饱和商品盒检测
            if hasattr(detector_model, "salient_color_boxes"):
                try:
                    for (cx, cy, cbw, cbh), prob in detector_model.salient_color_boxes(roi_crop):
                        gb = _clamp_box((x0 + cx, y0 + cy, cbw, cbh), w, h)
                        if gb is not None and not any(_iou(gb, rb) > 0.50 for rb, _, _, _ in raw_dets):
                            raw_dets.append((gb, "color_box", float(prob), 0.18))
                except Exception:
                    pass

        # 3) 显著前景物体分割（识别非纸箱类物体如杯子/手机/配件，同时严格拒绝空白墙面）
        if min(roi_crop.shape[:2]) >= 20:
            for (fx, fy, fbw, fbh), fconf in _extract_salient_foreground_in_roi(roi_crop):
                gb = _clamp_box((x0 + fx, y0 + fy, fbw, fbh), w, h)
                if gb is not None and not any(_iou(gb, rb) > 0.48 for rb, _, _, _ in raw_dets):
                    raw_dets.append((gb, "foreground", float(fconf), 0.08))

        # 4) 已标记物体多尺度模板定位（在较大框选空间内直接定位已标记物体子框）
        marked_cnt = len(self.registry.items)
        if marked_cnt > 0 and min(roi_crop.shape[:2]) >= 24:
            for (lx, ly, lbw, lbh), m_loc in self.registry.locate_in_roi(roi_crop):
                gb = _clamp_box((x0 + lx, y0 + ly, lbw, lbh), w, h)
                if gb is not None and m_loc["score"] >= 0.46:
                    if not any(_iou(gb, rb) > 0.48 for rb, _, _, _ in raw_dets):
                        raw_dets.append((gb, "marked_tmpl", float(m_loc["score"]), 0.25))

        # 5) 对所有框内识别候选逐一提取颜色、匹配已标记物体并生成结构化识别清单
        source_cn = {
            "yolo": "商品盒(YOLO)",
            "color_box": "彩色盒体",
            "foreground": "前景物体",
            "marked_tmpl": "标记匹配",
            "roi_self": "框选目标",
        }
        detections: List[Dict[str, Any]] = []
        for gb, src, conf, bonus in raw_dets:
            gx, gy, gbw, gbh = gb
            sub = frame[gy:gy+gbh, gx:gx+gbw]
            color_cn = describe_color_cn(sub)
            m = self.registry.match_crop(sub) if marked_cnt > 0 else None
            m_score = float(m["score"]) if m else 0.0
            is_yolo_or_box = src in ("yolo", "color_box")
            hit_marked = bool(
                m is not None
                and ((is_yolo_or_box and conf >= 0.18 and m_score >= 0.48) or (m_score >= 0.56))
            )
            label = (
                f"已标记:{m['name']} ({color_cn})"
                if hit_marked
                else f"{source_cn.get(src, src)} · {color_cn}"
            )
            rank_score = (1.0 + m_score if hit_marked else conf + bonus)
            detections.append({
                "bbox": [gx, gy, gbw, gbh],
                "source": src,
                "label": label,
                "confidence": round(conf, 3),
                "color": color_cn,
                "marked_match": hit_marked,
                "marked_id": m["id"] if hit_marked else None,
                "marked_name": m["name"] if hit_marked else None,
                "match_score": round(m_score, 3),
                "aspect": round(gbw / max(1.0, float(gbh)), 2),
                "area_pct": round(min(100.0, (gbw * gbh) / roi_area * 100.0), 1),
                "_rank": rank_score,
            })

        # 若紧贴物体画框且已标记库非空，也核验整块框选本身是否直接命中已标记物体
        if marked_cnt > 0:
            self_sub = frame[ry:ry+rh, rx:rx+rw]
            m_self = self.registry.match_crop(self_sub)
            if m_self and m_self["score"] >= 0.56 and not any(d["marked_match"] for d in detections):
                color_cn = describe_color_cn(self_sub)
                detections.append({
                    "bbox": [rx, ry, rw, rh],
                    "source": "roi_self",
                    "label": f"已标记:{m_self['name']} ({color_cn})",
                    "confidence": round(float(m_self["score"]), 3),
                    "color": color_cn,
                    "marked_match": True,
                    "marked_id": m_self["id"],
                    "marked_name": m_self["name"],
                    "match_score": round(float(m_self["score"]), 3),
                    "aspect": round(rw / max(1.0, float(rh)), 2),
                    "area_pct": 100.0,
                    "_rank": 1.0 + float(m_self["score"]),
                })

        detections.sort(key=lambda d: d["_rank"], reverse=True)
        # 去重并只保留前 5 个最有价值的识别结果
        dedup: List[Dict[str, Any]] = []
        for det in detections:
            if any(_iou(det["bbox"], kept["bbox"]) > 0.55 for kept in dedup):
                continue
            clean_det = {k: v for k, v in det.items() if k != "_rank"}
            dedup.append(clean_det)
            if len(dedup) >= 5:
                break

        best_det = dedup[0] if dedup else None
        best_marked = next((d for d in dedup if d["marked_match"]), None)
        best_yolo = next((d for d in dedup if d["source"] in ("yolo", "color_box")), None)

        contains_marked = best_marked is not None
        model_detected = best_det is not None
        primary_det = best_marked or best_yolo or best_det
        out_model_box = primary_det["bbox"] if primary_det else None
        out_model_conf = float(primary_det["confidence"]) if primary_det else 0.0
        matched_id = best_marked["marked_id"] if best_marked else None
        matched_name = best_marked["marked_name"] if best_marked else None
        match_score = float(best_marked["match_score"]) if best_marked else max((float(d["match_score"]) for d in dedup), default=0.0)

        # 6) 对框内识别到的主物体（或手动框本身）同时识别长方体「正面 + 顶面 + 侧面」三面、三面几何中心与面间移动趋势！
        roi_cuboid_faces: List[Dict[str, Any]] = []
        roi_cuboid_summary = ""
        roi_face_centers: Dict[str, Any] = {}
        roi_face_transitions: List[Dict[str, Any]] = []
        roi_transition_summary = ""
        roi_front_bbox: Optional[List[int]] = None
        roi_top_bbox: Optional[List[int]] = None
        roi_side_bbox: Optional[List[int]] = None
        face_target_box = out_model_box if out_model_box is not None else list(roi_box)
        if _face_pose is not None and face_target_box is not None:
            try:
                geom = _face_pose.analyze_cuboid_geometry(frame, face_target_box, primary_only=False)
                roi_cuboid_faces = geom.get("cuboid_faces") or []
                roi_cuboid_summary = str(geom.get("cuboid_face_summary") or "")
                roi_face_centers = geom.get("face_centers") or {}
                roi_face_transitions = geom.get("face_transitions") or []
                roi_transition_summary = str(geom.get("face_transition_summary") or "")

                def _bbox_for_roles(roles: Tuple[str, ...]) -> Optional[List[int]]:
                    f_hit = next((f for f in roi_cuboid_faces if f.get("name") in roles or f.get("role") in roles), None)
                    if f_hit and isinstance(f_hit.get("corners_px"), list) and len(f_hit["corners_px"]) == 4:
                        pts = np.asarray(f_hit["corners_px"], dtype=np.float32)
                        fx0, fy0 = float(pts[:, 0].min()), float(pts[:, 1].min())
                        fx1, fy1 = float(pts[:, 0].max()), float(pts[:, 1].max())
                        fb = _clamp_box((fx0, fy0, fx1 - fx0, fy1 - fy0), w, h)
                        if fb is not None:
                            return list(fb)
                    return None

                roi_front_bbox = _bbox_for_roles(("front",))
                roi_top_bbox = _bbox_for_roles(("top",))
                roi_side_bbox = _bbox_for_roles(("side", "left", "right"))
            except Exception:
                pass

        mode_hint_map = {
            "front_face": "锁定正面中心",
            "top_face": "锁定顶面中心",
            "side_face": "锁定侧面中心",
            "all_faces": "三面中心全识别",
        }
        mode_tag = f" [{mode_hint_map[self.follow_mode]}]" if self.follow_mode in mode_hint_map else ""
        face_suffix = f" · 识别面：{roi_cuboid_summary}{mode_tag}" if roi_cuboid_summary else mode_tag
        if contains_marked:
            verdict = "MATCHED_MARKED"
            verdict_text = f"✅ 框内识别到已标记物体「{matched_name}」(匹配{match_score*100:.0f}% · 共检出{len(dedup)}个){face_suffix}"
        elif best_yolo is not None:
            verdict = "MODEL_OBJECT_FOUND" if marked_cnt == 0 else "OBJECT_UNMARKED"
            verdict_text = (
                f"📦 框内识别到：{best_yolo['label']} ({best_yolo['confidence']*100:.0f}%){face_suffix}"
                + ("" if marked_cnt == 0 else f"，未匹配已标记库({match_score*100:.0f}%)")
            )
        elif best_det is not None:
            verdict = "FOREGROUND_OBJECT_FOUND"
            verdict_text = (
                f"🔍 框内识别到：{best_det['label']} ({best_det['confidence']*100:.0f}%){face_suffix}"
                + ("" if marked_cnt == 0 else f"，未匹配已标记库({match_score*100:.0f}%)")
            )
        elif roi_cuboid_faces:
            verdict = "FRONT_FACE_FOUND"
            verdict_text = f"📐 已框选识别长方体平面：{roi_cuboid_summary}{mode_tag}"
        else:
            verdict = "NO_OBJECT" if marked_cnt == 0 else "NO_MARKED_OBJECT"
            verdict_text = "❌ 框内未识别到明显物体（可能是纯色背景/空白区域）"

        return {
            "roi_mode": True,
            "roi_bbox": list(roi_box),
            "roi_follow_mode": self.follow_mode,
            "roi_only_follow_marked": self.only_follow_when_marked,
            "roi_contains_marked": contains_marked,
            "roi_model_detected": model_detected or bool(roi_cuboid_faces),
            "roi_model_conf": round(out_model_conf, 3),
            "roi_model_bbox": out_model_box,
            "roi_matched_id": matched_id,
            "roi_matched_name": matched_name,
            "roi_match_score": round(match_score, 3),
            "roi_detections": dedup,
            "roi_cuboid_faces": roi_cuboid_faces,
            "roi_cuboid_summary": roi_cuboid_summary,
            "roi_face_centers": roi_face_centers,
            "roi_face_transitions": roi_face_transitions,
            "roi_transition_summary": roi_transition_summary,
            "roi_front_bbox": roi_front_bbox,
            "roi_top_bbox": roi_top_bbox,
            "roi_side_bbox": roi_side_bbox,
            "roi_verdict": verdict,
            "roi_verdict_text": verdict_text,
            "marked_count": marked_cnt,
        }

    def update(self, frame: np.ndarray, detector_model=None) -> Optional[Dict[str, Any]]:
        """在手动框选模式下处理一帧：超过 5 秒有效时间或画面/目标开始运动后自动消除手动框，无缝交还全局识别。"""
        if not self.active:
            return None
        elapsed = (time.monotonic() - self.created_at) if self.created_at > 0 else 0.0
        if self.created_at > 0 and elapsed >= self.ttl_s:
            self.clear_roi()
            return None

        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        small_gray = cv2.resize(gray, (64, 48), interpolation=cv2.INTER_AREA)
        if self.size and self.size != (w, h):
            self.tracker = None
            if self.cur_box is not None:
                # 画面分辨率变化时按比例换算
                ow, oh = self.size
                bx, by, bw, bh = self.cur_box
                self.pending_norm = (bx / ow, by / oh, bw / ow, bh / oh)
                self.cur_box = None
        self.size = (w, h)

        track_score = 0.85
        if self.pending_norm is not None:
            nx, ny, nw, nh = self.pending_norm
            init_box = _clamp_box((nx * w, ny * h, nw * w, nh * h), w, h)
            self.pending_norm = None
            if init_box is None:
                self.clear_roi()
                return None
            self.cur_box = init_box
            self.filtered = np.array(init_box, dtype=float)
            self.init_center = (init_box[0] + init_box[2] * 0.5, init_box[1] + init_box[3] * 0.5)
            self.init_small_gray = small_gray.copy()
            self._init_tracker(frame, init_box, detector_model=detector_model)
            track_score = 0.95
        elif self.cur_box is not None:
            moved_box = None
            if self.tracker is not None:
                try:
                    ok, rect = self.tracker.update(frame)
                    sc = float(self.tracker.getTrackingScore())
                    cb = _clamp_box(rect, w, h)
                    if ok and cb is not None and sc >= 0.25:
                        moved_box = cb
                        track_score = sc
                except Exception:
                    self.tracker = None
            if moved_box is None and self.prev_gray is not None:
                moved_box, track_score = self._flow_track(self.prev_gray, gray, self.cur_box)
            if moved_box is not None:
                self.cur_box = moved_box
                curr = np.array(moved_box, dtype=float)
                if self.filtered is None:
                    self.filtered = curr
                else:
                    cm = float(np.linalg.norm((curr[:2] + 0.5 * curr[2:]) - (self.filtered[:2] + 0.5 * self.filtered[2:])))
                    gain = 0.16 if cm < 2.2 else min(0.82, 0.24 + 0.58 * (cm - 2.0) / max(8.0, 0.08 * min(moved_box[2:])))
                    self.filtered += gain * (curr - self.filtered)
                self.cur_box = _clamp_box(self.filtered, w, h) or moved_box

        self.prev_gray = gray
        self.frame_cnt += 1

        if self.cur_box is None:
            self.clear_roi()
            return None

        # 一旦开始运动（机械臂转动导致整体画面变化，或框内像素/目标明显位移），立刻消除手动框不长期滞留画面
        if self.frame_cnt >= 2:
            cx = self.cur_box[0] + self.cur_box[2] * 0.5
            cy = self.cur_box[1] + self.cur_box[3] * 0.5
            box_shift = float(math.hypot(cx - self.init_center[0], cy - self.init_center[1])) if self.init_center else 0.0
            frame_diff = float(cv2.absdiff(small_gray, self.init_small_gray).mean()) if self.init_small_gray is not None else 0.0
            roi_diff = 0.0
            if self.init_small_gray is not None:
                rx0 = max(0, int(self.cur_box[0] * 64 / max(1, w)))
                ry0 = max(0, int(self.cur_box[1] * 48 / max(1, h)))
                rx1 = min(64, max(rx0 + 2, int((self.cur_box[0] + self.cur_box[2]) * 64 / max(1, w))))
                ry1 = min(48, max(ry0 + 2, int((self.cur_box[1] + self.cur_box[3]) * 48 / max(1, h))))
                roi_diff = float(cv2.absdiff(small_gray[ry0:ry1, rx0:rx1], self.init_small_gray[ry0:ry1, rx0:rx1]).mean())
            if box_shift >= 5.0 or frame_diff >= 6.5 or roi_diff >= 11.0:
                self.clear_roi()
                return None

        # 每 2 帧（含第 1 帧）跑一次框内模型+已标记物体核验，流畅不卡顿
        if self.frame_cnt == 1 or (self.frame_cnt % 2 == 1):
            self.last_verify = self.inspect_roi_for_marked(frame, self.cur_box, detector_model=detector_model)
        else:
            self.last_verify["roi_bbox"] = list(self.cur_box)
            self.last_verify["marked_count"] = len(self.registry.items)
        self.last_verify["roi_remaining_s"] = round(max(0.0, self.ttl_s - elapsed), 1)

        # 决定机械臂跟踪目标框：
        # - front_face：锁定「正面」几何中心
        # - top_face / side_face：顶面与侧面同属非正面拍摄面，互为自动回退，锁定顶面/侧面几何中心！
        # - all_faces / object：识别三面全中心并锁定框内主物体
        # - space：始终跟随整个手动框选空间
        # - marked_only：仅当框内含已标记物体时跟随该物体，否则等待
        follow_ok = (self.follow_mode != "marked_only") or bool(self.last_verify.get("roi_contains_marked"))
        follow_box = self.cur_box
        cand_face_box = None
        if self.follow_mode == "front_face":
            cand_face_box = self.last_verify.get("roi_front_bbox")
        elif self.follow_mode == "top_face":
            cand_face_box = self.last_verify.get("roi_top_bbox") or self.last_verify.get("roi_side_bbox")
        elif self.follow_mode == "side_face":
            cand_face_box = self.last_verify.get("roi_side_bbox") or self.last_verify.get("roi_top_bbox")
        if cand_face_box:
            fb = _clamp_box(cand_face_box, w, h)
            if fb is not None:
                follow_box = fb
        elif self.follow_mode in ("front_face", "top_face", "side_face", "all_faces", "object", "marked_only") and self.last_verify.get("roi_model_bbox"):
            if self.follow_mode != "marked_only" or self.last_verify.get("roi_contains_marked"):
                mb = _clamp_box(self.last_verify["roi_model_bbox"], w, h)
                if mb is not None:
                    follow_box = mb

        res = position(follow_box, w, h)
        bx, by, bw, bh = follow_box
        sharp = float(cv2.Laplacian(gray[by:by+bh, bx:bx+bw], cv2.CV_64F).var()) if min(bw, bh) >= 6 else 0.0
        res.update(
            state="tracked",
            confidence=round(float(max(0.75, track_score)) if follow_ok else 0.15, 4),
            laplacian_var=round(sharp, 2),
            ready_to_record=bool(follow_ok and res["in_center_60"] and sharp >= 20),
            action_hint="ready" if (follow_ok and res["in_center_60"]) else ("adjust_or_hold" if follow_ok else "wait"),
            identity_score=0.95 if follow_ok else 0.10,
            lock_reason="locked" if follow_ok else "roi_waiting_marked",
            detection_source="manual_roi",
            transition_active=False,
            **self.last_verify,
        )
        return res
