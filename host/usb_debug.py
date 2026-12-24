"""USB live diagnostic for the K40 Pro. Log measurements only."""
import argparse
import csv
import json
import time
import sys
from pathlib import Path

import cv2
import live_viewfinder as live
from edge.yolo_vit import YoloVit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=20)
    args = parser.parse_args()
    try:
        import av
    except ModuleNotFoundError:
        sys.path.insert(0,str(live.PROJECT_ROOT.parent / "tmp/k40-av"))
        import av
    live.av = av
    model = YoloVit()
    adb, server, version = live.find_scrcpy_assets()
    stream = live.PhoneCameraStream(adb,server,version,live.detect_serial(adb))
    folder = live.RUNS_DIR / "yolo" / time.strftime("usb_%Y%m%d_%H%M%S")
    folder.mkdir(parents=True)
    print(folder,flush=True)
    win = "K40 Pro | USB | Q to stop"
    stats = dict(processed=0, visible=0, not_visible=0, skipped_decoded=0,
                 lost_after_lock=0, longest_missing=0, reacquisitions=0)
    prev = start = None
    missing = 0
    try:
        stream.start()
        cv2.namedWindow(win,cv2.WINDOW_NORMAL)
        cv2.resizeWindow(win,1080,608)
        last = time.monotonic()
        with (folder/"positions.jsonl").open("w",encoding="utf8",buffering=1) as log,                 (folder/"debug.csv").open("w",newline="",encoding="utf8") as out:
            while True:
                if cv2.waitKey(2)&255 in (27,81,113) or cv2.getWindowProperty(win,cv2.WND_PROP_VISIBLE)<1:
                    break
                now = time.monotonic()
                if start and now-start>=args.seconds:
                    break
                if stream.error or now-last>8:
                    raise RuntimeError(stream.error or "No camera frames")
                seq,img = stream.get_latest()
                if img is None or seq==prev:
                    continue
                last = now
                start = start or now
                gap = seq-prev-1 if prev is not None else 0
                prev = seq
                stamp = time.time_ns()//1000000
                t = time.perf_counter()
                d = model.update(img)
                d.update(seq=seq, epoch_ms=stamp, skipped_decoded=gap,
                         inference_ms=round((time.perf_counter()-t)*1000,2))
                stats["processed"]+=1
                stats["skipped_decoded"]+=gap
                if d["visible"]:
                    if missing and stats["visible"]:
                        stats["reacquisitions"]+=1
                    stats["visible"]+=1
                    missing=0
                else:
                    missing+=1
                    stats["not_visible"]+=1
                    stats["lost_after_lock"]+=int(stats["visible"]>0)
                    stats["longest_missing"]=max(stats["longest_missing"],missing)
                d["missing_streak"]=missing
                print(json.dumps(d),file=log)
                if stats["processed"]==1:
                    writer=csv.DictWriter(out,fieldnames=list(d))
                    writer.writeheader()
                writer.writerow(d)
                d["sharpness"]=d["laplacian_var"]
                label=f"Miss {stats['not_visible']}  Skip {stats['skipped_decoded']}  {args.seconds-(now-start):.0f}s"
                cv2.imshow(win,live.draw_preview_overlay(img,d,label,None))
    finally:
        if start:
            stats["seconds"]=round(time.monotonic()-start,3)
            stats["fps"]=round(stats["processed"]/max(.001,stats["seconds"]),2)
        (folder/"summary.json").write_text(json.dumps(stats,indent=2))
        print(stats)
        cv2.destroyAllWindows()
        stream.stop()


if __name__=="__main__":
    main()
