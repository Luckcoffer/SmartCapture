"""Fit a pinhole camera to checkerboard images from the corrected /raw.jpg stream."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def calibrate(directory, pattern, rotation):
    cols, rows = pattern
    if min(pattern) < 3:
        raise ValueError("Use at least 3x3 inner corners")
    grid = np.zeros((rows*cols, 3), np.float32)
    grid[:, :2] = np.mgrid[:cols, :rows].T.reshape(-1, 2)
    image_points = []
    names = []
    size = None
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            continue
        img = cv2.imdecode(np.fromfile(path, dtype=np.uint8),
                           cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
        if img is None:
            raise ValueError(f"Unreadable image {path.name}")
        if size is not None and img.shape[::-1] != size:
            raise ValueError("Mixed preview sizes")
        size = img.shape[::-1]
        ok, pts = cv2.findChessboardCornersSB(img, pattern)
        if ok:
            image_points.append(pts.reshape(-1, 1, 2))
            names.append(path.name)
    if len(names) < 8:
        raise ValueError(f"Detected {len(names)} boards. Supply at least 8 varied views.")
    rms, k, dist, rvs, tvs = cv2.calibrateCamera(
        [grid]*len(names), image_points, size, None, None)
    if not np.isfinite(rms) or not np.isfinite(k).all() or not np.isfinite(dist).all():
        raise ValueError("Invalid fit. Check view diversity and corner counts.")
    errors = {}
    for name, pts, rv, tv in zip(names, image_points, rvs, tvs):
        projected = cv2.projectPoints(grid, rv, tv, k, dist)[0]
        errors[name] = round(float(np.linalg.norm(pts.reshape(-1,2) -
                                                   projected.reshape(-1,2))/np.sqrt(len(grid))), 3)
    return dict(width=size[0], height=size[1], rotation=rotation,
                fx=k[0,0], fy=k[1,1], cx=k[0,2], cy=k[1,2],
                distortion=dist.ravel().tolist(), rms_px=float(rms), view_errors_px=errors)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--inner", type=int, nargs=2, metavar=("COLS", "ROWS"), required=True)
    p.add_argument("--rotation", type=int, choices=(0,90,180,270), required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        data = calibrate(args.directory, args.inner, args.rotation)
        with args.out.open("x", encoding="utf8") as out:
            json.dump(data, out, indent=2, allow_nan=False)
    except (ValueError, OSError, cv2.error) as exc:
        p.error(str(exc))
    print(f"{len(data['view_errors_px'])} views, RMS {data['rms_px']:.3f} px, {args.out}")
