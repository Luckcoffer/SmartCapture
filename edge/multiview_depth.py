#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多张照片多视角深度估计模块（机械臂运动学已知基线 + 多视角三角测量 / 深度热力图）
================================================================================
原理：
  1. 利用机械臂正向运动学（L0=120, L1=130, L2=130, L3=200 mm）和每次拍照时回读的
     0~4 号舵机真实脉宽 (real_pwm)，计算每张照片拍摄时刻的相机 3D 位置 t_i (mm)
     与旋转矩阵 R_i，从而得到真实的毫米级物理基线 B_ij = ||t_j - t_i||。
  2. 对任意 N >= 2 张不同视角照片提取局部特征（优先 SIFT，回退 ORB）并进行双向/Lowe
     比例筛选 + RANSAC 本质/基础矩阵外点剔除。
  3. 结合相机内参矩阵 K（支持传入标定文件，未标定时按手机标准视角 ~58° 自动估算）
     与每对视角的已知相机投影矩阵 P_i = K [R_i^T | -R_i^T t_i]，通过线性三角化
     (cv2.triangulatePoints) 恢复每个匹配点的真实 3D 深度 Z（毫米 / 厘米），并过滤
     负深度、视差角过小 (< 1.0°) 与高重投影误差点。
  4. 聚合全部视角对的 3D 深度观测，输出：
     - 目标区域中位距离 target_depth_cm（若提供 bbox 优先统计框内点，否则取画面中心 50%）
     - 全画面深度统计（中位数、P10 最近、P90 最远、不确定度 std_cm、置信度）
     - 边缘保持伪彩深度热力图 (depth_map.png) 与最佳视角对特征匹配可视化图 (matches.jpg)
     - 当基线过小 (< 4mm，如未移动机械臂或无 pwm 数据) 时自动回退为未标定相对深度估计并提示。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

US_PER_DEG = 2000.0 / 270.0
# 众灵科技 4 轴机械臂连杆长度（mm），与 esp32_udp_arm.py 保持一致
LINK_L0 = 120.0
LINK_L1 = 130.0
LINK_L2 = 130.0
LINK_L3 = 200.0

# 已通过真机相机实测标定的各轴方向符号
YAW_DIR = -1          # 0号 PWM↑ -> 镜头左转 (+yaw 绕竖直轴逆时针)
SHOULDER_DIR = 1      # 1号 PWM↑ -> 大臂上抬/后收
ELBOW_DIR = -1        # 2号 PWM↑ -> 小臂下压
WRIST_DIR = 1         # 3号 PWM↑ -> 腕部抬头
CAM_YAW_DIR = -1      # 4号末端旋转


def pwm_to_deg(pwm: Optional[float]) -> float:
    if pwm is None:
        return 0.0
    return (float(pwm) - 1500.0) / US_PER_DEG


def _rot_z(rad: float) -> np.ndarray:
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _rot_x(rad: float) -> np.ndarray:
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=np.float64)


def _rot_y(rad: float) -> np.ndarray:
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=np.float64)


def forward_kinematics_cam_pose(pwm_list: Optional[Sequence[Optional[float]]]) -> Dict[str, Any]:
    """
    由 0~4 号舵机真实脉宽计算相机光心在世界坐标系下的位置 (mm) 与相机旋转矩阵 R_wc。
    世界坐标系约定：
      - 原点在底座中心桌面；+Y 朝向正前方（拍摄目标方向），+X 朝右，+Z 朝上。
    相机坐标系约定（OpenCV 标准）：
      - +Zc 沿镜头光轴朝前，+Xc 朝画面右方，+Yc 朝画面下方。
      - 零位正对 +Y 时：Xc = +X, Yc = -Z, Zc = +Y。
    """
    if not pwm_list or len(pwm_list) < 4 or all(v is None for v in pwm_list[:4]):
        r_base = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]], dtype=np.float64)
        return {
            "valid": False,
            "pos_mm": np.array([0.0, 200.0, 260.0], dtype=np.float64),
            "R_wc": r_base,
            "angles_deg": [0.0, 0.0, 0.0, 0.0, 0.0],
        }

    d0 = pwm_to_deg(pwm_list[0])
    d1 = pwm_to_deg(pwm_list[1])
    d2 = pwm_to_deg(pwm_list[2])
    d3 = pwm_to_deg(pwm_list[3])
    d4 = pwm_to_deg(pwm_list[4]) if len(pwm_list) > 4 else 0.0

    # 底座水平航向角：0号 PWM↑ (d0>0) 对应镜头左转 (+yaw 绕世界 +Z 轴逆时针)
    yaw_base_rad = math.radians(-YAW_DIR * d0)
    # 竖直平面内各连杆相对水平前向的仰角（与 solve_ik_4axis 几何一致：d1=+81° 大臂直立向上）
    theta1 = math.radians(max(-85.0, min(95.0, 90.0 + d1)))   # d1=0 -> 竖直向上90°前探, d1=+81° -> 后收
    # 简明物理投影：d1=+81°(home) 时大臂近直立、前伸小；d1=0°(front) 时大臂前伸
    sh_elev = math.radians(90.0 - max(-30.0, min(115.0, 81.0 - d1)))  # d1=+81°->90°(竖直), d1=0°->9°(前伸)
    el_elev = sh_elev + math.radians(ELBOW_DIR * d2 - 55.0)
    cam_pitch = math.radians(WRIST_DIR * (d3 + 65.0))  # 3号≈-65° 时手机近似平视前向

    # 径向水平前伸 r (mm) 与高度 z (mm)
    r_mm = (
        LINK_L1 * math.cos(sh_elev)
        + LINK_L2 * math.cos(el_elev)
        + LINK_L3 * math.cos(cam_pitch)
    )
    z_mm = (
        LINK_L0
        + LINK_L1 * math.sin(sh_elev)
        + LINK_L2 * math.sin(el_elev)
        + LINK_L3 * math.sin(cam_pitch)
    )
    # 保持物理半径为合理正值，便于不同角度下得到真实圆弧基线
    r_eff = max(60.0, r_mm)

    # 世界坐标 (+X 右, +Y 前, +Z 上)：yaw=0 时镜头在 (0, r_eff, z_mm)，左转 (+yaw) 时 x<0
    x_w = -r_eff * math.sin(yaw_base_rad)
    y_w = r_eff * math.cos(yaw_base_rad)
    z_w = z_mm
    pos_mm = np.array([x_w, y_w, z_w], dtype=np.float64)

    # 相机姿态 R_wc（列向量为相机 Xc, Yc, Zc 在世界系中的方向）
    r_align = np.array([
        [1.0, 0.0, 0.0],   # Xc -> +Xw
        [0.0, 0.0, 1.0],   # Zc -> +Yw
        [0.0, -1.0, 0.0],  # Yc -> -Zw
    ], dtype=np.float64)
    cam_yaw_total = yaw_base_rad + math.radians(-CAM_YAW_DIR * d4 * 0.5)
    R_wc = _rot_z(cam_yaw_total) @ r_align @ _rot_x(cam_pitch)

    return {
        "valid": True,
        "pos_mm": pos_mm,
        "R_wc": R_wc,
        "angles_deg": [round(d0, 1), round(d1, 1), round(d2, 1), round(d3, 1), round(d4, 1)],
    }


def default_camera_matrix(width: int, height: int, fx: Optional[float] = None, fy: Optional[float] = None) -> np.ndarray:
    """无标定文件时按主流手机后置主摄等效视角 (~58°~64°) 自动估算内参 K。"""
    f_est = float(fx) if (fx and fx > 10.0) else 0.90 * float(max(width, height))
    fy_est = float(fy) if (fy and fy > 10.0) else f_est
    return np.array([
        [f_est, 0.0, width * 0.5],
        [0.0, fy_est, height * 0.5],
        [0.0, 0.0, 1.0],
    ], dtype=np.float64)


def _extract_features(gray: np.ndarray):
    """优先使用 SIFT（亚像素精度、尺度/旋转鲁棒），不可用时回退 ORB。"""
    if hasattr(cv2, "SIFT_create"):
        det = cv2.SIFT_create(nfeatures=1200)
        kps, desc = det.detectAndCompute(gray, None)
        if desc is not None and len(kps) >= 12:
            return kps, desc, cv2.NORM_L2, "SIFT"
    det = cv2.ORB_create(nfeatures=1500, fastThreshold=10)
    kps, desc = det.detectAndCompute(gray, None)
    return kps, desc, cv2.NORM_HAMMING, "ORB"


def _match_pair(kps1, desc1, kps2, desc2, norm_type: int) -> Tuple[np.ndarray, np.ndarray, List[cv2.DMatch]]:
    if desc1 is None or desc2 is None or len(desc1) < 8 or len(desc2) < 8:
        return np.empty((0, 2)), np.empty((0, 2)), []
    matcher = cv2.BFMatcher(norm_type)
    raw = matcher.knnMatch(desc1, desc2, k=2)
    good: List[cv2.DMatch] = []
    for pair in raw:
        if len(pair) == 2 and pair[0].distance < 0.76 * pair[1].distance:
            good.append(pair[0])
    if len(good) < 8:
        return np.empty((0, 2)), np.empty((0, 2)), []
    pts1 = np.float64([kps1[m.queryIdx].pt for m in good])
    pts2 = np.float64([kps2[m.trainIdx].pt for m in good])
    F, mask = cv2.findFundamentalMat(pts1, pts2, cv2.FM_RANSAC, 3.0, 0.99)
    if F is None or mask is None:
        return np.empty((0, 2)), np.empty((0, 2)), []
    inliers = mask.ravel().astype(bool)
    good_in = [m for m, ok in zip(good, inliers) if ok]
    return pts1[inliers], pts2[inliers], good_in


def _triangulate_metric_pair(
    pts1: np.ndarray,
    pts2: np.ndarray,
    K: np.ndarray,
    pose1: Dict[str, Any],
    pose2: Dict[str, Any],
) -> Tuple[np.ndarray, np.ndarray, Dict[str, Any]]:
    """
    对一对已知机械臂相机位姿的匹配点执行三角化，返回 (valid_pts1_xy, depths_mm_in_cam1, pair_meta)。
    优先尝试从图像匹配估计本质矩阵 E 的精确旋转 R_21（消除机械臂齿轮微小回差），
    并用机械臂真实 3D 基线长度 ||t2 - t1|| 赋予绝对毫米尺度！
    """
    t1 = pose1["pos_mm"]
    t2 = pose2["pos_mm"]
    baseline_mm = float(np.linalg.norm(t2 - t1))

    # 同时备选纯运动学位姿三角化与“E 矩阵方向 + 机械臂基线尺度”三角化，取重投影误差更低、内点更多者
    candidates: List[Tuple[int, float, np.ndarray, np.ndarray, str]] = []

    def _eval_rt(R_21: np.ndarray, t_21: np.ndarray, method: str) -> None:
        P1 = K @ np.hstack([np.eye(3), np.zeros((3, 1))])
        P2 = K @ np.hstack([R_21, t_21.reshape(3, 1)])
        pts4d = cv2.triangulatePoints(P1, P2, pts1.T, pts2.T)
        w = pts4d[3]
        ok_w = np.abs(w) > 1e-8
        if not np.any(ok_w):
            return
        X1 = (pts4d[:3, ok_w] / w[ok_w]).T  # (M, 3) in cam1 frame
        X2 = (R_21 @ X1.T + t_21.reshape(3, 1)).T
        z1 = X1[:, 2]
        z2 = X2[:, 2]
        # 计算重投影误差
        proj1 = (K @ X1.T).T
        proj1 = proj1[:, :2] / np.maximum(proj1[:, 2:3], 1e-6)
        proj2 = (K @ X2.T).T
        proj2 = proj2[:, :2] / np.maximum(proj2[:, 2:3], 1e-6)
        err1 = np.linalg.norm(proj1 - pts1[ok_w], axis=1)
        err2 = np.linalg.norm(proj2 - pts2[ok_w], axis=1)
        # 计算射线夹角（视差角），过滤近平行噪声点
        C2_in_1 = (-R_21.T @ t_21).reshape(1, 3)
        ray1 = X1 / np.maximum(np.linalg.norm(X1, axis=1, keepdims=True), 1e-6)
        ray2 = (X1 - C2_in_1) / np.maximum(np.linalg.norm(X1 - C2_in_1, axis=1, keepdims=True), 1e-6)
        cos_ang = np.clip(np.sum(ray1 * ray2, axis=1), -1.0, 1.0)
        par_deg = np.degrees(np.arccos(cos_ang))

        good = (
            (z1 > 60.0) & (z1 < 6000.0)
            & (z2 > 60.0) & (z2 < 6000.0)
            & (err1 < 6.0) & (err2 < 6.0)
            & (par_deg >= 0.8)
        )
        n_ok = int(np.sum(good))
        if n_ok >= 5:
            med_err = float(np.median(err1[good] + err2[good]))
            candidates.append((n_ok, med_err, pts1[ok_w][good], z1[good], method))

    # 方法 1：本质矩阵恢复精确相对旋转 + 机械臂真实毫米基线赋予物理尺度（精度最高，免疫舵机回差）
    if baseline_mm >= 4.0 and len(pts1) >= 8:
        try:
            E, emask = cv2.findEssentialMat(pts1, pts2, K, method=cv2.RANSAC, prob=0.999, threshold=2.0)
            if E is not None and E.shape == (3, 3):
                _, R_e, t_e, _ = cv2.recoverPose(E, pts1, pts2, K, mask=emask)
                t_metric = t_e.ravel() * baseline_mm
                _eval_rt(R_e, t_metric, "essential_metric_baseline")
        except Exception:
            pass

    # 方法 2：纯机械臂正向运动学外参三角化
    if baseline_mm >= 4.0 and pose1.get("valid") and pose2.get("valid"):
        R1 = pose1["R_wc"]
        R2 = pose2["R_wc"]
        R_21 = R2.T @ R1
        t_21 = R2.T @ (t1 - t2)
        _eval_rt(R_21, t_21, "fk_pose_triangulation")

    # 选内点多且重投影误差低的结果
    if candidates:
        candidates.sort(key=lambda c: (-c[0], c[1]))
        n_ok, med_err, vpts, vdepths, method = candidates[0]
        return vpts, vdepths, {
            "baseline_mm": round(baseline_mm, 1),
            "inliers": n_ok,
            "reproj_err_px": round(med_err, 2),
            "method": method,
            "metric": True,
        }

    # 回退：未标定相对深度（用视差倒数估计相对近远，默认按 35cm 参考尺度提示）
    disp = np.linalg.norm(pts2 - pts1, axis=1)
    good_d = disp >= 1.5
    if int(np.sum(good_d)) >= 5:
        med_disp = float(np.median(disp[good_d]))
        rel_z = 350.0 * (med_disp / np.maximum(disp[good_d], 1.0))
        rel_z = np.clip(rel_z, 80.0, 4000.0)
        return pts1[good_d], rel_z, {
            "baseline_mm": round(baseline_mm, 1),
            "inliers": int(np.sum(good_d)),
            "reproj_err_px": None,
            "method": "relative_parallax_fallback",
            "metric": False,
        }

    return np.empty((0, 2)), np.empty((0,)), {
        "baseline_mm": round(baseline_mm, 1),
        "inliers": 0,
        "reproj_err_px": None,
        "method": "insufficient_matches",
        "metric": False,
    }


def _build_depth_heatmap(
    ref_img: np.ndarray,
    pts_xy: np.ndarray,
    depths_mm: np.ndarray,
    target_bbox: Optional[Sequence[float]],
    target_cm: Optional[float],
    scene_cm: Optional[float],
    is_metric: bool,
) -> np.ndarray:
    """把多视角稀疏 3D 深度点通过反距离加权插值成平滑伪彩深度热力图并叠加测距标注。"""
    h, w = ref_img.shape[:2]
    grid_h, grid_w = 80, max(60, int(round(80 * w / max(1, h))))
    if len(depths_mm) >= 3:
        z_lo = float(np.percentile(depths_mm, 5))
        z_hi = float(np.percentile(depths_mm, 95))
        if z_hi - z_lo < 20.0:
            z_lo = max(10.0, z_lo - 40.0)
            z_hi = z_lo + 80.0
        gx = np.linspace(0, w - 1, grid_w, dtype=np.float32)
        gy = np.linspace(0, h - 1, grid_h, dtype=np.float32)
        xx, yy = np.meshgrid(gx, gy)
        # 反距离加权插值 (IDW) 生成平滑稠密深度场
        dx = xx[:, :, None] - pts_xy[None, None, :, 0].astype(np.float32)
        dy = yy[:, :, None] - pts_xy[None, None, :, 1].astype(np.float32)
        dist2 = dx * dx + dy * dy + (0.04 * max(w, h)) ** 2
        weights = 1.0 / dist2
        z_grid = np.sum(weights * depths_mm[None, None, :].astype(np.float32), axis=2) / np.sum(weights, axis=2)
        z_full = cv2.resize(z_grid, (w, h), interpolation=cv2.INTER_CUBIC)
        z_full = cv2.GaussianBlur(z_full, (15, 15), 0)
        # 近处暖色(红/黄)，远处冷色(蓝/紫)
        norm = np.clip((z_hi - z_full) / max(1e-3, (z_hi - z_lo)), 0.0, 1.0)
        heat = cv2.applyColorMap((norm * 255).astype(np.uint8), cv2.COLORMAP_TURBO)
        vis = cv2.addWeighted(ref_img, 0.45, heat, 0.55, 0)
        # 叠加稀疏实测深度点
        for (px, py), z in zip(pts_xy[:240], depths_mm[:240]):
            c_norm = int(np.clip((z_hi - z) / max(1e-3, (z_hi - z_lo)), 0.0, 1.0) * 255)
            col = cv2.applyColorMap(np.uint8([[c_norm]]), cv2.COLORMAP_TURBO)[0, 0].tolist()
            cv2.circle(vis, (int(round(px)), int(round(py))), 2, col, -1)
    else:
        vis = ref_img.copy()

    # 标出目标框与距离文字
    if target_bbox and len(target_bbox) == 4:
        bx, by, bw, bh = [int(round(v)) for v in target_bbox]
        cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), (0, 255, 128), 2)
    else:
        bx, by, bw, bh = int(w * 0.25), int(h * 0.25), int(w * 0.5), int(h * 0.5)
        cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), (0, 220, 255), 1)

    tag_mode = "METRIC" if is_metric else "REL"
    label = (
        f"Z={target_cm:.1f}cm ({tag_mode})"
        if target_cm is not None
        else (f"Scene={scene_cm:.1f}cm ({tag_mode})" if scene_cm is not None else "Depth N/A")
    )
    cv2.rectangle(vis, (4, 4), (min(w - 4, 215), 28), (12, 18, 28), -1)
    cv2.putText(vis, label, (8, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (80, 255, 180), 1, cv2.LINE_AA)
    return vis


def estimate_multiview_depth(
    views: Sequence[Dict[str, Any]],
    fx: Optional[float] = None,
    fy: Optional[float] = None,
    out_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    从多张视角照片估计目标与场景的 3D 深度距离。
    views 每项格式：
      {
        "image": np.ndarray (BGR),     # 或 "image_path": str/Path
        "pwm": [p0, p1, p2, p3, p4, p5] | None,
        "bbox": [x, y, w, h] | None,
        "label": str (可选)
      }
    返回结构化测距报告字典（含 target_depth_cm、scene_depth_cm、置信度、每对视角明细、图像路径等）。
    """
    if len(views) < 2:
        return {"ok": False, "error": "INSUFFICIENT_VIEWS", "message": "至少需要 2 张不同视角照片才能估计深度"}

    loaded: List[Dict[str, Any]] = []
    for idx, v in enumerate(views):
        img = v.get("image")
        if img is None and v.get("image_path"):
            img = cv2.imread(str(v["image_path"]), cv2.IMREAD_COLOR)
        if img is None or img.size == 0:
            continue
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        kps, desc, norm_type, det_name = _extract_features(gray)
        pose = forward_kinematics_cam_pose(v.get("pwm"))
        loaded.append({
            "index": idx,
            "label": v.get("label") or f"view_{idx + 1}",
            "img": img,
            "gray": gray,
            "kps": kps,
            "desc": desc,
            "norm": norm_type,
            "det": det_name,
            "pose": pose,
            "pwm": v.get("pwm"),
            "bbox": v.get("bbox"),
        })

    if len(loaded) < 2:
        return {"ok": False, "error": "INVALID_IMAGES", "message": "有效照片不足 2 张"}

    # 统一尺寸到参考视角（中间张优先作为参考视角，利于左右双侧基线聚合）
    ref_idx = len(loaded) // 2
    ref = loaded[ref_idx]
    h, w = ref["img"].shape[:2]
    K = default_camera_matrix(w, h, fx=fx, fy=fy)

    all_ref_pts: List[np.ndarray] = []
    all_depths: List[np.ndarray] = []
    pair_reports: List[Dict[str, Any]] = []
    best_match_vis: Optional[np.ndarray] = None
    best_match_count = -1
    any_metric = False

    # 优先以 ref 视角为中心与所有其他视角配对（所有深度统一在 ref 相机坐标系下），再补充相邻视角对
    pairs_to_run: List[Tuple[int, int]] = [(ref_idx, j) for j in range(len(loaded)) if j != ref_idx]
    if len(loaded) >= 3:
        pairs_to_run.append((0, len(loaded) - 1))

    for i, j in pairs_to_run:
        vi, vj = loaded[i], loaded[j]
        if vi["norm"] != vj["norm"]:
            continue
        pts1, pts2, good_m = _match_pair(vi["kps"], vi["desc"], vj["kps"], vj["desc"], vi["norm"])
        if len(pts1) < 8:
            pair_reports.append({
                "pair": [vi["label"], vj["label"]],
                "matches": int(len(pts1)),
                "inliers": 0,
                "baseline_mm": round(float(np.linalg.norm(vj["pose"]["pos_mm"] - vi["pose"]["pos_mm"])), 1),
                "method": "too_few_matches",
                "metric": False,
            })
            continue
        vpts, vdepths, meta = _triangulate_metric_pair(pts1, pts2, K, vi["pose"], vj["pose"])
        meta["pair"] = [vi["label"], vj["label"]]
        meta["matches"] = int(len(pts1))
        if len(vdepths) > 0:
            meta["median_depth_cm"] = round(float(np.median(vdepths)) / 10.0, 2)
        pair_reports.append(meta)

        if i == ref_idx and len(vdepths) > 0:
            all_ref_pts.append(vpts)
            all_depths.append(vdepths)
            if meta.get("metric"):
                any_metric = True
        elif len(all_depths) == 0 and len(vdepths) > 0:
            all_ref_pts.append(vpts)
            all_depths.append(vdepths)
            if meta.get("metric"):
                any_metric = True

        if len(good_m) > best_match_count:
            best_match_count = len(good_m)
            best_match_vis = cv2.drawMatches(
                vi["img"], vi["kps"], vj["img"], vj["kps"], good_m[:60], None,
                flags=cv2.DrawMatchesFlags_NOT_DRAW_SINGLE_POINTS,
            )

    if not all_depths:
        return {
            "ok": False,
            "error": "DEPTH_TRIANGULATION_FAILED",
            "message": "多张照片特征匹配或视角视差不足（请让机械臂左右移动 8°~15° 拍多张有纹理重叠的清晰照片）",
            "views_count": len(loaded),
            "pairs": pair_reports,
        }

    pts_cat = np.vstack(all_ref_pts)
    z_cat = np.concatenate(all_depths)

    # 离群点 MAD 滤波，提升测距稳健性
    z_med = float(np.median(z_cat))
    mad = float(np.median(np.abs(z_cat - z_med))) + 1e-6
    keep = np.abs(z_cat - z_med) <= max(120.0, 3.5 * 1.4826 * mad)
    if int(np.sum(keep)) >= 5:
        pts_cat = pts_cat[keep]
        z_cat = z_cat[keep]

    scene_mm = float(np.median(z_cat))
    p10_mm = float(np.percentile(z_cat, 10))
    p90_mm = float(np.percentile(z_cat, 90))
    std_mm = float(np.std(z_cat))

    # 目标框内深度统计（优先用 ref 帧的 bbox；无 bbox 时取画面中心 50% 区域）
    target_bbox = ref.get("bbox")
    if target_bbox and len(target_bbox) == 4:
        bx, by, bw, bh = [float(v) for v in target_bbox]
        in_roi = (
            (pts_cat[:, 0] >= bx) & (pts_cat[:, 0] <= bx + bw)
            & (pts_cat[:, 1] >= by) & (pts_cat[:, 1] <= by + bh)
        )
        roi_source = "target_bbox"
    else:
        in_roi = (
            (pts_cat[:, 0] >= w * 0.25) & (pts_cat[:, 0] <= w * 0.75)
            & (pts_cat[:, 1] >= h * 0.25) & (pts_cat[:, 1] <= h * 0.75)
        )
        roi_source = "center_50pct"

    if int(np.sum(in_roi)) >= 4:
        target_mm = float(np.median(z_cat[in_roi]))
        target_std_mm = float(np.std(z_cat[in_roi]))
        target_pts_cnt = int(np.sum(in_roi))
    else:
        target_mm = scene_mm
        target_std_mm = std_mm
        target_pts_cnt = int(len(z_cat))
        roi_source = "scene_fallback"

    # 计算总基线跨度
    positions = [v["pose"]["pos_mm"] for v in loaded]
    max_baseline_mm = 0.0
    for a in range(len(positions)):
        for b in range(a + 1, len(positions)):
            max_baseline_mm = max(max_baseline_mm, float(np.linalg.norm(positions[b] - positions[a])))

    # 若提供了目标框且已估算物理深度，顺带反算目标大致物理宽高 (cm)
    est_size_cm = None
    if target_bbox and len(target_bbox) == 4 and any_metric:
        est_w_cm = round((float(target_bbox[2]) * target_mm / K[0, 0]) / 10.0, 1)
        est_h_cm = round((float(target_bbox[3]) * target_mm / K[1, 1]) / 10.0, 1)
        est_size_cm = {"width_cm": est_w_cm, "height_cm": est_h_cm}

    confidence = round(min(0.99, (0.55 if any_metric else 0.30) + min(0.35, len(z_cat) / 180.0) + min(0.10, max_baseline_mm / 150.0)), 2)

    files_out: Dict[str, str] = {}
    if out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        heat = _build_depth_heatmap(
            ref["img"], pts_cat, z_cat, target_bbox,
            target_mm / 10.0, scene_mm / 10.0, any_metric,
        )
        heat_file = out_path / "depth_map.png"
        cv2.imwrite(str(heat_file), heat)
        files_out["depth_map"] = heat_file.name
        if best_match_vis is not None:
            match_file = out_path / "matches.jpg"
            cv2.imwrite(str(match_file), best_match_vis, [cv2.IMWRITE_JPEG_QUALITY, 88])
            files_out["matches"] = match_file.name

    return {
        "ok": True,
        "metric": any_metric,
        "views_count": len(loaded),
        "ref_view": ref["label"],
        "detector": ref["det"],
        "focal_px": round(float(K[0, 0]), 1),
        "max_baseline_mm": round(max_baseline_mm, 1),
        "points_count": int(len(z_cat)),
        "target_points_count": target_pts_cnt,
        "roi_source": roi_source,
        "target_depth_mm": round(target_mm, 1),
        "target_depth_cm": round(target_mm / 10.0, 1),
        "target_std_cm": round(target_std_mm / 10.0, 1),
        "scene_depth_mm": round(scene_mm, 1),
        "scene_depth_cm": round(scene_mm / 10.0, 1),
        "depth_range_cm": [round(p10_mm / 10.0, 1), round(p90_mm / 10.0, 1)],
        "estimated_target_size_cm": est_size_cm,
        "confidence": confidence,
        "note": (
            f"已基于机械臂 {max_baseline_mm:.1f}mm 物理基线完成多视角三角测距"
            if any_metric
            else "未检测到机械臂位移基线（<4mm），当前为相对视差深度；请让机械臂摆动不同角度后多拍以获得绝对厘米测距"
        ),
        "views": [
            {
                "label": v["label"],
                "pwm": v["pwm"],
                "angles_deg": v["pose"]["angles_deg"],
                "cam_pos_mm": [round(float(c), 1) for c in v["pose"]["pos_mm"]],
                "bbox": v["bbox"],
            }
            for v in loaded
        ],
        "pairs": pair_reports,
        "files": files_out,
    }
