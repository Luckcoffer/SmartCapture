"""Manual face references and stability checks for a stationary product."""
from dataclasses import dataclass

import cv2
import numpy as np

from .box_tracker import position
from .face_pose import FacePose, empty_pose
from .vision_contract import pose_angles


def sharpness(gray):
    return float(cv2.Laplacian(gray, cv2.CV_32F).var())


def similarity(a, b):
    scaled = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
    return float(cv2.matchTemplate(a, scaled, cv2.TM_CCOEFF_NORMED)[0, 0])


class Reference:
    """A tight rectangle captured at the desired final viewpoint."""

    def __init__(self, image, rect):
        h, w = image.shape[:2]
        x, y, bw, bh = map(int, rect)
        if min(x, y, w-x-bw, h-y-bh) < 2 or min(bw, bh) < 48 or bw*bh < .012*w*h:
            raise ValueError("Select a larger face with space on all sides")
        self.rect = (x, y, bw, bh)
        self.crop = image[y:y+bh, x:x+bw].copy()
        self.gray = cv2.cvtColor(self.crop, cv2.COLOR_BGR2GRAY)
        self.sharp = sharpness(self.gray)
        points = cv2.goodFeaturesToTrack(self.gray, 60, .01, 6)
        if (self.sharp < 20 or self.gray.std() < 9
                or points is None or len(points) < 6):
            raise ValueError("Too blurred or plain. Include clear print on this face")
        self.small = []
        for ratio in (1., .95, 1.05, .9, 1.1, .85, 1.15):
            size = round(bw*ratio/4), round(bh*ratio/4)
            if size[0] <= w//4 and size[1] <= h//4:
                template = cv2.resize(self.gray, size, interpolation=cv2.INTER_AREA)
                if template.std() > 5:
                    self.small.append(template)
        if not self.small:
            raise ValueError("Move closer to a distinctive area of the face")

    def locate(self, small):
        best, rect = -1., None
        for template in self.small:
            result = cv2.matchTemplate(small, template, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(result)
            if score > best:
                h, w = template.shape
                best, rect = score, (4*x, 4*y, 4*w, 4*h)
        return best, rect


@dataclass
class Anchor:
    gray: np.ndarray
    points: np.ndarray
    rect: tuple

    @classmethod
    def make(cls, gray, rect):
        x, y, w, h = rect
        points = cv2.goodFeaturesToTrack(gray[y:y+h, x:x+w], 60, .01, 6)
        if points is None or len(points) < 6:
            return None
        points += np.array([x, y], np.float32)
        return cls(gray, points, rect)

    def steady(self, gray, rect):
        # Compare to the beginning of the hold, so slow cumulative drift counts.
        x, y, w, h = self.rect
        u, v, a, b = rect
        limit = max(3., .012*min(w, h))
        if (abs(u+a/2-x-w/2) > limit+4 or abs(v+b/2-y-h/2) > limit+4
                or abs(a-w) > max(4, .065*w) or abs(b-h) > max(4, .065*h)):
            return False
        tracked, ok, err = cv2.calcOpticalFlowPyrLK(
            self.gray, gray, self.points, None, winSize=(17, 17), maxLevel=2)
        good = (ok.ravel() == 1) & (err.ravel() < 24)
        shift = np.linalg.norm((tracked-self.points).reshape(-1, 2), axis=1)
        return np.count_nonzero(good & (shift <= limit)) >= .75 * len(shift)


class FaceHold:
    """Check identity, framing and motion on fresh frames of one named face."""

    def __init__(self, target, other, camera=None):
        self.target, self.other = target, other
        self.pose = FacePose(camera, learn=True)
        self.reset()

    def reset(self):
        self.anchor = self.since = self.previous = None

    def update(self, image, stamp_ms):
        h, w = image.shape[:2]
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (w//4, h//4), interpolation=cv2.INTER_AREA)
        score, rect = self.target.locate(small)
        reason = None
        if score < .68:
            reason = "FIND TARGET"
        elif self.other.locate(small)[0] > score-.08:
            reason = "AMBIGUOUS VIEW"
        d = position(rect if not reason else None, w, h)
        d.update(width=w, height=h, rotation=0, confidence=round(score, 3),
                 clipped=False, laplacian_var=0.)
        if not reason:
            x, y, a, b = rect
            d["clipped"] = min(x, y, w-x-a, h-y-b) < 3
            d["laplacian_var"] = sharpness(gray[y:y+b, x:x+a])
            if d["clipped"] or abs(d["dx"]) > .10 or abs(d["dy"]) > .10:
                reason = "CENTER FACE"
            elif d["laplacian_var"] < max(20., .15*self.target.sharp):
                reason = "BLURRED"
        if self.pose.camera is not None:
            d.update(self.pose.measure(image, d, "hold", reason is None))
        else:
            d.update(empty_pose("NO_CALIBRATION"), face_corners_px=None)
        d.update(pose_angles(d))
        if not reason and self.previous is not None:
            if not 0 < stamp_ms-self.previous <= 250:
                reason = "FRAME GAP"
            elif not self.anchor.steady(gray, rect):
                reason = "MOVING"
        if not reason and self.anchor is None:
            self.anchor = Anchor.make(gray, rect)
            if self.anchor is None:
                reason = "NEED TEXTURE"
            self.since = stamp_ms
        if reason:
            self.reset()
        else:
            self.previous = stamp_ms
        d.update(reason=reason, held_ms=0 if reason else stamp_ms-self.since)
        return d
