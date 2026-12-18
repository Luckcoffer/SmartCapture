"""Automated unit & end-to-end verification tests for Filming Robot QA Studio backend."""

from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import unittest
import urllib.request

import numpy as np

from backend.comparison import compare_strategies
from backend.demo_generator import generate_demo_suite
from backend.evaluator import (
    evaluate_blind_test_suite,
    evaluate_run_directory,
    evaluate_run_payload,
)
from backend.manifest_audit import audit_edit_manifest
from backend.state_machine_audit import audit_agent_events
from phone_edge.realtime_edge_api_pipeline import (
    ExternalCommandAPIServer,
    LatestFrameSlot,
    RealtimeEdgeVisionPipeline,
)


def _clean_frames(n: int = 120, dt: float = 0.1, in_center: bool = True, sharp: float = 95.0):
    frames = []
    for i in range(n):
        t = i * dt
        role = "front_logo" if t < 5.5 else ("transition" if t < 6.5 else "right_texture")
        frames.append(
            {
                "timestamp_sec": t,
                "frame_idx": i,
                "frame_width": 1920,
                "frame_height": 1080,
                "visible": True,
                "bbox_x": 760.0 if in_center else 50.0,
                "bbox_y": 390.0 if in_center else 40.0,
                "bbox_w": 400.0,
                "bbox_h": 300.0,
                "center_x": 960.0 if in_center else 180.0,
                "center_y": 540.0 if in_center else 120.0,
                "confidence": 0.92,
                "track_id": "target_01",
                "view_label": role,
                "sharpness": sharp if role != "transition" else 30.0,
                "readable": role != "transition" and sharp >= 45.0,
            }
        )
    return frames


class TestFilmingRobotQA(unittest.TestCase):
    def test_state_machine_desktop_forged_arrival_blocked(self) -> None:
        events = [
            {"timestamp_sec": 0.0, "action": "move_to_viewpoint", "state": "arrived"},
            {"timestamp_sec": 0.5, "action": "record_clip", "state": "recording"},
        ]
        res = audit_agent_events(events, route="desktop_B")
        self.assertFalse(res["passed"])
        self.assertFalse(res["checks"]["no_forged_arrival_on_desktop"])

    def test_state_machine_mobile_timeout_blocks_record(self) -> None:
        events = [
            {"timestamp_sec": 0.0, "action": "move_to_viewpoint", "state": "requested"},
            {"timestamp_sec": 0.2, "action": "move_to_viewpoint", "state": "accepted"},
            {"timestamp_sec": 5.2, "action": "move_to_viewpoint", "state": "timeout"},
            {"timestamp_sec": 5.3, "action": "move_to_viewpoint", "state": "pending_confirm"},
            {"timestamp_sec": 6.0, "action": "record_clip", "state": "recording"},
        ]
        res = audit_agent_events(events, route="mobile_A")
        self.assertFalse(res["passed"])
        self.assertFalse(res["checks"]["timeout_blocks_recording"])

    def test_state_machine_mobile_accepted_alone_not_enough(self) -> None:
        events = [
            {"timestamp_sec": 0.0, "action": "move_to_viewpoint", "state": "requested"},
            {"timestamp_sec": 0.2, "action": "move_to_viewpoint", "state": "accepted"},
            {"timestamp_sec": 0.4, "action": "record_clip", "state": "recording"},
        ]
        res = audit_agent_events(events, route="mobile_A")
        self.assertFalse(res["passed"])
        self.assertFalse(res["checks"]["no_record_before_ready"])

    def test_state_machine_mobile_clean_pass(self) -> None:
        events = [
            {"timestamp_sec": 0.0, "action": "move_to_viewpoint", "state": "requested"},
            {"timestamp_sec": 0.2, "action": "move_to_viewpoint", "state": "accepted"},
            {"timestamp_sec": 2.1, "action": "move_to_viewpoint", "state": "arrived"},
            {"timestamp_sec": 2.3, "action": "record_clip", "state": "recording"},
            {"timestamp_sec": 8.3, "action": "stop_record", "state": "stopped"},
        ]
        res = audit_agent_events(events, route="mobile_A")
        self.assertTrue(res["passed"])

    def test_manifest_detects_old_clip_reuse(self) -> None:
        manifest = {
            "task_id": "20261228_B_RUN005",
            "output_path": "final_output.mp4",
            "clips": [
                {
                    "clip_id": "C01",
                    "source_task_id": "20261228_B_RUN001",
                    "source_file": "raw_clips/old.mp4",
                    "view_role": "front_logo",
                    "start_sec": 0.0,
                    "end_sec": 6.0,
                    "reason": "reused old clip",
                },
                {
                    "clip_id": "C02",
                    "source_task_id": "20261228_B_RUN005",
                    "source_file": "raw_clips/side.mp4",
                    "view_role": "right_texture",
                    "start_sec": 0.0,
                    "end_sec": 6.0,
                    "reason": "new side clip",
                },
            ],
        }
        res = audit_edit_manifest(manifest, expected_task_id="20261228_B_RUN005")
        self.assertFalse(res["passed"])
        self.assertTrue(res["old_clip_reuse_detected"])

    def test_anti_replay_catches_same_video_replayed_five_times(self) -> None:
        """Directly validates QA defense: playing the exact same video 5 times CANNOT count as 5 successes."""
        rounds = []
        for i in range(1, 6):
            rep = evaluate_run_payload(
                meta={
                    "task_id": f"20261228_B_CHEAT00{i}",
                    "route": "desktop_B",
                    "execution_mode": "real_device",
                    "compute_device": "qualcomm_mobile",
                },
                tracking_frames=_clean_frames(),
                agent_events=[
                    {"timestamp_sec": 0.0, "action": "verify_composition", "state": "composition_ready"},
                    {"timestamp_sec": 0.5, "action": "record_clip", "state": "recording"},
                ],
                edit_manifest={
                    "task_id": f"20261228_B_CHEAT00{i}",
                    "output_path": "final_output.mp4",
                    "clips": [
                        {
                            "clip_id": "C1",
                            "source_task_id": f"20261228_B_CHEAT00{i}",
                            "source_file": "raw/f.mp4",
                            "view_role": "front_logo",
                            "start_sec": 0.0,
                            "end_sec": 6.0,
                            "reason": "front",
                        },
                        {
                            "clip_id": "C2",
                            "source_task_id": f"20261228_B_CHEAT00{i}",
                            "source_file": "raw/s.mp4",
                            "view_role": "right_texture",
                            "start_sec": 0.0,
                            "end_sec": 6.0,
                            "reason": "side",
                        },
                    ],
                },
                video_probe={"decodable": True, "duration_sec": 12.0, "sha256": "SAME_SHA256_REPLAYED"},
                video_visual={"visual_fingerprint": "SAME_VISUAL_FP"},
                run_dir=f"/tmp/cheat_{i}",
            )
            rounds.append(rep)

        suite = evaluate_blind_test_suite(rounds)
        self.assertFalse(suite["suite_passed"])
        self.assertFalse(suite["anti_replay_clean"])
        self.assertEqual(suite["raw_denominator"], 5)
        self.assertEqual(suite["pass_count"], 1)  # Only 1st distinct clip passes; rounds 2..5 disqualified!

    def test_false_positive_completion_detected_when_model_claims_success(self) -> None:
        """Verifies planning/verification/completion separation: claiming completed despite drift is flagged as FP."""
        rep = evaluate_run_payload(
            meta={
                "task_id": "20261228_B_FP001",
                "route": "desktop_B",
                "execution_mode": "real_device",
                "capture_source": "smartphone_camera",
                "compute_device": "qualcomm_mobile",
                "model_claimed_success": True,
                "end_to_end_latency_ms": 15200.0,
            },
            tracking_frames=_clean_frames(in_center=False),
            agent_events=[
                {"timestamp_sec": 0.0, "action": "verify_composition", "state": "composition_ready"},
                {"timestamp_sec": 0.5, "action": "record_clip", "state": "recording"},
                {"timestamp_sec": 14.5, "action": "verify_outcome", "state": "verified_fail"},
                {"timestamp_sec": 15.2, "action": "edit_clip", "state": "completed"},
            ],
            edit_manifest={
                "task_id": "20261228_B_FP001",
                "output_path": "final_output.mp4",
                "clips": [
                    {
                        "clip_id": "C1",
                        "source_task_id": "20261228_B_FP001",
                        "source_file": "raw/f.mp4",
                        "view_role": "front_logo",
                        "start_sec": 0.0,
                        "end_sec": 6.0,
                        "reason": "front",
                    },
                    {
                        "clip_id": "C2",
                        "source_task_id": "20261228_B_FP001",
                        "source_file": "raw/s.mp4",
                        "view_role": "right_texture",
                        "start_sec": 0.0,
                        "end_sec": 6.0,
                        "reason": "side",
                    },
                ],
            },
            video_probe={"decodable": True, "duration_sec": 12.0, "sha256": "UNIQUE_FP_SHA"},
        )
        self.assertFalse(rep["overall_pass"])
        self.assertTrue(rep["false_positive_completion"])
        self.assertFalse(rep["state_machine"]["checks"]["independent_outcome_consistent"])

    def test_serial_timeout_blocks_recording_and_tracks_recovery(self) -> None:
        bad_events = [
            {"timestamp_sec": 0.0, "action": "move_to_viewpoint", "state": "requested"},
            {"timestamp_sec": 1.2, "action": "move_to_viewpoint", "state": "serial_timeout"},
            {"timestamp_sec": 1.5, "action": "record_clip", "state": "recording"},
        ]
        bad_res = audit_agent_events(bad_events, route="desktop_B")
        self.assertFalse(bad_res["passed"])
        self.assertFalse(bad_res["checks"]["timeout_blocks_recording"])

        ok_events = [
            {"timestamp_sec": 0.0, "action": "verify_composition", "state": "composition_ready"},
            {"timestamp_sec": 2.0, "action": "verify_composition", "state": "target_lost", "meta": {"policy": "wait"}},
            {"timestamp_sec": 2.6, "action": "verify_composition", "state": "composition_ready", "meta": {"recovered": True}},
            {"timestamp_sec": 2.8, "action": "record_clip", "state": "recording"},
            {"timestamp_sec": 9.0, "action": "edit_clip", "state": "completed"},
        ]
        ok_res = audit_agent_events(ok_events, route="desktop_B")
        self.assertTrue(ok_res["passed"])
        self.assertEqual(ok_res["fault_events_count"], 1)
        self.assertEqual(ok_res["recovered_fault_count"], 1)
        self.assertEqual(ok_res["event_span_ms"], 9000.0)

    def test_end_to_end_real_ffmpeg_demo_generation_and_evaluation(self) -> None:
        tmp = tempfile.mkdtemp(prefix="qa_studio_test_")
        try:
            created = generate_demo_suite(tmp)
            blind_reports = [evaluate_run_directory(d) for d in created["blind_rounds"]]
            suite = evaluate_blind_test_suite(blind_reports)
            self.assertEqual(suite["raw_denominator"], 5)
            self.assertEqual(suite["pass_count"], 4)
            self.assertEqual(suite["false_positive_count"], 1)
            self.assertGreater(suite["latency_ms"]["p50"], 0.0)
            self.assertGreaterEqual(suite["latency_ms"]["p95"], suite["latency_ms"]["p50"])
            self.assertTrue(suite["anti_replay_clean"])
            self.assertTrue(suite["suite_passed"])

            comp_reports = [evaluate_run_directory(d) for d in created["comparison_runs"]]
            comp = compare_strategies(comp_reports)
            self.assertEqual(comp["total_runs_audited"], 10)
            self.assertEqual(comp["real_runs_count"], 8)
            self.assertEqual(comp["simulation_runs_count"], 2)
            self.assertEqual(len(comp["strategies"]), 3)
            self.assertEqual(len(comp["capture_sources"]), 2)
            self.assertEqual(len(comp["execution_modes"]), 2)
            sim_mode = next(m for m in comp["execution_modes"] if m["execution_mode"] == "simulation")
            self.assertEqual(sim_mode["pass_count"], 0)  # Simulation NEVER counts as real-hardware pass!
            self.assertEqual(sim_mode["logic_pass_count"], 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_latest_frame_slot_drops_stale_frames_zero_backlog(self) -> None:
        slot = LatestFrameSlot()
        for idx in range(5):
            frm = np.full((64, 64, 3), idx * 20, dtype=np.uint8)
            slot.push(frm)
        seq, latest, _ = slot.pull_latest(0, timeout_sec=0.1)
        self.assertEqual(seq, 5)
        self.assertEqual(slot.frames_dropped_stale, 4)
        assert latest is not None
        self.assertEqual(int(latest[0, 0, 0]), 80)

    def test_bidirectional_http_and_udp_external_api_and_rlds_export(self) -> None:
        recv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        recv_sock.bind(("127.0.0.1", 0))
        recv_sock.settimeout(1.5)
        sink_port = int(recv_sock.getsockname()[1])

        pipeline = RealtimeEdgeVisionPipeline(
            task_id="20261216_B_APITEST01",
            route="desktop_B",
            sharpness_threshold=15.0,
            udp_target=("127.0.0.1", sink_port),
        )
        api = ExternalCommandAPIServer(
            pipeline,
            http_host="127.0.0.1",
            http_port=0,
            udp_cmd_host="127.0.0.1",
            udp_cmd_port=0,
        )
        tmp = tempfile.mkdtemp(prefix="edge_api_test_")
        try:
            http_port, udp_cmd_port = api.start()

            # 1. Before any frame arrives, One-by-One Step `record_clip` MUST be blocked by precondition gate
            req_block = urllib.request.Request(
                f"http://127.0.0.1:{http_port}/api/v1/command",
                data=json.dumps({"cmd": "step_action", "step_id": "S0", "action": "record_clip"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req_block, timeout=2.0)
                self.fail("Expected HTTP 400 when composition is not ready")
            except urllib.error.HTTPError as err:
                try:
                    self.assertEqual(err.code, 400)
                    body = json.loads(err.read().decode("utf-8"))
                    self.assertEqual(body["state"], "blocked_precondition")
                finally:
                    err.close()

            # 2. Synthesize a crisp textured product box centered on a uniform wood-like desk background
            frame = np.full((360, 640, 3), (95, 130, 165), dtype=np.uint8)
            frame[100:260, 210:430] = (235, 220, 240)
            # Checkerboard logo texture inside product box for high Laplacian sharpness
            for y in range(120, 240, 8):
                for x in range(230, 410, 8):
                    if ((x + y) // 8) % 2 == 0:
                        frame[y : y + 4, x : x + 4] = (40, 30, 90)

            pkt = pipeline.process_frame_once(frame, seq=1)
            self.assertTrue(pkt["visible"])
            self.assertTrue(pkt["in_center"])
            self.assertTrue(pkt["composition_ready"])

            # Verify outbound UDP 30Hz servo_delta packet arrived at external subscriber
            udp_raw, _ = recv_sock.recvfrom(8192)
            udp_pkt = json.loads(udp_raw.decode("utf-8"))
            self.assertEqual(udp_pkt["msg_type"], "servo_delta")
            self.assertTrue(udp_pkt["composition_ready"])

            # 3. Send inbound UDP command (`inject_s2_grounding`) and verify UDP JSON receipt
            cmd_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            cmd_sock.settimeout(1.5)
            try:
                cmd_sock.sendto(
                    json.dumps(
                        {
                            "cmd": "inject_s2_grounding",
                            "step_id": "S_VLM_1",
                            "bbox": [210, 100, 220, 160],
                            "view_label": "front_logo",
                            "readable": True,
                            "model": "Qwen2.5-VL-7B-Instruct",
                        }
                    ).encode("utf-8"),
                    ("127.0.0.1", udp_cmd_port),
                )
                rep_raw, _ = cmd_sock.recvfrom(8192)
                rep = json.loads(rep_raw.decode("utf-8"))
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["s2_source"], "Qwen2.5-VL-7B-Instruct")
            finally:
                cmd_sock.close()

            pipeline.process_frame_once(frame, seq=2)

            # 4. Execute One-by-One Step closed-loop sequence over HTTP REST
            for step_id, act in [
                ("S1", "verify_composition"),
                ("S2", "record_clip"),
                ("S3", "stop_record"),
                ("S4", "verify_outcome"),
            ]:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{http_port}/api/v1/command",
                    data=json.dumps({"cmd": "step_action", "step_id": step_id, "action": act}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    rbody = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(rbody["ok"])

            # 5. Export QA Studio V1.1 + RLDS logs and audit state machine
            paths = pipeline.export_logs(tmp)
            self.assertTrue(os.path.exists(paths["tracking_frames_csv"]))
            self.assertTrue(os.path.exists(paths["rlds_episode_jsonl"]))
            with open(paths["agent_events_json"], "r", encoding="utf-8") as f:
                evs = json.load(f)
            sm = audit_agent_events(evs, route="desktop_B")
            self.assertTrue(sm["passed"])

            with open(paths["rlds_episode_jsonl"], "r", encoding="utf-8") as f:
                rlds_lines = [json.loads(line) for line in f if line.strip()]
            self.assertEqual(len(rlds_lines), 2)
            self.assertTrue(rlds_lines[0]["is_first"])
            self.assertTrue(rlds_lines[-1]["is_last"])
        finally:
            api.stop()
            pipeline.stop_worker()
            recv_sock.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
