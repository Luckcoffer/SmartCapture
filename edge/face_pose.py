"""Estimate the dominant rectangular face, in the rotation-corrected preview."""
from dataclasses import dataclass
import json
import math
from pathlib import Path

import cv2
import numpy as np


@dataclass
class Calibration:
    size: tuple
    rotation: int
    matrix: np.ndarray
    distortion: np.ndarray

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        width, height = data["width"], data["height"]
        rotation = data["rotation"]
        matrix = np.array([[data["fx"], 0, data["cx"]],
                           [0, data["fy"], data["cy"]], [0, 0, 1]], dtype=float)
        dist = np.asarray(data["distortion"], dtype=float).reshape(-1)
        if (not all(type(v) is int and v > 0 for v in (width, height))
                or rotation not in (0, 90, 180, 270)
                or not np.isfinite(matrix).all() or min(matrix[0, 0], matrix[1, 1]) <= 0
                or not (0 <= matrix[0, 2] < width and 0 <= matrix[1, 2] < height)
                or dist.size not in (4, 5, 8, 12, 14) or not np.isfinite(dist).all()):
            raise ValueError("Invalid camera calibration")
        return cls((width, height), rotation, matrix, dist)


def empty_pose(reason):
    return dict(pose_valid=False, pose_reason=reason, roll_deg=None, pitch_deg=None,
                yaw_deg=None, normal_cam=None, reprojection_error_px=None)


def order_quad(points):
    """Cyclic contour to TL, TR, BR, BL for an approximately upright face."""
    q = np.asarray(points, np.float32).reshape(4, 2)
    if cv2.contourArea(q, oriented=True) < 0:
        q = q[::-1]
    # Choose the most rightward edge so tall boxes keep their top edge under roll.
    edge = np.roll(q, -1, axis=0)-q
    top = np.argmax(edge[:, 0] / np.maximum(np.linalg.norm(edge, axis=1), 1e-6))
    return np.roll(q, -int(top), axis=0).copy()


def _border_line(gray, start, length, edge, depth):
    """Find y = m*x + b from supported edge pixels in a strip near a box side."""
    left = max(0, round(start + .06*length))
    right = min(gray.shape[1], round(start + .94*length))
    top = max(0, round(edge - .16*depth))
    bottom = min(gray.shape[0], round(edge + .16*depth))
    roi = gray[top:bottom, left:right]
    if min(roi.shape) < 8:
        return None
    # The strongest edge need not be the carton edge (text, graphics, background).
    edges = cv2.Canny(roi, 18, 55, L2gradient=True)
    lines = cv2.HoughLinesP(edges, 1, np.pi/360, max(10, int(length*.1)),
                            minLineLength=length*.17, maxLineGap=length*.08)
    if lines is None:
        return None
    lines = lines.reshape(-1, 4).astype(float)
    x, y, u, v = lines.T
    keep = (u-x > .14*length) & (np.abs(v-y) < .46*(u-x))
    if not keep.any():
        return None
    m = ((v-y)[keep]/(u-x)[keep])[:, None]
    b = (y[keep, None] - m*x[keep, None])
    xs = np.linspace(0, roi.shape[1]-1, 64).astype(int)
    ys = np.rint(m*xs+b).astype(int)
    supported = cv2.dilate(edges, np.ones((5,1),np.uint8))
    hit = ((ys >= 0) & (ys < roi.shape[0]) &
           (supported[np.clip(ys,0,roi.shape[0]-1), xs] > 0))
    coverage = hit.mean(axis=1)
    offset = np.abs(ys[:, 32]+top-edge)/depth
    best = int(np.argmax(coverage - 1.5*offset))
    if coverage[best] < .60 or min(hit[best,:16].sum(), hit[best,-16:].sum()) < 4:
        return None
    py, px = np.nonzero(edges)
    close = np.abs(py - m[best, 0]*px - b[best, 0]) <= 2.5
    points = np.column_stack((px[close]+left, py[close]+top)).astype(np.float32)
    if len(points) < .35*length:
        return None
    vx, vy, x0, y0 = cv2.fitLine(points, cv2.DIST_HUBER, 0, .01, .01).ravel()
    if abs(vx) < .88:
        return None
    slope = vy/vx
    return slope, y0-slope*x0


def _broken_contour_quad(gray, bbox):
    """Intersect four independently observed lines when background breaks the contour."""
    x,y,w,h = bbox
    top, bottom = (_border_line(gray, x, w, edge, h) for edge in (y, y+h))
    left, right = (_border_line(gray.T, y, h, edge, w) for edge in (x, x+w))
    if any(line is None for line in (top, bottom, left, right)):
        return None
    corners = []
    for (m,b),(n,c) in ((top,left),(top,right),(bottom,right),(bottom,left)):
        u = (n*b+c)/(1-n*m)
        corners.append((u, m*u+b))
    q = np.array(corners, np.float32)
    if (not cv2.isContourConvex(q) or q.min() < 2 or np.min(gray.shape[::-1]-q) < 3
            or not .50*w*h < cv2.contourArea(q) < 1.35*w*h):
        return None
    return q


def detect_face(img, bbox):
    """Find an edge-supported quadrilateral. Never substitute the detector box."""
    x, y, w, h = map(int, bbox)
    if min(w, h) < 32:
        return None, "FACE_SMALL"
    pad = max(6, round(.12 * max(w, h)))
    x0, y0 = max(0, x-pad), max(0, y-pad)
    roi = img[y0:y+h+pad, x0:x+w+pad]
    full = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    scale = min(1., 480/max(full.shape))
    gray = cv2.resize(full, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else full
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blurred, 30, 95)
    support = cv2.dilate(edges, np.ones((5, 5), np.uint8))
    closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    _, binary = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    options = []
    frac = np.linspace(.08, .92, 24)[None, :, None]
    for mask in (edges, closed, binary):
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour) / (scale*scale*w*h)
            if not .22 <= area <= 1.35:
                continue
            hull = cv2.convexHull(contour)
            poly = cv2.approxPolyDP(hull, .022*cv2.arcLength(hull, True), True)
            if len(poly) != 4 or not cv2.isContourConvex(poly):
                continue
            q = order_quad(poly)
            if np.min(q) < 3 or np.min(gray.shape[::-1]-q) < 4:
                continue
            delta = np.roll(q, -1, axis=0)-q
            lengths = np.linalg.norm(delta, axis=1)
            if lengths.min() < 16:
                continue
            unit = delta/lengths[:, None]
            if np.max(np.abs((unit*np.roll(unit, 1, axis=0)).sum(axis=1))) > .87:
                continue
            samples = np.rint(q[:, None, :] + frac*delta[:, None, :]).astype(int)
            coverage = (support[samples[:, :, 1], samples[:, :, 0]] > 0).mean(axis=1)
            if coverage.min() < .60:
                continue
            centre = (q.mean(axis=0)/scale + [x0-x, y0-y])/[w, h]
            if np.max(np.abs(centre-.5)) > .4:
                continue
            score = min(area, 1/area) + .25*coverage.mean() - .25*np.linalg.norm(centre-.5)
            options.append((score, q/scale))
    options.sort(key=lambda item: item[0], reverse=True)
    if options:
        score, q = options[0]
        for other_score, other in options[1:]:
            if score-other_score < .1 and np.linalg.norm(q.mean(0)-other.mean(0)) > .2*min(w,h):
                return None, "MULTIPLE_FACES"
    # A rectangular printed band can have a much cleaner contour than the carton.
    if not options or cv2.contourArea(q) < .50*w*h:
        quad = _broken_contour_quad(blurred, np.array([x-x0, y-y0, w, h])*scale)
        if quad is None:
            return None, "NO_QUAD"
        return quad/scale + np.array([x0, y0], np.float32), None
    refined = q.copy()
    cv2.cornerSubPix(full, refined, (4, 4), (-1, -1),
                     (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, .03))
    if cv2.isContourConvex(refined) and np.max(np.linalg.norm(refined-q, axis=1)) <= 5:
        q = refined
    return q + np.array([x0, y0], np.float32), None


def _front_below_lid(img, bbox, camera, aspect):
    """Test the lower face when the detector also enclosed the top of a carton."""
    x, y, w, h = bbox
    if min(w, h) < 64:
        return None
    x0, y0 = max(0, x-w//8), max(0, y-h//8)
    roi = img[y0:y+h+h//8, x0:x+w+w//8]
    gray = cv2.GaussianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), (3,3), 0)
    x, y = x-x0, y-y0
    # Look for an actual seam below the outer edge. A shrinking lower edge
    # and a downward view must independently support the raised-camera case.
    for inset, margin in ((.19,.065), (.24,.12)):
        q = _broken_contour_quad(gray, (x+margin*w, y+inset*h, w*(1-2*margin), h*(1-inset)))
        if q is None or not .08*h < q[:2,1].mean()-y < .34*h:
            continue
        if np.linalg.norm(q[3]-q[2]) > .94*np.linalg.norm(q[1]-q[0]):
            continue
        upper = _border_line(gray, x, w, y, .52*h)
        if upper is None or (q[:2,1].mean()-(upper[0]*(x+w/2)+upper[1])) < .055*h:
            continue
        q += np.float32([x0,y0])
        pose = solve_face(q, camera, aspect)
        if pose["pose_valid"] and pose["pitch_deg"] > 12:
            return dict(pose, face_corners_px=q.astype(float).round(2).tolist())
    return None


def front_ratio(corners, camera):
    """Only learn dimensions from a nearly fronto-parallel, undistorted view."""
    pts = cv2.undistortPoints(corners.reshape(4, 1, 2), camera.matrix,
                              camera.distortion).reshape(4, 2)
    sides = np.roll(pts, -1, axis=0)-pts
    lengths = np.linalg.norm(sides, axis=1)
    if lengths.min() < 1e-6:
        return None
    unit = sides/lengths[:, None]
    if (np.max(np.abs(lengths[:2]/lengths[2:]-1)) > .10
            or np.max(np.abs((unit*np.roll(unit, 1, axis=0)).sum(axis=1))) > .09):
        return None
    # In normalized camera space the two homography columns are proportional
    # to the physical width and height times orthogonal unit directions.
    H = cv2.getPerspectiveTransform(np.float32([[0,0],[1,0],[1,1],[0,1]]), pts.astype(np.float32))
    axes = H[:, :2]
    scales = np.linalg.norm(axes, axis=0)
    if scales.min() < 1e-6:
        return None
    x_axis, y_axis = (axes/scales).T
    if abs(x_axis @ y_axis) > .04 or min(x_axis[0], y_axis[1]) <= 0:
        return None
    if np.cross(x_axis, y_axis)[2] < math.cos(math.radians(10)):
        return None
    return float(scales[0]/scales[1])


def solve_face(corners, camera, aspect):
    """Image axes x right, y down, z forward. R = Rz(roll) Ry(yaw) Rx(pitch)."""
    a = aspect/2
    obj = np.array([[-a, -.5, 0], [a, -.5, 0], [a, .5, 0], [-a, .5, 0]], np.float64)
    pixels = np.ascontiguousarray(corners, dtype=np.float64).reshape(4, 2)
    k, dist = camera.matrix, camera.distortion
    _, rotations, translations, *_ = cv2.solvePnPGeneric(
        obj, pixels, k, dist, flags=cv2.SOLVEPNP_IPPE)
    candidates = []
    for rv, tv in zip(rotations, translations):
        if not np.isfinite(rv).all() or not np.isfinite(tv).all():
            continue
        # Refine both hypotheses, especially near the fronto-parallel degeneracy.
        rv, tv = cv2.solvePnPRefineLM(obj, pixels, k, dist, rv.copy(), tv.copy())
        if not np.isfinite(rv).all() or not np.isfinite(tv).all():
            continue
        r = cv2.Rodrigues(rv)[0]
        if np.min((obj @ r.T + tv.reshape(3))[:, 2]) <= 0 or r[2, 2] < .20:
            continue
        projected = cv2.projectPoints(obj, rv, tv, k, dist)[0].reshape(4, 2)
        rms = float(np.sqrt(np.mean(np.sum((projected-pixels)**2, axis=1))))
        if math.isfinite(rms):
            candidates.append((rms, r))
    if not candidates:
        return empty_pose("NO_SOLUTION")
    candidates.sort(key=lambda item: item[0])
    error, r = candidates[0]
    if error > min(2.5, .025*np.min(np.linalg.norm(np.roll(pixels,-1,axis=0)-pixels, axis=1))):
        return dict(empty_pose("REPROJECTION_ERROR"), reprojection_error_px=round(error, 3))
    # Reject similar reprojections that imply substantially different normals.
    if len(candidates) > 1:
        second, alt = candidates[1]
        if second-error < .4 and float(r[:, 2] @ alt[:, 2]) < math.cos(math.radians(7)):
            return empty_pose("AMBIGUOUS_POSE")
    roll = math.atan2(r[1, 0], r[0, 0])
    pitch = math.atan2(r[2, 1], r[2, 2])
    yaw = math.atan2(-r[2, 0], math.hypot(r[0, 0], r[1, 0]))
    return dict(pose_valid=True, pose_reason=None, reprojection_error_px=round(error, 3),
                roll_deg=round(math.degrees(roll), 2), pitch_deg=round(math.degrees(pitch), 2),
                yaw_deg=round(math.degrees(yaw), 2), normal_cam=(-r[:, 2]).round(6).tolist())


class FacePose:
    def __init__(self, camera=None, aspect=None, learn=False):
        self.camera = camera
        self.fixed = aspect
        self.learn = learn
        self.reset(None)

    def reset(self, session):
        self.session = session
        self.aspect = self.fixed
        self.samples = []

    def measure(self, img, d, session, trusted):
        if self.session != session:
            self.reset(session)
        result = dict(face_corners_px=None, face_aspect=self.aspect,
                      **empty_pose("TARGET_LOST"))
        if not d["visible"] or d["clipped"]:
            self.samples.clear()
            if d["visible"]:
                result["pose_reason"] = "CLIPPED"
            return result
        try:
            corners, reason = detect_face(img, d["bbox"])
            cam = self.camera
            can_check_lid = (trusted and self.aspect is not None and cam is not None
                             and (d["width"], d["height"]) == cam.size
                             and d["rotation"] == cam.rotation)
            if corners is None:
                if reason == "NO_QUAD" and can_check_lid:
                    alternative = _front_below_lid(img, d["bbox"], cam, self.aspect)
                    if alternative:
                        result.update(alternative)
                        return result
                self.samples.clear()
                result["pose_reason"] = reason
                return result
            result["face_corners_px"] = corners.astype(float).round(2).tolist()
            if cam is None:
                reason = "NO_CALIBRATION"
            elif (d["width"], d["height"]) != cam.size or d["rotation"] != cam.rotation:
                reason = "CALIBRATION_MISMATCH"
            elif not trusted:
                reason = "UNTRUSTED_TARGET"
            elif self.aspect is None and not self.learn:
                reason = "NO_ASPECT"
            if reason:
                self.samples.clear()
                result["pose_reason"] = reason
                return result
            if self.aspect is None:
                ratio = front_ratio(corners, cam)
                if ratio is None:
                    self.samples.clear()
                else:
                    self.samples = (self.samples + [ratio])[-5:]
                if len(self.samples) < 5 or max(self.samples)/min(self.samples) > 1.03:
                    result["pose_reason"] = "WAIT_FRONT"
                    return result
                self.aspect = float(np.median(self.samples))
                result["face_aspect"] = self.aspect
            result.update(solve_face(corners, cam, self.aspect))
            if result["pose_reason"] == "REPROJECTION_ERROR" and can_check_lid:
                alternative = _front_below_lid(img, d["bbox"], cam, self.aspect)
                if alternative:
                    result.update(alternative)
        except cv2.error:
            # Keep the tracker available even if the pose backend rejects this frame.
            self.samples.clear()
            result.update(empty_pose("POSE_BACKEND_ERROR"))
        return result


def estimate_tilt(img, box):
    """Clockwise deviation from the nearest image axis, modulo 90 degrees."""
    x,y,w,h=box
    if min(w,h)<32:
        return None
    pad=min(w,h)//16
    roi=img[max(0,y-pad):y+h+pad,max(0,x-pad):x+w+pad]
    gray=cv2.cvtColor(roi,cv2.COLOR_BGR2GRAY)
    if max(gray.shape)>360:
        scale=360/max(gray.shape)
        gray=cv2.resize(gray,None,fx=scale,fy=scale)
    lines=cv2.createLineSegmentDetector().detect(gray)[0]
    if lines is None:
        return None
    lines=lines.reshape(-1,4)
    dx,dy=(lines[:,2:]-lines[:,:2]).T
    length=np.hypot(dx,dy)
    keep=length>max(14,.22*min(gray.shape))
    if keep.sum()<3:
        return None
    angles=np.degrees(np.arctan2(dy[keep],dx[keep]))
    weights=length[keep]
    # Perpendicular carton edges vote for the same orientation.
    mean=np.sum(weights*np.exp(4j*np.radians(angles)))
    centre=np.degrees(np.angle(mean))/4
    residual=(angles-centre+45)%90-45
    good=np.abs(residual)<6
    if good.sum()<3 or weights[good].sum()<.55*weights.sum():
        return None
    angle=centre+np.average(residual[good],weights=weights[good])
    return round(float((angle+45)%90-45),1)


def draw_face(img, d):
    if d["face_corners_px"] is None:
        return
    pts = np.rint(d["face_corners_px"]).astype(np.int32)
    cv2.polylines(img, [pts], True, (255, 130, 25), 2, cv2.LINE_AA)
    for i, point in enumerate(pts):
        cv2.circle(img, tuple(point), 4, (0, 220, 255), -1)
        cv2.putText(img, "ABCD"[i], tuple(point+[5, -5]), cv2.FONT_HERSHEY_SIMPLEX,
                    .47, (0, 220, 255), 1, cv2.LINE_AA)
    label = ("R {roll_deg:+.1f}  P {pitch_deg:+.1f}  Y {yaw_deg:+.1f}".format(**d)
             if d["pose_valid"] else "Pose: "+d["pose_reason"])
    for color, weight in [((0, 0, 0), 3), ((255, 255, 255), 1)]:
        cv2.putText(img, label, (8, img.shape[0]-12), cv2.FONT_HERSHEY_SIMPLEX,
                    .56, color, weight, cv2.LINE_AA)
