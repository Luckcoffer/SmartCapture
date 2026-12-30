"""Summarize --side measurements. The cues are timing windows, not annotations."""
import json
import sys
from pathlib import Path


def summarize(folder):
    rows = [json.loads(line) for line in (folder/"positions.jsonl").read_text().splitlines()]
    guided = [r for r in rows if r["guide_s"] is not None]
    report = {"run":folder.name, "initial_wait_frames":len(rows)-len(guided)}
    for name,start,end in [("front",0,5),("turn",5,10),("side",10,17),("far",17,24),("return",24,30)]:
        frames=[r for r in guided if start<=r["guide_s"]<end]
        boxes=[r["bbox"] for r in frames if r["visible"]]
        _,_,w,h=min(boxes,key=lambda b:b[2]*b[3],default=(0,0,None,None))
        report[name]=dict(frames=len(frames),visible=len(boxes),smallest_wh=[w,h],
                          side_template_frames=sum(bool(r.get("side_template")) for r in frames))
    report["missing_ranges_s"]=[]
    prev=None
    for row in guided:
        if not row["visible"] and prev is None:
            prev=row["guide_s"]
        if row["visible"] and prev is not None:
            report["missing_ranges_s"].append([prev,row["guide_s"]])
            prev=None
    if prev is not None:
        report["missing_ranges_s"].append([prev,None])
    (folder/"side_report.json").write_text(json.dumps(report,indent=2))
    print(report)


if __name__=="__main__":
    for arg in sys.argv[1:]:
        summarize(Path(arg))
