"""Pure-Python ISO-BMFF/MP4 box (`mvhd` + `tkhd` rotation matrix) & OpenCV frame-level decode verifier.

Eliminates external `ffprobe` / `ffmpeg` binary dependencies on Windows/Android/Termux hosts:
1. Parses MP4 top-level boxes (`ftyp`, `moov`, `mdat`), `mvhd` container duration, and the video track's
   `tkhd` 3x3 fixed-point transformation matrix (detecting 0/90/180/270 deg portrait/landscape tags such as
   Xiaomi 9 CameraX 1920x1080 + 90 deg `tkhd` clips that render sideways in naive OpenCV readers).
2. Uses `cv2.VideoCapture` to perform true frame-level hardware/software decoding, auto-applying `tkhd`
   orientation when evaluating head/mid/tail Laplacian sharpness (>= 45), central 60% framing hit rate (>= 80%),
   overexposure ratio (< 45%), perceptual anti-replay fingerprint, and `X-Clip-Sha256` receipt reconciliation.
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np


CONTAINER_BOXES = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"udta"}


def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def laplacian_variance(gray: np.ndarray) -> float:
    """Compute 2D discrete Laplacian variance (focus/sharpness metric)."""
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    g = gray.astype(np.float32)
    lap = (
        g[:-2, 1:-1]
        + g[2:, 1:-1]
        + g[1:-1, :-2]
        + g[1:-1, 2:]
        - 4.0 * g[1:-1, 1:-1]
    )
    return float(np.var(lap))


def _matrix_to_rotation_deg(matrix_9: Tuple[int, ...]) -> int:
    """Convert ISO/IEC 14496-12 `tkhd` 3x3 matrix [a,b,u,c,d,v,x,y,w] (16.16 fixed-point) to CW degrees."""
    a = matrix_9[0] / 65536.0
    b = matrix_9[1] / 65536.0
    c = matrix_9[3] / 65536.0
    d = matrix_9[4] / 65536.0

    # Standard canonical check first
    if round(a) == 1 and round(b) == 0 and round(c) == 0 and round(d) == 1:
        return 0
    if round(a) == 0 and round(b) == 1 and round(c) == -1 and round(d) == 0:
        return 90
    if round(a) == -1 and round(b) == 0 and round(c) == 0 and round(d) == -1:
        return 180
    if round(a) == 0 and round(b) == -1 and round(c) == 1 and round(d) == 0:
        return 270

    angle = int(round(math.degrees(math.atan2(b, a)))) % 360
    # Snap within 2 degrees of orthogonal quadrants
    for ortho in (0, 90, 180, 270):
        if abs(angle - ortho) <= 2 or abs(angle - (ortho + 360)) <= 2:
            return ortho
    return angle


def _parse_mvhd(payload: bytes) -> Optional[float]:
    if len(payload) < 20:
        return None
    version = payload[0]
    if version == 0 and len(payload) >= 20:
        timescale, duration = struct.unpack(">II", payload[12:20])
    elif version == 1 and len(payload) >= 32:
        timescale, duration = struct.unpack(">IQ", payload[20:32])
    else:
        return None
    if timescale == 0:
        return 0.0
    return float(duration) / float(timescale)


def _parse_tkhd(payload: bytes) -> Optional[Dict[str, Any]]:
    if len(payload) < 84:
        return None
    version = payload[0]
    flags = int.from_bytes(payload[1:4], "big")
    if version == 0:
        if len(payload) < 84:
            return None
        track_id = struct.unpack(">I", payload[12:16])[0]
        matrix_offset = 40
        dim_offset = 76
    elif version == 1:
        if len(payload) < 96:
            return None
        track_id = struct.unpack(">I", payload[20:24])[0]
        matrix_offset = 52
        dim_offset = 88
    else:
        return None

    matrix_9 = struct.unpack(">9i", payload[matrix_offset : matrix_offset + 36])
    width_fp, height_fp = struct.unpack(">II", payload[dim_offset : dim_offset + 8])
    width = round(width_fp / 65536.0, 2)
    height = round(height_fp / 65536.0, 2)
    rot_deg = _matrix_to_rotation_deg(matrix_9)

    return {
        "track_id": int(track_id),
        "flags": flags,
        "width": width,
        "height": height,
        "rotation_deg": rot_deg,
        "matrix_16_16": [
            round(matrix_9[0] / 65536.0, 4),
            round(matrix_9[1] / 65536.0, 4),
            round(matrix_9[3] / 65536.0, 4),
            round(matrix_9[4] / 65536.0, 4),
        ],
    }


def _iter_boxes(f, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            break
        size32, box_type = struct.unpack(">I4s", hdr)
        header_len = 8
        if size32 == 1:
            ext = f.read(8)
            if len(ext) < 8:
                break
            box_size = struct.unpack(">Q", ext)[0]
            header_len = 16
        elif size32 == 0:
            box_size = end - pos
        else:
            box_size = size32

        if box_size < header_len or pos + box_size > end:
            # Truncated / corrupt box boundary
            yield box_type, pos, header_len, end - pos, True
            break

        yield box_type, pos, header_len, box_size, False
        pos += box_size


def inspect_mp4_boxes(path: str) -> Dict[str, Any]:
    """Parse MP4 container boxes, `mvhd` duration, and video `tkhd` rotation metadata in pure Python."""
    if not os.path.isfile(path):
        return {
            "exists": False,
            "container_valid": False,
            "error": f"File not found: {path}",
            "size_bytes": 0,
        }

    file_size = os.path.getsize(path)
    if file_size == 0:
        return {
            "exists": True,
            "container_valid": False,
            "error": "Empty file (0 bytes)",
            "size_bytes": 0,
        }

    top_boxes: List[str] = []
    truncated_box = False
    mvhd_duration_sec: Optional[float] = None
    video_tracks: List[Dict[str, Any]] = []
    all_tracks: List[Dict[str, Any]] = []

    def _walk(f, start: int, end: int, depth: int = 0, current_trak: Optional[Dict[str, Any]] = None) -> None:
        nonlocal truncated_box, mvhd_duration_sec
        for btype, bpos, hlen, bsize, is_trunc in _iter_boxes(f, start, end):
            bname = btype.decode("latin1", errors="replace")
            if depth == 0:
                top_boxes.append(bname)
            if is_trunc:
                truncated_box = True
                return

            payload_start = bpos + hlen
            payload_len = bsize - hlen
            payload_end = bpos + bsize

            if btype == b"trak":
                trak_ctx: Dict[str, Any] = {"is_video": False, "tkhd": None}
                _walk(f, payload_start, payload_end, depth + 1, trak_ctx)
                all_tracks.append(trak_ctx)
                tk = trak_ctx.get("tkhd")
                if trak_ctx.get("is_video") or (tk and tk.get("width", 0) > 0 and tk.get("height", 0) > 0):
                    if tk:
                        video_tracks.append(tk)
            elif btype in CONTAINER_BOXES:
                _walk(f, payload_start, payload_end, depth + 1, current_trak)
            elif btype == b"mvhd" and payload_len <= 256:
                f.seek(payload_start)
                dur = _parse_mvhd(f.read(payload_len))
                if dur is not None:
                    mvhd_duration_sec = round(dur, 4)
            elif btype == b"tkhd" and current_trak is not None and payload_len <= 256:
                f.seek(payload_start)
                current_trak["tkhd"] = _parse_tkhd(f.read(payload_len))
            elif btype == b"vmhd" and current_trak is not None:
                current_trak["is_video"] = True
            elif btype == b"hdlr" and current_trak is not None and payload_len >= 12:
                f.seek(payload_start + 8)
                handler_type = f.read(4)
                if handler_type == b"vide":
                    current_trak["is_video"] = True

    with open(path, "rb") as f:
        _walk(f, 0, file_size, depth=0)

    has_ftyp = "ftyp" in top_boxes
    has_moov = "moov" in top_boxes
    has_mdat = "mdat" in top_boxes
    container_valid = bool(has_ftyp and has_moov and has_mdat and not truncated_box)

    primary_vtrack = video_tracks[0] if video_tracks else None
    rotation_deg = int(primary_vtrack["rotation_deg"]) if primary_vtrack else 0
    tkhd_w = float(primary_vtrack["width"]) if primary_vtrack else 0.0
    tkhd_h = float(primary_vtrack["height"]) if primary_vtrack else 0.0

    err = ""
    if not container_valid:
        reasons = []
        if not has_ftyp:
            reasons.append("missing ftyp")
        if not has_moov:
            reasons.append("missing moov (unfinalized MP4)")
        if not has_mdat:
            reasons.append("missing mdat")
        if truncated_box:
            reasons.append("truncated MP4 box boundary")
        err = "; ".join(reasons)

    return {
        "exists": True,
        "size_bytes": file_size,
        "top_level_boxes": top_boxes,
        "has_ftyp": has_ftyp,
        "has_moov": has_moov,
        "has_mdat": has_mdat,
        "truncated_box": truncated_box,
        "container_valid": container_valid,
        "mvhd_duration_sec": mvhd_duration_sec,
        "video_track_count": len(video_tracks),
        "total_track_count": len(all_tracks),
        "tkhd_rotation_deg": rotation_deg,
        "tkhd_width": tkhd_w,
        "tkhd_height": tkhd_h,
        "video_tkhd": primary_vtrack,
        "error": err,
    }


def apply_orientation(frame: np.ndarray, rotation_deg: int) -> np.ndarray:
    """Rotate decoded BGR/gray frame according to `tkhd` CW rotation angle."""
    rot = rotation_deg % 360
    if rot == 90:
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    if rot == 180:
        return cv2.rotate(frame, cv2.ROTATE_180)
    if rot == 270:
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return frame


def estimate_target_center_in_frame(frame: np.ndarray) -> Tuple[bool, float, float, float]:
    """Estimate primary foreground box centroid (nx, ny) & central-ROI overexposure ratio on a decoded frame."""
    h, w = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame

    y0, y1 = int(h * 0.20), int(h * 0.80)
    x0, x1 = int(w * 0.20), int(w * 0.80)
    roi = gray[y0:y1, x0:x1]
    overexposed_ratio = float(np.mean(roi >= 245)) if roi.size > 0 else 0.0

    # Combine high-gradient edges + deviation from border background mean to locate textured product box
    border_pixels = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    bg_med = float(np.median(border_pixels))
    diff = np.abs(gray.astype(np.float32) - bg_med)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.hypot(gx, gy)
    sal = 0.55 * diff + 0.45 * np.clip(grad, 0, 255)

    thresh_val = max(22.0, float(np.percentile(sal, 82)))
    mask = (sal >= thresh_val).astype(np.uint8) * 255
    # Zero out outer 2% border artifacts
    bx, by = max(1, int(w * 0.02)), max(1, int(h * 0.02))
    mask[:by, :] = 0
    mask[-by:, :] = 0
    mask[:, :bx] = 0
    mask[:, -bx:] = 0

    ys, xs = np.nonzero(mask)
    if len(xs) < max(25, int(w * h * 0.004)):
        return False, 0.5, 0.5, overexposed_ratio

    nx = float(np.mean(xs)) / float(w)
    ny = float(np.mean(ys)) / float(h)
    return True, round(nx, 4), round(ny, 4), round(overexposed_ratio, 4)


def inject_tkhd_rotation_for_test(src_mp4: str, dst_mp4: str, rotation_deg: int = 90) -> bool:
    """Patch a valid MP4's video `tkhd` 3x3 matrix to simulate smartphone portrait rotation tags (90/180/270)."""
    rot = rotation_deg % 360
    if rot == 0:
        mat = (65536, 0, 0, 0, 65536, 0, 0, 0, 1073741824)
    elif rot == 90:
        mat = (0, 65536, 0, -65536, 0, 0, 0, 0, 1073741824)
    elif rot == 180:
        mat = (-65536, 0, 0, 0, -65536, 0, 0, 0, 1073741824)
    elif rot == 270:
        mat = (0, -65536, 0, 65536, 0, 0, 0, 0, 1073741824)
    else:
        raise ValueError(f"Unsupported orthogonal test rotation: {rotation_deg}")

    with open(src_mp4, "rb") as f:
        data = bytearray(f.read())

    patched = False

    def _patch_range(start: int, end: int) -> None:
        nonlocal patched
        pos = start
        while pos + 8 <= end:
            size32, btype = struct.unpack(">I4s", data[pos : pos + 8])
            hlen = 8
            if size32 == 1:
                bsize = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
                hlen = 16
            elif size32 == 0:
                bsize = end - pos
            else:
                bsize = size32
            if bsize < hlen or pos + bsize > end:
                break
            pstart = pos + hlen
            pend = pos + bsize
            if btype in CONTAINER_BOXES:
                _patch_range(pstart, pend)
            elif btype == b"tkhd" and (pend - pstart) >= 84:
                ver = data[pstart]
                moff = pstart + (40 if ver == 0 else 52)
                doff = pstart + (76 if ver == 0 else 88)
                w_fp, h_fp = struct.unpack(">II", data[doff : doff + 8])
                if w_fp > 0 and h_fp > 0:
                    data[moff : moff + 36] = struct.pack(">9i", *mat)
                    patched = True
            pos += bsize

    _patch_range(0, len(data))
    with open(dst_mp4, "wb") as f:
        f.write(data)
    return patched


def verify_mp4_clip(
    path: str,
    expected_sha256: str = "",
    expected_duration_sec: Optional[float] = None,
    min_sharpness: float = 45.0,
    min_center_hit_rate: float = 0.80,
    max_overexposed_ratio: float = 0.45,
    max_sampled_frames: int = 45,
    auto_orient_tkhd: bool = True,
) -> Dict[str, Any]:
    """Full frame-level decode & `tkhd` orientation audit without `ffprobe`."""
    box_info = inspect_mp4_boxes(path)
    if not box_info.get("exists") or box_info.get("size_bytes", 0) == 0:
        return {
            **box_info,
            "decodable": False,
            "decode_backend": "opencv_videocapture_no_ffprobe",
            "decoded_frames": 0,
            "sha256": "",
            "sha256_match": False if expected_sha256 else True,
            "overall_clip_pass": False,
        }

    actual_sha = sha256_file(path)
    sha_match = (actual_sha.lower() == expected_sha256.strip().lower()) if expected_sha256 else True

    if not box_info.get("container_valid"):
        return {
            **box_info,
            "decodable": False,
            "decode_backend": "opencv_videocapture_no_ffprobe",
            "decoded_frames": 0,
            "sha256": actual_sha,
            "sha256_match": sha_match,
            "overall_clip_pass": False,
        }

    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        return {
            **box_info,
            "decodable": False,
            "decode_backend": "opencv_videocapture_no_ffprobe",
            "decoded_frames": 0,
            "sha256": actual_sha,
            "sha256_match": sha_match,
            "error": "cv2.VideoCapture failed to open MP4 stream",
            "overall_clip_pass": False,
        }

    reported_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    reported_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    coded_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    coded_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)

    # Disable OpenCV's inconsistent auto-rotation so we apply exact deterministic `tkhd` rotation ourselves
    orient_prop = getattr(cv2, "CAP_PROP_ORIENTATION_AUTO", None)
    if orient_prop is not None:
        try:
            cap.set(orient_prop, 0)
        except Exception:
            pass

    rotation_deg = int(box_info.get("tkhd_rotation_deg", 0))
    stride = max(1, reported_frames // max_sampled_frames) if reported_frames > max_sampled_frames else 1

    decoded_total = 0
    sampled_sharpness: List[float] = []
    timeline: List[Dict[str, float]] = []
    center_hits = 0
    visible_samples = 0
    overexposed_samples: List[float] = []
    fp_hasher = hashlib.sha256()
    display_w, display_h = coded_w, coded_h

    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            idx = decoded_total
            decoded_total += 1
            if idx == 0:
                coded_h, coded_w = frame.shape[:2]

            if idx % stride != 0 and idx != max(0, reported_frames - 1):
                continue

            eval_frame = apply_orientation(frame, rotation_deg) if auto_orient_tkhd else frame
            display_h, display_w = eval_frame.shape[:2]
            gray = cv2.cvtColor(eval_frame, cv2.COLOR_BGR2GRAY)

            y0, y1 = int(display_h * 0.20), int(display_h * 0.80)
            x0, x1 = int(display_w * 0.20), int(display_w * 0.80)
            roi_sharp = laplacian_variance(gray[y0:y1, x0:x1])
            sampled_sharpness.append(roi_sharp)

            fps_eff = reported_fps if reported_fps > 0 else 30.0
            timeline.append(
                {
                    "frame_idx": idx,
                    "timestamp_sec": round(idx / fps_eff, 3),
                    "roi_sharpness": round(roi_sharp, 2),
                }
            )

            vis, nx, ny, overexp = estimate_target_center_in_frame(eval_frame)
            overexposed_samples.append(overexp)
            if vis:
                visible_samples += 1
                if 0.20 <= nx <= 0.80 and 0.20 <= ny <= 0.80:
                    center_hits += 1

            small = cv2.resize(gray, (16, 9), interpolation=cv2.INTER_AREA)
            bits = (small > float(np.mean(small))).astype(np.uint8).tobytes()
            fp_hasher.update(bits)
    finally:
        cap.release()

    if decoded_total == 0:
        return {
            **box_info,
            "decodable": False,
            "decode_backend": "opencv_videocapture_no_ffprobe",
            "decoded_frames": 0,
            "sha256": actual_sha,
            "sha256_match": sha_match,
            "error": "Zero decodable video frames in MP4 stream",
            "overall_clip_pass": False,
        }

    fps_used = reported_fps if reported_fps > 0 else 30.0
    decoded_duration_sec = round(decoded_total / fps_used, 3)
    mvhd_dur = box_info.get("mvhd_duration_sec")
    effective_duration_sec = round(float(mvhd_dur), 3) if mvhd_dur and mvhd_dur > 0 else decoded_duration_sec

    duration_match = True
    if expected_duration_sec is not None and expected_duration_sec > 0:
        duration_match = abs(effective_duration_sec - expected_duration_sec) <= max(0.6, expected_duration_sec * 0.15)

    head_sharp = round(sampled_sharpness[0], 2) if sampled_sharpness else 0.0
    mid_sharp = round(sampled_sharpness[len(sampled_sharpness) // 2], 2) if sampled_sharpness else 0.0
    tail_sharp = round(sampled_sharpness[-1], 2) if sampled_sharpness else 0.0
    mean_sharp = round(float(np.mean(sampled_sharpness)), 2) if sampled_sharpness else 0.0
    min_sharp = round(float(np.min(sampled_sharpness)), 2) if sampled_sharpness else 0.0
    max_sharp = round(float(np.max(sampled_sharpness)), 2) if sampled_sharpness else 0.0

    center_hit_rate = round(center_hits / visible_samples, 4) if visible_samples > 0 else 0.0
    mean_overexp = round(float(np.mean(overexposed_samples)), 4) if overexposed_samples else 0.0

    sideways_raw_risk = bool(rotation_deg in (90, 270) and coded_w >= coded_h)
    display_orientation = "portrait" if display_h > display_w else "landscape"

    sharpness_pass = mean_sharp >= min_sharpness and tail_sharp >= (min_sharpness * 0.7)
    center_pass = center_hit_rate >= min_center_hit_rate
    exposure_pass = mean_overexp < max_overexposed_ratio
    decodable = decoded_total > 0 and coded_w > 0 and coded_h > 0 and effective_duration_sec > 0

    overall_pass = bool(
        decodable
        and sha_match
        and duration_match
        and sharpness_pass
        and center_pass
        and exposure_pass
    )

    return {
        **box_info,
        "decodable": decodable,
        "decode_backend": "opencv_videocapture_no_ffprobe",
        "coded_width": coded_w,
        "coded_height": coded_h,
        "display_width": display_w,
        "display_height": display_h,
        "display_orientation": display_orientation,
        "sideways_raw_risk_detected": sideways_raw_risk,
        "orientation_mount_recommendation": (
            "Option_A_Horizontal_Mount_Recommended (clip uses 90/270 deg tkhd rotation tag on landscape buffer)"
            if sideways_raw_risk
            else "Native_Landscape_Zero_Rotation_OK"
        ),
        "fps": round(fps_used, 2),
        "reported_frames": reported_frames,
        "decoded_frames": decoded_total,
        "decoded_duration_sec": decoded_duration_sec,
        "duration_sec": effective_duration_sec,
        "duration_match": duration_match,
        "sha256": actual_sha,
        "sha256_match": sha_match,
        "head_sharpness": head_sharp,
        "mid_sharpness": mid_sharp,
        "tail_sharpness": tail_sharp,
        "mean_sharpness": mean_sharp,
        "min_sharpness": min_sharp,
        "max_sharpness": max_sharp,
        "sharpness_pass": sharpness_pass,
        "sampled_frames": len(sampled_sharpness),
        "visible_sampled_frames": visible_samples,
        "center_60x60_hit_rate": center_hit_rate,
        "center_60x60_pass": center_pass,
        "mean_overexposed_ratio": mean_overexp,
        "overexposure_pass": exposure_pass,
        "visual_fingerprint": fp_hasher.hexdigest()[:24],
        "timeline": timeline,
        "overall_clip_pass": overall_pass,
    }
