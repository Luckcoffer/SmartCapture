"""Framing center-zone hit rate, continuous readable segment detection, jitter, and ID-switch audit."""

from __future__ import annotations

import csv
import json
import math
from typing import Any, Dict, List, Tuple

from .config import AcceptanceThresholds, DEFAULT_THRESHOLDS


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in ("1", "true", "yes", "y")


def load_tracking_frames(path: str) -> List[Dict[str, Any]]:
    if path.lower().endswith(".json"):
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        rows = raw.get("frames", raw) if isinstance(raw, dict) else raw
    else:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))

    frames: List[Dict[str, Any]] = []
    for idx, r in enumerate(rows):
        fw = int(float(r.get("frame_width", 1920)))
        fh = int(float(r.get("frame_height", 1080)))
        cx = float(r.get("center_x", fw / 2.0))
        cy = float(r.get("center_y", fh / 2.0))
        frames.append(
            {
                "timestamp_sec": float(r.get("timestamp_sec", idx * 0.1)),
                "frame_idx": int(float(r.get("frame_idx", idx))),
                "frame_width": fw,
                "frame_height": fh,
                "visible": _to_bool(r.get("visible", True)),
                "bbox_x": float(r.get("bbox_x", cx - 100)),
                "bbox_y": float(r.get("bbox_y", cy - 100)),
                "bbox_w": float(r.get("bbox_w", 200)),
                "bbox_h": float(r.get("bbox_h", 200)),
                "center_x": cx,
                "center_y": cy,
                "confidence": float(r.get("confidence", 0.9)),
                "track_id": str(r.get("track_id", "target_01")),
                "view_label": str(r.get("view_label", "front_logo")).strip(),
                "sharpness": float(r.get("sharpness", 80.0)),
                "readable": _to_bool(r.get("readable", True)),
            }
        )
    frames.sort(key=lambda x: x["timestamp_sec"])
    return frames


def _longest_continuous_segment(
    frames: List[Dict[str, Any]],
    view_label: str,
    th: AcceptanceThresholds,
) -> Tuple[float, Dict[str, float]]:
    """Return longest continuous duration (sec) where target is visible, sharp, confident, and readable."""
    qualifying = [
        f
        for f in frames
        if f["view_label"] == view_label
        and f["visible"]
        and f["readable"]
        and f["confidence"] >= th.min_track_confidence
        and f["sharpness"] >= th.min_laplacian_var
    ]
    if not qualifying:
        return 0.0, {"start_sec": 0.0, "end_sec": 0.0, "duration_sec": 0.0}

    # Estimate nominal frame interval from all frames
    dts = [
        frames[i + 1]["timestamp_sec"] - frames[i]["timestamp_sec"]
        for i in range(len(frames) - 1)
        if frames[i + 1]["timestamp_sec"] > frames[i]["timestamp_sec"]
    ]
    nominal_dt = sorted(dts)[len(dts) // 2] if dts else 0.1
    max_step = max(nominal_dt * 1.8, th.max_segment_gap_sec)

    best = (0.0, 0.0, 0.0)  # dur, start, end
    seg_start = qualifying[0]["timestamp_sec"]
    seg_prev = seg_start

    for f in qualifying[1:]:
        t = f["timestamp_sec"]
        if (t - seg_prev) <= max_step + 1e-6:
            seg_prev = t
        else:
            dur = (seg_prev - seg_start) + nominal_dt
            if dur > best[0]:
                best = (dur, seg_start, seg_prev + nominal_dt)
            seg_start = t
            seg_prev = t

    dur = (seg_prev - seg_start) + nominal_dt
    if dur > best[0]:
        best = (dur, seg_start, seg_prev + nominal_dt)

    return round(best[0], 3), {
        "start_sec": round(best[1], 3),
        "end_sec": round(best[2], 3),
        "duration_sec": round(best[0], 3),
    }


def evaluate_framing(
    frames: List[Dict[str, Any]],
    th: AcceptanceThresholds = DEFAULT_THRESHOLDS,
) -> Dict[str, Any]:
    if not frames:
        return {
            "total_frames": 0,
            "visible_frames": 0,
            "center_hit_frames": 0,
            "center_hit_rate": 0.0,
            "center_hit_pass": False,
            "front_readable_sec": 0.0,
            "front_readable_pass": False,
            "front_best_segment": {"start_sec": 0.0, "end_sec": 0.0, "duration_sec": 0.0},
            "side_readable_sec": 0.0,
            "side_readable_pass": False,
            "side_best_segment": {"start_sec": 0.0, "end_sec": 0.0, "duration_sec": 0.0},
            "mean_center_offset_norm": 0.0,
            "rms_jitter_norm": 0.0,
            "id_switches": 0,
            "occlusion_events": 0,
            "trajectory": [],
            "issues": ["No tracking frames provided."],
        }

    visible_frames = 0
    center_hit_frames = 0
    offsets: List[float] = []
    step_deltas: List[float] = []
    prev_vis_norm: Tuple[float, float] | None = None
    prev_track_id: str | None = None
    id_switches = 0
    occlusion_events = 0
    in_occlusion = False
    trajectory: List[Dict[str, Any]] = []

    for f in frames:
        fw = max(1, f["frame_width"])
        fh = max(1, f["frame_height"])
        nx = f["center_x"] / fw
        ny = f["center_y"] / fh
        in_center = (
            th.center_box_x_min <= nx <= th.center_box_x_max
            and th.center_box_y_min <= ny <= th.center_box_y_max
        )
        if f["visible"]:
            visible_frames += 1
            if in_center:
                center_hit_frames += 1
            dist = math.hypot(nx - 0.5, ny - 0.5)
            offsets.append(dist)
            if prev_vis_norm is not None:
                step_deltas.append(math.hypot(nx - prev_vis_norm[0], ny - prev_vis_norm[1]))
            prev_vis_norm = (nx, ny)

            tid = f["track_id"]
            if prev_track_id is not None and tid != prev_track_id:
                id_switches += 1
            prev_track_id = tid
            in_occlusion = False
        else:
            prev_vis_norm = None
            if not in_occlusion:
                occlusion_events += 1
                in_occlusion = True

        trajectory.append(
            {
                "t": round(f["timestamp_sec"], 2),
                "nx": round(nx, 4),
                "ny": round(ny, 4),
                "visible": f["visible"],
                "in_center": bool(f["visible"] and in_center),
                "view_label": f["view_label"],
                "sharpness": round(f["sharpness"], 2),
                "confidence": round(f["confidence"], 3),
                "track_id": f["track_id"],
                "readable": f["readable"],
            }
        )

    hit_rate = (center_hit_frames / visible_frames) if visible_frames > 0 else 0.0
    front_sec, front_seg = _longest_continuous_segment(frames, "front_logo", th)
    side_sec, side_seg = _longest_continuous_segment(frames, "right_texture", th)

    # Jitter metric: RMS of frame-to-frame normalized center displacement
    rms_jitter = (
        math.sqrt(sum(d * d for d in step_deltas) / len(step_deltas))
        if step_deltas
        else 0.0
    )
    mean_offset = (sum(offsets) / len(offsets)) if offsets else 0.0

    issues: List[str] = []
    if hit_rate < th.min_center_hit_rate:
        issues.append(
            f"Center 60%x60% hit rate {hit_rate*100:.1f}% < required {th.min_center_hit_rate*100:.0f}%."
        )
    if front_sec < th.min_front_readable_sec:
        issues.append(
            f"Front logo continuous readable duration {front_sec:.2f}s < required {th.min_front_readable_sec:.1f}s."
        )
    if side_sec < th.min_side_readable_sec:
        issues.append(
            f"Right-side texture continuous readable duration {side_sec:.2f}s < required {th.min_side_readable_sec:.1f}s."
        )
    if id_switches > 0:
        issues.append(f"Detected {id_switches} tracker ID switch(es) — verify target did not drift to another object.")

    return {
        "total_frames": len(frames),
        "visible_frames": visible_frames,
        "center_hit_frames": center_hit_frames,
        "center_hit_rate": round(hit_rate, 4),
        "center_hit_pass": hit_rate >= th.min_center_hit_rate,
        "front_readable_sec": front_sec,
        "front_readable_pass": front_sec >= th.min_front_readable_sec,
        "front_best_segment": front_seg,
        "side_readable_sec": side_sec,
        "side_readable_pass": side_sec >= th.min_side_readable_sec,
        "side_best_segment": side_seg,
        "mean_center_offset_norm": round(mean_offset, 4),
        "rms_jitter_norm": round(rms_jitter, 4),
        "id_switches": id_switches,
        "occlusion_events": occlusion_events,
        "trajectory": trajectory,
        "issues": issues,
    }
