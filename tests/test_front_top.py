"""Exercise enrollment, live checks and real H.264 output without a phone."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import av
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host.front_top_capture import Selection, Sequence, preview


def product(seed, x=200):
    image = np.full((360, 640, 3), 20, np.uint8)
    texture = np.random.default_rng(seed).integers(0, 255, (20, 30, 3), np.uint8)
    image[100:260, x:x+240] = cv2.resize(texture, (240, 160))
    return image


class TestFrontTop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.shots = Sequence(self.folder)
        self.addCleanup(self.shots.interrupt)
        self.a, self.b = product(1), product(2)
        self.rect = (200, 100, 240, 160)

    def enroll(self):
        self.shots.enroll(self.a, self.rect)
        self.shots.enroll(self.b, self.rect)

    def test_selection_freezes_and_preserves_clean_source(self):
        drag = Selection()
        drag.live = self.a
        drag.mouse(cv2.EVENT_LBUTTONDOWN, 440, 260, 0, None)
        drag.live = self.b
        drag.mouse(cv2.EVENT_LBUTTONUP, 200, 100, 0, None)
        self.assertEqual(drag.rect, self.rect)
        self.assertIs(drag.frozen, self.a)
        preview(drag.frozen, "Select", drag.rect)
        self.shots.enroll(drag.frozen, drag.rect)
        self.assertIsNone(self.shots.face)
        raw = (self.folder/"front_ref.png").read_bytes()
        crop = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        np.testing.assert_array_equal(crop, product(1)[100:260, 200:440])

    def test_rejects_plain_tiny_and_duplicate(self):
        with self.assertRaises(ValueError):
            self.shots.enroll(self.a, (20, 20, 10, 10))
        with self.assertRaises(ValueError):
            self.shots.enroll(np.zeros_like(self.a), self.rect)
        self.shots.enroll(self.a, self.rect)
        with self.assertRaises(ValueError):
            self.shots.enroll(self.a, self.rect)
        self.assertFalse((self.folder/"top_ref.png").exists())

    def test_order_loss_restart_and_clean_files(self):
        self.enroll()
        self.assertFalse(self.shots.update(self.b, 0)["visible"])
        for ms in range(100, 5400, 50):
            d = self.shots.update(self.a, ms)
        self.assertEqual(d["recorded_ms"], 4900)
        self.assertFalse(self.shots.update(self.b, 5400)["recording"])
        self.assertFalse(list(self.folder.glob("*.mp4")))
        self.assertEqual(self.shots.face, "front")
        t = 5500
        for image, face in [(self.a, "front"), (self.b, "top")]:
            if face == "top":
                for _ in range(12):
                    t += 100
                    self.assertFalse(self.shots.update(self.a, t)["recording"])
            for i in range(150):
                t += (43, 61, 52)[i%3]
                d = self.shots.update(image, t)
                json.dumps(d, allow_nan=False)
                self.assertEqual(d["face"], face)
                if d["saved"]:
                    break
            self.assertTrue(d["saved"])
            self.assertGreaterEqual(d["held_ms"], 5350)
            self.assertEqual(d["recorded_ms"], 5000)
            with av.open(str(self.folder/(face+"_raw.mp4"))) as clip:
                video = clip.streams.video[0]
                self.assertEqual(video.duration*video.time_base, 5)
                frames = list(clip.decode(video=0))
                self.assertGreater(len(frames), 90)
                for frame in (frames[0], frames[-1]):
                    decoded = frame.to_ndarray(format="bgr24")
                    self.assertLess(cv2.absdiff(decoded, image).mean(), 4)
        self.assertTrue(self.shots.done)
        self.assertFalse(list(self.folder.glob("*.partial.mp4")))

    def test_cumulative_drift_off_center_and_blur(self):
        self.enroll()
        for n in range(3):
            d = self.shots.update(product(1, x=200+2*n), 50*n)
        self.assertEqual(d["reason"], "MOVING")
        self.assertEqual(d["held_ms"], 0)
        self.assertEqual(self.shots.update(product(1, x=280), 200)["reason"], "CENTER FACE")
        blur = cv2.GaussianBlur(self.a, (33, 33), 6)
        self.assertIsNotNone(self.shots.update(blur, 250)["reason"])

    def test_duplicate_timeout_and_cancel_discard_partial(self):
        self.enroll()
        for end in (500, 800, None):
            for ms in range(0, 501, 50):
                d = self.shots.update(self.a, ms)
            self.assertTrue(d["recording"])
            if end is not None:
                self.assertEqual(self.shots.update(self.a, end)["reason"], "FRAME GAP")
            else:
                self.shots.interrupt()
            self.assertFalse(list(self.folder.glob("*.mp4")))
            self.assertEqual(self.shots.face, "front")


if __name__ == "__main__":
    unittest.main()
