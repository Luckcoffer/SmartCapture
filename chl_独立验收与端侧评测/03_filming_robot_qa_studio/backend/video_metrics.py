"""Real video inspection via ffprobe/ffmpeg + NumPy Laplacian sharpness & anti-replay hashing."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


from .mp4_decode_verifier import sha256_file, verify_mp4_clip


def _find_bin(name: str) -> Optional[str]:
    return shutil.which(name)


def probe_video(path: str) -> Dict[str, Any]:
    """Run ffprobe to verify decodability, codec, resolution, fps, duration, and file size."""
    if not os.path.isfile(path):
        return {
            "exists": False,
            "decodable": False,
            "error": f"File not found: {path}",
            "size_bytes": 0,
        }
    size_bytes = os.path.getsize(path)
    if size_bytes == 0:
        return {
            "exists": True,
            "decodable": False,
            "error": "Empty file (0 bytes)",
            "size_bytes": 0,
        }

    ffprobe_bin = _find_bin("ffprobe")
    if not ffprobe_bin:
        cv_rep = verify_mp4_clip(path)
        return {
            "exists": True,
            "decodable": bool(cv_rep.get("decodable")),
            "size_bytes": size_bytes,
            "duration_sec": float(cv_rep.get("duration_sec", 0.0)),
            "width": int(cv_rep.get("display_width", cv_rep.get("coded_width", 0))),
            "height": int(cv_rep.get("display_height", cv_rep.get("coded_height", 0))),
            "coded_width": int(cv_rep.get("coded_width", 0)),
            "coded_height": int(cv_rep.get("coded_height", 0)),
            "tkhd_rotation_deg": int(cv_rep.get("tkhd_rotation_deg", 0)),
            "fps": float(cv_rep.get("fps", 0.0)),
            "nb_frames": int(cv_rep.get("decoded_frames", 0)),
            "codec": "mp4_opencv_decoded",
            "sha256": cv_rep.get("sha256") or sha256_file(path),
            "error": cv_rep.get("error", ""),
        }

    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if proc.returncode != 0:
        return {
            "exists": True,
            "decodable": False,
            "error": (proc.stderr or "ffprobe failed").strip(),
            "size_bytes": size_bytes,
            "sha256": sha256_file(path),
        }

    data = json.loads(proc.stdout or "{}")
    vstreams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    if not vstreams:
        return {
            "exists": True,
            "decodable": False,
            "error": "No video stream found",
            "size_bytes": size_bytes,
            "sha256": sha256_file(path),
        }

    vs = vstreams[0]
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or vs.get("duration") or 0.0)
    width = int(vs.get("width") or 0)
    height = int(vs.get("height") or 0)
    fps_raw = vs.get("avg_frame_rate") or vs.get("r_frame_rate") or "0/1"
    try:
        num, den = fps_raw.split("/")
        fps = float(num) / float(den) if float(den) > 0 else 0.0
    except Exception:
        fps = 0.0
    nb_frames = int(vs.get("nb_frames") or round(duration * fps))

    return {
        "exists": True,
        "decodable": duration > 0 and width > 0 and height > 0,
        "size_bytes": size_bytes,
        "duration_sec": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 2),
        "nb_frames": nb_frames,
        "codec": vs.get("codec_name", "unknown"),
        "sha256": sha256_file(path),
    }


def laplacian_variance(gray: np.ndarray) -> float:
    """Compute 2D discrete Laplacian variance (focus/sharpness metric) purely with NumPy."""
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


def sample_video_sharpness_and_fingerprint(
    path: str,
    sample_fps: float = 2.0,
    target_width: int = 320,
    target_height: int = 180,
) -> Dict[str, Any]:
    """Decode sampled grayscale frames via ffmpeg pipe to compute sharpness timeline and perceptual frame fingerprint."""
    ffmpeg_bin = _find_bin("ffmpeg")
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        return {
            "sampled_frames": 0,
            "timeline": [],
            "mean_sharpness": 0.0,
            "min_sharpness": 0.0,
            "max_sharpness": 0.0,
            "visual_fingerprint": "",
        }
    if not ffmpeg_bin:
        cv_rep = verify_mp4_clip(path)
        return {
            "sampled_frames": int(cv_rep.get("sampled_frames", 0)),
            "timeline": cv_rep.get("timeline", []),
            "mean_sharpness": float(cv_rep.get("mean_sharpness", 0.0)),
            "min_sharpness": float(cv_rep.get("min_sharpness", 0.0)),
            "max_sharpness": float(cv_rep.get("max_sharpness", 0.0)),
            "visual_fingerprint": str(cv_rep.get("visual_fingerprint", "")),
        }

    cmd = [
        ffmpeg_bin,
        "-v",
        "error",
        "-i",
        path,
        "-vf",
        f"fps={sample_fps},scale={target_width}:{target_height},format=gray",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=30)
    if proc.returncode != 0 or not proc.stdout:
        return {
            "sampled_frames": 0,
            "timeline": [],
            "mean_sharpness": 0.0,
            "min_sharpness": 0.0,
            "max_sharpness": 0.0,
            "visual_fingerprint": "",
        }

    frame_size = target_width * target_height
    raw = proc.stdout
    n_frames = len(raw) // frame_size
    if n_frames == 0:
        return {
            "sampled_frames": 0,
            "timeline": [],
            "mean_sharpness": 0.0,
            "min_sharpness": 0.0,
            "max_sharpness": 0.0,
            "visual_fingerprint": "",
        }

    timeline: List[Dict[str, float]] = []
    fp_hasher = hashlib.sha256()
    sharp_vals: List[float] = []

    for i in range(n_frames):
        buf = raw[i * frame_size : (i + 1) * frame_size]
        frame = np.frombuffer(buf, dtype=np.uint8).reshape((target_height, target_width))
        # Central 60% ROI sharpness & full-frame sharpness
        y0, y1 = int(target_height * 0.2), int(target_height * 0.8)
        x0, x1 = int(target_width * 0.2), int(target_width * 0.8)
        roi_sharp = laplacian_variance(frame[y0:y1, x0:x1])
        sharp_vals.append(roi_sharp)
        timeline.append(
            {
                "timestamp_sec": round(i / sample_fps, 2),
                "roi_sharpness": round(roi_sharp, 2),
            }
        )
        # Coarse 16x9 quantized visual digest so re-encoded duplicates are still caught
        small = frame.reshape(9, target_height // 9, 16, target_width // 16).mean(axis=(1, 3))
        bits = (small > small.mean()).astype(np.uint8).tobytes()
        fp_hasher.update(bits)

    return {
        "sampled_frames": n_frames,
        "timeline": timeline,
        "mean_sharpness": round(float(np.mean(sharp_vals)), 2),
        "min_sharpness": round(float(np.min(sharp_vals)), 2),
        "max_sharpness": round(float(np.max(sharp_vals)), 2),
        "visual_fingerprint": fp_hasher.hexdigest()[:24],
    }
