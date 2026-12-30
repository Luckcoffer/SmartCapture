"""USB viewfinder workflow for two manually registered shooting surfaces."""
from fractions import Fraction
import json
import time

import cv2

from edge.face_pose import Calibration, draw_face
from edge.front_top import FaceHold, Reference, similarity


class TimedClip:
    """Mux clean frames with their decode timestamps, trimming the last sample."""

    def __init__(self, folder, name, width, height):
        import av
        self.av = av
        self.path = folder / (name + ".partial.mp4")
        self.final = folder / (name + "_raw.mp4")
        self.out = av.open(str(self.path), "w")
        self.stream = self.out.add_stream("libx264", rate=30)
        self.stream.width, self.stream.height = width, height
        self.stream.pix_fmt = "yuv420p"
        self.stream.options = {"preset": "ultrafast", "tune": "zerolatency", "crf": "18"}
        self.stream.time_base = self.stream.codec_context.time_base = Fraction(1, 1000)
        self.last = None
        self.count = 0

    def write(self, image, ms):
        frame = self.av.VideoFrame.from_ndarray(image, format="bgr24")
        frame.time_base = Fraction(1, 1000)
        frame.pts = ms
        for packet in self.stream.encode(frame):
            self._mux(packet.pts)
            self.last = packet
        self.count += 1

    def _mux(self, end):
        if self.last is not None:
            self.last.duration = end-self.last.pts
            self.out.mux(self.last)

    def finish(self, duration):
        for packet in self.stream.encode():
            self._mux(packet.pts)
            self.last = packet
        self._mux(duration)
        self.out.close()
        with self.av.open(str(self.path)) as saved:
            video = saved.streams.video[0]
            if (video.frames != self.count or video.duration is None
                    or abs(video.duration*video.time_base - duration/1000) > .002):
                raise RuntimeError("MP4 verification failed")
        self.path.replace(self.final)

    def discard(self):
        self.out.close()
        self.path.unlink(missing_ok=True)


class Sequence:
    faces = ("front", "top")
    settle_ms = 350

    def __init__(self, folder, camera=None, top_seconds=5):
        self.folder, self.camera = folder, camera
        self.refs = {}
        self.durations = {"front": 5000, "top": top_seconds*1000}
        self.face = self.hold = self.clip = None
        self.done = False

    def enroll(self, image, rect):
        name = self.faces[len(self.refs)]
        ref = Reference(image, rect)
        if self.refs and similarity(self.refs["front"].gray, ref.gray) >= .80:
            raise ValueError("Looks like FRONT. Select a different TOP view")
        (self.folder / (name+"_ref.png")).write_bytes(cv2.imencode(".png", ref.crop)[1].tobytes())
        self.refs[name] = ref
        if len(self.refs) == 2:
            self.face = "front"
            self.hold = FaceHold(self.refs["front"], self.refs["top"], self.camera)

    def interrupt(self):
        if self.clip:
            self.clip.discard()
            self.clip = None
        if self.hold:
            self.hold.reset()

    def update(self, image, stamp_ms):
        d = self.hold.update(image, stamp_ms)
        duration = self.durations[self.face]
        d.update(face=self.face, time_ms=stamp_ms, recorded_ms=0, duration_ms=duration,
                 saved=False, recording=False)
        if d["reason"]:
            self.interrupt()
        elif d["held_ms"] >= self.settle_ms:
            if self.clip is None:
                self.clip = TimedClip(self.folder, self.face, d["width"], d["height"])
                self.start = stamp_ms
            elapsed = stamp_ms-self.start
            d["recorded_ms"] = min(duration, elapsed)
            if elapsed < duration:
                self.clip.write(image, elapsed)
                d["recording"] = True
            else:
                self.clip.finish(duration)
                self.clip = None
                d["saved"] = True
                if self.face == "front":
                    self.face = "top"
                    self.hold = FaceHold(self.refs["top"], self.refs["front"], self.camera)
                else:
                    self.done = True
        return d


class Selection:
    """Freeze the displayed frame on mouse-down so the crop cannot slip."""
    def __init__(self):
        self.live = self.frozen = self.start = self.rect = None
        self.error = ""

    def mouse(self, event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and self.live is not None:
            if self.frozen is None:
                self.frozen = self.live
            self.start, self.rect, self.error = (x, y), None, ""
        elif self.start and event in (cv2.EVENT_MOUSEMOVE, cv2.EVENT_LBUTTONUP):
            u, v = self.start
            self.rect = min(x, u), min(y, v), abs(x-u), abs(y-v)
            if event == cv2.EVENT_LBUTTONUP:
                self.start = None


def preview(frame, title, rect=None, d=None, reference=None):
    vis = frame.copy()
    if rect:
        x, y, w, h = rect
        cv2.rectangle(vis, (x, y), (x+w, y+h), (72, 230, 100), 2)
    if d:
        draw_face(vis, d)
        cv2.drawMarker(vis, (d["width"]//2, d["height"]//2), (255, 220, 50), markerSize=18)
        if d["visible"]:
            title += f"   dx {d['dx']:+.3f}  dy {d['dy']:+.3f}"
        if d["recording"]:
            end = round(vis.shape[1]*d["recorded_ms"]/d["duration_ms"])
            cv2.line(vis, (0, 47), (end, 47), (65, 235, 115), 5)
    if reference is not None:
        h, w = reference.shape[:2]
        ratio = min(vis.shape[1]*.16/w, vis.shape[0]*.20/h)
        thumb = cv2.resize(reference, (max(1, round(w*ratio)), max(1, round(h*ratio))),
                           interpolation=cv2.INTER_AREA)
        h, w = thumb.shape[:2]
        x = vis.shape[1]-w-12
        cv2.rectangle(vis, (x-2, 60), (x+w+1, 63+h), (35, 210, 255), -1)
        vis[62:62+h, x:x+w] = thumb
    scale = min(.75, (vis.shape[1]-24)/max(1, cv2.getTextSize(title, 0, 1., 2)[0][0]))
    cv2.rectangle(vis, (0, 0), (vis.shape[1], 44), (29, 28, 25), -1)
    cv2.putText(vis, title, (10, 30), 0, scale, (240, 245, 250), 2, cv2.LINE_AA)
    return vis


def run(stream, folder, args):
    camera = Calibration.load(args.pose_config) if args.pose_config else None
    shots = Sequence(folder, camera, args.top_seconds)
    win = "K40 | FRONT -> TOP | Q to quit"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, 1080, 608)
    sel = Selection()
    cv2.setMouseCallback(win, sel.mouse)
    print("对准正面后拖框，回车确认。再对准顶面重复一次。R 取消框选，Q 退出。")
    print("两面记录后，先回到正面，保存成功再移到顶面。输出目录", folder)
    last_seq = -1
    try:
        with (folder/"measurements.jsonl").open("w", encoding="utf8", buffering=1) as log:
            while not shots.done:
                seq, stamp, image = stream.get_timed()
                age = time.monotonic_ns()//1_000_000 - stamp
                if stream.error or age > 3000:
                    raise RuntimeError(stream.error or "Camera stopped")
                if not shots.face:
                    sel.live = image
                    current = sel.frozen if sel.frozen is not None else image
                    name = shots.faces[len(shots.refs)].upper()
                    title = sel.error or f"SELECT {name}  |  Drag box   ENTER confirm   R unfreeze"
                    vis = preview(current, title, sel.rect)
                elif age > 250:
                    shots.interrupt()
                    vis = preview(image, "FRAME GAP - waiting for camera")
                elif seq != last_seq:
                    d = shots.update(image, stamp)
                    print(json.dumps(d, allow_nan=False), file=log)
                    state = d["reason"] or ("REC" if d["recording"] else "HOLD STILL")
                    stage = "1/2 FRONT" if d["face"] == "front" else "2/2 TOP"
                    title = f"{stage}  {state}   {d['recorded_ms']/1000:.2f} / {d['duration_ms']/1000:g}s"
                    if d["saved"]:
                        title = "DONE" if shots.done else "FRONT SAVED - MOVE TO TOP"
                        print(title, flush=True)
                    vis = preview(image, title, d["bbox"], d, shots.refs[d["face"]].crop)
                last_seq = seq
                cv2.imshow(win, vis)
                key = cv2.waitKey(5) & 255
                if key in (27, 81, 113) or cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                    break
                if shots.face:
                    continue
                if key in (82, 114):
                    sel = Selection()
                    cv2.setMouseCallback(win, sel.mouse)
                elif key in (10, 13) and sel.rect and sel.start is None:
                    try:
                        shots.enroll(sel.frozen, sel.rect)
                    except ValueError as exc:
                        sel.error = str(exc) + "   R retry"
                        continue
                    sel = Selection()
                    cv2.setMouseCallback(win, sel.mouse)
                    if shots.face:
                        print("参考图已保存。请对准正面，稳定后自动录制。", flush=True)
                        cv2.setMouseCallback(win, lambda *args: None)
    finally:
        shots.interrupt()
        cv2.destroyAllWindows()
    return 0 if shots.done else 1
