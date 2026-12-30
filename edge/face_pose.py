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


def _clamp_quad(pts, w, h):
    q = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    q[:, 0] = np.clip(q[:, 0], 0, max(1, w - 1))
    q[:, 1] = np.clip(q[:, 1], 0, max(1, h - 1))
    return q


def _profile_outer_y(edges_roi, x_col, y_lo, y_hi):
    """在指定列附近估计长方体上下外轮廓 y 坐标，用于还原多面透视倾角。"""
    rh, rw = edges_roi.shape[:2]
    c0 = max(0, int(x_col) - 4)
    c1 = min(rw, int(x_col) + 5)
    r0 = max(0, int(y_lo))
    r1 = min(rh, int(y_hi))
    if c1 <= c0 or r1 <= r0:
        return float(y_lo), float(y_hi)
    ys = np.nonzero(edges_roi[r0:r1, c0:c1].max(axis=1))[0]
    if ys.size >= 2:
        return float(r0 + ys[0]), float(r0 + ys[-1])
    return float(y_lo), float(y_hi)


def _quad_centroid(q):
    """计算四边形精确几何面积质心（退化时回退四顶点均值）。"""
    pts = np.asarray(q, dtype=np.float64).reshape(-1, 2)
    n = len(pts)
    if n < 3:
        return float(pts[:, 0].mean()), float(pts[:, 1].mean())
    x = pts[:, 0]
    y = pts[:, 1]
    x_next = np.roll(x, -1)
    y_next = np.roll(y, -1)
    cross = x * y_next - x_next * y
    area2 = float(cross.sum())
    if abs(area2) < 1e-4:
        return float(x.mean()), float(y.mean())
    cx = float(((x + x_next) * cross).sum() / (3.0 * area2))
    cy = float(((y + y_next) * cross).sum() / (3.0 * area2))
    return cx, cy


def _build_face_centers_and_transitions(faces, bbox, img_w, img_h, pose_info=None):
    """
    基于检测到的长方体各面，输出：
    1) face_centers: 正面(front)、侧面(side)、顶面(top) 三个面的几何中心追踪点（未直接露出时给出边界参考点并标记 observed=False）；
    2) face_transitions: 面中心之间的有向移动趋势参考向量（正面→侧面、正面→顶面、侧面→顶面），
       包含像素位移 delta_px、归一化位移 delta_norm、方向角、以及机械臂换面参考建议。
    """
    W = float(max(1, img_w))
    H = float(max(1, img_h))
    bx, by, bw, bh = [float(v) for v in bbox]

    centers = {}
    for f in faces:
        nm = f.get("name", "")
        role = "side" if nm in ("left", "right", "side") else nm
        if role not in ("front", "top", "side"):
            continue
        # 若同时出现左右两侧面，保留面积更大的那个作为主侧面追踪点
        if role in centers and f.get("area_pct", 0.0) <= centers[role].get("area_pct", 0.0):
            continue
        cx, cy = float(f["center_px"][0]), float(f["center_px"][1])
        centers[role] = {
            "role": role,
            "name": nm,
            "label_cn": f.get("label_cn", role),
            "center_px": [round(cx, 1), round(cy, 1)],
            "center_norm": [round(cx / W, 4), round(cy / H, 4)],
            "dx": round(cx / W - 0.5, 4),
            "dy": round(cy / H - 0.5, 4),
            "area_pct": float(f.get("area_pct", 0.0)),
            "confidence": float(f.get("confidence", 0.0)),
            "observed": True,
        }

    # 为尚未直接露出的面补充透视边界参考追踪点（observed=False, estimated=True），保证三面参考始终完整
    if "front" not in centers:
        fcx, fcy = bx + bw * 0.5, by + bh * 0.56
        centers["front"] = {
            "role": "front", "name": "front", "label_cn": "正面(参考)",
            "center_px": [round(fcx, 1), round(fcy, 1)],
            "center_norm": [round(fcx / W, 4), round(fcy / H, 4)],
            "dx": round(fcx / W - 0.5, 4), "dy": round(fcy / H - 0.5, 4),
            "area_pct": 0.0, "confidence": 0.0, "observed": False, "estimated": True,
        }

    f_cx, f_cy = centers["front"]["center_px"]
    if "top" not in centers:
        tcx = bx + bw * 0.5
        tcy = max(1.0, by + bh * 0.09)
        centers["top"] = {
            "role": "top", "name": "top", "label_cn": "顶面(参考)",
            "center_px": [round(tcx, 1), round(tcy, 1)],
            "center_norm": [round(tcx / W, 4), round(tcy / H, 4)],
            "dx": round(tcx / W - 0.5, 4), "dy": round(tcy / H - 0.5, 4),
            "area_pct": 0.0, "confidence": 0.0, "observed": False, "estimated": True,
        }

    if "side" not in centers:
        # 结合当前 3D yaw（若有）或默认右侧估算侧面中心参考方向
        yaw_v = None
        if isinstance(pose_info, dict) and isinstance(pose_info.get("yaw_deg"), (int, float)):
            yaw_v = float(pose_info["yaw_deg"])
        side_is_left = (yaw_v is not None and yaw_v > 5.0)
        scx = max(1.0, bx + bw * (0.08 if side_is_left else 0.92))
        scy = f_cy
        centers["side"] = {
            "role": "side",
            "name": "left" if side_is_left else "right",
            "label_cn": "左侧面(参考)" if side_is_left else "右侧面(参考)",
            "center_px": [round(scx, 1), round(scy, 1)],
            "center_norm": [round(scx / W, 4), round(scy / H, 4)],
            "dx": round(scx / W - 0.5, 4), "dy": round(scy / H - 0.5, 4),
            "area_pct": 0.0, "confidence": 0.0, "observed": False, "estimated": True,
        }

    # 构建三面中心之间的有向移动趋势参考向量
    def _mk_trans(src_r, dst_r):
        s = centers[src_r]
        d = centers[dst_r]
        x1, y1 = float(s["center_px"][0]), float(s["center_px"][1])
        x2, y2 = float(d["center_px"][0]), float(d["center_px"][1])
        vx, vy = x2 - x1, y2 - y1
        dist = math.hypot(vx, vy)
        ang = math.degrees(math.atan2(vy, vx))
        obs_both = bool(s.get("observed") and d.get("observed"))
        h_dir = "右" if vx > 2.0 else ("左" if vx < -2.0 else "平")
        v_dir = "下" if vy > 2.0 else ("上" if vy < -2.0 else "平")
        if src_r == "front" and dst_r == "side":
            arm_hint = "底座右绕+微调俯仰" if vx >= 0 else "底座左绕+微调俯仰"
        elif dst_r == "top":
            arm_hint = "大臂上抬+腕部下压俯拍顶面"
        else:
            arm_hint = f"沿{h_dir}{v_dir}方向平滑过渡"
        lbl_map = {"front": "正面", "side": "侧面", "top": "顶面"}
        pair_cn = f"{lbl_map[src_r]}→{lbl_map[dst_r]}"
        tag = "" if obs_both else "(参考)"
        trend_txt = f"{pair_cn}{tag}: Δx={vx:+.0f}px Δy={vy:+.0f}px · {arm_hint}"
        return {
            "from_role": src_r,
            "to_role": dst_r,
            "from_label": s["label_cn"],
            "to_label": d["label_cn"],
            "pair_label": pair_cn,
            "from_px": [round(x1, 1), round(y1, 1)],
            "to_px": [round(x2, 1), round(y2, 1)],
            "delta_px": [round(vx, 1), round(vy, 1)],
            "delta_norm": [round(vx / W, 4), round(vy / H, 4)],
            "dist_px": round(dist, 1),
            "angle_deg": round(ang, 1),
            "observed_both": obs_both,
            "predicted": not obs_both,
            "arm_hint": arm_hint,
            "trend_text": trend_txt,
        }

    transitions = [
        _mk_trans("front", "side"),
        _mk_trans("front", "top"),
        _mk_trans("side", "top"),
    ]
    obs_trans = [t for t in transitions if t["observed_both"]]
    ref_list = obs_trans if obs_trans else transitions[:2]
    trans_summary = " | ".join(t["trend_text"] for t in ref_list)
    return centers, transitions, trans_summary


def detect_cuboid_faces(img, bbox, main_corners=None, pose_info=None, primary_only=False):
    """
    长方体三面精准识别（正面 + 侧面 + 顶面），并为每个面输出几何中心追踪点及面间移动趋势：
    1) 通过 Lab 亮度/色差阶跃 + 水平折痕棱线 + 主平面四边形上沿留空，分割「顶面 (top)」透视梯形；
    2) 通过竖直折痕棱线 + 左右受光/色差阶跃，分割「正面 (front)」与「左/右侧面 (left/right)」；
    3) 对所有检出的面计算精确多边形面积质心 center_px，作为各面独立追踪识别点。
    """
    H_img, W_img = img.shape[:2]
    x, y, w, h = [int(round(v)) for v in bbox]
    x = max(0, min(W_img - 2, x))
    y = max(0, min(H_img - 2, y))
    w = max(2, min(W_img - x, w))
    h = max(2, min(H_img - y, h))
    if min(w, h) < 12:
        return [], ""

    # 针对 240x320 低分辨率画面中的小长方体（如 33x21 px），自动放大到 >= 60px 再提取折痕，最后映射回原坐标
    roi_raw = img[y:y + h, x:x + w]
    up = 1.0
    if min(w, h) < 52:
        up = min(4.0, 64.0 / float(max(1, min(w, h))))
        rw_s, rh_s = max(16, int(round(w * up))), max(16, int(round(h * up)))
        roi = cv2.resize(roi_raw, (rw_s, rh_s), interpolation=cv2.INTER_CUBIC)
    else:
        rw_s, rh_s = w, h
        roi = roi_raw
    w_ori, h_ori = w, h
    w, h = rw_s, rh_s
    gray = cv2.GaussianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), (3, 3), 0)
    lab = cv2.GaussianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2LAB), (3, 3), 0).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    lab_gx = np.sqrt(
        cv2.Sobel(lab[:, :, 0], cv2.CV_32F, 1, 0, ksize=3) ** 2
        + cv2.Sobel(lab[:, :, 1], cv2.CV_32F, 1, 0, ksize=3) ** 2
        + cv2.Sobel(lab[:, :, 2], cv2.CV_32F, 1, 0, ksize=3) ** 2
    )
    lab_gy = np.sqrt(
        cv2.Sobel(lab[:, :, 0], cv2.CV_32F, 0, 1, ksize=3) ** 2
        + cv2.Sobel(lab[:, :, 1], cv2.CV_32F, 0, 1, ksize=3) ** 2
        + cv2.Sobel(lab[:, :, 2], cv2.CV_32F, 0, 1, ksize=3) ** 2
    )
    horiz_edge = ((gy > 15.0) | (lab_gy > 19.0)) & (lab_gy >= 1.08 * lab_gx)
    vert_edge = ((gx > 17.0) | (lab_gx > 21.0)) & (lab_gx >= 1.12 * lab_gy)
    edges_all = cv2.Canny(gray, 24, 80)

    # 1) 水平折痕（区分「顶面」与「正面/侧面」）
    y_top = 0
    top_conf = 0.0
    c_l, c_r = max(2, int(0.12 * w)), min(w - 2, int(0.88 * w))

    if main_corners is not None:
        mc = (np.asarray(main_corners, dtype=np.float32).reshape(4, 2) - np.float32([x, y])) * up
        mc_top_y = float(np.mean(mc[:2, 1]))
        if 0.09 * h <= mc_top_y <= 0.50 * h:
            r_idx = int(round(mc_top_y))
            band_h = max(4, int(0.13 * h))
            above = lab[max(1, r_idx - band_h):max(2, r_idx - 1), c_l:c_r].mean(axis=(0, 1))
            below = lab[min(h - 2, r_idx + 1):min(h - 1, r_idx + band_h), c_l:c_r].mean(axis=(0, 1))
            step = float(np.linalg.norm(above - below))
            if step >= 5.5:
                y_top = r_idx
                top_conf = round(min(0.94, 0.58 + step / 42.0), 3)

    if y_top == 0 and h >= 28:
        best_sc, best_r = 0.0, 0
        band_h = max(4, int(0.13 * h))
        for r in range(max(4, int(0.09 * h)), min(h - 8, int(0.50 * h))):
            r0, r1 = max(0, r - 2), min(h, r + 3)
            cov = float(horiz_edge[r0:r1, c_l:c_r].max(axis=0).mean())
            if cov < 0.28:
                continue
            above = lab[max(1, r - band_h):max(2, r - 1), c_l:c_r].mean(axis=(0, 1))
            below = lab[min(h - 2, r + 1):min(h - 1, r + band_h), c_l:c_r].mean(axis=(0, 1))
            step = float(np.linalg.norm(above - below))
            l_diff = abs(float(above[0]) - float(below[0]))
            if (cov >= 0.30 and (step >= 7.5 or l_diff >= 6.5)) or (cov >= 0.48 and step >= 5.0):
                sc = cov * 0.62 + min(1.0, max(step, l_diff) / 32.0) * 0.58
                if sc > best_sc:
                    best_sc, best_r = sc, r
        if best_r > 0:
            y_top = best_r
            top_conf = round(min(0.92, 0.42 + 0.45 * best_sc), 3)

    # 2) 竖直折痕（区分「正面」与「左/右侧面」，默认开启以同时识别正面、侧面、顶面三面！）
    x_split = 0
    split_conf = 0.0
    if (not primary_only) and w >= 28 and (h - y_top) >= 16:
        v_y0 = min(h - 6, y_top + max(2, int(0.06 * (h - y_top))))
        v_y1 = max(v_y0 + 4, h - max(2, int(0.06 * (h - y_top))))
        best_sc, best_c = 0.0, 0
        band_w = max(4, int(0.12 * w))
        for c in range(max(6, int(0.14 * w)), min(w - 6, int(0.86 * w))):
            c0, c1 = max(0, c - 2), min(w, c + 3)
            cov = float(vert_edge[v_y0:v_y1, c0:c1].max(axis=1).mean())
            if cov < 0.32:
                continue
            lft = lab[v_y0:v_y1, max(1, c - band_w):max(2, c - 1)].mean(axis=(0, 1))
            rgt = lab[v_y0:v_y1, min(w - 2, c + 1):min(w - 1, c + band_w)].mean(axis=(0, 1))
            step = float(np.linalg.norm(lft - rgt))
            l_diff = abs(float(lft[0]) - float(rgt[0]))
            if (cov >= 0.34 and (step >= 8.5 or l_diff >= 7.0)) or (cov >= 0.50 and step >= 5.5):
                sc = cov * 0.60 + min(1.0, max(step, l_diff) / 32.0) * 0.52
                if sc > best_sc:
                    best_sc, best_c = sc, c
        if best_c > 0:
            x_split = best_c
            split_conf = round(min(0.92, 0.44 + 0.45 * best_sc), 3)

    # 3) 组装三面多边形（正面 + 顶面 + 侧面）并精确计算每个面的几何中心追踪点
    faces = []
    box_area = float(max(1, w * h))
    _, yl_bot = _profile_outer_y(edges_all, max(2, int(0.05 * w)), 0, h)
    _, yr_bot = _profile_outer_y(edges_all, min(w - 3, int(0.95 * w)), 0, h)
    yl_bot = max(float(h) * 0.88, min(float(h), yl_bot))
    yr_bot = max(float(h) * 0.88, min(float(h), yr_bot))

    def _add_face(name, label_cn, pts_local, conf):
        pts_scaled = np.asarray(pts_local, dtype=np.float32)
        q = _clamp_quad(pts_scaled / float(up) + np.float32([x, y]), W_img, H_img)
        area = float(cv2.contourArea(pts_scaled))
        if area < 0.04 * box_area:
            return
        mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(mask, np.rint(pts_scaled).astype(np.int32), 255)
        ys_m, xs_m = np.nonzero(mask)
        bright = float(gray[ys_m, xs_m].mean()) if ys_m.size > 0 else 128.0
        cx, cy = _quad_centroid(q)
        role = "side" if name in ("left", "right", "side") else name
        faces.append({
            "name": name,
            "role": role,
            "label_cn": label_cn,
            "corners_px": q.round(1).tolist(),
            "center_px": [round(cx, 1), round(cy, 1)],
            "center_norm": [round(cx / float(max(1, W_img)), 4), round(cy / float(max(1, H_img)), 4)],
            "dx": round(cx / float(max(1, W_img)) - 0.5, 4),
            "dy": round(cy / float(max(1, H_img)) - 0.5, 4),
            "area_pct": round(min(100.0, area / box_area * 100.0), 1),
            "brightness": round(bright, 1),
            "confidence": round(float(conf), 3),
        })

    if y_top > 0:
        top_row_edges = np.nonzero(edges_all[:max(3, int(y_top * 0.45)), :].max(axis=0))[0]
        if top_row_edges.size >= 4:
            tx_l = max(0.0, min(0.18 * w, float(top_row_edges[0])))
            tx_r = min(float(w), max(0.82 * w, float(top_row_edges[-1])))
        else:
            inset = min(0.10 * w, 0.25 * y_top)
            tx_l, tx_r = inset, float(w) - inset
        top_quad = [[tx_l, 0.0], [tx_r, 0.0], [float(w), float(y_top)], [0.0, float(y_top)]]
        _add_face("top", "顶面", top_quad, top_conf)

    if x_split > 0:
        left_quad = [[0.0, float(y_top)], [float(x_split), float(y_top)], [float(x_split), float(h)], [0.0, float(yl_bot)]]
        right_quad = [[float(x_split), float(y_top)], [float(w), float(y_top)], [float(w), float(yr_bot)], [float(x_split), float(h)]]
        if (w - x_split) >= x_split:
            _add_face("front", "正面", right_quad, max(0.76, split_conf))
            _add_face("left", "左侧面", left_quad, split_conf)
        else:
            _add_face("front", "正面", left_quad, max(0.76, split_conf))
            _add_face("right", "右侧面", right_quad, split_conf)
    else:
        used_main = False
        if main_corners is not None:
            mc = (np.asarray(main_corners, dtype=np.float32).reshape(4, 2) - np.float32([x, y])) * float(up)
            if cv2.contourArea(mc) >= 0.40 * w * (h - y_top):
                _add_face("front", "正面", mc, 0.88)
                used_main = True
        if not used_main:
            fquad = [[0.0, float(y_top)], [float(w), float(y_top)], [float(w), float(yr_bot)], [0.0, float(yl_bot)]]
            _add_face("front", "正面", fquad, 0.82)

    order_map = {"front": 0, "top": 1, "left": 2, "right": 3, "bottom": 4}
    faces.sort(key=lambda f: order_map.get(f["name"], 9))
    summary = " + ".join(f["label_cn"] for f in faces) + f" (共{len(faces)}面)" if faces else ""
    return faces, summary


def analyze_cuboid_geometry(img, bbox, main_corners=None, pose_info=None, primary_only=False):
    """一次性返回长方体各面多边形、三面几何中心追踪点及面间中心移动趋势向量。"""
    faces, summary = detect_cuboid_faces(
        img, bbox, main_corners=main_corners, pose_info=pose_info, primary_only=primary_only
    )
    H_img, W_img = img.shape[:2]
    if not faces:
        return {
            "cuboid_faces": [],
            "cuboid_face_count": 0,
            "cuboid_face_summary": "",
            "face_centers": {},
            "face_transitions": [],
            "face_transition_summary": "",
        }
    centers, transitions, trans_summary = _build_face_centers_and_transitions(
        faces, bbox, W_img, H_img, pose_info=pose_info
    )
    return {
        "cuboid_faces": faces,
        "cuboid_face_count": len(faces),
        "cuboid_face_summary": summary,
        "face_centers": centers,
        "face_transitions": transitions,
        "face_transition_summary": trans_summary,
    }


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
                      cuboid_faces=[], cuboid_face_count=0, cuboid_face_summary="",
                      face_centers={}, face_transitions=[], face_transition_summary="",
                      **empty_pose("TARGET_LOST"))
        if not d["visible"]:
            self.samples.clear()
            return result
        if d["clipped"]:
            self.samples.clear()
            result["pose_reason"] = "CLIPPED"
            try:
                result.update(analyze_cuboid_geometry(img, d["bbox"], primary_only=False))
            except cv2.error:
                pass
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
                else:
                    self.samples.clear()
                    result["pose_reason"] = reason
            else:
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
                else:
                    if self.aspect is None:
                        ratio = front_ratio(corners, cam)
                        if ratio is None:
                            self.samples.clear()
                        else:
                            self.samples = (self.samples + [ratio])[-5:]
                        if len(self.samples) < 5 or max(self.samples)/min(self.samples) > 1.03:
                            result["pose_reason"] = "WAIT_FRONT"
                        else:
                            self.aspect = float(np.median(self.samples))
                            result["face_aspect"] = self.aspect
                    if self.aspect is not None:
                        result.update(solve_face(corners, cam, self.aspect))
                        if result["pose_reason"] == "REPROJECTION_ERROR" and can_check_lid:
                            alternative = _front_below_lid(img, d["bbox"], cam, self.aspect)
                            if alternative:
                                result.update(alternative)

            # 无论是否完成单目内参 PnP 标定，始终解析并输出长方体正面+侧面+顶面、几何中心追踪点与换面趋势！
            result.update(analyze_cuboid_geometry(
                img, d["bbox"], main_corners=result.get("face_corners_px"),
                pose_info=result, primary_only=False
            ))
        except cv2.error:
            # Keep the tracker available even if the pose backend rejects this frame.
            self.samples.clear()
            result.update(empty_pose("POSE_BACKEND_ERROR"))
        return result


_FACE_BGR = {
    "front": (248, 189, 56),   # 青蓝（正面）
    "top": (21, 204, 250),     # 金黄（顶面）
    "bottom": (60, 146, 251),  # 橙色
    "left": (60, 146, 251),    # 亮橙（左侧面）
    "right": (60, 146, 251),   # 亮橙（右侧面）
    "side": (60, 146, 251),    # 亮橙（侧面）
}
_FACE_SHORT = {"front": "F", "top": "T", "bottom": "B", "left": "S-L", "right": "S-R", "side": "S"}


def draw_face(img, d):
    faces = d.get("cuboid_faces") or d.get("roi_cuboid_faces") or []
    centers = d.get("face_centers") or d.get("roi_face_centers") or {}
    transitions = d.get("face_transitions") or d.get("roi_face_transitions") or []

    if faces:
        overlay = img.copy()
        for f in faces:
            pts = np.rint(f["corners_px"]).astype(np.int32)
            col = _FACE_BGR.get(f["name"], (255, 180, 50))
            cv2.fillPoly(overlay, [pts], col)
        cv2.addWeighted(overlay, 0.20, img, 0.80, 0, img)
        for f in faces:
            pts = np.rint(f["corners_px"]).astype(np.int32)
            col = _FACE_BGR.get(f["name"], (255, 180, 50))
            cv2.polylines(img, [pts], True, col, 2, cv2.LINE_AA)

    # 绘制正面、侧面、顶面各自几何中心追踪点（十字准星 + 实心追踪点）
    for role in ("front", "side", "top"):
        c = centers.get(role)
        if not isinstance(c, dict) or not c.get("center_px"):
            continue
        cx, cy = int(round(c["center_px"][0])), int(round(c["center_px"][1]))
        col = _FACE_BGR.get(c.get("name", role), _FACE_BGR.get(role, (255, 220, 80)))
        obs = bool(c.get("observed", True))
        if obs:
            cv2.circle(img, (cx, cy), 6, (0, 0, 0), 2, cv2.LINE_AA)
            cv2.circle(img, (cx, cy), 4, col, -1, cv2.LINE_AA)
            cv2.drawMarker(img, (cx, cy), (255, 255, 255), cv2.MARKER_CROSS, 11, 1, cv2.LINE_AA)
        else:
            cv2.circle(img, (cx, cy), 4, col, 1, cv2.LINE_AA)
        tag = _FACE_SHORT.get(c.get("name", role), role[:1].upper()) + ("" if obs else "*")
        cv2.putText(img, tag, (max(2, cx + 6), max(11, cy - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (0, 0, 0), 2, cv2.LINE_AA)
        cv2.putText(img, tag, (max(2, cx + 6), max(11, cy - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.40, col, 1, cv2.LINE_AA)

    # 绘制面中心之间的移动趋势箭头（正面→侧面、正面→顶面、侧面→顶面）
    for tr in transitions:
        fp = tr.get("from_px")
        tp = tr.get("to_px")
        if not (fp and tp) or float(tr.get("dist_px", 0.0)) < 6.0:
            continue
        p1 = (int(round(fp[0])), int(round(fp[1])))
        p2 = (int(round(tp[0])), int(round(tp[1])))
        obs_both = bool(tr.get("observed_both"))
        acol = (0, 235, 255) if tr.get("to_role") == "top" else (80, 180, 255)
        if obs_both:
            cv2.arrowedLine(img, p1, p2, (0, 0, 0), 3, cv2.LINE_AA, tipLength=0.22)
            cv2.arrowedLine(img, p1, p2, acol, 2, cv2.LINE_AA, tipLength=0.22)
        elif tr.get("from_role") == "front":
            # 虚线参考方向（从正面中心指向尚未完全露出的侧面/顶面方向）
            cv2.arrowedLine(img, p1, p2, acol, 1, cv2.LINE_AA, tipLength=0.20)

    if not faces and d.get("face_corners_px") is not None:
        pts = np.rint(d["face_corners_px"]).astype(np.int32)
        cv2.polylines(img, [pts], True, (255, 130, 25), 2, cv2.LINE_AA)
        for i, point in enumerate(pts):
            cv2.circle(img, tuple(point), 4, (0, 220, 255), -1)
            cv2.putText(img, "ABCD"[i], tuple(point+[5, -5]), cv2.FONT_HERSHEY_SIMPLEX,
                        .47, (0, 220, 255), 1, cv2.LINE_AA)

    if d.get("pose_valid"):
        label = "R {roll_deg:+.1f}  P {pitch_deg:+.1f}  Y {yaw_deg:+.1f}".format(**d)
    elif faces:
        label = "Faces(%d): %s" % (len(faces), "+".join(_FACE_SHORT.get(f["name"], f["name"]) for f in faces))
    elif d.get("face_corners_px") is not None:
        label = "Pose: " + str(d.get("pose_reason"))
    else:
        return
    for color, weight in [((0, 0, 0), 3), ((255, 255, 255), 1)]:
        cv2.putText(img, label, (8, img.shape[0]-12), cv2.FONT_HERSHEY_SIMPLEX,
                    .52, color, weight, cv2.LINE_AA)
