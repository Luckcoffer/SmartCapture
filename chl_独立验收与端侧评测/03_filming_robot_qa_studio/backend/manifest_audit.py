"""Clip-to-raw-video provenance & edit manifest auditor."""

from __future__ import annotations

import os
from typing import Any, Dict, List

from .config import AcceptanceThresholds, DEFAULT_THRESHOLDS
from .video_metrics import probe_video


def audit_edit_manifest(
    manifest: Dict[str, Any],
    expected_task_id: str,
    run_dir: str | None = None,
    th: AcceptanceThresholds = DEFAULT_THRESHOLDS,
) -> Dict[str, Any]:
    """Verify edit manifest traceability: task_id match, no old-clip reuse, front->side order, valid sources."""
    issues: List[str] = []
    manifest_task_id = str(manifest.get("task_id", "")).strip()
    output_path = str(manifest.get("output_path", "")).strip()
    clips = manifest.get("clips") or []

    if not manifest_task_id:
        issues.append("Edit manifest is missing 'task_id'.")
    elif expected_task_id and manifest_task_id != expected_task_id:
        issues.append(
            f"Manifest task_id '{manifest_task_id}' does not match current run task_id '{expected_task_id}'."
        )

    if not output_path:
        issues.append("Edit manifest is missing 'output_path'.")

    if not clips:
        issues.append("Edit manifest contains zero clip entries.")

    clip_reports: List[Dict[str, Any]] = []
    roles_seen: List[str] = []
    old_clip_reuse_detected = False
    total_manifest_duration = 0.0

    for idx, c in enumerate(clips):
        cid = str(c.get("clip_id", f"clip_{idx}")).strip()
        src_task = str(c.get("source_task_id", "")).strip()
        src_file = str(c.get("source_file", "")).strip()
        role = str(c.get("view_role", "")).strip()
        start_sec = float(c.get("start_sec", 0.0))
        end_sec = float(c.get("end_sec", 0.0))
        reason = str(c.get("reason", "")).strip()
        dur = max(0.0, end_sec - start_sec)
        total_manifest_duration += dur
        roles_seen.append(role)

        c_issues: List[str] = []
        if not src_task:
            c_issues.append("Missing source_task_id.")
        elif expected_task_id and src_task != expected_task_id:
            old_clip_reuse_detected = True
            c_issues.append(
                f"OLD CLIP REUSE DETECTED: clip '{cid}' comes from prior task '{src_task}' instead of '{expected_task_id}'."
            )

        if not src_file:
            c_issues.append("Missing source_file.")
        if dur <= 0:
            c_issues.append(f"Invalid time window [{start_sec}, {end_sec}].")
        if not reason:
            c_issues.append("Missing selection reason.")

        probe_info: Dict[str, Any] | None = None
        if run_dir and src_file:
            full_src = src_file if os.path.isabs(src_file) else os.path.join(run_dir, src_file)
            probe_info = probe_video(full_src)
            if not probe_info.get("decodable"):
                c_issues.append(
                    f"Source raw clip '{src_file}' is missing or undecodable ({probe_info.get('error', 'unknown')})."
                )
            elif end_sec > float(probe_info.get("duration_sec", 0.0)) + 0.25:
                c_issues.append(
                    f"Manifest end_sec ({end_sec}s) exceeds raw source duration ({probe_info.get('duration_sec')}s)."
                )

        if c_issues:
            issues.extend([f"[{cid}] {m}" for m in c_issues])

        clip_reports.append(
            {
                "clip_id": cid,
                "source_task_id": src_task,
                "source_file": src_file,
                "view_role": role,
                "start_sec": round(start_sec, 3),
                "end_sec": round(end_sec, 3),
                "duration_sec": round(dur, 3),
                "reason": reason,
                "source_probe": probe_info,
                "valid": len(c_issues) == 0,
            }
        )

    # Check front_logo appears before right_texture
    has_front = "front_logo" in roles_seen
    has_side = "right_texture" in roles_seen
    order_valid = False
    if not has_front:
        issues.append("Manifest missing required 'front_logo' clip segment.")
    if not has_side:
        issues.append("Manifest missing required 'right_texture' clip segment.")
    if has_front and has_side:
        first_front = roles_seen.index("front_logo")
        last_side = len(roles_seen) - 1 - roles_seen[::-1].index("right_texture")
        order_valid = first_front < last_side
        if not order_valid:
            issues.append("Clip ordering violation: 'front_logo' must precede 'right_texture'.")

    # Check clip duration sum vs acceptance window
    if total_manifest_duration < th.clip_min_duration_sec or total_manifest_duration > th.clip_max_duration_sec:
        issues.append(
            f"Total manifest clip duration {total_manifest_duration:.2f}s outside [{th.clip_min_duration_sec:.0f}s, {th.clip_max_duration_sec:.0f}s]."
        )

    return {
        "task_id": manifest_task_id,
        "output_path": output_path,
        "clip_count": len(clip_reports),
        "total_manifest_duration_sec": round(total_manifest_duration, 3),
        "order_valid": order_valid,
        "old_clip_reuse_detected": old_clip_reuse_detected,
        "clips": clip_reports,
        "issues": issues,
        "passed": len(issues) == 0,
    }
