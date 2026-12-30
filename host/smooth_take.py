"""Stabilize one continuous product shot without splicing the transition."""
import argparse
import json
import math
from pathlib import Path

import av
import cv2
import numpy as np


def estimate_step(prev, gray):
    """Estimate motion near the product, ignoring changes of scale and perspective."""
    h, w = gray.shape
    mask = np.zeros_like(prev)
    mask[h//7:-h//7, w//7:-w//7] = 255
    pts = cv2.goodFeaturesToTrack(prev, 220, .008, 7, mask=mask)
    if pts is None or len(pts) < 10:
        return None
    nxt, valid, err = cv2.calcOpticalFlowPyrLK(prev, gray, pts, None, winSize=(21, 21), maxLevel=3)
    keep = (valid.ravel() == 1) & (err.ravel() < 32)
    if keep.sum() < 10:
        return None
    affine, inliers = cv2.estimateAffinePartial2D(pts[keep], nxt[keep], method=cv2.RANSAC,
                                                  ransacReprojThreshold=2.5)
    if affine is None or inliers.sum() < max(8, .28*keep.sum()):
        return None
    center = np.array([w/2, h/2])
    shift = affine[:, :2] @ center + affine[:, 2] - center
    roll = math.atan2(affine[1, 0], affine[0, 0])
    if np.linalg.norm(shift) > .12*min(w, h) or abs(roll) > .12:
        return None
    return shift[0]/w, shift[1]/h, roll


def corrections(times, steps, sigma=.16):
    # Smooth the integrated path in seconds. A slow arc survives this filter.
    times = np.asarray(times)
    path = np.cumsum(steps, axis=0)
    offsets = np.zeros_like(path, dtype=float)
    for i, t in enumerate(times):
        lo, hi = np.searchsorted(times, (t-3*sigma, t+3*sigma))
        weights = np.exp(-.5*((times[lo:hi]-t)/sigma)**2)
        offsets[i] = np.average(path[lo:hi], weights=weights, axis=0)-path[i]
    return offsets


def read_frame(frame, native=False):
    image = frame.to_ndarray(format='bgr24')
    rotation = getattr(frame, 'rotation', 0)
    if rotation and not native:
        image = np.ascontiguousarray(np.rot90(image, round(rotation/90)))
    return image


def measure(path, native=False, interval=None):
    times, steps, failures = [], [], []
    prev = None
    with av.open(str(path)) as source:
        for frame in source.decode(video=0):
            if interval and frame.time is not None and not interval[0] <= frame.time < interval[1]:
                continue
            image = read_frame(frame, native)
            h, w = image.shape[:2]
            rate = min(1., 620/max(w, h))
            gray = cv2.cvtColor(cv2.resize(image, (round(w*rate), round(h*rate)),
                                           interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            if prev is not None and prev.shape != gray.shape:
                raise ValueError("Orientation changed during the take")
            step = (0., 0., 0.) if prev is None else estimate_step(prev, gray)
            if step is None:
                failures.append(len(times))
            if frame.time is None or (times and frame.time <= times[-1]):
                raise ValueError('Missing or non-increasing video timestamps')
            times.append(frame.time)
            steps.append(step or (0., 0., 0.))
            prev = gray
    if len(times) < 3:
        raise ValueError('Missing video frames')
    return np.asarray(times)-times[0], np.asarray(steps), failures, (w, h)

def transforms(offsets, size, max_zoom=1.10):
    w, h = size
    # Fixed crop throughout the take. Reserve enough margin for all four corners.
    shift = offsets[:, :2]*np.array([w, h])
    angle = offsets[:, 2]
    needed = np.abs(shift) + np.abs(angle[:, None])*np.array([h/2, w/2])
    margin = np.max(needed/np.array([w/2, h/2]), axis=1)
    budget = 1-1/max_zoom
    strength = np.minimum(1., max(0., budget-2/min(size))/np.maximum(margin, 1e-7))
    zoom = min(max_zoom, 1/(1-min(budget, float(margin.max())+2/min(size))))
    matrices = []
    for xy, radians, gain in zip(shift, angle, strength):
        matrix = cv2.getRotationMatrix2D((w/2, h/2), -math.degrees(radians*gain), zoom)
        matrix[:, 2] += xy*gain*zoom
        matrices.append(matrix)
    return matrices, zoom, int(np.count_nonzero(strength < .999))


def stabilize(path, output=None, sigma=.16, native=False, interval=None, max_zoom=1.10):
    from fractions import Fraction
    if not 0 < sigma <= 2 or not 1 <= max_zoom <= 1.10:
        raise ValueError('Expected 0 < sigma <= 2 and 1 <= max_zoom <= 1.10')
    if interval is not None and not 0 <= interval[0] < interval[1]:
        raise ValueError('Expected an increasing time range in seconds')
    path = Path(path)
    output = Path(output) if output else path.with_name('front_to_top.mp4')
    if path.resolve() == output.resolve():
        raise ValueError('Keep the raw take separate')
    temp = output.with_suffix('.partial.mp4')
    if temp.resolve() == path.resolve():
        raise ValueError('Temporary path conflicts with input')
    times, steps, failures, size = measure(path, native, interval)
    offsets = corrections(times, steps, sigma)
    matrices, zoom, limited = transforms(offsets, size, max_zoom)
    periods = np.diff(times)
    median = float(np.median(periods))
    time_base = Fraction(1, 90000)
    with av.open(str(path)) as src, av.open(str(temp), 'w') as dest:
        video = src.streams.video[0]
        duration = float(video.duration*video.time_base) if video.duration else 0.
        if interval or not times[-1] < duration <= times[-1]+.5:
            duration = float(times[-1]+median)
        stamps = np.rint(np.append(times, duration)/float(time_base)).astype(np.int64)
        durations = dict(zip(stamps[:-1], np.diff(stamps)))
        def mux(packet):
            packet.duration = int(durations[packet.pts])
            dest.mux(packet)
        out = dest.add_stream('libx264', rate=round(1/median))
        out.width, out.height = size
        out.pix_fmt = 'yuv420p'
        out.time_base = out.codec_context.time_base = time_base
        out.options = {'preset': 'veryfast', 'crf': '17', 'bf': '0'}
        frames = (f for f in src.decode(video=0)
                  if not interval or interval[0] <= f.time < interval[1])
        for i, frame in enumerate(frames):
            corrected = cv2.warpAffine(read_frame(frame, native), matrices[i], size,
                                       flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            sample = av.VideoFrame.from_ndarray(corrected, format='bgr24')
            sample.time_base = time_base
            sample.pts = int(stamps[i])
            for packet in out.encode(sample):
                mux(packet)
        for packet in out.encode():
            mux(packet)
    with av.open(str(temp)) as saved:
        stream = saved.streams.video[0]
        if stream.duration is None or abs(float(stream.duration*stream.time_base)-duration) > .002:
            raise RuntimeError('Output duration does not match input')
        check = np.array([f.time for f in saved.decode(video=0)])
        if len(check) != len(times) or max(abs(times-check)) > .001:
            raise RuntimeError('Output frame count or timing does not match input')
    temp.replace(output)
    report = dict(frames=len(times), width=size[0], height=size[1],
                  duration_s=round(duration, 3), zoom=round(zoom, 4),
                  limited_frames=limited, motion_estimate_failures=failures,
                  max_gap_ms=round(float(periods.max()*1000), 2),
                  gaps_over_100ms=np.flatnonzero(periods > .1).tolist())
    output.with_suffix('.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    return report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('--output', type=Path)
    p.add_argument('--native', action='store_true', help='Ignore incorrect phone rotation metadata')
    p.add_argument('--interval', type=float, nargs=2, metavar=('IN', 'OUT'))
    p.add_argument('--sigma', type=float, default=.16)
    p.add_argument('--max-zoom', type=float, default=1.10)
    args = p.parse_args()
    print(stabilize(args.source, args.output, args.sigma, args.native, args.interval, args.max_zoom))
