"""On-device MiniCam receiver and loopback-only viewfinder."""
import argparse
from contextlib import contextmanager
from pathlib import Path
import vision_contract as vc
from face_pose import Calibration, FacePose, draw_face, empty_pose
from roi_marked_detector import MarkedObjectRegistry, ManualRoiController
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np
from minicam_lib import FrameFeed, MiniCamClient
from yolo_vit import ProductTracker as YoloVit

PAGE = """<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>SmartCapture · 双机检测与手动框选</title>
<style>body{background:#10151b;color:white;font:14px system-ui;margin:0;text-align:center}
header{padding:10px;color:#7ce6bf;font-weight:600}
.bar{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;padding:0 8px 8px}
button{background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:6px;padding:6px 10px;font-size:13px;cursor:pointer}
button.on{background:#f59e0b;color:#0f172a;border-color:#fbbf24;font-weight:600}
button.pri{background:#2563eb;border-color:#3b82f6}
.stage{position:relative;display:inline-block;max-width:100%;touch-action:none}
.stage img{max-height:66vh;max-width:100%;display:block;margin:auto;user-select:none;-webkit-user-drag:none}
.sel{position:absolute;border:2px dashed #facc15;background:rgba(250,204,21,0.18);pointer-events:none;display:none}
p{font-variant-numeric:tabular-nums;margin:8px;padding:0 10px}
.dets{max-width:520px;margin:4px auto;text-align:left;background:#16202c;border-radius:8px;padding:8px 10px;font-size:12.5px}
small{color:#adbdca}</style>
<header>SmartCapture · 视觉检测与手动框选</header>
<div class="bar">
  <button id="bDraw">✏️ 手动框选识别</button>
  <select id="selMode" style="background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:6px;padding:5px 8px;font-size:12.5px">
    <option value="all_faces">三面全识别(正+顶+侧)</option>
    <option value="front_face">框选正面</option>
    <option value="top_face">框选顶面</option>
    <option value="side_face">框选侧面</option>
    <option value="object">锁定主物体</option>
  </select>
  <button id="bClear" style="display:none">✕ 取消框选</button>
  <button id="bMark" class="pri">🏷️ 标记框内物体</button>
</div>
<div class="stage" id="stage"><img hidden id="img"><div class="sel" id="sel"></div></div>
<p id="info">连接中…</p>
<p id="trend" style="color:#7dd3fc;font-size:12px;margin:2px 8px"></p>
<div class="dets" id="dets" style="display:none"></div>
<small>开启「手动框选识别」后在画面上拖拽画框，可同时框选正面、顶面与侧面，并显示三面几何中心与面间移动趋势参考</small>
<script>
const img=document.getElementById('img'),info=document.getElementById('info'),
      trend=document.getElementById('trend'),selMode=document.getElementById('selMode'),
      dets=document.getElementById('dets'),stage=document.getElementById('stage'),
      sel=document.getElementById('sel'),bDraw=document.getElementById('bDraw'),
      bClear=document.getElementById('bClear'),bMark=document.getElementById('bMark');
let drawOn=false,dragging=false,sPt=null;
bDraw.onclick=()=>{drawOn=!drawOn;bDraw.classList.toggle('on',drawOn);bDraw.textContent=drawOn?'✏️ 拖拽画框中(点此退出)':'✏️ 手动框选识别';};
bClear.onclick=async()=>{drawOn=false;bDraw.classList.remove('on');bDraw.textContent='✏️ 手动框选识别';
  await fetch('/vision/roi',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'clear'})});};
bMark.onclick=async()=>{const name=prompt('输入要标记的物体名称：','目标物体');if(name===null)return;
  await fetch('/vision/marked/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});};
function ptOf(e){const r=img.getBoundingClientRect();return{x:Math.max(0,Math.min(1,(e.clientX-r.left)/Math.max(1,r.width))),y:Math.max(0,Math.min(1,(e.clientY-r.top)/Math.max(1,r.height))),r};}
stage.addEventListener('pointerdown',e=>{if(!drawOn||img.hidden)return;e.preventDefault();dragging=true;sPt=ptOf(e);stage.setPointerCapture(e.pointerId);sel.style.display='block';});
stage.addEventListener('pointermove',e=>{if(!dragging)return;const p=ptOf(e),r=p.r;
  const x0=Math.min(sPt.x,p.x)*r.width,y0=Math.min(sPt.y,p.y)*r.height,w=Math.abs(p.x-sPt.x)*r.width,h=Math.abs(p.y-sPt.y)*r.height;
  sel.style.left=x0+'px';sel.style.top=y0+'px';sel.style.width=w+'px';sel.style.height=h+'px';});
async function endDrag(e){if(!dragging)return;dragging=false;sel.style.display='none';try{stage.releasePointerCapture(e.pointerId)}catch(_){}
  const p=ptOf(e),nx=Math.min(sPt.x,p.x),ny=Math.min(sPt.y,p.y),nw=Math.abs(p.x-sPt.x),nh=Math.abs(p.y-sPt.y);
  if(nw<0.04||nh<0.04)return;
  await fetch('/vision/roi',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'set',bbox_norm:[nx,ny,nw,nh],follow_mode:selMode.value||'all_faces'})});}
stage.addEventListener('pointerup',endDrag);stage.addEventListener('pointercancel',endDrag);
async function poll(){
 try{
  const r=await fetch('/result.json',{signal:AbortSignal.timeout(1500)});
  const d=await r.json();
  if(d.seq==null){img.hidden=true;info.textContent='等待拍摄端更新画面';trend.textContent='';}
  else{
   img.hidden=false;img.src='/frame.jpg?'+Date.now();
   bClear.style.display=d.roi_mode?'inline-block':'none';
   trend.textContent=d.face_transition_summary||d.roi_transition_summary||'';
   if(d.roi_mode){
     info.textContent=(d.roi_verdict_text||'框选识别中')+(d.dx_px!=null?'  Δx '+d.dx_px+' Δy '+d.dy_px:'');
     const list=d.roi_detections||[];
     dets.style.display='block';
     dets.innerHTML=list.length?('<b>框内模型识别 ('+list.length+'个):</b><br>'+list.map((o,i)=>'#'+(i+1)+' '+o.label+' · 置信 '+(o.confidence*100).toFixed(0)+'% · 占框 '+o.area_pct+'%').join('<br>')):'框内暂未识别到明显物体';
   }else{
     dets.style.display='none';
     info.textContent=d.visible?('Δx '+d.dx_px+'　Δy '+d.dy_px+'　'+(d.cuboid_face_summary||'')+'　'+(d.clipped?'贴边，请留白':d.state==='tracked'?'跟踪中':'已检测')):'搜索商品中';
   }
  }
 }catch(e){img.hidden=true;info.textContent='本机检测服务未连接';trend.textContent='';}
 setTimeout(poll,110)
}
poll()
</script></html>""".encode()

RESULT_PORT = 8091
hub=vc.Observations()
face_pose=FacePose()
roi_lock=threading.Lock()
marked_registry=MarkedObjectRegistry(Path(__file__).resolve().parent/"marked_objects.json")
roi_ctrl=ManualRoiController(marked_registry)
latest_raw_bgr=None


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


class _ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


@contextmanager
def result_server(port=RESULT_PORT):
    global latest
    latest=None
    with _ReusableHTTPServer(("127.0.0.1",port),View) as server:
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
        if self.path == "/vision/tracking":
            try:
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n)) if 0 < n <= 4096 else {}
            except Exception as exc:
                return self.send_json(400, {"ok": False, "error": str(exc)})
            enable = bool(body.get("enable", True))
            with hub.cv:
                hub.udp_enabled = enable
                if not enable and hub.sock:
                    try:
                        stop_pkt = {"type": "vision_feedback", "version": hub.feedback_version, "visible": False, "valid": False, "dx": None, "dy": None}
                        hub.sock.sendto(json.dumps(stop_pkt).encode(), hub.endpoint)
                        hub.sock.sendto(json.dumps({"msg_type": "tracking", "enable": False}).encode(), hub.endpoint)
                        hub.sock.sendto(json.dumps({"msg_type": "stop"}).encode(), hub.endpoint)
                    except OSError:
                        pass
            return self.send_json(200, {"ok": True, "tracking_enabled": enable})
        if self.path in ("/vision/roi", "/vision/marked/sync", "/vision/marked/add", "/vision/marked/delete"):
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if not 0 < n <= 2 * 1024 * 1024:
                    raise ValueError("bad length")
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict):
                    raise ValueError("bad body")
            except (ValueError, TypeError) as exc:
                return self.send_json(400, {"ok": False, "error": str(exc)})
            with roi_lock:
                if self.path == "/vision/roi":
                    action = str(body.get("action", "set")).lower()
                    if action == "clear":
                        st = roi_ctrl.clear_roi()
                    else:
                        bn = body.get("bbox_norm")
                        if not isinstance(bn, list) or len(bn) != 4:
                            return self.send_json(400, {"ok": False, "error": "bbox_norm required"})
                        st = roi_ctrl.set_roi_norm(
                            bn,
                            only_follow_when_marked=bool(body.get("only_follow_when_marked", False)),
                            follow_mode=body.get("follow_mode"),
                            ttl_s=float(body.get("ttl_s", 5.0)),
                        )
                    return self.send_json(200, {"ok": True, "roi": st, "marked_objects": marked_registry.list_public()})
                if self.path == "/vision/marked/sync":
                    items = body.get("items")
                    if not isinstance(items, list):
                        return self.send_json(400, {"ok": False, "error": "items list required"})
                    marked_registry.replace_all(items)
                    roi_ctrl.frame_cnt = 0  # 强制下一帧立刻重新核验
                    return self.send_json(200, {"ok": True, "count": len(marked_registry.items), "roi": roi_ctrl.status()})
                if self.path == "/vision/marked/add":
                    if latest_raw_bgr is None:
                        return self.send_json(409, {"ok": False, "error": "NO_FRAME"})
                    bn = body.get("bbox_norm")
                    h, w = latest_raw_bgr.shape[:2]
                    if isinstance(bn, list) and len(bn) == 4:
                        px_box = [bn[0] * w, bn[1] * h, bn[2] * w, bn[3] * h]
                    elif roi_ctrl.last_verify.get("roi_model_bbox"):
                        px_box = list(roi_ctrl.last_verify["roi_model_bbox"])
                    elif roi_ctrl.cur_box is not None:
                        px_box = list(roi_ctrl.cur_box)
                    else:
                        return self.send_json(400, {"ok": False, "error": "bbox_norm required"})
                    try:
                        item = marked_registry.add_from_frame(str(body.get("name", "")), latest_raw_bgr, px_box, note=str(body.get("note", "")))
                    except Exception as exc:
                        return self.send_json(400, {"ok": False, "error": str(exc)})
                    roi_ctrl.frame_cnt = 0
                    return self.send_json(200, {"ok": True, "item": item, "marked_objects": marked_registry.list_public(), "roi": roi_ctrl.status()})
                if self.path == "/vision/marked/delete":
                    marked_registry.delete(str(body.get("id", "")))
                    roi_ctrl.frame_cnt = 0
                    return self.send_json(200, {"ok": True, "marked_objects": marked_registry.list_public(), "roi": roi_ctrl.status()})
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
        elif path == "/vision/tracking":
            return self.send_json(200, {"ok": True, "tracking_enabled": bool(hub.udp_enabled)})
        elif path == "/vision/roi":
            with roi_lock:
                payload = {"ok": True, "roi": roi_ctrl.status(), "marked_objects": marked_registry.list_public()}
            return self.send_json(200, payload)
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
    global latest_raw_bgr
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
    latest_raw_bgr = img.copy()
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
    with roi_lock:
        d = roi_ctrl.update(img, detector_model=model) if roi_ctrl.active else None
    if d is None:
        d = model.update(img)
    elif hub.udp_enabled and d.get("visible") and d.get("dx") is not None and d.get("dy") is not None:
        # 一旦触发机械臂实际开始运动（偏移超出死区且正在下发跟拍），立即撤销手动框不再长期留在画面中
        if roi_ctrl.frame_cnt >= 2 and (abs(float(d["dx"])) > 0.06 or abs(float(d["dy"])) > 0.06):
            with roi_lock:
                roi_ctrl.clear_roi()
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
    if d.get("roi_mode") and d.get("roi_bbox"):
        rx, ry, rw, rh = [int(v) for v in d["roi_bbox"]]
        rcol = (50, 235, 88) if d.get("roi_contains_marked") else (0, 215, 255)
        cv2.rectangle(img, (rx, ry), (rx + rw - 1, ry + rh - 1), rcol, 2)
        for idx_o, det_o in enumerate(d.get("roi_detections") or []):
            mx, my, mw, mh = [int(v) for v in det_o["bbox"]]
            ocol = (50, 235, 88) if (det_o.get("marked_match") or idx_o == 0) else (80, 200, 255)
            cv2.rectangle(img, (mx, my), (mx + mw - 1, my + mh - 1), ocol, 2)
            cv2.putText(img, f"#{idx_o+1} {int(det_o.get('confidence',0)*100)}%",
                        (mx + 2, max(12, my - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, ocol, 1, cv2.LINE_AA)
        if d["visible"]:
            cv2.circle(img, tuple(map(round, d["center_px"])), 5, (0, 0, 255), -1)
    elif d["visible"]:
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
