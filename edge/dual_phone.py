"""On-device MiniCam receiver and loopback-only viewfinder."""
import argparse
from contextlib import contextmanager
import vision_contract as vc
from face_pose import Calibration, FacePose, draw_face, empty_pose
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np
from minicam_lib import FrameFeed, MiniCamClient
from yolo_vit import ProductTracker as YoloVit

PAGE = """<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SmartCapture · 双机检测</title>
<style>body{background:#10151b;color:white;font:16px system-ui;margin:0;text-align:center}
header{padding:14px;color:#7ce6bf}img{max-height:73vh;max-width:100%;display:block;margin:auto}
p{font-variant-numeric:tabular-nums;margin:12px}small{color:#adbdca}</style>
<header>SmartCapture　商品定位</header><img hidden><p>连接中…</p>
<small>绿框为目标，蓝线为候选拍摄面，黄点为四角。R / P / Y 为横滚、俯仰、偏航角（度）<br>向右、向下为正，单位为像素</small>
<script>
const img=document.querySelector('img'), info=document.querySelector('p');
async function poll(){
 try{
  const r=await fetch('/result.json',{signal:AbortSignal.timeout(1500)});
  const d=await r.json();
  if(d.seq==null){img.style.display='none';info.textContent='等待拍摄端更新画面'}
  else{
   img.style.display='block';
   img.src='/frame.jpg?'+Date.now();
   info.textContent=d.visible?
    'Δx '+d.dx_px+'　Δy '+d.dy_px+'　'+(d.clipped?'贴边，请留白':d.state==='tracked'?'跟踪中':'已检测'):
    '搜索商品中';
  }
 }catch(e){img.style.display='none';info.textContent='本机检测服务未连接'}
 setTimeout(poll,80)
}
poll()
</script></html>""".encode()

RESULT_PORT = 8091
hub=vc.Observations()
face_pose=FacePose()


def configure(args):
    global hub, face_pose
    camera = Calibration.load(args.pose_config) if args.pose_config else None
    aspect = args.face_size[0]/args.face_size[1] if args.face_size else None
    face_pose = FacePose(camera, aspect, args.learn_front_ratio)
    hub=vc.Observations(args.task_id,args.camera_id,args.target_id,args.esp32,args.feedback_version)


INVALID_EVENTS = frozenset(("link_lost", "preview_stale", "preview_unavailable", "preview_link_error"))


def stale_frame(frame):
    return not isinstance(frame["seq"], int) or (frame.get("frame_age_ms") or 0) > 1000


def duplicate_frame(frame, previous):
    return previous is not None and (frame["seq"], frame["mono_ms"]) == previous[:2]


latest = None
WAIT = dict(**empty_pose("WAITING"), **vc.pose_angles({}), face_corners_px=None, face_aspect=None, seq=None, mono_ms=None, epoch_ms=None, frame_age_ms=None, fetch_ms=None,
            rotation=None, width=None, height=None, clipped=False, inference_ms=None,
            distance_px=None, state="waiting", visible=False, ready_to_record=False, action_hint="wait",
            bbox=None, center_px=None, center_norm=None, dx_px=None, dy_px=None,
            dx=None, dy=None, confidence=0, in_center_60=False, laplacian_var=0)


def current_result(snap):
    if snap and snap[1].get("session_id")==hub.session:
        elapsed=max(0,round((time.monotonic()-snap[0])*1000))
        age=elapsed+max(0,snap[1].get("frame_age_ms") or 0)
        if age<1000:
            result={**WAIT,**snap[1],"result_age_ms":age}
            if age>=250:
                result.update(**empty_pose("FRAME_STALE"), **vc.pose_angles({}),
                              ready_to_record=False,action_hint="wait",
                              reject_reason=list(dict.fromkeys(result["reject_reason"]+["FRAME_STALE"])))
            return result,snap[2]
    return dict(WAIT,**hub.meta(),result_age_ms=None,observation_id=None,reference_id=hub.reference_id,
                identity_state="lost",tracking_state="waiting",stable_ms=0,area_ratio=None,
                reject_reason=["FRAME_STALE" if snap else "CAMERA_OFFLINE"]),None


@contextmanager
def result_server(port=RESULT_PORT):
    global latest
    latest=None
    with ThreadingHTTPServer(("127.0.0.1",port),View) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            yield server
        finally:
            invalidate()
            server.shutdown()


class View(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self,status,obj):
        self._send_bytes(status, "application/json", json.dumps(obj,allow_nan=False).encode())

    def _send_bytes(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path not in ("/vision/observe","/vision/reset"):
            return self.send_error(404)
        if self.headers.get_content_type()!="application/json":
            return self.send_error(415)
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=4096:
                raise ValueError()
            body=json.loads(self.rfile.read(n))
            if not isinstance(body,dict):
                raise ValueError()
            for k in ("request_id","task_id","target_id"):
                vc.identifier(body.get(k))
            for k in ("action_id","viewpoint_id"):
                if k in body:
                    vc.identifier(body[k])
        except (ValueError,TypeError):
            return self.send_json(400,{"error":"invalid_request"})
        if self.path=="/vision/observe":
            return self.send_json(*hub.observe(body))
        with hub.cv:
            key=body["task_id"],body["request_id"]
            if key not in hub.resets:
                hub.reset(body["task_id"],body["target_id"])
                hub.resets[key]=dict(hub.meta(),request_id=body["request_id"],status="accepted")
                if len(hub.resets)>128:
                    hub.resets.popitem(last=False)
            response=hub.resets[key]
        if response["target_id"]!=body["target_id"]:
            return self.send_json(409,{"error":"request_id_conflict"})
        return self.send_json(202,response)

    def do_GET(self):
        with hub.cv:
            result,jpg=current_result(hub.live)
            ref=hub.reference
            raw=hub.cache[result["observation_id"]][1] if jpg else None
        path = self.path.split("?")[0]
        if path.startswith("/observation/"):
            oid,_,kind=path[len("/observation/"):].partition("/")
            with hub.cv:
                pair=hub.cache.get(oid)
            if not pair:
                return self.send_error(404)
            if not kind:
                return self.send_json(200,dict(pair[0][1],historical=True))
            if kind not in ("raw.jpg","frame.jpg"):
                return self.send_error(404)
            mime,data="image/jpeg",pair[1] if kind=="raw.jpg" else pair[0][2]
        elif path=="/raw.jpg" and raw:
            mime,data="image/jpeg",raw
        elif path=="/reference.jpg" and ref:
            mime,data="image/jpeg",ref
        elif path == "/":
            mime, data = "text/html; charset=utf-8", PAGE
        elif path == "/result.json":
            mime, data = "application/json", json.dumps(result).encode()
        elif path == "/frame.jpg" and jpg is not None:
            mime, data = "image/jpeg", jpg
        else:
            return self.send_error(404)
        self._send_bytes(200, mime, data)


def estimate_tilt(img, box):
    """Clockwise deviation from the nearest image axis, modulo 90 degrees."""
    x,y,w,h=box
    if min(w,h)<32:
        return None
    pad=min(w,h)//16
    roi=img[max(0,y-pad):y+h+pad,max(0,x-pad):x+w+pad]
    gray=cv2.cvtColor(roi,cv2.COLOR_BGR2GRAY)
    if max(gray.shape)>360:
        scale=360/max(gray.shape)
        gray=cv2.resize(gray,None,fx=scale,fy=scale)
    lines=cv2.createLineSegmentDetector().detect(gray)[0]
    if lines is None:
        return None
    lines=lines.reshape(-1,4)
    dx,dy=(lines[:,2:]-lines[:,:2]).T
    length=np.hypot(dx,dy)
    keep=length>max(14,.22*min(gray.shape))
    if keep.sum()<3:
        return None
    angles=np.degrees(np.arctan2(dy[keep],dx[keep]))
    weights=length[keep]
    # Perpendicular carton edges vote for the same orientation.
    mean=np.sum(weights*np.exp(4j*np.radians(angles)))
    centre=np.degrees(np.angle(mean))/4
    residual=(angles-centre+45)%90-45
    good=np.abs(residual)<6
    if good.sum()<3 or weights[good].sum()<.55*weights.sum():
        return None
    angle=centre+np.average(residual[good],weights=weights[good])
    return round(float((angle+45)%90-45),1)


def process(model, f):
    start = time.monotonic()
    img = cv2.imdecode(np.frombuffer(f["jpeg"], np.uint8),
                       cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if img is None:
        raise ValueError("Invalid JPEG")
    rot = f["rotation"] or 0
    if rot:
        img = cv2.rotate(img, {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                               270: cv2.ROTATE_90_COUNTERCLOCKWISE}[rot])
    h,w = img.shape[:2]
    raw=cv2.imencode(".jpg",img,[cv2.IMWRITE_JPEG_QUALITY,90])[1].tobytes()
    with hub.cv:
        if hub.reference and (hub.previous is None or start-hub.previous>=1 or
                (hub.live and (f["seq"]<=hub.live[1]["seq"] or rot!=hub.live[1]["rotation"] or
                               (w,h)!=(hub.live[1]["width"],hub.live[1]["height"])))):
            hub.reset(hub.task,hub.target)
        if hub.pending:
            model.reset()
            hub.pending=False
        generation=hub.session
    d = model.update(img)
    tilt=estimate_tilt(img,d["bbox"]) if d["visible"] else None
    d.update(tilt_deg=tilt,tilt_valid=tilt is not None,
             is_level=None if tilt is None else abs(tilt)<=3,
             tilt_direction=None if tilt is None else "clockwise" if tilt>0 else "counterclockwise" if tilt<0 else "level")
    d.update({k:f.get(k) for k in ("seq","mono_ms","epoch_ms","frame_age_ms","fetch_ms","rotation")})
    d.update(width=w, height=h, clipped=False)
    if d["visible"]:
        x,y,bw,bh = d["bbox"]
        d["clipped"] = min(x,y,w-x-bw,h-y-bh) <= 1
        if d["clipped"]:
            d.update(ready_to_record=False, action_hint="adjust_or_hold")
    age = f.get("frame_age_ms")
    trusted = (vc.trusted_target(d) and age is not None and 0 <= age < 250
               and d["laplacian_var"] >= 20)
    d.update(face_pose.measure(img, d, generation, trusted))
    d["inference_ms"] = round((time.monotonic()-start)*1000,2)
    if d["visible"]:
        cv2.rectangle(img,(x,y),(x+bw-1,y+bh-1),(50,235,88),2)
        cv2.circle(img,tuple(map(round,d["center_px"])),5,(0,0,255),-1)
        label="Tilt --" if tilt is None else f"Tilt {tilt:+.1f} deg"
        origin=(max(2,min(x,w-180)),y-9 if y>32 else min(h-6,y+bh+24))
        for colour,thickness in [((0,0,0),4),((80,245,255),2)]:
            cv2.putText(img,label,origin,cv2.FONT_HERSHEY_SIMPLEX,.65,colour,thickness,cv2.LINE_AA)
    draw_face(img, d)
    cv2.drawMarker(img,(w//2,h//2),(255,255,0),cv2.MARKER_CROSS,22,2)
    overlay=cv2.imencode(".jpg",img,[cv2.IMWRITE_JPEG_QUALITY,82])[1].tobytes()
    with hub.cv:
        if generation!=hub.session:
            raise ValueError("target changed during processing")
        hub.publish(start,d,raw,overlay)
    return start,d,overlay


def invalidate():
    global latest
    latest = None
    hub.invalidate()


def receive(client, model):
    global latest
    prev = None
    last_print = 0
    last_clock_try = 0
    def event(ev):
        if ev.get("event") in INVALID_EVENTS:
            invalidate()
            time.sleep(.15)
    while True:
        feed = FrameFeed(client,poll_interval=.005,status_timeout=1,stale_seconds=1,on_event=event)
        for f in feed.iter_frames():
            if feed.clock_offset_ms is None and time.monotonic()-last_clock_try>=2.0:
                last_clock_try = time.monotonic()
                try:
                    hr, health = client.health(timeout=0.5)
                    if hr.error is None and hr.status == 200 and isinstance(health, dict):
                        feed.clock_offset_ms = int(health["clock"]["epoch_ms"]) - int(time.time()*1000)
                except Exception:
                    pass
            seq = f["seq"]
            if stale_frame(f):
                invalidate()
                continue
            if duplicate_frame(f, prev):
                continue
            if (not latest or time.monotonic()-latest[0]>=1 or
                    seq<=prev[0] or f["rotation"]!=prev[2]):
                model.reset()
            prev = seq,f["mono_ms"],f["rotation"]
            try:
                latest = process(model,f)
            except (cv2.error, ValueError, KeyError) as exc:
                invalidate()
                print("Invalid frame",exc)
                continue
            if time.monotonic()-last_print>.5:
                last_print = time.monotonic()
                d = latest[1]
                print(seq,d["state"],"dx",d["dx_px"],"dy",d["dy_px"])
        invalidate()
        print("Reconnecting to MiniCam...")
        time.sleep(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("host",nargs="?")
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--http-port",type=int,default=RESULT_PORT)
    vc.arguments(parser)
    args = parser.parse_args()
    configure(args)
    host = args.host or input("拍摄手机 IP 地址 > ").strip()
    if not host:
        parser.error("Camera IP required")
    cv2.setNumThreads(2)
    model = YoloVit()
    with result_server(args.http_port):
        print(f"打开 http://127.0.0.1:{args.http_port}/   Ctrl+C 停止")
        try:
            receive(MiniCamClient(host,args.port),model)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
