#!/usr/bin/env python3
"""
On-device S1 edge visual tracking, ROI Laplacian sharpness evaluation,
automatic clearest-clip selection, and ffmpeg editing pipeline.

Designed to run 100% on-device inside Termux on Redmi K40 Pro (Snapdragon 888 / SM8350).
Supports OpenCV (`cv2`) as primary backend and vectorized NumPy + ffmpeg pipe as a
zero-extra-dependency fallback backend.
"""

from __future__ import annotations

import argparse
import sys
import hashlib
import json
import platform
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

if __package__:
    from .box_tracker import BoxTracker, detect_box
else:
    from box_tracker import BoxTracker, detect_box

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:
    cv2 = None
    HAS_CV2 = False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_video(path: Path) -> Dict[str, Any]:
    """Read video metadata using ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames,duration:stream_side_data=rotation",
        "-show_entries",
        "format=duration,size",
        "-of",
        "json",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {res.stderr.strip()}")
    data = json.loads(res.stdout)
    streams = data.get("streams", [])
    if not streams:
        raise RuntimeError(f"No video stream found in {path}")
    s = streams[0]
    fmt = data.get("format", {})

    def parse_rate(rate_str: str) -> float:
        if not rate_str or rate_str == "0/0":
            return 30.0
        if "/" in rate_str:
            a, b = rate_str.split("/", 1)
            return float(a) / max(float(b), 1e-6)
        return float(rate_str)

    fps = parse_rate(s.get("avg_frame_rate") or s.get("r_frame_rate") or "30/1")
    duration = float(fmt.get("duration") or s.get("duration") or 0.0)
    # Both ffmpeg and OpenCV apply the display rotation during decode.
    rotation = next((int(r["rotation"]) for r in s.get("side_data_list", []) if "rotation" in r), 0)
    width, height = int(s["width"]), int(s["height"])
    if rotation % 180 == 90:
        width, height = height, width
    return {
        "codec": s.get("codec_name", "unknown"),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "duration_s": round(duration, 3),
        "size_bytes": int(fmt.get("size", path.stat().st_size)),
    }


def laplacian_variance(gray_roi: np.ndarray) -> float:
    """Compute exact 4-neighbor discrete Laplacian variance on a 2D grayscale array."""
    if gray_roi.shape[0] < 3 or gray_roi.shape[1] < 3:
        return 0.0
    if HAS_CV2:
        lap = cv2.Laplacian(gray_roi, cv2.CV_64F)
        return float(lap.var())
    arr = gray_roi.astype(np.float32)
    lap = (
        arr[:-2, 1:-1]
        + arr[2:, 1:-1]
        + arr[1:-1, :-2]
        + arr[1:-1, 2:]
        - 4.0 * arr[1:-1, 1:-1]
    )
    return float(np.var(lap))


def detect_initial_roi(gray: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
    return detect_box(gray)[0]


class FastS1Tracker(BoxTracker):
    """Keep the original frame interface and full-resolution sharpness metric."""

    def update(self, gray: np.ndarray) -> Dict[str, Any]:
        result = super().update(gray)
        sharp = 0.
        if result["visible"]:
            x, y, w, h = result["bbox"]
            sharp = laplacian_variance(gray[y:y+h, x:x+w])
        result["laplacian_var"] = round(sharp, 2)
        return result


def iter_gray_frames(video_path: Path, meta: Dict[str, Any], color=False):
    """Yield (frame_index, timestamp_s, gray_uint8_2d) using cv2 or ffmpeg pipe."""
    fps = meta["fps"] if meta["fps"] > 0 else 30.0
    if HAS_CV2:
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise RuntimeError(f"OpenCV failed to open {video_path}")
        idx = 0
        try:
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                gray = frame if color else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                yield idx, idx / fps, gray
                idx += 1
        finally:
            cap.release()
        return

    # Pure ffmpeg raw grayscale luma pipe fallback
    w, h = meta["width"], meta["height"]
    frame_bytes = w * h
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(video_path),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    assert proc.stdout is not None
    idx = 0
    try:
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            gray = np.frombuffer(buf, dtype=np.uint8).reshape((h, w))
            yield idx, idx / fps, gray
            idx += 1
    finally:
        proc.stdout.close()
        if proc.wait() != 0:
            raise RuntimeError(f"FFmpeg decoding failed: {video_path}")


def analyze_video(
    video_path: Path, clear_threshold: float = 20.0, yolo=False
) -> Dict[str, Any]:
    """Run S1 tracker + ROI Laplacian sharpness over every frame of a video."""
    meta = probe_video(video_path)
    if yolo:
        if not HAS_CV2:
            raise RuntimeError("YOLO + VitTrack requires OpenCV with TrackerVit_create")
        if __package__:
            from .yolo_vit import YoloVit
        else:
            from yolo_vit import YoloVit
        tracker = YoloVit()
    else:
        tracker = FastS1Tracker()

    latencies_ms: List[float] = []
    sharp_values: List[float] = []
    frame_records: List[Dict[str, Any]] = []

    for idx, ts, gray in iter_gray_frames(video_path, meta, color=yolo):
        if idx == 0:
            meta["height"], meta["width"] = gray.shape[:2]
        t0 = time.perf_counter()
        info = tracker.update(gray)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(dt_ms)
        sharp_values.append(info["laplacian_var"])
        info["frame_idx"] = idx
        info["timestamp_s"] = round(ts, 3)
        info["frame_ms"] = round(dt_ms, 3)
        frame_records.append(info)

    if not latencies_ms:
        raise RuntimeError(f"Decoded 0 frames from {video_path}")

    lat_arr = np.array(latencies_ms, dtype=np.float64)
    sharp_arr = np.array(sharp_values, dtype=np.float64)
    mean_ms = float(np.mean(lat_arr))
    p50_ms = float(np.percentile(lat_arr, 50))
    p95_ms = float(np.percentile(lat_arr, 95))
    fps_throughput = 1000.0 / max(mean_ms, 1e-6)

    visible_frames = [r for r in frame_records if r["visible"]]
    visible_ratio = len(visible_frames) / len(frame_records)
    center_in_visible = (
        sum(1 for r in visible_frames if r["in_center_60"]) / len(visible_frames)
        if visible_frames
        else 0.0
    )

    # Compute longest continuous clear run
    fps = meta["fps"] if meta["fps"] > 0 else 30.0
    max_run = 0
    cur_run = 0
    for r in frame_records:
        if r["visible"] and r["laplacian_var"] >= clear_threshold:
            cur_run += 1
            if cur_run > max_run:
                max_run = cur_run
        else:
            cur_run = 0
    max_continuous_clear_s = max_run / fps

    return {
        "video_path": str(video_path),
        "video_meta": meta,
        "backend": "YOLOv8n+OpenCV+VitTrack" if yolo else f"opencv-{cv2.__version__}" if HAS_CV2 else "ffmpeg+numpy",
        "arch": platform.machine(),
        "frame_count": len(frame_records),
        "latency_mean_ms": round(mean_ms, 2),
        "latency_p50_ms": round(p50_ms, 2),
        "latency_p95_ms": round(p95_ms, 2),
        "sustained_fps": round(fps_throughput, 1),
        "sharpness_mean": round(float(np.mean(sharp_arr)), 2),
        "sharpness_p50": round(float(np.percentile(sharp_arr, 50)), 2),
        "sharpness_max": round(float(np.max(sharp_arr)), 2),
        "visible_ratio": round(visible_ratio, 4),
        "offset_summary": {
            "visible_frames": len(visible_frames),
            "mean_distance_px": round(float(np.mean([r["distance_px"] for r in visible_frames])), 2)
                if visible_frames else None,
            "last_frame": {k: frame_records[-1][k] for k in
                           ("visible", "state", "bbox", "center_px", "dx_px", "dy_px", "dx", "dy")},
        },
        "center_60_ratio_on_visible": round(center_in_visible, 4),
        "max_continuous_clear_s": round(max_continuous_clear_s, 3),
        "frames": frame_records,
    }


def select_best_window(
    analysis: Dict[str, Any], target_duration_s: float = 6.0, clear_threshold: float = 20.0
) -> Dict[str, Any]:
    """Sliding-window selection of the clearest, best-centered continuous segment."""
    frames = analysis["frames"]
    fps = analysis["video_meta"]["fps"] or 30.0
    total_dur = analysis["video_meta"]["duration_s"] or (len(frames) / fps)
    dur = min(target_duration_s, max(2.0, total_dur - 0.1))
    win_len = max(1, min(len(frames), int(round(dur * fps))))

    best_score = -1.0
    best_start = 0
    best_stats: Dict[str, Any] = {}

    for start in range(0, len(frames) - win_len + 1):
        sub = frames[start : start + win_len]
        mean_sharp = sum(r["laplacian_var"] for r in sub) / win_len
        vis_r = sum(1 for r in sub if r["visible"]) / win_len
        ctr_r = sum(1 for r in sub if r["in_center_60"]) / win_len

        # Longest clear run inside this candidate window
        max_run = 0
        cur_run = 0
        for r in sub:
            if r["visible"] and r["laplacian_var"] >= clear_threshold:
                cur_run += 1
                max_run = max(max_run, cur_run)
            else:
                cur_run = 0
        clear_s = max_run / fps

        # Prioritize windows that satisfy >= 2s clear, high center ratio, and sharp ROI
        score = mean_sharp * (0.4 + 0.6 * ctr_r) * (0.3 + 0.7 * vis_r)
        if clear_s >= 2.0:
            score += 500.0
        if score > best_score:
            best_score = score
            best_start = start
            best_stats = {
                "mean_sharpness": round(mean_sharp, 2),
                "visible_ratio": round(vis_r, 4),
                "center_60_ratio": round(ctr_r, 4),
                "continuous_clear_s": round(clear_s, 3),
            }

    start_s = round(best_start / fps, 3)
    end_s = round(min(total_dur, (best_start + win_len) / fps), 3)
    return {
        "start_s": start_s,
        "end_s": end_s,
        "duration_s": round(end_s - start_s, 3),
        **best_stats,
        "selection_reason": (
            f"Sliding window max sharpness+center score: mean_laplacian={best_stats['mean_sharpness']}, "
            f"center_60_ratio={best_stats['center_60_ratio']*100:.1f}%, "
            f"continuous_clear={best_stats['continuous_clear_s']}s"
        ),
    }


def cut_and_concat_ffmpeg(
    front_path: Path,
    front_win: Dict[str, Any],
    side_path: Path,
    side_win: Dict[str, Any],
    out_dir: Path,
    task_id: str,
) -> Tuple[Path, Path, Path]:
    """Trim front & side clips cleanly and concatenate in strict front -> side order."""
    front_clip = out_dir / f"{task_id}_clip01_front.mp4"
    side_clip = out_dir / f"{task_id}_clip02_side.mp4"
    final_mp4 = out_dir / f"final_{task_id}.mp4"

    def cut_one(src: Path, dst: Path, start_s: float, duration_s: float) -> None:
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{start_s:.3f}",
            "-i",
            str(src),
            "-t",
            f"{duration_s:.3f}",
            "-vf",
            "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=30",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "22",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(dst),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"ffmpeg cut failed for {src}: {res.stderr.strip()}")

    cut_one(front_path, front_clip, front_win["start_s"], front_win["duration_s"])
    cut_one(side_path, side_clip, side_win["start_s"], side_win["duration_s"])

    concat_list = out_dir / f"{task_id}_concat.txt"
    concat_list.write_text(
        f"file '{front_clip.resolve()}'\nfile '{side_clip.resolve()}'\n",
        encoding="utf-8",
    )
    concat_cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(final_mp4),
    ]
    res = subprocess.run(concat_cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg concat failed: {res.stderr.strip()}")
    return front_clip, side_clip, final_mp4


def write_positions(analysis: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = analysis["video_meta"]
    with path.open("w", encoding="utf-8") as stream:
        for row in analysis["frames"]:
            record = dict(width=meta["width"], height=meta["height"], **row)
            stream.write(json.dumps(record, allow_nan=False) + "\n")


def save_benchmark(analysis, out_path, device_json=""):
    summary = {k: v for k, v in analysis.items() if k != "frames"}
    summary["created_at_utc"] = datetime.now(timezone.utc).isoformat()
    summary["device_arch"] = platform.machine()
    summary["python_version"] = platform.python_version()
    if device_json and Path(device_json).exists():
        summary["device_info"] = json.loads(Path(device_json).read_text(encoding="utf-8"))

    trace = out_path.with_suffix(".positions.jsonl")
    write_positions(analysis, trace)
    summary["positions_file"] = str(trace)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def cmd_benchmark(args: argparse.Namespace) -> int:
    analysis = analyze_video(Path(args.video), clear_threshold=args.clear_threshold, yolo=args.yolo)
    summary = save_benchmark(analysis, Path(args.output_json), args.device_json)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_produce(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    front_path = Path(args.front)
    side_path = Path(args.side)

    front_res = analyze_video(front_path, clear_threshold=args.clear_threshold, yolo=args.yolo)
    side_res = analyze_video(side_path, clear_threshold=args.clear_threshold, yolo=args.yolo)

    for face, analysis in (("front", front_res), ("side", side_res)):
        write_positions(analysis, out_dir / f"{face}.positions.jsonl")

    front_win = select_best_window(
        front_res, target_duration_s=args.clip_seconds, clear_threshold=args.clear_threshold
    )
    side_win = select_best_window(
        side_res, target_duration_s=args.clip_seconds, clear_threshold=args.clear_threshold
    )

    front_clip, side_clip, final_mp4 = cut_and_concat_ffmpeg(
        front_path, front_win, side_path, side_win, out_dir, args.task_id
    )
    final_meta = probe_video(final_mp4)

    all_lat = [r["frame_ms"] for r in front_res["frames"]] + [
        r["frame_ms"] for r in side_res["frames"]
    ]
    lat_arr = np.array(all_lat, dtype=np.float64)
    mean_ms = float(np.mean(lat_arr))

    all_visible = [r for r in front_res["frames"] + side_res["frames"] if r["visible"]]
    combined_center_60 = (
        sum(1 for r in all_visible if r["in_center_60"]) / len(all_visible)
        if all_visible
        else 0.0
    )

    device_info: Dict[str, Any] = {
        "arch": platform.machine(),
        "python_version": platform.python_version(),
        "inference_backend": front_res["backend"],
    }
    if args.device_json and Path(args.device_json).exists():
        device_info.update(json.loads(Path(args.device_json).read_text(encoding="utf-8")))

    contract = {
        "schema_version": "1.1",
        "task_id": args.task_id,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "device_info": device_info,
        "benchmark_summary": {
            "backend": front_res["backend"],
            "total_frames_processed": len(all_lat),
            "latency_mean_ms": round(mean_ms, 2),
            "latency_p50_ms": round(float(np.percentile(lat_arr, 50)), 2),
            "latency_p95_ms": round(float(np.percentile(lat_arr, 95)), 2),
            "sustained_fps": round(1000.0 / max(mean_ms, 1e-6), 1),
        },
        "raw_inputs": {
            "front": {
                "path": str(front_path),
                "sha256": sha256_file(front_path),
                **front_res["video_meta"],
            },
            "side": {
                "path": str(side_path),
                "sha256": sha256_file(side_path),
                **side_res["video_meta"],
            },
        },
        "tracking_summary": {
            "clear_threshold_laplacian": args.clear_threshold,
            "combined_center_60_ratio_on_visible": round(combined_center_60, 4),
            "front": {k: v for k, v in front_res.items() if k != "frames"},
            "side": {k: v for k, v in side_res.items() if k != "frames"},
            "sampled_trace_front": front_res["frames"][::5],
            "sampled_trace_side": side_res["frames"][::5],
        },
        "edit_manifest": [
            {
                "clip_id": f"{args.task_id}_clip01_front",
                "face": "front",
                "source_file": str(front_path),
                "start_s": front_win["start_s"],
                "end_s": front_win["end_s"],
                "duration_s": front_win["duration_s"],
                "continuous_clear_s": front_win["continuous_clear_s"],
                "mean_sharpness": front_win["mean_sharpness"],
                "selection_reason": front_win["selection_reason"],
                "clip_output_path": str(front_clip),
            },
            {
                "clip_id": f"{args.task_id}_clip02_side",
                "face": "side",
                "source_file": str(side_path),
                "start_s": side_win["start_s"],
                "end_s": side_win["end_s"],
                "duration_s": side_win["duration_s"],
                "continuous_clear_s": side_win["continuous_clear_s"],
                "mean_sharpness": side_win["mean_sharpness"],
                "selection_reason": side_win["selection_reason"],
                "clip_output_path": str(side_clip),
            },
        ],
        "final_output": {
            "output_path": str(final_mp4),
            "sha256": sha256_file(final_mp4),
            **final_meta,
        },
    }

    if __package__:
        from .vision_contract import clip_intervals
    else:
        from vision_contract import clip_intervals
    for clip, analysis in zip(contract["edit_manifest"],(front_res,side_res)):
        clip["usable_intervals"]=clip_intervals(analysis,args.clear_threshold)
    contract_path = out_dir / f"contract_{args.task_id}.json"
    contract_path.write_text(
        json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Wrote contract: {contract_path}")
    print(f"Wrote final video: {final_mp4} ({final_meta['duration_s']}s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="On-device S1 tracking and auto-editing pipeline")
    sub = p.add_subparsers(dest="mode", required=True)

    b = sub.add_parser("benchmark", help="Run real-device S1 tracking + sharpness benchmark")
    b.add_argument("--video", required=True, help="Input camera mp4 file")
    b.add_argument("--output-json", required=True, help="Output benchmark json path")
    b.add_argument("--device-json", default="", help="Optional device telemetry json")
    b.add_argument("--clear-threshold", type=float, default=20.0)
    b.add_argument("--yolo", action="store_true")
    b.set_defaults(func=cmd_benchmark)

    pr = sub.add_parser("produce", help="Analyze front/side videos, auto-edit, write contract")
    pr.add_argument("--task-id", required=True)
    pr.add_argument("--front", required=True)
    pr.add_argument("--side", required=True)
    pr.add_argument("--out-dir", required=True)
    pr.add_argument("--device-json", default="")
    pr.add_argument("--clip-seconds", type=float, default=6.0)
    pr.add_argument("--clear-threshold", type=float, default=20.0)
    pr.add_argument("--yolo", action="store_true")
    pr.set_defaults(func=cmd_produce)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
