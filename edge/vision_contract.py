"""Shared measurement contract. No motor commands or simulated device receipts."""
from collections import OrderedDict
import ipaddress
import json
import math
import re
import socket
import threading
import time
import uuid


def identifier(s):
    if not isinstance(s,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,48}",s):
        raise ValueError("invalid identifier")
    return s


def destination(s):
    host,port=s.rsplit(":",1)
    addr=ipaddress.IPv4Address(host)
    if not addr.is_private or addr.is_unspecified or addr.is_multicast or host.endswith(".255"):
        raise ValueError("expected private unicast IP")
    if not 1<=int(port)<=65535:
        raise ValueError("invalid port")
    return str(addr),int(port)


def positive_size(value):
    size = float(value)
    if not math.isfinite(size) or not 0 < size <= 1e6:
        raise ValueError("Invalid face dimension")
    return size


def arguments(parser):
    parser.add_argument("--task-id",type=identifier,default="live")
    parser.add_argument("--camera-id",type=identifier,default="CAM_A")
    parser.add_argument("--target-id",type=identifier,default="BOX_01")
    parser.add_argument("--pose-config", help="Calibration JSON on the inference phone")
    shape = parser.add_mutually_exclusive_group()
    shape.add_argument("--face-size", nargs=2, type=positive_size, metavar=("WIDTH","HEIGHT"))
    shape.add_argument("--learn-front-ratio", action="store_true")
    parser.add_argument("--esp32",type=destination,metavar="IP:PORT")
    parser.add_argument("--feedback-version", type=int, choices=(1, 2), default=1,
                        help="UDP v1: dx/dy, v2: also Roll/Pitch/Yaw in degrees")


def trusted_target(d):
    score = d.get("identity_score")
    return bool(d["visible"] and d["bbox"] is not None and score is not None and score >= .44
                and d["confidence"] >= .30 and not d.get("transition_active")
                and d.get("lock_reason") in ("locked", "retry", "flow")
                and d.get("detection_source") != "geometry")


def trackable_target(d):
    """实时跟拍判定：目标稳定可见且外观匹配时，即使处于盒面过渡态(transition_active)也不断流。"""
    score = d.get("identity_score")
    return bool(d["visible"] and d["bbox"] is not None and score is not None and score >= .42
                and d["confidence"] >= .28
                and d.get("lock_reason") in ("locked", "retry", "flow", None)
                and d.get("detection_source") != "geometry")


def pose_angles(d):
    """The three named control fields are one measurement in camera coordinates."""
    values = [d.get(k) for k in ("roll_deg", "pitch_deg", "yaw_deg")]
    if not d.get("pose_valid") or not all(isinstance(v, (int, float)) and math.isfinite(v)
                                          for v in values):
        values = [None, None, None]
    return dict(zip(("Roll", "Pitch", "Yaw"), values))


def feedback(d, version=1):
    ok=d["identity_state"]=="confirmed"
    track_ok = ok or trackable_target(d)
    age=d.get("frame_age_ms")
    valid=bool(track_ok and d.get("reference_id") and d["visible"]
               and (age is None or 0<=age) and d["result_age_ms"]<280
               and d["confidence"]>=.28 and d.get("lock_reason") in ("locked","retry","flow",None))
    packet={k:d[k] for k in ("task_id","session_id","target_id","seq","observation_id",
                              "area_ratio","visible","confidence","clipped")}
    packet.update(type="vision_feedback",version=1,identity_ok=ok,valid=valid,
                  age_ms=d["result_age_ms"],dx=d["dx"] if valid else None,
                  dy=d["dy"] if valid else None)
    if version == 2:
        angles = pose_angles(d if valid else {})
        packet.update(version=2, pose_valid=angles["Roll"] is not None, **angles)
    return packet


class Observations:
    def __init__(self,task="live",camera="CAM_A",target="BOX_01",endpoint=None,feedback_version=1):
        self.cv=threading.Condition()
        self.endpoint=endpoint
        self.feedback_version=feedback_version
        self.udp_enabled=True
        self.sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM) if endpoint else None
        if self.sock:
            self.sock.setblocking(False)
        self.camera=camera
        self.number=0
        self.resets=OrderedDict()
        self.reset(task,target)
        self.pending=False

    def reset(self,task,target):
        with self.cv:
            self.task,self.target=task,target
            self.session=uuid.uuid4().hex
            self.reference=None
            self.reference_id=None
            self.cache=OrderedDict()
            self.pending=True
            self.invalidate()

    def invalidate(self):
        with self.cv:
            self.live=None
            self.since=self.previous=None
            self.cv.notify_all()

    def meta(self):
        return dict(schema_version="vision.v1",task_id=self.task,camera_id=self.camera,
                    session_id=self.session,target_id=self.target)

    def publish(self,t,d,raw,overlay):
        with self.cv:
            self.number+=1
            oid=f"{self.session}-{self.number}"
            d.update(self.meta(),observation_id=oid,tracking_state=d["state"])
            box=d["bbox"]
            seen=bool(d["visible"] and box)
            age=d.get("frame_age_ms")
            d["result_age_ms"]=max(0,age or 0)+round((time.monotonic()-t)*1000)
            d["area_ratio"]=round(box[2]*box[3]/(d["width"]*d["height"]),6) if seen else None
            trusted=trusted_target(d)
            d["identity_state"]="confirmed" if trusted else "uncertain" if seen else "lost"
            if not seen:
                d.update(bbox=None,dx=None,dy=None,dx_px=None,dy_px=None,center_norm=None,center_px=None)
            reasons=[]
            if not seen:
                reasons.append("TARGET_LOST")
            elif not trusted:
                reasons.append("IDENTITY_UNCERTAIN")
            if age is None or age<0:
                reasons.append("TIME_UNVERIFIED")
            if d["result_age_ms"]>=250:
                reasons.append("FRAME_STALE")
            if seen:
                for test,name in [(d["confidence"]<.30,"LOW_CONFIDENCE"),(d["clipped"],"CLIPPED"),
                                  (not d["in_center_60"],"OFF_CENTER"),(d["laplacian_var"]<20,"BLURRED"),
                                  (d["area_ratio"]<.012,"TOO_SMALL")]:
                    if test:
                        reasons.append(name)
            fresh_time = (age is None or age >= 0) and d["result_age_ms"] < 280
            if trusted and not self.reference and fresh_time:
                self.reference=raw
                self.reference_id=oid
            d["reference_id"]=self.reference_id
            if d.get("pose_valid") and (not trusted or self.reference is None or d["result_age_ms"]>=250):
                d.update(pose_valid=False, pose_reason="FRAME_STALE" if d["result_age_ms"]>=250 else "NO_REFERENCE",
                         roll_deg=None, pitch_deg=None, yaw_deg=None, normal_cam=None, reprojection_error_px=None)
            if trusted and self.reference is None:
                d["identity_state"]="uncertain"
                reasons.append("NO_REFERENCE")
            if not d["ready_to_record"] or reasons:
                self.since=None
            elif self.previous is None or t-self.previous>.25 or self.since is None:
                self.since=t
            self.previous=t
            d["stable_ms"]=round(1000*(t-self.since)) if self.since is not None else 0
            if seen and d["stable_ms"]<300:
                reasons.append("UNSTABLE")
            d.update(reject_reason=reasons,ready_to_record=not reasons,
                     action_hint="ready" if not reasons else "adjust_or_hold" if trusted else "wait")
            d.update(pose_angles(d))
            self.live=(t,d.copy(),overlay)
            self.cache[oid]=(self.live,raw)
            if len(self.cache)>16:
                self.cache.popitem(last=False)
            self.cv.notify_all()
            if self.sock and self.udp_enabled:
                try:
                    self.sock.sendto(json.dumps(feedback(d, self.feedback_version),allow_nan=False).encode(),self.endpoint)
                except OSError as exc:
                    print("UDP feedback failed:",exc)

    def observe(self,body):
        # Skip a possibly in-flight capture, then require a newer acquisition time.
        requested=time.monotonic()
        deadline=requested+1.2
        with self.cv:
            session=self.session
            if any(body.get(k)!=v for k,v in (("task_id",self.task),("target_id",self.target))):
                return 409,{"error":"target_mismatch"}
            number=self.number
            barrier=None
            while True:
                if session!=self.session:
                    return 409,{"error":"session_changed"}
                remaining=deadline-time.monotonic()
                if remaining<=0:
                    return 408,dict(error="NO_NEW_FRAME",ready_to_record=False,request_id=body["request_id"])
                if self.live and self.number>number:
                    number=self.number
                    t,d,_=self.live
                    mono=d.get("mono_ms")
                    if isinstance(mono,int):
                        if barrier is None:
                            barrier=(mono,d["seq"])
                        elif mono>barrier[0] and d["seq"]>barrier[1]:
                            age=round((time.monotonic()-t)*1000)+max(0,d.get("frame_age_ms") or 0)
                            if d.get("frame_age_ms") is not None and 0<=d["frame_age_ms"] and age<250 and time.monotonic()-age/1000>requested:
                                return 200,dict(d,request_id=body["request_id"],result_age_ms=age,
                                                action_id=body.get("action_id"),viewpoint_id=body.get("viewpoint_id"))
                self.cv.wait(remaining)


def clip_intervals(analysis,threshold):
    """Candidate intervals on the source video timeline, not preview time."""
    fps=analysis["video_meta"]["fps"] or 30.
    runs=[]
    group=[]
    prev=None
    def flush():
        if len(group)/fps>=2:
            runs.append(dict(start_s=group[0]["timestamp_s"],end_s=round(group[-1]["timestamp_s"]+1/fps,3),
                             duration_s=round(len(group)/fps,3),center_ratio=1.0,
                             mean_sharpness=round(sum(x["laplacian_var"] for x in group)/len(group),2),
                             mean_confidence=round(sum(x["confidence"] for x in group)/len(group),4)))
        group.clear()
    for r in analysis["frames"]:
        box=r.get("bbox")
        meta=analysis["video_meta"]
        if not (box and r["visible"] and r["in_center_60"] and r["laplacian_var"]>=threshold
                and box[0]>1 and box[1]>1 and box[0]+box[2]<meta["width"]-1
                and box[1]+box[3]<meta["height"]-1):
            flush()
            prev=None
            continue
        cx,cy=r["center_norm"]
        if prev and (math.dist((cx,cy),prev["center_norm"])>.035 or r["frame_idx"]!=prev["frame_idx"]+1):
            flush()
        group.append(r)
        prev=r
    flush()
    return runs
