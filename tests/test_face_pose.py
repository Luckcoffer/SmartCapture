"""Calibrated synthetic rectangles, independent of the camera, model and robot."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "edge"))
from face_pose import Calibration, FacePose, detect_face, solve_face


K = np.array([[620., 0, 320], [0, 630., 240], [0, 0, 1]])
CAM = Calibration((640, 480), 0, K, np.array([-.1, .016, .001, 0., 0.]))


def scene(roll=0, pitch=0, yaw=0, aspect=1.5, distance=3.4):
    rz, rx, ry = np.radians([roll, pitch, yaw])
    r = (cv2.Rodrigues(np.array([0., 0., rz]))[0] @
         cv2.Rodrigues(np.array([0., ry, 0.]))[0] @
         cv2.Rodrigues(np.array([rx, 0., 0.]))[0])
    pts = np.array([[-aspect,-1,0], [aspect,-1,0], [aspect,1,0], [-aspect,1,0]], float)/2
    q = cv2.projectPoints(pts, cv2.Rodrigues(r)[0], np.array([0.,0.,distance]),
                          K, CAM.distortion)[0].reshape(4, 2)
    img = np.full((480,640,3), 38, np.uint8)
    cv2.fillConvexPoly(img, np.rint(q).astype(np.int32), (212,213,214), cv2.LINE_AA)
    d = dict(visible=True, clipped=False, bbox=cv2.boundingRect(q.astype(np.float32)),
             width=640, height=480, rotation=0)
    return img, d, q


class TestFace(unittest.TestCase):
    def test_known_angles(self):
        for angles in [(0,0,0), (12,15,30), (-14,-16,-28), (5,-10,38), (0,25,0)]:
            with self.subTest(angles=angles):
                img, d, q = scene(*angles)
                exact = solve_face(q, CAM, 1.5)
                self.assertTrue(exact["pose_valid"], exact)
                result = FacePose(CAM, 150/100).measure(img, d, "s", True)
                self.assertTrue(result["pose_valid"], result)
                np.testing.assert_allclose(result["face_corners_px"], q, atol=2)
                for pose, tolerance in [(exact, .02), (result, 2)]:
                    np.testing.assert_allclose([pose[k+"_deg"] for k in ("roll","pitch","yaw")],
                                               angles, atol=tolerance)
                    self.assertLess(pose["normal_cam"][2], 0)
                    json.dumps(pose, allow_nan=False)

    def test_ratio_and_reset(self):
        f = FacePose(CAM, learn=True)
        img, d, _ = scene()
        for _ in range(4):
            self.assertEqual(f.measure(img, d, "s", True)["pose_reason"], "WAIT_FRONT")
        self.assertAlmostEqual(f.measure(img, d, "s", True)["face_aspect"], 1.5, delta=.02)
        img, d, _ = scene(10, 12, -30)
        self.assertTrue(f.measure(img, d, "s", True)["pose_valid"])
        for _ in range(6):
            self.assertEqual(f.measure(img, d, "new", True)["pose_reason"], "WAIT_FRONT")

    def test_missing_data(self):
        img, d, _ = scene()
        for estimator, frame, trusted, reason in [
            (FacePose(), d, True, "NO_CALIBRATION"),
            (FacePose(CAM), d, True, "NO_ASPECT"),
            (FacePose(CAM,1.5), dict(d, rotation=180), True, "CALIBRATION_MISMATCH"),
            (FacePose(CAM,1.5), dict(d, width=1280), True, "CALIBRATION_MISMATCH"),
            (FacePose(CAM,1.5), d, False, "UNTRUSTED_TARGET"),
            (FacePose(CAM,1.5), dict(d, clipped=True), True, "CLIPPED"),
            (FacePose(CAM,1.5), dict(d, visible=False, bbox=None), True, "TARGET_LOST")]:
            res = estimator.measure(img, frame, "s", trusted)
            self.assertFalse(res["pose_valid"])
            self.assertIsNone(res["pitch_deg"])
            self.assertEqual(res["pose_reason"], reason)
            if reason == "NO_CALIBRATION":
                self.assertEqual(len(res["face_corners_px"]), 4)
        self.assertEqual(detect_face(img*0, d["bbox"])[1], "NO_QUAD")

    def test_broken_outline_and_printed_band(self):
        img = np.zeros((480,640,3),np.uint8)
        for start,end in [((212,91),(390,91)), ((400,102),(400,365)),
                          ((212,375),(390,375)), ((200,102),(200,365))]:
            cv2.line(img, start, end, (255,255,255), 2)
        cv2.rectangle(img, (205,94), (395,163), (170,170,170), -1)
        q, reason = detect_face(img, (194,84,211,300))
        self.assertIsNone(reason)
        np.testing.assert_allclose(q, [[200,91],[400,91],[400,375],[200,375]], atol=4)
        img[350:] = 0
        self.assertIsNone(detect_face(img, (194,84,211,300))[0])

    def test_two_faces(self):
        img = np.zeros((320,480,3), np.uint8)
        for x in (60,250):
            cv2.rectangle(img,(x,60),(x+168,260),(220,220,220),-1)
        self.assertEqual(detect_face(img, (60,60,358,200))[1], "MULTIPLE_FACES")

    def test_ambiguous_pose(self):
        _, _, q = scene(5, 12, 30, distance=30.)
        result = solve_face(q, CAM, 1.5)
        self.assertEqual(result["pose_reason"], "AMBIGUOUS_POSE")
        self.assertIsNone(result["normal_cam"])

    def test_bad_aspect(self):
        _, _, q = scene(6,15,25)
        self.assertFalse(solve_face(q, CAM, .65)["pose_valid"])

    def test_receiver(self):
        import dual_phone as phone
        from box_tracker import position
        from vision_contract import Observations
        img, d, _ = scene(8,15,30)
        class Model:
            def reset(self):
                pass

            def update(self, frame):
                return dict(position(d["bbox"],640,480), state="tracked", confidence=.9,
                            ready_to_record=True, action_hint="ready", identity_score=.95,
                            laplacian_var=100, lock_reason="locked")
        f = dict(rotation=0, seq=1, mono_ms=1, frame_age_ms=5,
                 jpeg=cv2.imencode(".jpg",img)[1].tobytes())
        with patch.object(phone, "hub", Observations()), patch.object(phone, "face_pose", FacePose(CAM,1.5)):
            t, data, jpg = phone.process(Model(), f)
            self.assertTrue(data["pose_valid"], data)
            self.assertAlmostEqual(data["yaw_deg"],30,delta=2)
            self.assertTrue(jpg.startswith(b"\xff\xd8"))
            stale, _ = phone.current_result((time.monotonic()-.4, data, jpg))
            self.assertFalse(stale["pose_valid"])
            self.assertIsNone(stale["yaw_deg"])
            for alias in ("Roll", "Pitch", "Yaw"):
                self.assertIsNone(stale[alias])
                self.assertEqual(data[alias], data[alias.lower()+"_deg"])
            self.assertTrue(data["pose_valid"])

    def test_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"camera.json"
            data = dict(width=640,height=480,rotation=0,fx=620,fy=630,cx=320,cy=240,
                        distortion=CAM.distortion.tolist())
            path.write_text(json.dumps(data))
            np.testing.assert_equal(Calibration.load(path).matrix, K)
            path.write_text(json.dumps(dict(data, fx=0)))
            with self.assertRaises(ValueError):
                Calibration.load(path)


if __name__ == "__main__":
    unittest.main()
