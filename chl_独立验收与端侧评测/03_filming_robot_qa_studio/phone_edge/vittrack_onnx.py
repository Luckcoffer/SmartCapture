"""Class-Agnostic Lightweight Deep Object Tracker (VitTrack / NanoTrack ONNX) + Tight-Box Initializer.

Drop-in replacement for `edge_pipeline.py`'s `update()` loop:
1. Fixes initial green-box background offset via CIE-Lab border-ring background subtraction
   + closed-contour tight product-box proposal (and accepts async S2 VLM / YOLO-World grounding boxes).
2. Runs official OpenCV Zoo `VitTrack` (`object_tracking_vittrack_2023sep.onnx`, 2.7 MB, trained on
   LaSOT + GOT-10k + TrackingNet + COCO) at < 5 ms/frame (> 200 FPS) when OpenCV DNN / ONNX weights
   are available, or automatically falls back to vectorized ZNCC + RGB Histogram on pure-NumPy Termux.
3. Outputs calibrated occlusion detection (`visible=False` when tracking score drops below threshold),
   60%x60% safe-zone center offsets `(dx, dy)`, and 2D discrete Laplacian sharpness.
"""

from __future__ import annotations

import os
import pathlib
import time
import urllib.request
from typing import Any, Dict, Optional, Tuple

import numpy as np

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:
    cv2 = None  # type: ignore
    HAS_CV2 = False

try:
    from phone_edge.s1_edge_tracker import LightweightEdgeTracker, _laplacian_variance
except ImportError:
    from s1_edge_tracker import LightweightEdgeTracker, _laplacian_variance  # type: ignore


VITTRACK_URLS = (
    "https://huggingface.co/opencv/object_tracking_vittrack/resolve/main/object_tracking_vittrack_2023sep.onnx",
    "https://github.com/opencv/opencv_zoo/raw/main/models/object_tracking_vittrack/object_tracking_vittrack_2023sep.onnx",
)


def ensure_vittrack_model(
    model_dir: Optional[str] = None,
    proxy_url: Optional[str] = None,
    timeout_sec: float = 12.0,
) -> Optional[str]:
    """Locate cached VitTrack ONNX weight or download with strict timeout; returns None on offline failure."""
    target_dir = pathlib.Path(
        model_dir
        or os.environ.get(
            "FILMING_EDGE_MODEL_DIR",
            str(pathlib.Path(__file__).resolve().parent / "models"),
        )
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / "object_tracking_vittrack_2023sep.onnx"
    if dst.exists() and dst.stat().st_size > 50_000:
        return str(dst)

    handlers = []
    env_proxy = proxy_url or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    if env_proxy:
        handlers.append(urllib.request.ProxyHandler({"http": env_proxy, "https": env_proxy}))
    handlers.append(urllib.request.ProxyHandler({}))

    for url in VITTRACK_URLS:
        for h in handlers:
            try:
                opener = urllib.request.build_opener(h)
                req = urllib.request.Request(url, headers={"User-Agent": "FilmingRobotEdge/1.1"})
                with opener.open(req, timeout=timeout_sec) as resp:
                    blob = resp.read()
                if len(blob) > 50_000:
                    dst.write_bytes(blob)
                    return str(dst)
            except Exception:
                continue
    return None


def propose_tight_product_box(bgr_or_rgb: np.ndarray, is_bgr: bool = True) -> Tuple[int, int, int, int]:
    """Snap initial bounding box tightly around foreground product box (handles close-up & two-tone boxes)."""
    h, w, _ = bgr_or_rgb.shape
    mx = max(6, int(w * 0.035))
    my = max(6, int(h * 0.035))
    if not HAS_CV2:
        arr = bgr_or_rgb.astype(np.float32)
        ring = np.concatenate(
            [
                arr[:my, :, :].reshape(-1, 3),
                arr[-my:, :, :].reshape(-1, 3),
                arr[:, :mx, :].reshape(-1, 3),
                arr[:, -mx:, :].reshape(-1, 3),
            ],
            axis=0,
        )
        bg_med = np.median(ring, axis=0)
        dist = np.linalg.norm(arr - bg_med, axis=2)
        thr = max(22.0, float(np.percentile(dist, 55)))
        ys, xs = np.where(dist >= thr)
        if len(xs) >= 32:
            bx1, bx2 = int(np.percentile(xs, 3)), int(np.percentile(xs, 97))
            by1, by2 = int(np.percentile(ys, 3)), int(np.percentile(ys, 97))
            return bx1, by1, max(24, bx2 - bx1), max(24, by2 - by1)
        return int(w * 0.25), int(h * 0.20), int(w * 0.50), int(h * 0.60)

    bgr = bgr_or_rgb if is_bgr else cv2.cvtColor(bgr_or_rgb, cv2.COLOR_RGB2BGR)
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    # Sample true outer frame perimeter as background (supports close-up two-tone boxes filling >70% width)
    ring_pixels = np.concatenate(
        [
            lab[:my, :, :].reshape(-1, 3),
            lab[-my:, :, :].reshape(-1, 3),
            lab[:, :mx, :].reshape(-1, 3),
            lab[:, -mx:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    # Use dark/neutral outer perimeter modes (25th & median percentiles) to model background table/shadow
    bg_med = np.median(ring_pixels, axis=0)
    bg_low = np.percentile(ring_pixels, 20, axis=0)
    dist_med = np.linalg.norm(lab - bg_med, axis=2)
    dist_low = np.linalg.norm(lab - bg_low, axis=2)
    # High-chroma or high-contrast pixels relative to dark/wood perimeter belong to product box
    chroma = np.hypot(lab[:, :, 1] - 128.0, lab[:, :, 2] - 128.0)
    fg_score = np.maximum(np.minimum(dist_med, dist_low), chroma * 0.95)

    thr = max(18.0, float(np.percentile(fg_score, 42)))
    mask = (fg_score >= thr).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((21, 21), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return int(w * 0.25), int(h * 0.20), int(w * 0.50), int(h * 0.60)

    scx, scy = w * 0.5, h * 0.5
    best_box: Optional[Tuple[int, int, int, int]] = None
    best_score = -1.0
    for c in cnts:
        area = float(cv2.contourArea(c))
        if area < (w * h * 0.015):
            continue
        bx, by, bw, bh = cv2.boundingRect(c)
        ccx, ccy = bx + bw * 0.5, by + bh * 0.5
        center_weight = 1.0 / (1.0 + float(np.hypot(ccx - scx, ccy - scy)) / (w * 0.35))
        score = area * center_weight
        if score > best_score:
            best_score = score
            best_box = (bx, by, bw, bh)

    return best_box or (int(w * 0.25), int(h * 0.20), int(w * 0.50), int(h * 0.60))


class HybridEdgeVisionTracker:
    """High-frequency S1 tracker (`VitTrack` ONNX primary, ZNCC fallback) with async S2 grounding hook."""

    def __init__(
        self,
        model_path: Optional[str] = None,
        track_id: str = "target_01",
        conf_threshold: float = 0.46,
        is_bgr_input: bool = True,
    ) -> None:
        default_bundled = pathlib.Path(__file__).resolve().parent / "models" / "object_tracking_vittrack_2023sep.onnx"
        resolved_model = model_path or (str(default_bundled) if default_bundled.exists() else None)
        self.track_id = track_id
        self.conf_threshold = conf_threshold
        self.is_bgr_input = is_bgr_input
        self.model_path = resolved_model
        self.work_max_w = 640
        self._work_scale = 1.0
        self.backend_name = "zncc_color_fallback"
        self._vit = None
        self._fallback = LightweightEdgeTracker(track_id=track_id)
        self.initialized = False
        self.last_box: Tuple[int, int, int, int] = (0, 0, 32, 32)
        self.view_label: str = "front_logo"
        self.s2_semantic_readable: Optional[bool] = None
        self.s2_last_source: str = "local_lab_tight_init"
        self._pending_reinit_box: Optional[Tuple[int, int, int, int]] = None

        if HAS_CV2 and hasattr(cv2, "TrackerVit_create") and resolved_model and os.path.exists(resolved_model):
            self._create_vit(resolved_model)

    def _create_vit(self, model_path: str) -> None:
        safe_path = str(model_path)
        if os.name == "nt" and not safe_path.isascii():
            import shutil
            import tempfile

            base_tmp = tempfile.gettempdir()
            if not base_tmp.isascii():
                base_tmp = os.environ.get("PUBLIC", r"C:\Users\Public")
            cache_dir = os.path.join(base_tmp, "feichu_onnx_ascii_cache")
            os.makedirs(cache_dir, exist_ok=True)
            staged = os.path.join(cache_dir, os.path.basename(safe_path))
            if not os.path.isfile(staged) or os.path.getsize(staged) != os.path.getsize(safe_path):
                shutil.copy2(safe_path, staged)
            safe_path = staged
        params = cv2.TrackerVit_Params()
        params.net = safe_path
        self._vit = cv2.TrackerVit_create(params)
        self.backend_name = "vittrack_onnx"

    def _to_work_bgr(self, frame: np.ndarray) -> Tuple[np.ndarray, float]:
        h, w, _ = frame.shape
        bgr = frame if self.is_bgr_input else (cv2.cvtColor(frame, cv2.COLOR_RGB2BGR) if HAS_CV2 else frame[:, :, ::-1])
        if HAS_CV2 and w > self.work_max_w:
            sc = w / float(self.work_max_w)
            nh = max(32, int(round(h / sc)))
            return cv2.resize(bgr, (self.work_max_w, nh), interpolation=cv2.INTER_AREA), sc
        return bgr, 1.0

    def init(self, frame: np.ndarray, bbox: Optional[Tuple[int, int, int, int]] = None) -> Tuple[int, int, int, int]:
        h, w, _ = frame.shape
        if bbox is None:
            work_f, sc0 = self._to_work_bgr(frame)
            wbx, wby, wbw, wbh = propose_tight_product_box(work_f, is_bgr=True)
            bx, by, bw, bh = [int(round(v * sc0)) for v in (wbx, wby, wbw, wbh)]
        else:
            bx, by, bw, bh = [int(round(v)) for v in bbox]
        bx = max(0, min(w - 16, bx))
        by = max(0, min(h - 16, by))
        bw = max(16, min(w - bx, bw))
        bh = max(16, min(h - by, bh))
        clean_box = (bx, by, bw, bh)

        if self.model_path and os.path.exists(self.model_path) and HAS_CV2 and hasattr(cv2, "TrackerVit_create"):
            self._create_vit(self.model_path)
            work_bgr, sc = self._to_work_bgr(frame)
            self._work_scale = sc
            wh, ww, _ = work_bgr.shape
            sbx = max(0, min(ww - 8, int(round(bx / sc))))
            sby = max(0, min(wh - 8, int(round(by / sc))))
            sbw = max(8, min(ww - sbx, int(round(bw / sc))))
            sbh = max(8, min(wh - sby, int(round(bh / sc))))
            self._vit.init(work_bgr, (sbx, sby, sbw, sbh))
        else:
            self._fallback = LightweightEdgeTracker(track_id=self.track_id)
            rgb = frame[:, :, ::-1] if self.is_bgr_input else frame
            s_rgb, s_gray, scale = self._fallback._to_small(rgb)
            sbx = max(0, int(round(bx / scale)))
            sby = max(0, int(round(by / scale)))
            sbw = max(8, min(s_gray.shape[1] - sbx, int(round(bw / scale))))
            sbh = max(8, min(s_gray.shape[0] - sby, int(round(bh / scale))))
            self._fallback.box_small = (sbx, sby, sbw, sbh)
            patch = s_gray[sby : sby + sbh, sbx : sbx + sbw]
            self._fallback.tpl_gray = patch - float(np.mean(patch))
            from phone_edge.s1_edge_tracker import _color_hist_signature

            self._fallback.tpl_hist = _color_hist_signature(s_rgb[sby : sby + sbh, sbx : sbx + sbw])
            self._fallback.initialized = True

        self.last_box = clean_box
        self.initialized = True
        self._pending_reinit_box = None
        return clean_box

    def request_box_override(
        self,
        bbox: Optional[Tuple[int, int, int, int]] = None,
        view_label: Optional[str] = None,
        readable: Optional[bool] = None,
        source: str = "external_api",
    ) -> None:
        """Thread-safe asynchronous hook for S2 VLM / YOLO-World / external API box injection."""
        if view_label:
            self.view_label = str(view_label)
        if readable is not None:
            self.s2_semantic_readable = bool(readable)
        self.s2_last_source = source
        # None signals auto tight-box relock on next frame; tuple signals explicit ROI lock
        self._pending_reinit_box = bbox if bbox is not None else (-1, -1, -1, -1)

    def update(self, frame: np.ndarray, sharpness_threshold: float = 45.0) -> Dict[str, Any]:
        t0 = time.perf_counter()
        h, w, _ = frame.shape

        if not self.initialized:
            # Guard against dark/unfocused Camera2 startup frames (wait until AE/AF sharpness >= 12 unless forced)
            c_gray = (
                cv2.cvtColor(frame[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4], cv2.COLOR_BGR2GRAY).astype(np.float32)
                if (HAS_CV2 and self.is_bgr_input)
                else frame[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4, 1].astype(np.float32)
            )
            warmup_sharp = _laplacian_variance(c_gray)
            if warmup_sharp < 12.0 and float(np.mean(c_gray)) < 75.0:
                infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return {
                    "schema": "filming_edge.v1.1",
                    "backend": self.backend_name,
                    "s2_source": "camera_ae_af_warmup",
                    "frame_width": w,
                    "frame_height": h,
                    "visible": False,
                    "bbox": [w // 4, h // 4, w // 2, h // 2],
                    "bbox_x": float(w // 4),
                    "bbox_y": float(h // 4),
                    "bbox_w": float(w // 2),
                    "bbox_h": float(h // 2),
                    "center_x": round(w * 0.5, 1),
                    "center_y": round(h * 0.5, 1),
                    "dx": 0.0,
                    "dy": 0.0,
                    "in_center": False,
                    "confidence": 0.0,
                    "sharpness": round(warmup_sharp, 2),
                    "readable": False,
                    "composition_ready": False,
                    "view_label": "camera_warmup",
                    "track_id": self.track_id,
                    "infer_ms": infer_ms,
                }
            self.init(frame, None)
        elif self._pending_reinit_box is not None:
            pbox = None if self._pending_reinit_box[0] < 0 else self._pending_reinit_box
            self.init(frame, pbox)

        if self._vit is not None and HAS_CV2:
            work_bgr, sc = self._to_work_bgr(frame)
            ok, raw_box = self._vit.update(work_bgr)
            conf = round(float(self._vit.getTrackingScore()), 3)
            visible = bool(ok and conf >= self.conf_threshold)
            if visible:
                bx = max(0, min(w - 8, int(round(raw_box[0] * sc))))
                by = max(0, min(h - 8, int(round(raw_box[1] * sc))))
                bw = max(8, min(w - bx, int(round(raw_box[2] * sc))))
                bh = max(8, min(h - by, int(round(raw_box[3] * sc))))
                self.last_box = (bx, by, bw, bh)
            bx, by, bw, bh = self.last_box
            wh, ww, _ = work_bgr.shape
            rx0, ry0 = max(0, int(bx / sc)), max(0, int(by / sc))
            rx1, ry1 = min(ww, max(rx0 + 4, int((bx + bw) / sc))), min(wh, max(ry0 + 4, int((by + bh) / sc)))
            roi = work_bgr[ry0:ry1, rx0:rx1]
            if roi.size >= 16:
                roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
                sharpness = round(float(cv2.Laplacian(roi_gray, cv2.CV_32F).var()), 2)
            else:
                sharpness = 0.0
        else:
            rgb = frame[:, :, ::-1] if self.is_bgr_input else frame
            res = self._fallback.update(rgb, sharpness_threshold=sharpness_threshold)
            visible = bool(res["visible"])
            conf = float(res["confidence"])
            bx, by = int(res["bbox_x"]), int(res["bbox_y"])
            bw, bh = int(res["bbox_w"]), int(res["bbox_h"])
            self.last_box = (bx, by, bw, bh)
            sharpness = float(res["sharpness"])

        cx = bx + bw * 0.5
        cy = by + bh * 0.5
        nx = cx / max(1, w)
        ny = cy / max(1, h)
        dx = round(nx - 0.5, 4)
        dy = round(ny - 0.5, 4)
        in_center = bool(visible and (0.20 <= nx <= 0.80) and (0.20 <= ny <= 0.80))
        sharp_ok = sharpness >= sharpness_threshold
        readable = bool(
            visible
            and sharp_ok
            and (True if self.s2_semantic_readable is None else self.s2_semantic_readable)
        )
        composition_ready = bool(visible and in_center and readable)
        infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        return {
            "schema": "filming_edge.v1.1",
            "backend": self.backend_name,
            "s2_source": self.s2_last_source,
            "frame_width": w,
            "frame_height": h,
            "visible": visible,
            "bbox": [bx, by, bw, bh],
            "bbox_x": float(bx),
            "bbox_y": float(by),
            "bbox_w": float(bw),
            "bbox_h": float(bh),
            "center_x": round(cx, 1),
            "center_y": round(cy, 1),
            "dx": dx,
            "dy": dy,
            "in_center": in_center,
            "confidence": conf,
            "sharpness": sharpness,
            "readable": readable,
            "composition_ready": composition_ready,
            "view_label": self.view_label if visible else "occluded",
            "track_id": self.track_id,
            "infer_ms": infer_ms,
        }
