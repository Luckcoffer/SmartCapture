"""Two-view appearance tracking for a stationary box. No recording or motion commands."""
import cv2
import numpy as np

from .box_tracker import position
from .face_pose import FacePose, estimate_tilt, empty_pose
from .vision_contract import pose_angles


def texture(gray):
    # Suppress broad changes in illumination and clip strong reflections.
    return np.clip(gray.astype(np.float32)-cv2.GaussianBlur(gray, (0, 0), 2.4), -16, 16)


class Pyramid:
    def __init__(self, crop, frame_width):
        src = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        self.chroma = cv2.mean(cv2.cvtColor(crop, cv2.COLOR_BGR2YCrCb))[1:3]
        self.patterns = []
        h, w = src.shape
        for scale in (.5, .56, .62, .68, .74, .80, .86, .93, 1., 1.08, 1.16, 1.26, 1.38, 1.53):
            for aspect in (1., .87, .73, .60, .50, 1.1):
                a = round(w*scale*107/frame_width)
                b = round(h*scale*aspect*107/frame_width)
                if a > 107 or b > 107 or min(a, b) < 13:
                    continue
                patch = cv2.resize(src, (a, b), interpolation=cv2.INTER_AREA)
                template = texture(patch[2:-2, 2:-2])
                if template.std() > 2:
                    self.patterns.append((template, a, b))
        if not self.patterns:
            raise ValueError('Move closer and include distinct print')

    def match(self, small, color):
        best, box = 0., None
        h, w = color.shape[:2]
        for template, a, b in self.patterns:
            if b > small.shape[0]:
                continue
            result = cv2.matchTemplate(small[2:-2, 2:-2], template, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(result)
            if score <= best:
                continue
            k = w/107
            r = round(x*k), round(y*k), round(a*k), round(b*k)
            u, v, bw, bh = r
            chroma = cv2.mean(color[v:v+bh,u:u+bw])[1:3]
            if max(abs(t-s) for t, s in zip(chroma, self.chroma)) <= 24:
                best, box = score, r
        return best, box


def follow(prev, gray, rect):
    x, y, w, h = rect
    points = cv2.goodFeaturesToTrack(prev[y:y+h, x:x+w], 60, .01, 5)
    if points is None or len(points) < 6:
        return None
    points += np.float32([x, y])
    q, ok, err = cv2.calcOpticalFlowPyrLK(prev, gray, points, None)
    back, valid, _ = cv2.calcOpticalFlowPyrLK(gray, prev, q, None)
    good = ((ok.ravel()==1) & (valid.ravel()==1) & (err.ravel()<23)
            & (np.linalg.norm((points-back).reshape(-1, 2), axis=1)<1.5))
    if good.sum() < max(6, len(points)*.45):
        return None
    mat, mask = cv2.estimateAffinePartial2D(points[good], q[good], ransacReprojThreshold=2.5)
    if mat is None or mask.sum() < max(5, good.sum()*.55):
        return None
    scale = np.linalg.norm(mat[0,:2])
    cx, cy = mat @ [x+w/2, y+h/2, 1.]
    a, b = w*scale, h*scale
    if not .85 <= scale <= 1.15 or min(cx-a/2, cy-b/2, gray.shape[1]-cx-a/2, gray.shape[0]-cy-b/2) < 1:
        return None
    return tuple(map(round, (cx-a/2, cy-b/2, a, b)))


class Tracker:
    def __init__(self, crops, frame_width=320, camera=None):
        self.bank = {name: Pyramid(crops[name], frame_width) for name in ('front','top')}
        self.poses = {name: FacePose(camera, learn=True) for name in self.bank}
        self.reset()

    def reset(self):
        self.active = self.pending = self.box = self.prev = self.stamp = None
        self.votes = self.last_match = 0

    def update(self, img, stamp):
        h, w = img.shape[:2]
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if self.stamp is not None and (not 0 < stamp-self.stamp <= 250 or gray.shape != self.prev.shape):
            self.reset()
        small = texture(cv2.resize(gray, (107, round(h*107/w)), interpolation=cv2.INTER_AREA))
        color = cv2.cvtColor(img, cv2.COLOR_BGR2YCrCb)
        hits = {key: ref.match(small, color) for key, ref in self.bank.items()}
        winner = max(hits, key=lambda k:hits[k][0])
        score, rect = hits[winner]
        margin = abs(hits['front'][0]-hits['top'][0])
        flow = follow(self.prev, gray, self.box) if self.box else None
        locked = False
        if score >= .42 and margin >= .045 and rect:
            self.votes = self.votes+1 if self.pending == winner else 1
            self.pending = winner
            if self.active == winner or self.votes >= 3:
                if flow and self.active == winner:
                    rect = tuple(round(.6*a+.4*b) for a,b in zip(flow,rect))
                self.active, self.box, self.last_match = winner, rect, stamp
                locked = True
        else:
            self.pending, self.votes = None, 0
        if not locked:
            self.box = flow if stamp-self.last_match <= 250 else None
            if self.box is None:
                self.active = None
        self.prev, self.stamp = gray, stamp
        state = 'matched' if locked else 'flow' if self.box else 'confirming' if self.pending else 'lost'
        d = position(self.box, w, h)
        d.update(width=w, height=h, rotation=0, clipped=False, face=self.active,
                 state=state, valid=locked, scores={k:round(v[0],3) for k,v in hits.items()},
                 tilt_deg=None, face_corners_px=None, **empty_pose('UNCONFIRMED'))
        if locked:
            x,y,a,b=self.box
            d['clipped'] = min(x,y,w-x-a,h-y-b) <= 1
            d['tilt_deg'] = estimate_tilt(img,self.box)
            if self.poses[self.active].camera:
                d.update(self.poses[self.active].measure(img,d,'manual',True))
            else:
                d['pose_reason'] = 'NO_CALIBRATION'
            d['valid'] = not d['clipped']
        if not d['valid']:
            d.update(dx=None,dy=None,dx_px=None,dy_px=None)
        d.update(pose_angles(d))
        return d
