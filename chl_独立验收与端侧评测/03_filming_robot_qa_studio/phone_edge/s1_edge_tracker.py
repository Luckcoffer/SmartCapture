"""On-device Qualcomm/Termux S1 Lightweight Edge Vision Tracker & Sharpness Probe.

Zero heavy GUI/Qt dependencies: runs natively in Android Termux with Python + NumPy + FFmpeg.
Measures real wall-clock per-frame inference latency (P50 / P95 / FPS), computes target center
in the 60%x60% safe zone, ROI 2D discrete Laplacian variance sharpness, and handles short-term
occlusion + re-acquisition without ID drift.
"""

from __future__ import annotations

import math
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


def _percentile(values: List[float], p: float) -> float:
    clean = sorted(float(v) for v in values if v >= 0)
    if not clean:
        return 0.0
    if len(clean) == 1:
        return round(clean[0], 2)
    k = (len(clean) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(clean) - 1)
    if f == c:
        return round(clean[f], 2)
    return round(clean[f] + (clean[c] - clean[f]) * (k - f), 2)


def _laplacian_variance(gray: np.ndarray) -> float:
    """2D discrete Laplacian variance (exact match with QA Studio video_metrics.py)."""
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    lap = (
        -4.0 * gray[1:-1, 1:-1]
        + gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
    )
    return float(np.var(lap))


def _color_hist_signature(rgb_roi: np.ndarray) -> np.ndarray:
    """Compact 24-bin normalized RGB histogram signature for occlusion re-ID."""
    if rgb_roi.size == 0:
        return np.zeros(24, dtype=np.float32)
    bins = []
    for c in range(3):
        h, _ = np.histogram(rgb_roi[:, :, c], bins=8, range=(0, 256))
        bins.append(h.astype(np.float32))
    vec = np.concatenate(bins)
    s = float(np.sum(vec))
    return (vec / s) if s > 1e-6 else vec


def _bhattacharyya_sim(h1: np.ndarray, h2: np.ndarray) -> float:
    return float(np.sum(np.sqrt(np.maximum(0.0, h1 * h2))))


def _init_target_box(rgb: np.ndarray) -> Tuple[int, int, int, int]:
    """Locate initial salient product box ROI around the central region using edge energy."""
    h, w, _ = rgb.shape
    gray = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    edge = gx + gy

    # Search central 60%x60% window for salient high-energy center of mass
    x0, x1 = int(w * 0.22), int(w * 0.78)
    y0, y1 = int(h * 0.22), int(h * 0.78)
    sub = edge[y0:y1, x0:x1]
    thresh = float(np.percentile(sub, 78)) if sub.size else 0.0
    mask = sub >= max(thresh, 6.0)
    ys, xs = np.where(mask)
    if len(xs) >= 16:
        cx = int(x0 + np.median(xs))
        cy = int(y0 + np.median(ys))
        bw = int(np.clip(np.percentile(xs, 90) - np.percentile(xs, 10), w * 0.22, w * 0.46))
        bh = int(np.clip(np.percentile(ys, 90) - np.percentile(ys, 10), h * 0.28, h * 0.54))
    else:
        cx, cy = w // 2, h // 2
        bw, bh = int(w * 0.34), int(h * 0.42)

    bx = max(0, min(w - bw, cx - bw // 2))
    by = max(0, min(h - bh, cy - bh // 2))
    return bx, by, bw, bh


class LightweightEdgeTracker:
    """Fast vectorized ZNCC + Color-Histogram tracker tailored for mobile ARM64 CPUs."""

    def __init__(self, track_id: str = "target_01", downscale_w: int = 160) -> None:
        self.track_id = track_id
        self.downscale_w = downscale_w
        self.initialized = False
        self.tpl_gray: Optional[np.ndarray] = None
        self.tpl_hist: Optional[np.ndarray] = None
        self.box_small: Tuple[int, int, int, int] = (0, 0, 0, 0)
        self.lost_streak = 0

    def _to_small(self, rgb: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float]:
        h, w, _ = rgb.shape
        step = max(1, int(round(w / float(self.downscale_w))))
        small_rgb = rgb[::step, ::step, :]
        small_gray = (
            0.299 * small_rgb[:, :, 0]
            + 0.587 * small_rgb[:, :, 1]
            + 0.114 * small_rgb[:, :, 2]
        ).astype(np.float32)
        return small_rgb, small_gray, float(step)

    def update(
        self,
        rgb: np.ndarray,
        sharpness_threshold: float = 35.0,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        orig_h, orig_w, _ = rgb.shape
        s_rgb, s_gray, scale = self._to_small(rgb)
        sh, sw = s_gray.shape

        if not self.initialized:
            bx, by, bw, bh = _init_target_box(s_rgb)
            self.box_small = (bx, by, bw, bh)
            patch = s_gray[by : by + bh, bx : bx + bw]
            self.tpl_gray = patch - float(np.mean(patch))
            self.tpl_hist = _color_hist_signature(s_rgb[by : by + bh, bx : bx + bw])
            self.initialized = True
            conf = 0.95
            visible = True
        else:
            assert self.tpl_gray is not None and self.tpl_hist is not None
            px, py, bw, bh = self.box_small
            tpl = self.tpl_gray
            tpl_norm = float(np.linalg.norm(tpl)) + 1e-6

            # Local window normally; widen to global scan during occlusion recovery
            if self.lost_streak >= 2:
                rx, ry, stride = sw // 2, sh // 2, 4
            else:
                rx, ry, stride = max(10, bw // 2), max(10, bh // 2), 2

            x_min = max(0, px - rx)
            x_max = min(sw - bw, px + rx)
            y_min = max(0, py - ry)
            y_max = min(sh - bh, py + ry)

            best_score = -1.0
            best_xy = (px, py)
            for y in range(y_min, y_max + 1, stride):
                for x in range(x_min, x_max + 1, stride):
                    cand = s_gray[y : y + bh, x : x + bw]
                    cand_zm = cand - float(np.mean(cand))
                    denom = tpl_norm * (float(np.linalg.norm(cand_zm)) + 1e-6)
                    zncc = float(np.sum(tpl * cand_zm)) / denom
                    if zncc > best_score:
                        best_score = zncc
                        best_xy = (x, y)

            # Fine 1-px local refinement around coarse peak
            cx0, cy0 = best_xy
            for y in range(max(0, cy0 - stride), min(sh - bh, cy0 + stride) + 1):
                for x in range(max(0, cx0 - stride), min(sw - bw, cx0 + stride) + 1):
                    cand = s_gray[y : y + bh, x : x + bw]
                    cand_zm = cand - float(np.mean(cand))
                    denom = tpl_norm * (float(np.linalg.norm(cand_zm)) + 1e-6)
                    zncc = float(np.sum(tpl * cand_zm)) / denom
                    if zncc > best_score:
                        best_score = zncc
                        best_xy = (x, y)

            bx, by = best_xy
            cand_hist = _color_hist_signature(s_rgb[by : by + bh, bx : bx + bw])
            hist_sim = _bhattacharyya_sim(self.tpl_hist, cand_hist)
            # Combine normalized ZNCC [0,1] + color signature similarity [0,1]
            zncc_01 = max(0.0, min(1.0, (best_score + 1.0) * 0.5))
            conf = round(0.60 * zncc_01 + 0.40 * hist_sim, 3)

            if conf >= 0.48:
                visible = True
                self.lost_streak = 0
                self.box_small = (bx, by, bw, bh)
                # Gentle EMA template adaptation only when high confidence
                if conf >= 0.72:
                    new_patch = s_gray[by : by + bh, bx : bx + bw]
                    new_zm = new_patch - float(np.mean(new_patch))
                    self.tpl_gray = 0.90 * self.tpl_gray + 0.10 * new_zm
                    self.tpl_hist = 0.92 * self.tpl_hist + 0.08 * cand_hist
            else:
                visible = False
                self.lost_streak += 1

        # Map bounding box back to full resolution & compute true ROI Laplacian variance
        bx_f = int(round(self.box_small[0] * scale))
        by_f = int(round(self.box_small[1] * scale))
        bw_f = min(orig_w - bx_f, max(16, int(round(self.box_small[2] * scale))))
        bh_f = min(orig_h - by_f, max(16, int(round(self.box_small[3] * scale))))
        cx_f = bx_f + bw_f * 0.5
        cy_f = by_f + bh_f * 0.5

        roi_rgb = rgb[by_f : by_f + bh_f, bx_f : bx_f + bw_f, :]
        roi_gray = (
            0.299 * roi_rgb[:, :, 0]
            + 0.587 * roi_rgb[:, :, 1]
            + 0.114 * roi_rgb[:, :, 2]
        ).astype(np.float32)
        sharpness = round(_laplacian_variance(roi_gray), 2)

        nx = cx_f / max(1, orig_w)
        ny = cy_f / max(1, orig_h)
        in_center = (0.20 <= nx <= 0.80) and (0.20 <= ny <= 0.80)
        readable = bool(visible and conf >= 0.50 and sharpness >= sharpness_threshold)

        infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "frame_width": orig_w,
            "frame_height": orig_h,
            "visible": visible,
            "bbox_x": round(float(bx_f), 1),
            "bbox_y": round(float(by_f), 1),
            "bbox_w": round(float(bw_f), 1),
            "bbox_h": round(float(bh_f), 1),
            "center_x": round(float(cx_f), 1),
            "center_y": round(float(cy_f), 1),
            "in_center": in_center,
            "confidence": conf,
            "track_id": self.track_id,
            "sharpness": sharpness,
            "readable": readable,
            "infer_ms": infer_ms,
        }


def stream_video_frames(
    video_path: str,
    sample_fps: float = 10.0,
    width: int = 640,
    height: int = 360,
):
    """Yield (frame_idx, timestamp_sec, rgb_ndarray) from an MP4 via on-device ffmpeg."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        video_path,
        "-vf",
        f"fps={sample_fps},scale={width}:{height}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None
    frame_bytes = width * height * 3
    idx = 0
    try:
        while True:
            raw = proc.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            arr = np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3))
            yield idx, round(idx / sample_fps, 3), arr
            idx += 1
    finally:
        proc.stdout.close()
        proc.wait(timeout=15)


def benchmark_video_clip(
    video_path: str,
    view_label: str,
    sample_fps: float = 10.0,
    width: int = 640,
    height: int = 360,
    sharpness_threshold: float = 35.0,
    time_offset_sec: float = 0.0,
    frame_offset: int = 0,
) -> Dict[str, Any]:
    """Run real on-device S1 tracking on one MP4 clip and collect per-frame rows + latency stats."""
    tracker = LightweightEdgeTracker(track_id="target_01")
    rows: List[Dict[str, Any]] = []
    infer_times: List[float] = []
    sharpnesses: List[float] = []

    for local_idx, local_t, rgb in stream_video_frames(
        video_path, sample_fps=sample_fps, width=width, height=height
    ):
        res = tracker.update(rgb, sharpness_threshold=sharpness_threshold)
        infer_times.append(res["infer_ms"])
        if res["visible"]:
            sharpnesses.append(res["sharpness"])

        rows.append(
            {
                "timestamp_sec": round(time_offset_sec + local_t, 3),
                "local_t": local_t,
                "frame_idx": frame_offset + local_idx,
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
                "view_label": view_label if res["visible"] else "occluded",
                "sharpness": res["sharpness"],
                "readable": 1 if res["readable"] else 0,
                "in_center": res["in_center"],
                "infer_ms": res["infer_ms"],
            }
        )

    mean_ms = round(sum(infer_times) / len(infer_times), 2) if infer_times else 0.0
    p50_ms = _percentile(infer_times, 50.0)
    p95_ms = _percentile(infer_times, 95.0)
    sustained_fps = round(1000.0 / mean_ms, 1) if mean_ms > 0 else 0.0
    return {
        "rows": rows,
        "frames_processed": len(rows),
        "infer_ms_mean": mean_ms,
        "infer_ms_p50": p50_ms,
        "infer_ms_p95": p95_ms,
        "sustained_fps": sustained_fps,
        "sharpness_mean": round(sum(sharpnesses) / len(sharpnesses), 2) if sharpnesses else 0.0,
        "sharpness_p50": _percentile(sharpnesses, 50.0),
    }
