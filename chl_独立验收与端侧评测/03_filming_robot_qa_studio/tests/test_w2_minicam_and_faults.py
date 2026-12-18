"""Unit & integration tests for W2 MiniCam v1.0 adapter, OpenCV/tkhd MP4 decode verifier, and F00-F06 fault harness."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from backend.minicam_client import write_synthetic_mp4
from backend.mp4_decode_verifier import verify_mp4_clip
from w2_fault_harness import CASE_DEFINITIONS, execute_w2_fault_suite


class TestW2MiniCamAndFaultHarness(unittest.TestCase):
    def test_mp4_tkhd_90deg_rotation_and_opencv_decode_without_ffprobe(self) -> None:
        tmp = tempfile.mkdtemp(prefix="w2_mp4_test_")
        try:
            mp4_path = os.path.join(tmp, "portrait_90_tag.mp4")
            meta = write_synthetic_mp4(
                mp4_path,
                width=640,
                height=360,
                fps=30.0,
                num_frames=45,
                tkhd_rotation_deg=90,
            )
            rep = verify_mp4_clip(mp4_path, expected_sha256=meta["sha256"])
            self.assertTrue(rep["container_valid"])
            self.assertTrue(rep["decodable"])
            self.assertEqual(rep["tkhd_rotation_deg"], 90)
            self.assertTrue(rep["sideways_raw_risk_detected"])
            # Auto-oriented from 640x360 + 90deg tkhd -> 360x640 portrait display
            self.assertEqual(rep["coded_width"], 640)
            self.assertEqual(rep["coded_height"], 360)
            self.assertEqual(rep["display_width"], 360)
            self.assertEqual(rep["display_height"], 640)
            self.assertEqual(rep["display_orientation"], "portrait")
            self.assertTrue(rep["sha256_match"])
            self.assertGreaterEqual(rep["mean_sharpness"], 45.0)
            self.assertTrue(rep["overall_clip_pass"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_w2_fault_suite_f00_through_f06_creates_fresh_dirs_and_split_tables(self) -> None:
        tmp_runs = tempfile.mkdtemp(prefix="w2_runs_test_")
        try:
            out = execute_w2_fault_suite(mode="sim", runs_root=tmp_runs, day_tag="W2D1")
            s = out["summary"]
            self.assertEqual(s["sim_executed_count"], len(CASE_DEFINITIONS))
            self.assertEqual(s["sim_pass_count"], len(CASE_DEFINITIONS))
            # SIM runs must NEVER contaminate REAL pass count!
            self.assertEqual(s["real_executed_count"], 0)
            self.assertEqual(s["real_pass_count"], 0)

            for item in s["sim_ledger"]:
                rdir = item["run_dir"]
                self.assertTrue(os.path.isdir(rdir))
                for req_file in ("request.json", "device_receipt.json", "final_state.json"):
                    fpath = os.path.join(rdir, req_file)
                    self.assertTrue(os.path.isfile(fpath), f"Missing {req_file} in {rdir}")
                    with open(fpath, "r", encoding="utf-8") as f:
                        doc = json.load(f)
                    self.assertIsInstance(doc, dict)

            # Specifically check F01 and F02 never invoked /v1/record/start
            f01 = next(x for x in s["sim_ledger"] if x["case_id"] == "F01")
            f02 = next(x for x in s["sim_ledger"] if x["case_id"] == "F02")
            self.assertEqual(f01["record_start_calls"], 0)
            self.assertEqual(f02["record_start_calls"], 0)
        finally:
            shutil.rmtree(tmp_runs, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
