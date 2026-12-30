"""Bounded on-phone test of the MiniCam feed, with matched image and telemetry."""
import argparse
import csv
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import dual_phone
from dual_phone import FrameFeed, MiniCamClient, YoloVit, cv2, process

snapshot = None
reset_requested = threading.Event()


def invalidate(event=None):
    global snapshot
    if event is None or event.get("event") in dual_phone.INVALID_EVENTS:
        snapshot=None
        dual_phone.invalidate()


class Display(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path!="/reset" or self.headers.get("X-K40")!="reset":
            return self.send_error(404)
        dual_phone.hub.reset(dual_phone.hub.task,dual_phone.hub.target)
        reset_requested.set()
        invalidate()
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        frame = snapshot
        if not frame or time.monotonic() - frame[0] > 1 or self.path == "/" + str(frame[1]):
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("X-Result", frame[2])
        self.send_header("Content-Length",str(len(frame[3])))
        self.end_headers()
        self.wfile.write(frame[3])


def main():
    global snapshot
    p = argparse.ArgumentParser()
    p.add_argument("host")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--seconds", type=int, default=30)
    p.add_argument("--guide",action="store_true")
    dual_phone.vc.arguments(p)
    args = p.parse_args()
    dual_phone.configure(args)
    locked_at = None
    cv2.setNumThreads(2)
    model = YoloVit()
    client = MiniCamClient(args.host,args.port)
    folder = Path("runs") / time.strftime("dual_%Y%m%d_%H%M%S")
    folder.mkdir(parents=True)
    print(folder,flush=True)
    s = dict(processed=0,visible=0,not_visible=0,seq_gaps=0,detected=0,tracked=0,
             lost_after_lock=0,longest_missing=0,reacquired=0,clipped_frames=0,
             invalid=0,stale=0,duplicates=0,preview_errors=0)
    previous = first = last = None
    missing = 0
    end = time.monotonic()+15
    def timed_frames(feed):
        # The deadline changes on first frame and first lock. Keep deduplication state.
        while not feed.link_lost and time.monotonic()<end:
            remaining=max(.01,end-time.monotonic())
            yield from feed.iter_frames(duration_s=min(.25,remaining))

    with (dual_phone.result_server(),
          ThreadingHTTPServer(("127.0.0.1",8093),Display) as server,
          (folder/"positions.jsonl").open("w",buffering=1) as log,
          (folder/"debug.csv").open("w",newline="") as out):
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            while time.monotonic()<end:
                feed = FrameFeed(client,poll_interval=.003,status_timeout=1,stale_seconds=1,on_event=invalidate)
                if time.monotonic()>=end:
                    break
                for f in timed_frames(feed):
                    seq = f["seq"]
                    if time.monotonic()>=end:
                        break
                    if dual_phone.stale_frame(f):
                        s["stale"]+=1
                        invalidate()
                        continue
                    if dual_phone.duplicate_frame(f, previous):
                        continue
                    if not previous or time.monotonic()-last>1 or seq<=previous[0] or previous[2]!=f["rotation"]:
                        model.reset()
                    if reset_requested.is_set():
                        reset_requested.clear()
                        model.reset()
                        invalidate()
                    try:
                        t,d,jpg = process(model,f)
                    except (ValueError,cv2.error,KeyError):
                        invalidate()
                        s["invalid"]+=1
                        model.reset()
                        continue
                    if reset_requested.is_set():
                        continue
                    # process() already cached an isolated snapshot before log fields are added.
                    dual_phone.latest=dual_phone.hub.live
                    if first is None:
                        first = t
                        end = first+args.seconds+(15 if args.guide else 0)
                    gap = max(0,seq-previous[0]-1) if previous else 0
                    previous = seq,f["mono_ms"],f["rotation"]
                    last = t
                    s["seq_gaps"]+=gap
                    s["processed"]+=1
                    if d["visible"]:
                        if missing and s["visible"]:
                            s["reacquired"]+=1
                        missing = 0
                        s["visible"]+=1
                        s[d["state"]]+=1
                        s["clipped_frames"]+=int(d["clipped"])
                    else:
                        missing+=1
                        s["not_visible"]+=1
                        s["lost_after_lock"]+=int(s["visible"]>0)
                        s["longest_missing"]=max(missing,s["longest_missing"])
                    if args.guide and d["visible"] and locked_at is None:
                        locked_at=t
                        end=t+args.seconds
                    d["guide_s"]=None if locked_at is None else round(t-locked_at,3)
                    d.update(index=s["processed"],gap=gap,missing_streak=missing,
                             elapsed_s=round(t-first,3),total_gaps=s["seq_gaps"],miss=s["not_visible"])
                    row=json.dumps(d)
                    print(row,file=log)
                    if s["processed"]==1:
                        writer=csv.DictWriter(out,fieldnames=list(d))
                        writer.writeheader()
                    writer.writerow(d)
                    snapshot=t,s["processed"],row,jpg
                    if s["processed"]%30==1:
                        print(s["processed"],seq,d["state"],d["dx_px"],d["dy_px"],flush=True)
                s["duplicates"]+=feed.frames_duplicate
                s["preview_errors"]+=feed.preview_errors
                if not first or feed.link_lost:
                    break
        finally:
            if first is not None:
                s["seconds"]=round(time.monotonic()-first,3)
                s["fps"]=round(s["processed"]/max(.001,s["seconds"]),2)
            (folder/"summary.json").write_text(json.dumps(s,indent=2))
            print(s,flush=True)
            server.shutdown()


if __name__=="__main__":
    main()
