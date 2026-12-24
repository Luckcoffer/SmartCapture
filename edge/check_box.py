"""No camera, model, example files or OpenCV required. Run with python check_box.py."""
import json
import platform
import time
import unittest

import numpy as np

if __package__:
    from .edge_pipeline import FastS1Tracker
    from .box_tracker import position
else:
    from edge_pipeline import FastS1Tracker
    from box_tracker import position


def fixture(x, y, width=1280, height=720):
    """A front, top and right face. True silhouette bounds = [x, y, 320, 240]."""
    frame = np.full((height, width), 200, np.uint8)
    for i in range(64):
        frame[y+i, x+64-i:x+320] = 152
        frame[y+64-i:y+240-i, x+256+i] = 75
    frame[y+64:y+240, x:x+256] = 42
    frame[y+116:y+138, x+32:x+220] = 188
    frame[y+154:y+168, x+32:x+124] = 188
    return frame


class Checks(unittest.TestCase):
    def test_signs_and_units(self):
        self.assertEqual(position((650, 185, 200, 150), 1280, 720)["dx_px"], 110)
        self.assertEqual(position((650, 185, 200, 150), 1280, 720)["dy_px"], -100)
        for x, y in ((480, 240), (20, 240), (928, 240), (480, 24), (480, 452)):
            result = FastS1Tracker().update(fixture(x, y))
            self.assertTrue(result["visible"], (x, y))
            self.assertAlmostEqual(result["dx_px"], x-480, delta=4)
            self.assertAlmostEqual(result["dy_px"], y-240, delta=4)
            self.assertAlmostEqual(result["dx"], (x-480)/1280, delta=.004)
            self.assertAlmostEqual(result["dy"], (y-240)/720, delta=.006)
            self.assertEqual(result["in_center_60"], abs(x-480) <= 384 and abs(y-240) <= 216)

    def test_empty_and_round(self):
        y, x = np.ogrid[:360, :640]
        for mask in ((x-320)**2 + (y-180)**2 < 90**2,
                     np.abs(x-320) < (y-60)*.55):
            frame = np.full((360, 640), 38, np.uint8)
            frame[mask & (y < 290)] = 215
            self.assertFalse(FastS1Tracker().update(frame)["visible"])

    def test_reacquisition(self):
        tracker = FastS1Tracker()
        self.assertTrue(tracker.update(fixture(180, 100))["visible"])
        for _ in range(3):
            lost = tracker.update(np.full((720, 1280), 120, np.uint8))
            for k in ("bbox", "center_norm", "center_px", "dx", "dy", "dx_px", "dy_px", "distance_px"):
                self.assertIsNone(lost[k])
            self.assertFalse(lost["visible"] or lost["in_center_60"])
        self.assertAlmostEqual(tracker.update(fixture(820, 344))["dx_px"], 340, delta=4)

    def test_stationary_and_size_change(self):
        tracker = FastS1Tracker()
        frame = np.full((720, 1280), 35, np.uint8)
        frame[200:520, 120:540] = 210
        for _ in range(14):
            self.assertEqual(tracker.update(frame)["center_px"], [330., 360.])
        result = tracker.update(fixture(180, 400, width=720, height=1280))
        self.assertAlmostEqual(result["dx_px"], -20, delta=4)
        self.assertAlmostEqual(result["dy_px"], -120, delta=4)

    def test_background_and_scale(self):
        frame = fixture(220, 240)
        frame[480:] = 116
        self.assertAlmostEqual(FastS1Tracker().update(frame)["dx_px"], -260, delta=4)
        frame = fixture(120, 100)[::2, ::2]
        self.assertAlmostEqual(FastS1Tracker().update(frame)["dx_px"], -180, delta=3)

    def test_motion(self):
        tracker = FastS1Tracker()
        times, errors = [], []
        for i in range(80):
            x, y = 32 + i*11, 80 + i*4
            frame = fixture(x, y)
            start = time.perf_counter()
            result = tracker.update(frame)
            times.append((time.perf_counter()-start)*1000)
            self.assertTrue(result["visible"], i)
            errors.append(np.hypot(result["dx_px"]-(x-480), result["dy_px"]-(y-240)))
        print(json.dumps(dict(arch=platform.machine(), fixture="synthetic-1280x720",
                              frames=len(errors), mean_error_px=round(float(np.mean(errors)), 2),
                              max_error_px=round(float(max(errors)), 2),
                              update_p50_ms=round(float(np.median(times)), 2),
                              update_p95_ms=round(float(np.percentile(times, 95)), 2))))
        self.assertLessEqual(max(errors), 8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
