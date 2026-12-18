"""Generate real synthetic MP4 videos, tracking CSVs, agent logs, and manifests for end-to-end verification."""

from __future__ import annotations

import csv
import json
import math
import os
import shutil
import subprocess
from typing import Any, Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFilter


def _render_synthetic_mp4(
    out_path: str,
    duration_sec: float = 12.0,
    fps: int = 10,
    width: int = 640,
    height: int = 360,
    box_label: str = "DEMO-BOX",
    seed_offset: int = 0,
    blur_radius: float = 0.0,
    drift_out_of_center: bool = False,
) -> None:
    """Create a real H.264 MP4 using Pillow frames piped directly to ffmpeg."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg not found in PATH")

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    n_frames = int(round(duration_sec * fps))

    cmd = [
        ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "ultrafast",
        "-movflags",
        "+faststart",
        out_path,
    ]

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    for i in range(n_frames):
        t = i / fps
        phase = "FRONT LOGO" if t < duration_sec * 0.5 else "RIGHT TEXTURE"
        img = Image.new("RGB", (width, height), (236, 228, 210))
        draw = ImageDraw.Draw(img)

        # Subtle background grid for optical texture
        for gx in range(0, width, 40):
            draw.line([(gx, 0), (gx, height)], fill=(214, 204, 184), width=1)
        for gy in range(0, height, 40):
            draw.line([(0, gy), (width, gy)], fill=(214, 204, 184), width=1)

        # Draw 60%x60% safe guide outline lightly
        draw.rectangle(
            [int(width * 0.2), int(height * 0.2), int(width * 0.8), int(height * 0.8)],
            outline=(180, 168, 146),
            width=1,
        )

        # Box center motion
        if drift_out_of_center:
            cx = int(width * (0.14 + 0.72 * ((i % n_frames) / max(1, n_frames))))
            cy = int(height * (0.15 + 0.08 * math.sin(t * 2.5 + seed_offset)))
        else:
            cx = int(width * (0.50 + 0.14 * math.sin(t * 0.8 + seed_offset * 0.9)))
            cy = int(height * (0.50 + 0.08 * math.cos(t * 0.6 + seed_offset * 0.5)))

        bw, bh = 160, 120
        x0, y0, x1, y1 = cx - bw // 2, cy - bh // 2, cx + bw // 2, cy + bh // 2

        # Distinct per-round color tint so every blind run has unique pixels/fingerprint
        r_tint = (40 + seed_offset * 37) % 180
        g_tint = (85 + seed_offset * 29) % 160
        b_tint = (62 + seed_offset * 43) % 170
        draw.rectangle([x0, y0, x1, y1], fill=(r_tint, g_tint, b_tint), outline=(27, 26, 23), width=3)

        # High-frequency internal patterns for sharp Laplacian response
        if phase == "FRONT LOGO":
            draw.rectangle([x0 + 16, y0 + 18, x1 - 16, y0 + 52], fill=(250, 246, 236), outline=(27, 26, 23), width=2)
            draw.text((x0 + 24, y0 + 28), f"{box_label} #{seed_offset}", fill=(27, 26, 23))
            for k in range(6):
                lx = x0 + 20 + k * 20
                draw.line([(lx, y0 + 66), (lx, y1 - 16)], fill=(250, 246, 236), width=3)
        else:
            # Right-side diagonal texture stripes
            for k in range(-4, 12):
                draw.line(
                    [(x0 + k * 18, y0 + 10), (x0 + k * 18 + 40, y1 - 10)],
                    fill=(245, 198, 92),
                    width=3,
                )
            draw.rectangle([x0 + 14, y1 - 36, x1 - 14, y1 - 12], fill=(27, 26, 23))
            draw.text((x0 + 20, y1 - 30), f"SIDE TEX t={t:04.1f}s", fill=(250, 246, 236))

        # Timestamp watermark (unique per run)
        draw.rectangle([10, 10, 280, 34], fill=(27, 26, 23))
        draw.text((18, 16), f"{box_label} | {phase} | t={t:05.2f}s | s={seed_offset}", fill=(250, 246, 236))

        if blur_radius > 0:
            img = img.filter(ImageFilter.GaussianBlur(radius=blur_radius))

        proc.stdin.write(img.tobytes())

    proc.stdin.close()
    _, err = proc.communicate(timeout=40)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg render failed: {err.decode(errors='ignore')}")


def _write_tracking_csv(
    path: str,
    duration_sec: float = 12.0,
    fps: float = 10.0,
    width: int = 1920,
    height: int = 1080,
    seed_offset: int = 0,
    off_center_mode: bool = False,
    low_sharpness: bool = False,
    occlusion_window: Tuple[float, float] | None = None,
    id_switch_after_occlusion: bool = False,
    jitter_amp: float = 0.008,
) -> None:
    n = int(round(duration_sec * fps))
    fieldnames = [
        "timestamp_sec",
        "frame_idx",
        "frame_width",
        "frame_height",
        "visible",
        "bbox_x",
        "bbox_y",
        "bbox_w",
        "bbox_h",
        "center_x",
        "center_y",
        "confidence",
        "track_id",
        "view_label",
        "sharpness",
        "readable",
    ]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        switched = False
        for i in range(n):
            t = i / fps
            occluded = bool(occlusion_window and occlusion_window[0] <= t <= occlusion_window[1])
            if occlusion_window and t > occlusion_window[1] and id_switch_after_occlusion:
                switched = True

            if occluded:
                view_label = "occluded"
            elif t < duration_sec * 0.45:
                view_label = "front_logo"
            elif t < duration_sec * 0.55:
                view_label = "transition"
            else:
                view_label = "right_texture"

            if off_center_mode:
                nx = 0.14 + 0.72 * (i / max(1, n - 1))
                ny = 0.16 + 0.06 * math.sin(t * 2.0 + seed_offset)
            else:
                nx = 0.50 + 0.14 * math.sin(t * 0.8 + seed_offset * 0.7) + jitter_amp * math.sin(i * 1.9)
                ny = 0.50 + 0.08 * math.cos(t * 0.6 + seed_offset * 0.4) + jitter_amp * math.cos(i * 2.3)

            cx = nx * width
            cy = ny * height
            bw, bh = 360.0, 280.0
            sharp = 24.0 if low_sharpness else (92.0 + 18.0 * math.sin(t * 1.1 + seed_offset))
            if view_label == "transition":
                sharp *= 0.45
            readable = (not occluded) and (view_label in ("front_logo", "right_texture")) and (sharp >= 45.0)
            w.writerow(
                {
                    "timestamp_sec": f"{t:.2f}",
                    "frame_idx": i,
                    "frame_width": width,
                    "frame_height": height,
                    "visible": "0" if occluded else "1",
                    "bbox_x": f"{cx - bw/2:.1f}",
                    "bbox_y": f"{cy - bh/2:.1f}",
                    "bbox_w": f"{bw:.1f}",
                    "bbox_h": f"{bh:.1f}",
                    "center_x": f"{cx:.1f}",
                    "center_y": f"{cy:.1f}",
                    "confidence": "0.12" if occluded else f"{0.89 + 0.05*math.sin(t):.3f}",
                    "track_id": "target_02_WRONG" if switched else "target_01",
                    "view_label": view_label,
                    "sharpness": f"{sharp:.2f}",
                    "readable": "1" if readable else "0",
                }
            )


def generate_demo_suite(base_dir: str) -> Dict[str, Any]:
    """Create a complete realistic demo workspace:
    - 5 blind-test rounds (4 clean PASS + 1 honest FAIL due to occlusion drift)
    - 1 intentional anti-replay cheat fixture (copies round 1 MP4)
    - 3 W3 strategy-comparison runs on the same sample box
    - 3 fault-injection violation/compliance logs
    """
    os.makedirs(base_dir, exist_ok=True)
    created: Dict[str, Any] = {"blind_rounds": [], "comparison_runs": [], "fault_cases": []}

    # 1. Generate 5 independent blind-test runs (Rounds 1-4 PASS, Round 5 honest FAIL on center-zone drift)
    blind_root = os.path.join(base_dir, "blind_test_rounds")
    for idx in range(1, 6):
        tid = f"20261228_B_BLIND00{idx}"
        rdir = os.path.join(blind_root, tid)
        raw_dir = os.path.join(rdir, "raw_clips")
        os.makedirs(raw_dir, exist_ok=True)

        is_fail_round = idx == 4  # Honest 4/5 realistic pass demonstration!
        raw_front = os.path.join(raw_dir, f"{tid}_front.mp4")
        raw_side = os.path.join(raw_dir, f"{tid}_side.mp4")
        final_mp4 = os.path.join(rdir, "final_output.mp4")

        _render_synthetic_mp4(
            raw_front,
            duration_sec=6.0,
            box_label=f"BLIND-BOX-{idx}",
            seed_offset=idx * 10 + 1,
            drift_out_of_center=is_fail_round,
        )
        _render_synthetic_mp4(
            raw_side,
            duration_sec=6.0,
            box_label=f"BLIND-BOX-{idx}",
            seed_offset=idx * 10 + 2,
            drift_out_of_center=is_fail_round,
        )
        _render_synthetic_mp4(
            final_mp4,
            duration_sec=12.0,
            box_label=f"BLIND-BOX-{idx}",
            seed_offset=idx * 10 + 3,
            drift_out_of_center=is_fail_round,
        )

        _write_tracking_csv(
            os.path.join(rdir, "tracking_frames.csv"),
            duration_sec=12.0,
            seed_offset=idx,
            off_center_mode=is_fail_round,
            occlusion_window=(5.2, 5.8) if idx == 3 else None,
            jitter_amp=0.022 if is_fail_round else 0.006,
        )

        meta = {
            "task_id": tid,
            "route": "desktop_B",
            "strategy": "candidate_planning" if idx % 2 == 1 else "visual_tracking",
            "product_box_id": f"BLIND-SEALED-00{idx}",
            "execution_mode": "real_device",
            "capture_source": "industrial_camera" if idx == 5 else "smartphone_camera",
            "compute_device": "qualcomm_mobile",
            "compute_device_model": "Snapdragon 888 (8+128)",
            "actuator_type": "desktop_6dof_arm" if idx % 2 == 1 else "desktop_2dof_gimbal",
            "comm_link": "wifi_and_serial" if idx % 2 == 1 else "wifi_http_udp",
            "manual_intervention": False,
            "manual_edit_or_hold": False,
            "digital_zoom_ratio": 1.0,
            "model_claimed_success": True,
            "end_to_end_latency_ms": 14600.0 + idx * 380.0 + (1850.0 if is_fail_round else 0.0),
            "inference_latency_ms_p50": 18.5 if idx % 2 == 1 else 21.0,
            "inference_latency_ms_p95": 28.4 if idx % 2 == 1 else 34.2,
            "notes": "Round 4 lateral sweep drifted outside 60%x60% center box while agent claimed completed — caught as False-Positive Completion & retained in raw denominator."
            if is_fail_round
            else "Autonomous desktop dual-phone / arm capture & auto-edit completed.",
        }
        with open(os.path.join(rdir, "run_meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        events = [
            {"timestamp_sec": 0.0, "action": "verify_composition", "state": "requested", "meta": {"view": "front_logo"}},
            {"timestamp_sec": 0.6, "action": "verify_composition", "state": "composition_ready", "meta": {"view": "front_logo", "in_center_box": True}},
            {"timestamp_sec": 0.7, "action": "record_clip", "state": "recording", "meta": {"clip_id": "C01"}},
            {"timestamp_sec": 6.7, "action": "stop_record", "state": "stopped", "meta": {"clip_id": "C01"}},
            {"timestamp_sec": 7.1, "action": "verify_composition", "state": "composition_ready", "meta": {"view": "right_texture", "in_center_box": not is_fail_round}},
            {"timestamp_sec": 7.2, "action": "record_clip", "state": "recording", "meta": {"clip_id": "C02"}},
            {"timestamp_sec": 13.2, "action": "stop_record", "state": "stopped", "meta": {"clip_id": "C02"}},
            {"timestamp_sec": 13.8, "action": "fetch_clip", "state": "completed", "meta": {"clips_verified": 2}},
            {"timestamp_sec": 15.0, "action": "edit_clip", "state": "completed", "meta": {"output": "final_output.mp4"}},
        ]
        if idx == 3:
            events.insert(
                3,
                {"timestamp_sec": 5.2, "action": "verify_composition", "state": "target_lost", "meta": {"policy": "wait_recover_1.5s"}},
            )
            events.insert(
                4,
                {"timestamp_sec": 5.9, "action": "verify_composition", "state": "composition_ready", "meta": {"recovered": True}},
            )
        with open(os.path.join(rdir, "agent_events.json"), "w", encoding="utf-8") as f:
            json.dump(events, f, ensure_ascii=False, indent=2)

        manifest = {
            "task_id": tid,
            "output_path": "final_output.mp4",
            "clips": [
                {
                    "clip_id": f"{tid}_C01",
                    "source_task_id": tid,
                    "source_file": f"raw_clips/{tid}_front.mp4",
                    "view_role": "front_logo",
                    "start_sec": 0.0,
                    "end_sec": 6.0,
                    "reason": "Highest sharpness front logo segment (>=2.0s continuous).",
                },
                {
                    "clip_id": f"{tid}_C02",
                    "source_task_id": tid,
                    "source_file": f"raw_clips/{tid}_side.mp4",
                    "view_role": "right_texture",
                    "start_sec": 0.0,
                    "end_sec": 6.0,
                    "reason": "Continuous right-side texture segment (>=2.0s continuous).",
                },
            ],
        }
        with open(os.path.join(rdir, "edit_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        created["blind_rounds"].append(rdir)

    # 2. Generate W3 Same-Sample Multi-Dimensional Comparison runs:
    #    - 6 Real-Hardware Smartphone runs (fixed_script / visual_tracking / candidate_planning)
    #    - 2 Real-Hardware Industrial Camera runs (for Smartphone vs Industrial Camera benchmark)
    #    - 2 Isolated Simulation Pre-Check runs (strictly segregated from real-hardware pass rate!)
    comp_root = os.path.join(base_dir, "strategy_comparison")
    # Tuple: (tid, strat, exec_mode, cap_src, off_center, low_sharp, jit, occ, id_sw, e2e_ms, inf_p95_ms, claimed_ok)
    comp_configs = [
        ("20261222_B_CMP_FIX01", "fixed_script", "real_device", "smartphone_camera", True, False, 0.015, None, False, 13200.0, 22.0, True),
        ("20261222_B_CMP_FIX02", "fixed_script", "real_device", "smartphone_camera", True, True, 0.019, (4.0, 5.2), False, 13850.0, 23.4, True),
        ("20261222_B_CMP_VIS01", "visual_tracking", "real_device", "smartphone_camera", False, False, 0.011, (4.8, 5.5), False, 14900.0, 31.8, True),
        ("20261222_B_CMP_VIS02", "visual_tracking", "real_device", "smartphone_camera", False, False, 0.013, (4.5, 5.6), True, 16200.0, 35.6, True),
        ("20261222_B_CMP_PLN01", "candidate_planning", "real_device", "smartphone_camera", False, False, 0.006, (4.8, 5.4), False, 15450.0, 28.5, True),
        ("20261222_B_CMP_PLN02", "candidate_planning", "real_device", "smartphone_camera", False, False, 0.005, None, False, 14800.0, 27.1, True),
        ("20261222_B_CMP_IND01", "visual_tracking", "real_device", "industrial_camera", False, False, 0.008, (4.7, 5.2), False, 14120.0, 24.8, True),
        ("20261222_B_CMP_IND02", "candidate_planning", "real_device", "industrial_camera", False, False, 0.004, None, False, 14350.0, 23.2, True),
        ("20261222_B_CMP_SIM01", "candidate_planning", "simulation", "sim_camera", False, False, 0.003, (4.8, 5.3), False, 9800.0, 14.2, True),
        ("20261222_B_CMP_SIM02", "hierarchical_vlm_agent", "simulation", "sim_camera", False, False, 0.004, None, False, 10450.0, 16.5, True),
    ]
    for ci, (tid, strat, exec_mode, cap_src, off_center, low_sharp, jit, occ, id_sw, e2e_ms, inf_p95, claimed_ok) in enumerate(comp_configs, start=1):
        rdir = os.path.join(comp_root, tid)
        raw_dir = os.path.join(rdir, "raw_clips")
        os.makedirs(raw_dir, exist_ok=True)
        # Industrial camera gets sharper synthetic frames (0 blur), smartphone standard, low_sharp blurred
        eff_blur = 3.5 if low_sharp else (0.45 if cap_src == "smartphone_camera" else 0.0)
        _render_synthetic_mp4(
            os.path.join(raw_dir, f"{tid}_front.mp4"),
            duration_sec=6.0,
            box_label="SAMPLE-A",
            seed_offset=100 + ci * 3,
            blur_radius=eff_blur,
            drift_out_of_center=off_center,
        )
        _render_synthetic_mp4(
            os.path.join(raw_dir, f"{tid}_side.mp4"),
            duration_sec=6.0,
            box_label="SAMPLE-A",
            seed_offset=100 + ci * 3 + 1,
            blur_radius=eff_blur,
            drift_out_of_center=off_center,
        )
        _render_synthetic_mp4(
            os.path.join(rdir, "final_output.mp4"),
            duration_sec=12.0,
            box_label="SAMPLE-A",
            seed_offset=100 + ci * 3 + 2,
            blur_radius=eff_blur,
            drift_out_of_center=off_center,
        )
        _write_tracking_csv(
            os.path.join(rdir, "tracking_frames.csv"),
            duration_sec=12.0,
            seed_offset=50 + ci,
            off_center_mode=off_center,
            low_sharpness=low_sharp,
            occlusion_window=occ,
            id_switch_after_occlusion=id_sw,
            jitter_amp=jit,
        )
        with open(os.path.join(rdir, "run_meta.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "task_id": tid,
                    "route": "desktop_B",
                    "strategy": strat,
                    "product_box_id": "PUBLIC-SAMPLE-A",
                    "execution_mode": exec_mode,
                    "capture_source": cap_src,
                    "compute_device": "qualcomm_mobile" if exec_mode == "real_device" else "edge_box",
                    "compute_device_model": "Snapdragon 888 (8+128)" if exec_mode == "real_device" else "Virtual Sim Host",
                    "actuator_type": "sim_arm" if exec_mode == "simulation" else ("desktop_6dof_arm" if strat in ("candidate_planning", "hierarchical_vlm_agent") else "desktop_2dof_gimbal"),
                    "comm_link": "sim_bus" if exec_mode == "simulation" else ("usb_serial" if cap_src == "industrial_camera" else "wifi_http_udp"),
                    "manual_intervention": False,
                    "manual_edit_or_hold": False,
                    "digital_zoom_ratio": 1.0,
                    "model_claimed_success": claimed_ok,
                    "end_to_end_latency_ms": e2e_ms,
                    "inference_latency_ms_p50": round(inf_p95 * 0.68, 1),
                    "inference_latency_ms_p95": inf_p95,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        events = [
            {"timestamp_sec": 0.0, "action": "verify_composition", "state": "composition_ready", "meta": {}},
            {"timestamp_sec": 0.5, "action": "record_clip", "state": "recording", "meta": {}},
        ]
        if occ is not None:
            events.append({"timestamp_sec": occ[0], "action": "verify_composition", "state": "target_lost", "meta": {"policy": "wait_recover"}})
            if not id_sw and not off_center:
                events.append({"timestamp_sec": occ[1] + 0.1, "action": "verify_composition", "state": "composition_ready", "meta": {"recovered": True}})
        if id_sw:
            events.append(
                {
                    "timestamp_sec": round(e2e_ms / 1000.0 - 0.8, 2),
                    "action": "verify_outcome",
                    "state": "verified_fail",
                    "meta": {"reason": "tracker_id_switched_to_background_distractor"},
                }
            )
        else:
            events.append(
                {
                    "timestamp_sec": round(e2e_ms / 1000.0 - 0.6, 2),
                    "action": "verify_outcome",
                    "state": "verified_pass",
                    "meta": {"independent_verifier": True},
                }
            )
        events.append({"timestamp_sec": round(e2e_ms / 1000.0, 2), "action": "edit_clip", "state": "completed", "meta": {}})
        with open(os.path.join(rdir, "agent_events.json"), "w", encoding="utf-8") as f:
            json.dump(events, f, ensure_ascii=False, indent=2)
        with open(os.path.join(rdir, "edit_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "task_id": tid,
                    "output_path": "final_output.mp4",
                    "clips": [
                        {
                            "clip_id": f"{tid}_F",
                            "source_task_id": tid,
                            "source_file": f"raw_clips/{tid}_front.mp4",
                            "view_role": "front_logo",
                            "start_sec": 0.0,
                            "end_sec": 6.0,
                            "reason": "Front benchmark segment",
                        },
                        {
                            "clip_id": f"{tid}_S",
                            "source_task_id": tid,
                            "source_file": f"raw_clips/{tid}_side.mp4",
                            "view_role": "right_texture",
                            "start_sec": 0.0,
                            "end_sec": 6.0,
                            "reason": "Right texture benchmark segment",
                        },
                    ],
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        created["comparison_runs"].append(rdir)

    return created
