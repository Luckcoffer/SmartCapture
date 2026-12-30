"""Continuous MiniCam take. Only previews are sampled on the computer."""
import argparse
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tmp/minicam"))
from host.front_top_capture import Sequence, Selection
from edge.front_top import FaceHold


def cue(elapsed, move):
    if elapsed < 5:
        return 'FRONT', elapsed/5, 5-elapsed
    if elapsed < 5+move:
        u = (elapsed-5)/move
        return 'MOVE UP', u*u*u*(10-15*u+6*u*u), 5+move-elapsed
    return 'TOP', min(1., (elapsed-5-move)/5), max(0., 10+move-elapsed)


class Dwell:
    """Allow momentary motion without counting persistent movement as a hold."""
    def __init__(self):
        self.since = self.last_good = None

    def update(self, now, reason):
        if self.last_good is not None and now-self.last_good > .20:
            self.since = None
        if reason is None:
            if self.since is None:
                self.since = now
            self.last_good = now
        elif reason not in ('MOVING', 'FIND TARGET'):
            self.since = None
        return 0. if self.since is None else self.last_good-self.since


def matches(data, task):
    return isinstance(data, dict) and data.get('task_id') == task and data.get('segment_id') == 'arc'


def start_camera(client, task, limit_ms):
    _, _, response, data = client.start(task, 'arc', max_duration_ms=limit_ms, timeout=6)
    if response.status == 200 and data and data.get('accepted') and data.get('state') == 'RECORDING':
        return
    if data and data.get('accepted') is False:
        raise RuntimeError('MiniCam start rejected: '+str(data.get('fail_reason')))
    for _ in range(12):
        _, status = client.status(timeout=1)
        if status and status.get('state') == 'RECORDING' and matches(status.get('current'), task):
            return
        time.sleep(.15)
    raise RuntimeError('MiniCam did not confirm recording')


def finish_camera(client, task, folder):
    _, _, _, data = client.stop(task, 'arc', timeout=15)
    for _ in range(40):
        if matches(data, task) and data.get('state') in ('DONE', 'FAILED'):
            break
        time.sleep(.25)
        _, status = client.status(timeout=1)
        data = (status or {}).get('last_receipt')
    if not matches(data, task) or data.get('state') != 'DONE' or data.get('accepted') is not True:
        raise RuntimeError('No matching DONE receipt for '+task)
    (folder/'receipt.json').write_text(json.dumps(data, indent=2), encoding='utf8')
    meta = data['file']
    file = folder/'arc_raw.mp4'
    result = client.fetch_file(task, 'arc', file, expect_sha256=meta.get('sha256'),
                               use_ffprobe=False, timeout=90)
    if not result['ok'] or meta.get('size_bytes', file.stat().st_size) != file.stat().st_size:
        raise RuntimeError('Download failed verification')
    return file


def connect(host, port):
    from minicam_lib import MiniCamClient
    client = MiniCamClient(host, port, timeout=1.5, device_name='SmartCapture-PC')
    if not client.token and not client.password:
        import tkinter as tk
        from tkinter import simpledialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        password = simpledialog.askstring('MiniCam - SmartCapture', '请输入手机 MiniCam 的连接密码', show='*', parent=root)
        root.destroy()
        if password is None:
            raise SystemExit(1)
        if client.login(password)[0].status != 200 or not client.token:
            raise RuntimeError('MiniCam login failed')
    return client


def get_frame(client):
    _, jpeg, meta = client.preview(timeout=.7)
    if not jpeg:
        return None, meta
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is not None and meta.get('rotation'):
        image = cv2.rotate(image, {90: 0, 180: 1, 270: 2}[meta['rotation']])
    return image, meta


def guide(client, folder, task, refs, move, timed=False):
    win = 'SmartCapture   |   FRONT  >  MOVE UP  >  TOP'
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, 880, 660)
    enroll = Sequence(folder)
    if refs:
        for name in enroll.faces:
            crop = cv2.imdecode(np.frombuffer((refs/(name+'_ref.png')).read_bytes(), np.uint8), 1)
            h, w = crop.shape[:2]
            enroll.enroll(cv2.copyMakeBorder(crop, 8, 8, 8, 8, cv2.BORDER_REPLICATE), (8, 8, w, h))
    def mouse(event, x, y, flags, param):
        if not enroll.face and selection.live is not None:
            scale = selection.live.shape[1]/880
            selection.mouse(event, round(x*scale), round(y*scale), flags, param)

    selection = Selection()
    cv2.setMouseCallback(win, mouse)
    start = countdown = last_seq = previous_stage = None
    dwell = Dwell()
    hold = None
    snapshot = 0.
    last_good = time.monotonic()
    complete = False
    active = False
    with (folder/'measurements.jsonl').open('w', encoding='utf8', buffering=1) as log:
        try:
            while True:
                key = cv2.waitKey(5) & 255
                if key in (27, 113, 81) or cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                    break
                if start is None:
                    if key in (78, 110):
                        enroll = Sequence(folder)
                        selection = Selection()
                        cv2.setMouseCallback(win, mouse)
                        countdown = hold = previous_stage = None
                    if not enroll.face:
                        if key in (82, 114):
                            selection = Selection()
                            cv2.setMouseCallback(win, mouse)
                        if key in (10, 13) and selection.rect and not selection.start:
                            try:
                                enroll.enroll(selection.frozen, selection.rect)
                                selection = Selection()
                                cv2.setMouseCallback(win, mouse)
                            except ValueError as exc:
                                selection.error = str(exc)
                    elif key == 32 and countdown is None:
                        countdown = time.monotonic()+3
                img, m = get_frame(client)
                now = time.monotonic()
                if img is None or last_seq == m.get('seq'):
                    if now-last_good > 3:
                        raise RuntimeError('MiniCam preview stopped')
                    time.sleep(.01)
                    continue
                last_good, last_seq = now, m['seq']
                if not enroll.face:
                    selection.live = img
                    frame = selection.frozen if selection.frozen is not None else img
                    vis = frame.copy()
                    if selection.rect:
                        cv2.rectangle(vis, selection.rect, (55, 255, 70), 1)
                    label = selection.error or 'SELECT '+enroll.faces[len(enroll.refs)].upper()+' | Drag, ENTER confirm, R retry'
                    progress = 0.
                else:
                    elapsed = now-start if start is not None else 0.
                    stage, progress, left = cue(elapsed, move)
                    if stage != previous_stage:
                        print('Stage', stage, flush=True)
                        if stage != 'MOVE UP':
                            dwell = Dwell()
                            name = stage.lower()
                            other = 'top' if name == 'front' else 'front'
                            hold = FaceHold(enroll.refs[name], enroll.refs[other])
                        previous_stage = stage
                    vis = img.copy()
                    label = f'REC    {stage}    {left:.1f}s'
                    if start is None:
                        label = ('SPACE start   |   N new boxes   |   Q quit' if countdown is None
                                 else f'Get ready   {max(0., countdown-now):.1f}s')
                    d = {}
                    if stage != 'MOVE UP':
                        d = hold.update(img, m['mono_ms'])
                        if d['visible']:
                            cv2.rectangle(vis, d['bbox'], (60, 245, 75), 1)
                        held = dwell.update(now, d['reason'])
                        if start is None and countdown is not None and now >= countdown:
                            label = 'Center FRONT and hold still'
                            if timed or (held >= .8 and not d['reason']):
                                start_camera(client, task, (move+20)*1000)
                                active = True
                                start = time.monotonic()
                                label = 'REC    FRONT    5.0s'
                        elif stage == 'TOP' and timed:
                            complete = left <= 0
                        elif stage == 'TOP':
                            progress = min(1., held/5)
                            label = (f'REC    HOLD TOP   {5*(1-progress):.1f}s'
                                     if held else 'REC    CENTER TOP')
                            complete = progress >= 1. and not d['reason']
                    print(json.dumps(dict(d, seq=last_seq, phase=stage, elapsed=elapsed,
                                          progress=progress, recording=active)), file=log)
                    if complete or elapsed >= move+16:
                        break
                vis = cv2.resize(vis, (880, round(880*vis.shape[0]/vis.shape[1])))
                # Reserve the center 80% of the expected landscape recording.
                # A 4:3 preview can show more at the top/bottom than the 16:9 file.
                pad = round((vis.shape[0] - .8*min(vis.shape[0], 880*9/16))/2)
                cv2.rectangle(vis, (88, pad), (792, vis.shape[0]-pad), (220, 193, 65), 2)
                cv2.drawMarker(vis, (440, vis.shape[0]//2), (30, 220, 250),
                               cv2.MARKER_CROSS, 18, 2)
                cv2.rectangle(vis, (0, 0), (880, 54), (26, 25, 23), -1)
                cv2.putText(vis, label, (12, 36), 0, .83, (233, 249, 251), 2, cv2.LINE_AA)
                cv2.line(vis, (0, 54), (round(progress*880), 54), (76, 233, 143), 6)
                cv2.imshow(win, vis)
                if now-snapshot > .5:
                    snapshot = now
                    try:
                        (folder/'preview.jpg').write_bytes(cv2.imencode('.jpg', vis)[1])
                    except OSError:
                        pass
        finally:
            cv2.destroyAllWindows()
            if active:
                print('Downloading original', flush=True)
                finish_camera(client, task, folder)
    return complete


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--refs', type=Path)
    parser.add_argument('--move', type=int, choices=range(3, 13), default=5)
    parser.add_argument('--timed', action='store_true', help='Use a fixed schedule even when references fail')
    parser.add_argument('--native', action='store_true', help='Ignore incorrect recording rotation metadata')
    args = parser.parse_args()
    task = 'arc_'+str(time.time_ns())
    folder = ROOT/'runs'/task
    folder.mkdir(parents=True)
    print(folder, flush=True)
    client = connect(args.host, args.port)
    try:
        ok = guide(client, folder, task, args.refs, args.move, args.timed)
    finally:
        client.logout()
    if ok:
        from host.smooth_take import stabilize
        print('Rendering', folder/'front_to_top.mp4', flush=True)
        print(stabilize(folder/'arc_raw.mp4', native=args.native))
    else:
        print('Incomplete take. No automatic export.', flush=True)


if __name__ == '__main__':
    main()
