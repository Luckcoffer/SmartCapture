"""Unit tests for ExternalCommandBridge (inbound/outbound commands, live vision frame tracking, and RLDS/Step-JSON export)."""

from __future__ import annotations

import base64
import unittest

import cv2
import numpy as np

from backend.external_bridge import ExternalCommandBridge


def _make_sample_jpeg_b64() -> str:
    img = np.full((360, 640, 3), 232, dtype=np.uint8)
    cv2.rectangle(img, (240, 120), (400, 240), (65, 95, 165), -1)
    cv2.rectangle(img, (254, 136), (386, 170), (250, 246, 238), -1)
    cv2.putText(img, "FEICHU-309", (260, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (20, 20, 20), 2)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode("ascii")


class TestExternalCommandBridge(unittest.TestCase):
    def test_desktop_blocks_forged_arrival_and_unready_record(self):
        bridge = ExternalCommandBridge()
        bridge.receive_command({"action": "reset_session", "route": "desktop_B", "task_id": "20261228_B_UNIT01"})

        # Forged mobile arrival must be rejected on desktop_B
        forged = bridge.receive_command(
            {"action": "move_to_viewpoint", "route": "desktop_B", "params": {"simulate_state": "arrived"}}
        )
        self.assertFalse(forged["ok"])
        self.assertEqual(forged["receipt_state"], "rejected")

        # Recording before composition_ready must be rejected
        premature = bridge.receive_command({"action": "record_clip", "route": "desktop_B"})
        self.assertFalse(premature["ok"])
        self.assertEqual(premature["receipt_state"], "rejected")

        # Passing a sharp centered JPEG frame satisfies verify_composition -> composition_ready
        b64 = _make_sample_jpeg_b64()
        ready = bridge.receive_command(
            {
                "action": "verify_composition",
                "route": "desktop_B",
                "params": {"view_label": "front_logo", "init_roi": [240, 120, 160, 120]},
                "frame_jpeg_b64": b64,
            }
        )
        self.assertTrue(ready["ok"])
        self.assertEqual(ready["receipt_state"], "composition_ready")
        self.assertIsNotNone(ready["vision"])
        self.assertTrue(ready["vision"]["in_center_60x60"])

        # Now recording succeeds
        rec = bridge.receive_command({"action": "record_clip", "route": "desktop_B"})
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["receipt_state"], "recording")

    def test_rlds_and_step_json_export_formats(self):
        bridge = ExternalCommandBridge()
        b64 = _make_sample_jpeg_b64()
        bridge.receive_command(
            {
                "action": "verify_composition",
                "route": "desktop_B",
                "task_id": "20261228_B_RLDS01",
                "params": {"view_label": "front_logo", "init_roi": [240, 120, 160, 120]},
                "frame_jpeg_b64": b64,
            }
        )
        rlds = bridge.export_dataset("rlds")
        self.assertIn("RLDS", rlds["format"])
        self.assertEqual(len(rlds["steps"]), 1)
        step0 = rlds["steps"][0]
        self.assertTrue(step0["is_first"])
        self.assertTrue(step0["is_last"])
        self.assertIn("observation", step0)
        self.assertIn("action", step0)

        step_json = bridge.export_dataset("step_json")
        self.assertEqual(step_json["task_id"], "20261228_B_RLDS01")
        self.assertGreaterEqual(len(step_json["tracking_frames"]), 1)

        ros2 = bridge.export_dataset("ros2")
        self.assertEqual(len(ros2["messages"]), 1)

    def test_udp_timeout_never_hangs_and_flags_serial_timeout(self):
        bridge = ExternalCommandBridge()
        # Dispatch to an unused local UDP port awaiting ACK with short timeout
        res = bridge.dispatch_outbound(
            {
                "target": "udp://127.0.0.1:59998",
                "await_ack": True,
                "timeout_ms": 120,
                "command": {"cmd": "servo_delta", "yaw_delta": 1.5},
            }
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "serial_timeout")
        self.assertLess(res["latency_ms"], 1000.0)


if __name__ == "__main__":
    unittest.main()
