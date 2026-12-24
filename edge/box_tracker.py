"""Box-shaped silhouettes + local NCC. Only NumPy is required on the phone.

Coordinates are pixel edges in the decoded frame, with (0,0) at top left.
Rectangles are (x,y,width,height), right and bottom exclusive.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

import numpy as np

Rect = Tuple[int, int, int, int]


def position(box: Optional[Rect], width: int, height: int) -> dict:
    """Keep the demo's full-frame normalization. Missing is not centered."""
    if box is None:
        return dict(bbox=None, center_px=None, center_norm=None, dx_px=None, dy_px=None,
                    dx=None, dy=None, distance_px=None, visible=False, in_center_60=False)
    x, y, w, h = map(int, box)
    cx, cy = x + w / 2, y + h / 2
    ex, ey = cx - width / 2, cy - height / 2
    dx, dy = ex / width, ey / height
    return dict(bbox=[x, y, w, h], center_px=[cx, cy],
                center_norm=[round(0.5 + dx, 6), round(0.5 + dy, 6)],
                dx_px=ex, dy_px=ey, dx=round(dx, 6), dy=round(dy, 6),
                distance_px=round(math.hypot(ex, ey), 2),
                visible=True, in_center_60=abs(dx) <= .30 and abs(dy) <= .30)


def _components(mask: np.ndarray):
    """8-connected runs. Keep boundary endpoints, not one Python object per pixel."""
    height, width = mask.shape
    yy, xx = np.nonzero(np.diff(np.pad(mask, ((0, 0), (1, 1))), axis=1))
    if len(xx) > 12000:  # very textured mask, bound the work per proposal pass
        return
    runs = list(zip(yy[::2].tolist(), xx[::2].tolist(), (xx[1::2] - 1).tolist()))
    parent = list(range(len(runs)))

    def root(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    start = 0
    for i, (y, left, right) in enumerate(runs):
        while start < i and (runs[start][0] < y - 1 or
                             (runs[start][0] == y - 1 and runs[start][2] < left - 1)):
            start += 1
        j = start
        while j < i and runs[j][0] < y and runs[j][1] <= right + 1:
            parent[root(j)] = root(i)
            j += 1
    groups = {}
    for i, run in enumerate(runs):
        groups.setdefault(root(i), []).append(run)
    for group in groups.values():
        if group[-1][0] - group[0][0] < 8:
            continue
        lo = min(a for _, a, _ in group)
        hi = max(b for _, _, b in group)
        if lo == 0 or hi == width-1 or group[0][0] == 0 or group[-1][0] == height-1:
            continue  # incomplete outline or exterior background
        area = (hi - lo + 1) * (group[-1][0] - group[0][0] + 1)
        if hi - lo >= 8 and .008 <= area / mask.size <= .87:
            yield group


def _cross(a, b, c):
    return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])


def _outline(runs):
    # Extreme points of each scanline suffice for the convex hull.
    left, right = [], []
    for y, x0, x1 in runs:
        if not left or left[-1][1] != y:
            left.append((x0, y))
            right.append((x1, y))
        else:
            right[-1] = (x1, y)
    hull = []
    for chain in (left, reversed(right)):
        half = []
        for p in chain:
            while len(half) >= 2 and _cross(half[-2], half[-1], p) >= 0:
                half.pop()
            half.append(p)
        hull.extend(half)
    return hull


def _area(poly):
    return abs(sum(a[0]*b[1] - a[1]*b[0] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2


def _shape(poly, area):
    """Require straight opposing sides of a projected box, reject rounded blobs."""
    poly = poly.copy()
    while len(poly) >= 4:
        n = len(poly)
        if n in (4, 6) and _area(poly) >= .93 * area:
            edges = [(b[0]-a[0], b[1]-a[1]) for a, b in zip(poly, poly[1:]+poly[:1])]
            lengths = [math.hypot(*v) for v in edges]
            if min(lengths) >= max(3, .10 * max(lengths)):
                def cosine(i, j):
                    return (edges[i][0]*edges[j][0]+edges[i][1]*edges[j][1]) / (lengths[i]*lengths[j])
                half = n // 2
                parallel = all(cosine(i, i+half) < -.90 and
                               .44 < lengths[i]/lengths[i+half] < 2.28 for i in range(half))
                square = max(abs(cosine(i, i-1)) for i in range(n)) < (.57 if n == 4 else .965)
                if parallel and square:
                    return poly
        # Remove the vertex whose removal changes the polygon's area least.
        i = min(range(n), key=lambda k: abs(_cross(poly[k-1], poly[k], poly[(k+1) % n])))
        poly.pop(i)
    return None


def _support(gray, poly):
    """Sample across every candidate edge so disconnected texture cannot fill a hull."""
    p = np.asarray(poly, np.float32)
    v = np.roll(p, -1, axis=0) - p
    normals = v[:, [1, 0]] * np.array([-1, 1], np.float32)
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    points = p[:, None, :] + v[:, None, :] * np.linspace(.08, .92, 16, dtype=np.float32)[None, :, None]
    h, w = gray.shape
    def at(delta):
        q = np.rint(points + normals[:, None, :] * delta).astype(np.int32)
        return gray[q[..., 1].clip(0, h-1), q[..., 0].clip(0, w-1)]
    contrast = np.maximum(np.abs(at(-2) - at(2)), np.abs(at(-3) - at(3)))
    ratios = (contrast >= 10).mean(axis=1)
    if ratios.min() < .375 or ratios.mean() < .69:
        return 0.
    return min(1., float(.7 * ratios.mean() + .3 * np.minimum(contrast / 50, 1).mean()))


def _open(mask):
    # Remove thin table seams joining the product to the edge of the image.
    def grow(m):
        a = np.pad(m, 1, mode="edge")
        b = a[:-2] | a[1:-1] | a[2:]
        return b[:, :-2] | b[:, 1:-1] | b[:, 2:]
    return grow(~grow(~mask))


def _masks(gray):
    # Foreground relative to the border, plus both polarities of Otsu.
    border = np.concatenate((gray[:3].ravel(), gray[-3:].ravel(),
                             gray[:, :3].ravel(), gray[:, -3:].ravel()))
    base = np.median(border)
    spread = np.median(np.abs(border - base))
    if spread <= 24:
        yield _open(np.abs(gray - base) >= max(12, 3 * spread)), 0
    # Two frequent border tones (e.g. wall and tabletop) can both be background.
    low, high = np.percentile(border, [20, 80])
    if high-low >= 30:
        tones = np.arange(256)
        lut = (np.abs(tones-low) >= 12) & (np.abs(tones-high) >= 12)
        yield _open(lut[gray.astype(np.uint8)]), 0
        # On a tabletop the background intensity can change sharply by row.
        sides = np.concatenate((gray[:, :4], gray[:, -4:]), axis=1)
        row_bg = np.median(sides, axis=1, keepdims=True)
        yield _open(np.abs(gray-row_bg) >= 14), 0
    hist = np.bincount(gray.astype(np.uint8).ravel(), minlength=256)
    count = hist.cumsum().astype(float)
    total = (hist * np.arange(256)).cumsum()
    between = (total[-1]*count - total*count[-1])**2 / np.maximum(count*(count[-1]-count), 1)
    bright = gray > between.argmax()
    yield bright, 0
    yield ~bright, 0
    # Closed boundaries can group a printed front and a differently shaded side.
    edge = np.zeros_like(gray, dtype=bool)
    edge[:, 1:-1] |= np.abs(gray[:, 2:] - gray[:, :-2]) >= 19
    edge[1:-1] |= np.abs(gray[2:] - gray[:-2]) >= 19
    yield edge, 1


def _iou(a, b):
    x, y, w, h = a
    u, v, s, t = b
    common = max(0, min(x+w, u+s) - max(x, u)) * max(0, min(y+h, v+t) - max(y, v))
    return common / (w*h + s*t - common)


def detect_box(gray, prior=None):
    """Full-frame initialization, with no center bias or fabricated default box."""
    h, w = gray.shape
    step = max(1, math.ceil(max(w, h) / 320))
    # A 2x2 average suppresses sensor noise without copying a full-resolution frame.
    if step >= 2:
        i = (step-1)//2
        a = gray[i:-1:step, i:-1:step].astype(np.float32)
        a += gray[i+1::step, i:-1:step]
        a += gray[i:-1:step, i+1::step]
        a += gray[i+1::step, i+1::step]
        small = a * .25
    else:
        small = gray.astype(np.float32)
    if min(small.shape) < 10 or np.ptp(small) < 10:
        return None, 0.
    best, best_score, quality = None, 0., 0.
    for mask, shrink in _masks(small):
        for runs in _components(mask):
            hull = _outline(runs)
            area = _area(hull)
            if area < .006 * small.size:
                continue
            poly = _shape(hull, area)
            if not poly:
                continue
            support = _support(small, poly)
            if not support:
                continue
            xs, ys = zip(*poly)
            x, y = (min(xs)+shrink)*step, (min(ys)+shrink)*step
            x1, y1 = min(w, (max(xs)+1-shrink)*step), min(h, (max(ys)+1-shrink)*step)
            box = (x, y, x1-x, y1-y)
            # A large complete box outranks a printed rectangle inside it.
            score = support * (area/small.size)**.30 * (.94 if shrink else 1.)
            if prior is not None:
                score *= 1 + 1.6 * _iou(prior, box)
            if score > best_score:
                best, best_score, quality = box, score, support
    return best, quality


class BoxTracker:
    """Detect periodically and on loss. Track between detections by sparse NCC."""

    def __init__(self, refresh=6):
        self.refresh = max(1, refresh)
        self.reset()

    def reset(self, custom_bbox: Optional[Rect] = None):
        self.pending = custom_bbox
        self.box = None
        self.template = None
        self.age = 0
        self.size = None

    @staticmethod
    def _samples(box, w, h):
        # Include a narrow rim of background so even an unprinted face has contrast.
        x, y, bw, bh = box
        mx = min(x, w-x-bw, max(2, bw//12))
        my = min(y, h-y-bh, max(2, bh//12))
        def axis(a, size, pad, count):
            b = a + size - 1
            # Sample densely at both edges. A plain face has no texture inside.
            rim = np.array([-pad, -min(4, pad), -min(1, pad), 0, 1, 4], dtype=np.int32)
            return np.unique(np.concatenate((a+rim, b-rim,
                              np.linspace(a, b, count).round().astype(np.int32))))
        xs = axis(x, bw, mx, 14)
        ys = axis(y, bh, my, 10)
        return xs, ys

    def _match(self, gray):
        h, w = gray.shape
        x, y, bw, bh = self.box
        xs, ys = self.coords
        t = self.template
        centered = t - t.mean()
        energy = np.sum(centered * centered)
        if energy < 9 * t.size:
            return None, 0.
        # Coarse-to-fine translation. Avoid the dense 4-D full-template tensor.
        step = min(8, max(2, round(max(w, h)/200)))
        def search(dx, dy, offsets):
            ox, oy = dx + offsets, dy + offsets
            ox = ox[(ox+xs[0] >= 0) & (ox+xs[-1] < w)]
            oy = oy[(oy+ys[0] >= 0) & (oy+ys[-1] < h)]
            patches = gray[(oy[:, None] + ys)[:, None, :, None],
                           (ox[:, None] + xs)[None, :, None, :]].astype(np.float32)
            patches -= patches.mean(axis=(2, 3), keepdims=True)
            dot = np.einsum("ijkl,kl->ij", patches, centered)
            norm = np.einsum("ijkl,ijkl->ij", patches, patches)
            scores = dot / np.sqrt(energy * np.maximum(norm, 1))
            scores[norm < 9*t.size] = 0
            # Prefer minimal motion for tied scores on uniform packaging.
            preference = (ox[None, :]**2 + oy[:, None]**2) * 1e-7
            j, i = np.unravel_index(np.argmax(scores - preference), scores.shape)
            return int(ox[i]), int(oy[j]), min(1., float(scores[j, i]))

        dx, dy, _ = search(0, 0, np.arange(-8, 9, dtype=np.int32) * step)
        dx, dy, conf = search(dx, dy, np.arange(-step, step+1, dtype=np.int32))
        # At the search boundary the best local match may only be one side.
        # Run a fresh full-frame detection instead of returning a clipped shift.
        if conf < .78 or max(abs(dx), abs(dy)) >= 5*step:
            return None, 0.
        self.coords = (xs+dx, ys+dy)
        return (x+dx, y+dy, bw, bh), conf

    def update(self, gray):
        if gray.ndim != 2 or gray.dtype != np.uint8 or not gray.size:
            raise ValueError("Expected nonempty uint8 grayscale frame")
        h, w = gray.shape
        if self.size is not None and self.size != (w, h):
            self.reset()
        self.size = (w, h)
        box, conf, state = None, 0., "searching"
        if self.pending is not None:
            x, y, bw, bh = self.pending
            self.pending = None
            if 0 <= x < x+bw <= w and 0 <= y < y+bh <= h:
                box, conf, state = (x, y, bw, bh), 1., "manual"
        if box is None and self.box is not None:
            box, conf = self._match(gray)
            if box is not None:
                state = "tracked"
        if box is None or self.age >= self.refresh:
            candidate, support = detect_box(gray, box or self.box)
            if candidate is not None and (box is None or _iou(candidate, box) > .30):
                box, conf, state = candidate, support, "detected"
            self.age = 0
        self.box = box
        if box is not None:
            if state != "tracked":
                self.coords = self._samples(box, w, h)
            xs, ys = self.coords
            patch = gray[ys[:, None], xs].astype(np.float32)
            if state != "tracked":
                self.template = patch
            elif conf > .86:
                self.template = self.template * .94 + patch * .06
            self.age += 1
        return dict(**position(box, w, h), state=state, confidence=round(conf, 4))
