"""YOLOv8n single product detection + conservative contour refinement + VitTrack."""
import os
import cv2
import numpy as np
from pathlib import Path
if __package__:
    from .box_tracker import position, _iou
else:
    from box_tracker import position, _iou

MODELS = Path(__file__).resolve().parent / "models"
SIZE = 224


def refine(frame, box):
    x,y,w,h = box
    x0,y0 = max(0,x-w//6),max(0,y-h//6)
    roi = frame[y0:y+h+h//6,x0:x+w+w//6]
    gray = cv2.cvtColor(roi,cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray,(5,5),0),42,120)
    edges = cv2.morphologyEx(edges,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8))
    contours,_ = cv2.findContours(edges,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    best, corrected = .64, box
    for contour in contours:
        if cv2.contourArea(contour) < .48*w*h:
            continue
        hull = cv2.convexHull(contour)
        polygon = cv2.approxPolyDP(hull,.024*cv2.arcLength(hull,True),True)
        if not 4 <= len(polygon) <= 6:
            continue
        a,b,c,d = cv2.boundingRect(hull)
        proposal = (x0+a,y0+b,c,d)
        score = _iou(proposal,box)
        if score > best and cv2.contourArea(hull) > .65*c*d:
            best,corrected = score,proposal
    return corrected


class YoloVit:
    def __init__(self, threshold=.16, refresh=18):
        self.net = cv2.dnn.readNetFromONNX(np.fromfile(MODELS/'carton.onnx',dtype=np.uint8))
        self.vit = cv2.TrackerVit_Params()
        self.vit.net = os.path.relpath(MODELS/'vit.onnx')
        self.threshold,self.refresh = threshold,refresh
        self.reset()

    def reset(self,custom_bbox=None):
        self.tracker = None
        self.pending = custom_bbox
        self.size = None
        self.age = 0
        self.stable = 0
        self.last = None

    def candidates(self, frame):
        height,width = frame.shape[:2]
        scale = SIZE/max(width,height)
        nw,nh = max(1,round(width*scale)),max(1,round(height*scale))
        left,top = (SIZE-nw)//2,(SIZE-nh)//2
        padded = np.full((SIZE,SIZE,3),114,np.uint8)
        padded[top:top+nh,left:left+nw] = cv2.resize(frame,(nw,nh))
        self.net.setInput(cv2.dnn.blobFromImage(padded,1/255,swapRB=True))
        out = self.net.forward()[0].T
        boxes,scores = [],[]
        for cx,cy,bw,bh,prob in out[out[:,4]>=self.threshold]:
            x,x1 = np.clip(np.rint((np.array([cx-bw/2,cx+bw/2])-left)*width/nw),0,width).astype(int)
            y,y1 = np.clip(np.rint((np.array([cy-bh/2,cy+bh/2])-top)*height/nh),0,height).astype(int)
            if min(x1-x,y1-y)>=12:
                boxes.append(tuple(map(int,(x,y,x1-x,y1-y))))
                scores.append(float(prob))
        keep = cv2.dnn.NMSBoxes(boxes,scores,self.threshold,.5)
        return [(boxes[i],scores[i]) for i in keep]

    def detect(self, frame, prior=None):
        valid = [(box,score) for box,score in self.candidates(frame)
                 if prior is None or _iou(box,prior)>.25]
        if not valid:
            return None,0.
        box,score = max(valid,key=lambda pair:pair[1]+(_iou(prior,pair[0]) if prior else 0))
        return refine(frame,box),score

    def keep_tracking(self, frame, box, conf):
        return False

    def update(self, image):
        frame = cv2.cvtColor(image,cv2.COLOR_GRAY2BGR) if image.ndim==2 else image
        h,w = frame.shape[:2]
        if self.size and self.size!=(w,h):
            self.reset()
        self.size = (w,h)
        box,conf,state = None,0.,'searching'
        if self.tracker is not None:
            ok,rect = self.tracker.update(frame)
            score = self.tracker.getTrackingScore()
            x,y,bw,bh = rect
            left,top = max(x,0),max(y,0)
            rect = (left,top,min(w,x+bw)-left,min(h,y+bh)-top)
            if (ok and .32<=score<=1 and min(rect[2:])>8
                    and rect[2]*rect[3] >= .70*bw*bh and _iou(rect,self.last)>.15):
                box,conf,state = rect,float(score),'tracked'
        if box is None or self.age>=self.refresh:
            if self.pending:
                box,conf,state = self.pending,1.,'manual'
                self.pending = None
            else:
                found,prob = self.detect(frame,box)
                if found or box is None or not self.keep_tracking(frame,box,conf):
                    box,conf = found,prob
                    state = 'detected' if box else 'searching'
            if state != 'tracked':
                self.tracker = None
                self.age = 0
                if box:
                    self.tracker = cv2.TrackerVit_create(self.vit)
                    self.tracker.init(frame,box)
        result = position(box,w,h)
        sharp = 0.
        if box:
            x,y,bw,bh = box
            roi = cv2.cvtColor(frame[y:y+bh,x:x+bw],cv2.COLOR_BGR2GRAY)
            sharp = float(cv2.Laplacian(roi,cv2.CV_64F).var())
            self.age += 1
        self.stable = self.stable+1 if box and self.last and _iou(self.last,box)>.85 else 0
        self.last = box
        ready = bool(result['in_center_60'] and self.stable>=4 and sharp>=20)
        return dict(**result,confidence=round(conf,5),laplacian_var=round(sharp,2),
                    state=state,ready_to_record=ready,
                    action_hint='wait' if not box else 'ready' if ready else 'adjust_or_hold')



class ProductTracker(YoloVit):
    """Keep one product identity across exits. Reset explicitly to change products."""
    _face_cascade = None
    _face_cascade_loaded = False

    @classmethod
    def _get_face_cascade(cls):
        if cls._face_cascade_loaded:
            return cls._face_cascade
        cls._face_cascade_loaded = True
        candidates = []
        haar_dir = getattr(getattr(cv2, "data", None), "haarcascades", "")
        if haar_dir:
            candidates.append(Path(haar_dir) / "haarcascade_frontalface_default.xml")
        # Termux/本地打包路径兜底
        here = Path(__file__).resolve().parent
        candidates.extend([
            here / "deps/local/data/data/com.termux/files/usr/share/opencv5/haarcascades/haarcascade_frontalface_default.xml",
            here / "deps/local/data/data/com.termux/files/usr/share/opencv4/haarcascades/haarcascade_frontalface_default.xml",
        ])
        for p in candidates:
            try:
                if p.is_file():
                    c = cv2.CascadeClassifier(str(p))
                    if not c.empty():
                        cls._face_cascade = c
                        break
            except Exception:
                pass
        return cls._face_cascade

    def reset(self, custom_bbox=None):
        super().reset(custom_bbox)
        self.memory_box = self.adaptive = None
        self.missed = 0
        self.hue = None
        self.source = "none"
        self.recent=[]
        self.zoom_scale = 2
        self.search_count = 0
        self.weak_count = 0
        self.reference = None
        self.side_reference = None
        self.side_votes = 0
        self.prev_gray = self.prev_desc = None
        self.flow_steps=0
        self.front_area = None
        self.transition = None
        self.transition_votes = 0
        self.transition_left = 0
        self.candidate = None
        self.hits = 0
        self.filtered = None
        self.reason = 'search'
        self.match = None
        self._person_zones = []
        self._face_tick = 0

    def _update_person_zones(self, frame):
        """每 4 帧轻量检测一次人脸，并外推人脸+躯干禁检区，彻底防止误把人当盒子。"""
        self._face_tick += 1
        if self._face_tick % 4 != 1:
            return
        cascade = self._get_face_cascade()
        if cascade is None:
            self._person_zones = []
            return
        h, w = frame.shape[:2]
        scale = min(1.0, 200.0 / max(1, max(h, w)))
        small = cv2.resize(frame, (max(32, int(w * scale)), max(32, int(h * scale)))) if scale < 1.0 else frame
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.18, minNeighbors=4, minSize=(18, 18))
        zones = []
        for fx, fy, fw, fh in faces:
            x, y, bw, bh = fx / scale, fy / scale, fw / scale, fh / scale
            # 人脸框本身
            zones.append((int(max(0, x - 0.35 * bw)), int(max(0, y - 0.30 * bh)),
                          int(bw * 1.70), int(bh * 1.65)))
            # 人脸正下方肩膀与上身躯干
            zones.append((int(max(0, x - 1.35 * bw)), int(max(0, y + 0.70 * bh)),
                          int(bw * 3.70), int(min(h, bh * 4.5))))
        self._person_zones = zones

    def _in_person_zone(self, box):
        if not self._person_zones:
            return False
        bx, by, bw, bh = box
        cx, cy = bx + bw * 0.5, by + bh * 0.5
        for zx, zy, zw, zh in self._person_zones:
            if zx <= cx <= zx + zw and zy <= cy <= zy + zh:
                return True
            if _iou(box, (zx, zy, zw, zh)) > 0.25:
                return True
        return False

    @staticmethod
    def color_stats(frame, box):
        """分析框内色彩饱和度、多色丰富度与亮度：提升彩色印刷盒召回，同时抑制黑/灰衣服误检。"""
        x, y, w, h = box
        if w < 8 or h < 8:
            return 0.0, 0, 128.0
        mx, my = int(w * 0.12), int(h * 0.12)
        roi = frame[y+my:max(y+my+4, y+h-my), x+mx:max(x+mx+4, x+w-mx)]
        if roi.size == 0:
            return 0.0, 0, 128.0
        small = cv2.resize(roi, (28, 28), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        sat_mask = (hsv[:, :, 1] >= 58) & (hsv[:, :, 2] >= 48)
        colorful_ratio = float(sat_mask.mean())
        hue_bins = 0
        if colorful_ratio >= 0.08:
            hues = hsv[:, :, 0][sat_mask] // 15  # 12 个色相区间
            counts = np.bincount(hues, minlength=12)
            hue_bins = int(np.sum(counts >= max(8, int(0.06 * hues.size))))
        mean_v = float(hsv[:, :, 2].mean())
        return colorful_ratio, hue_bins, mean_v

    @staticmethod
    def signature(frame, box):
        x,y,w,h = box
        crop = frame[y+h//8:y+h-h//8,x+w//8:x+w-w//8]
        small = cv2.resize(crop,(48,48),interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small,cv2.COLOR_BGR2HSV)
        # Ignore hue of near-neutral pixels.
        hsv[:,:,0][hsv[:,:,1]<40] = 0
        hist = cv2.calcHist([hsv],[0,1,2],None,[12,4,4],[0,180,0,256,0,256])
        gray = cv2.resize(cv2.cvtColor(small,cv2.COLOR_BGR2GRAY),(12,12),interpolation=cv2.INTER_AREA)
        pattern = gray.astype(np.float32)-gray.mean()
        return np.sqrt(hist/hist.sum()),pattern/max(1.,np.linalg.norm(pattern)),w/h

    def similarity(self, frame, box):
        if self.reference is None:
            return 1.
        return self._score_signature(box, self.signature(frame, box))

    def _score_signature(self, box, signature):
        # Reuse pixel features only. Scores depend on the current tracker state.
        if self.reference is None:
            return 1.
        score=self.compare(self.reference, signature)
        # A recent view can support local motion, never replace the original identity.
        if (self.adaptive is not None and self.memory_box and self.missed<=12
                and _iou(box,self.memory_box)>.38 and score>=.39):
            score=max(score,min(.59,self.compare(self.adaptive,signature)-.09))
        if self.side_reference is not None:
            side=self.compare(self.side_reference,signature)
            score=max(score,side-.025)
        if self.transition is not None and self.last and _iou(box,self.last)>.45:
            score=max(score,self.compare(self.transition,signature)-.06)
        return score

    def update_transition(self,frame,old,raw,d):
        # Short-lived support only. Never use it to initiate a track after loss.
        if self.transition is not None:
            self.transition_left-=1
            if self.transition_left<=0 or old is None or _iou(old,raw)<.45:
                self.transition=None
            return
        if self.side_reference is not None or not self.front_area:
            return
        stable=(old is not None and _iou(old,raw)>.78 and d['state']=='tracked'
                and d['confidence']>.80 and .53<=self.match<.70
                and max(abs(d["dx"]),abs(d["dy"]))<.20
                and .045<raw[2]*raw[3]/self.front_area<.48)
        self.transition_votes=self.transition_votes+1 if stable else 0
        if self.transition_votes>=6:
            self.transition=self.signature(frame,raw)
            self.transition_left=36
            self.transition_votes=0

    @staticmethod
    def compare(reference, signature):
        a,b,r=reference
        c,d,s=signature
        shape = min(r/s,s/r)
        if shape < .58:
            # Side faces can be much narrower. Require matching colour instead.
            colour=float(np.sum(a*c))
            if shape<.055 or colour<.55:
                return 0.
            return min(1.,.78*colour+.12*shape+.1*max(0.,float(np.sum(b*d))))
        return min(1.,float(.65*np.sum(a*c)+.20*max(0.,np.sum(b*d))+.15*shape))

    @staticmethod
    def interior(box,w,h):
        x,y,bw,bh = box
        return min(x,w-x-bw)>.006*w and min(y,h-y-bh)>.006*h

    def learn_colour(self, frame, box):
        x,y,w,h=box
        hsv=cv2.cvtColor(frame[y:y+h,x:x+w],cv2.COLOR_BGR2HSV)
        hues=hsv[:,:,0][(hsv[:,:,1]>75)&(hsv[:,:,2]>55)]
        if len(hues)<.18*w*h:
            return
        hist=np.bincount(hues,minlength=180)
        counts=sum(np.roll(hist,k) for k in range(-7,8))
        if counts.max()>.15*w*h:
            self.hue=int(counts.argmax())

    def side_regions(self, frame, colour=True):
        # Work at camera resolution, retaining narrow edges lost at 224 px.
        h,w=frame.shape[:2]
        if colour and self.hue is not None:
            hsv=cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)
            dist=np.abs(hsv[:,:,0].astype(np.int16)-self.hue)
            mask=((np.minimum(dist,180-dist)<13)&(hsv[:,:,1]>55)&(hsv[:,:,2]>45)).astype(np.uint8)*255
        else:
            gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
            mask=cv2.Canny(cv2.GaussianBlur(gray,(3,3),0),35,105)
        mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8),iterations=2)
        contours,_=cv2.findContours(mask,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
        for contour in sorted(contours,key=cv2.contourArea,reverse=True)[:16]:
            box=cv2.boundingRect(contour)
            x,y,bw,bh=box
            if min(bw,bh)<10 or bw*bh<.0025*w*h or not self.interior(box,w,h):
                continue
            if cv2.contourArea(contour)<.53*bw*bh:
                continue
            poly=cv2.approxPolyDP(cv2.convexHull(contour),.025*cv2.arcLength(contour,True),True)
            if 4<=len(poly)<=7:
                yield box

    def salient_color_boxes(self, frame):
        """补充检测高饱和度/彩色矩形商品盒（弥补 carton.onnx 偏向单色快递箱、对彩色印刷盒偏弱的问题）。"""
        h, w = frame.shape[:2]
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        ycrcb = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)
        # 剔除肤色区间，只保留彩色高饱和前景块
        skin = ((ycrcb[:, :, 0] > 45) & (ycrcb[:, :, 1] >= 133) & (ycrcb[:, :, 1] <= 173)
                & (ycrcb[:, :, 2] >= 77) & (ycrcb[:, :, 2] <= 127))
        sat_mask = ((hsv[:, :, 1] >= 72) & (hsv[:, :, 2] >= 52) & (~skin)).astype(np.uint8) * 255
        sat_mask = cv2.morphologyEx(sat_mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        sat_mask = cv2.morphologyEx(sat_mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
        contours, _ = cv2.findContours(sat_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
            x, y, bw, bh = cv2.boundingRect(c)
            area_r = (bw * bh) / max(1, w * h)
            if min(bw, bh) < 16 or not (0.008 <= area_r <= 0.36):
                continue
            if max(bw / max(1, bh), bh / max(1, bw)) > 4.2:
                continue
            # 必须完整位于画面内（不贴边），且轮廓饱满近似矩形
            if x <= 4 or y <= 4 or x + bw >= w - 4 or y + bh >= h - 4:
                continue
            hull = cv2.convexHull(c)
            hull_area = cv2.contourArea(hull)
            if hull_area < 0.72 * bw * bh:
                continue
            poly = cv2.approxPolyDP(hull, 0.04 * cv2.arcLength(hull, True), True)
            if not (4 <= len(poly) <= 6):
                continue
            # 与四周背景具备显著色彩对比且有清晰盒边
            pad = max(4, min(bw, bh) // 6)
            x0, y0 = max(0, x - pad), max(0, y - pad)
            x1, y1 = min(w, x + bw + pad), min(h, y + bh + pad)
            inner = frame[y:y+bh, x:x+bw].mean(axis=(0, 1))
            rim = frame[y0:y1, x0:x1]
            rim_px = max(1, rim.shape[0] * rim.shape[1] - bw * bh)
            border = (rim.sum(axis=(0, 1), dtype=float) - inner * bw * bh) / rim_px
            if float(np.linalg.norm(inner - border)) < 38.0:
                continue
            edge_sup = self.box_border_support(frame, (x, y, bw, bh))
            if edge_sup < 0.42:
                continue
            yield (x, y, bw, bh), min(0.52, 0.32 + 0.25 * edge_sup)

    def centre_rectangles(self,frame):
        # Search at native resolution with small kernels so thin sides stay separate.
        h,w=frame.shape[:2]
        gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
        blur=cv2.GaussianBlur(gray,(3,3),0)
        edges=cv2.Canny(blur,24,76)
        for size in (3,7):
            mask=cv2.morphologyEx(edges,cv2.MORPH_CLOSE,np.ones((size,size),np.uint8))
            contours,_=cv2.findContours(mask,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
            for c in contours:
                x,y,bw,bh=cv2.boundingRect(c)
                if min(bw,bh)<12 or bw*bh<.0025*w*h or bw*bh>.25*w*h:
                    continue
                if abs(x+bw/2-w/2)>.13*w or abs(y+bh/2-h/2)>.15*h:
                    continue
                if min(x,y,w-x-bw,h-y-bh)<5 or cv2.contourArea(c)<.60*bw*bh:
                    continue
                hull=cv2.convexHull(c)
                poly=cv2.approxPolyDP(hull,.035*cv2.arcLength(hull,True),True)
                if 4<=len(poly)<=6:
                    yield x,y,bw,bh

    @staticmethod
    def skin_ratio(frame, box):
        """YCrCb 核心区肤色占比估计：检查框内中心 64% 区域，过滤人脸/手掌/手臂同时不误杀手持商品盒。"""
        x,y,w,h = box
        if w < 8 or h < 8:
            return 0.0
        mx, my = int(w * 0.18), int(h * 0.18)
        roi = frame[y+my:max(y+my+4, y+h-my), x+mx:max(x+mx+4, x+w-mx)]
        if roi.size == 0:
            return 0.0
        small = cv2.resize(roi, (28, 28), interpolation=cv2.INTER_AREA)
        ycrcb = cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb)
        cr, cb = ycrcb[:, :, 1], ycrcb[:, :, 2]
        mask = (ycrcb[:, :, 0] > 45) & (cr >= 133) & (cr <= 173) & (cb >= 77) & (cb <= 127)
        return float(mask.mean())

    @staticmethod
    def box_border_support(frame, box):
        """检查候选框四边附近是否存在清晰直线/轮廓边缘，抑制衣服躯干等软边缘误检。"""
        h, w = frame.shape[:2]
        x, y, bw, bh = box
        pad = max(3, min(bw, bh) // 12)
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(w, x + bw + pad), min(h, y + bh + pad)
        roi = frame[y0:y1, x0:x1]
        if min(roi.shape[:2]) < 12:
            return 0.0
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 32, 96)
        edges = cv2.dilate(edges, np.ones((3, 3), np.uint8))
        rx, ry = x - x0, y - y0
        eh, ew = edges.shape
        t = edges[max(0, ry - 2):min(eh, ry + 3), rx:min(ew, rx + bw)].max(axis=0).mean() / 255.0 if bw > 0 else 0.0
        b = edges[max(0, ry + bh - 3):min(eh, ry + bh + 2), rx:min(ew, rx + bw)].max(axis=0).mean() / 255.0 if bw > 0 else 0.0
        l = edges[ry:min(eh, ry + bh), max(0, rx - 2):min(ew, rx + 3)].max(axis=1).mean() / 255.0 if bh > 0 else 0.0
        r = edges[ry:min(eh, ry + bh), max(0, rx + bw - 3):min(ew, rx + bw + 2)].max(axis=1).mean() / 255.0 if bh > 0 else 0.0
        sides = sorted((float(t), float(b), float(l), float(r)))
        return 0.5 * (sides[1] + sides[2])

    def detect(self,frame,prior=None):
        h,w=frame.shape[:2]
        anchor=prior if prior is not None else self.last
        if not anchor:
            self._update_person_zones(frame)
        options=[]
        self.reason='no_match'
        proposals=self.candidates(frame)
        self.proposals=[(b,round(p,3)) for b,p in proposals[:4]]
        self.search_count+=1

        def consider(rect,prob,source):
            x,y,bw,bh=rect
            area_r = (bw * bh) / max(1, w * h)
            small=area_r<.012
            # 过滤过小噪点与占满画面的大块躯干/背景墙误检
            if area_r<.004 or area_r>.50 or min(bw,bh)<14:
                return
            if max(bw/max(1,bh), bh/max(1,bw)) > 5.0:
                return
            off=max(abs((x+bw/2)/w-.5),abs((y+bh/2)/h-.5))
            if anchor:
                if _iou(rect,anchor)<.28:
                    return
            elif off>(.44 if self.reference is None else .47):
                return
            elif prob<.26 and not self.interior(rect,w,h):
                return
            # 色彩与纹理特征：彩色/多色印刷盒放松最低置信门槛(0.16)，单色/暗色物体维持严门槛防误认人衣
            colorful_ratio, hue_bins, mean_v = self.color_stats(frame, rect)
            is_colorful = (colorful_ratio >= 0.16) or (hue_bins >= 2 and colorful_ratio >= 0.10)
            if not anchor and source != 'contour':
                min_prob = 0.16 if is_colorful else 0.25
                if prob < min_prob:
                    return
            weak=prob<(.30 if is_colorful else .36) and source!='contour'
            if weak and not anchor and off>.38:
                return
            if source=='contour' or small:
                box = rect
            else:
                cand_ref = refine(frame, rect)
                # 彩色印刷盒图案丰富，防止 refine 误缩进局部文字/Logo 里
                ref_area = cand_ref[2] * cand_ref[3]
                raw_area = max(1, bw * bh)
                box = cand_ref if (not is_colorful or 0.72 * raw_area <= ref_area <= 1.15 * raw_area) else rect
            if not anchor and prob<.26 and not self.interior(box,w,h):
                return
            # 1) 人脸及正下方躯干禁检区拦截
            if not anchor and self._in_person_zone(box):
                self.rejects.append([source, "person_face_torso", round(prob, 3)])
                return
            # 2) 过滤人脸/手掌/手臂等核心高肤色目标（仅检中心 64%，手捏盒边不误杀）
            skin = self.skin_ratio(frame, box)
            if (not anchor and skin > .30) or (skin > .42 and prob < .65):
                self.rejects.append([source, "person_skin", round(skin, 3)])
                return
            # 3) 边缘支持度与贴边黑衣/人体躯干拦截
            touches_border = (box[0] <= 3 or box[1] <= 3 or box[0] + box[2] >= w - 3 or box[1] + box[3] >= h - 3)
            edge_sup = self.box_border_support(frame, box) if (not anchor and source != 'contour') else 1.0
            if not anchor and source != 'contour':
                # 贴边且较大的低边缘软块（典型人体肩膀/袖子/黑外套）直接拦截
                if touches_border and area_r >= 0.10 and edge_sup < 0.38:
                    self.rejects.append([source, "border_cloth", round(edge_sup, 3)])
                    return
                # 暗色单调低饱和物体（深色衣服/阴影）额外提高准入门槛
                if mean_v < 78.0 and colorful_ratio < 0.12 and (prob < 0.45 or edge_sup < 0.40):
                    self.rejects.append([source, "dark_cloth", round(prob, 3)])
                    return
                if prob < .48 and (edge_sup < .28 or (skin > .15 and edge_sup < .42)):
                    self.rejects.append([source, "weak_edge", round(edge_sup, 3)])
                    return
            sim=self.similarity(frame,box)
            overlap=_iou(box,anchor) if anchor else 0.
            if source=='contour':
                if not anchor and (off>.34 or sim<.52):
                    return
                if sim<.44:
                    return
                prob=sim
            elif sim<(.40 if anchor else .46):
                self.rejects.append([source,"appearance",round(sim,3)])
                return
            if anchor and weak and (overlap<.35 or sim<.46):
                return
            rank=prob+.7*sim+(overlap if anchor else -.65*off)
            if is_colorful and not anchor:
                rank += 0.08
            if source=='contour':
                rank-=.22
            options.append((rank,box,prob,sim,source))

        for rect,prob in proposals:
            consider(rect,prob,'yolo')
        if self.reference is not None:
            for colour in ([True,False] if self.hue is not None else [False]):
                for rect in self.side_regions(frame,colour):
                    consider(rect,0.,'contour')
        zoom_due=not options or anchor is not None or self.search_count%2==0 or self.hits>0
        if zoom_due and (not options or (self.source=="zoom" and not any(v[-1]=="yolo" for v in options))):
            # Retain the crop scale during tracker refresh, including off-centre views.
            cx,cy=w//2,h//2
            if not self.hits and not anchor:
                self.zoom_scale=4 if self.search_count%4==0 else 2
            if anchor:
                self.zoom_scale=4 if max(anchor[2]/w,anchor[3]/h)<.17 else 2
            cw,ch=w//self.zoom_scale,h//self.zoom_scale
            if anchor:
                ax,ay,aw,ah=anchor
                cx,cy=ax+aw//2,ay+ah//2
                cw,ch=min(w,max(cw,int(aw*1.55))),min(h,max(ch,int(ah*1.55)))
            x0,y0=max(0,min(w-cw,cx-cw//2)),max(0,min(h-ch,cy-ch//2))
            crop=frame[y0:y0+ch,x0:x0+cw]
            for (x,y,bw,bh),prob in self.candidates(crop):
                if min(x,y,crop.shape[1]-x-bw,crop.shape[0]-y-bh)>2 and prob>(.18 if anchor else .20):
                    self.zoom_candidates.append(([x+x0,y+y0,bw,bh],round(prob,3)))
                    consider((x+x0,y+y0,bw,bh),prob,'zoom')
        if not options and not anchor:
            for rect, prob in self.salient_color_boxes(frame):
                consider(rect, prob, 'color_box')
        if not options and self.reference is None:
            # Geometry-only acquisition needs a distinct, centred rectangle.
            for x,y,bw,bh in self.centre_rectangles(frame):
                # Require detector corroboration before seeding a permanent identity.
                if not any(_iou((x,y,bw,bh),b)>.25 for b,_ in self.proposals+self.zoom_candidates):
                    continue
                if (max(abs(x+bw/2-w/2)/w,abs(y+bh/2-h/2)/h)>.22 or
                        min(bw,bh)<14 or bw*bh>.32*w*h or max(bw,bh)>8*min(bw,bh)):
                    continue
                tile=frame[y:y+bh,x:x+bw]
                rim=frame[y-4:y+bh+4,x-4:x+bw+4]
                inner=np.mean(tile,axis=(0,1))
                border=(np.sum(rim,axis=(0,1),dtype=float)-inner*bw*bh)/((bw+8)*(bh+8)-bw*bh)
                if np.linalg.norm(inner-border)<28:
                    continue
                area=bw*bh/(w*h)
                options.append((area,(x,y,bw,bh),.45,1.,'geometry'))
        if not anchor:
            self.recent.append([entry[1] for entry in options])
            self.recent=self.recent[-8:]
            self.centre_candidates=[entry[1] for entry in options[:5]]
        if not options:
            self.hits=0
            self.candidate=None
            return None,0.
        _,box,prob,self.match,source=max(options)
        if not anchor:
            self.hits=self.hits+1 if self.candidate and _iou(box,self.candidate)>.35 else 1
            self.candidate=box
            votes=sum(any(_iou(b,box)>.35 for b in boxes) for boxes in self.recent)
            local = (self.memory_box and self.missed<=20 and source in ("yolo","zoom")
                     and prob>=.32 and self.match>=.48 and _iou(box,self.memory_box)>.28)
            if local or (source in ("yolo","zoom") and prob>=.44):
                required = 1
            elif source == "geometry":
                required = 4
            elif prob < .32 or source == "contour":
                required = 3
            else:
                required = 2
            if max(self.hits,votes)<required:
                self.reason='confirming'
                return None,0.
        self.hits=0
        self.candidate=None
        self.search_count=0
        self.recent=[]
        self.source=source
        if self.reference is None:
            self.front_area=box[2]*box[3]
            self.reference=self.signature(frame,box)
            self.learn_colour(frame,box)
        return box,prob

    def keep_tracking(self,frame,box,conf):
        # 强粘性稳态锁定：VitTrack 置信与外观仍吻合时尽量持续锁定不闪丢、不跳框
        if self.age >= self.refresh+12 or conf<.45 or _iou(self.last,box)<=.38:
            return False
        sim = self.similarity(frame,box)
        if sim<.42:
            return False
        if (self.weak_count<10 and conf>=.55 and sim>=.50 and self.age>=self.refresh and
                (any(.14<=score<.35 and _iou(box,rect)>.48 for rect,score in self.proposals)
                 or (conf>=.68 and sim>=.58))):
            self.age = max(0, self.refresh-8)
            self.weak_support = True
            self.weak_count += 1
        return True

    @staticmethod
    def flow_box(before,after,box):
        """Use only distributed interior features with forward/backward agreement."""
        before=cv2.GaussianBlur(before,(5,5),1.2)
        after=cv2.GaussianBlur(after,(5,5),1.2)
        x,y,bw,bh=box
        x0,y0=x+max(2,bw//7),y+max(2,bh//7)
        roi=before[y0:2*y+bh-y0,x0:2*x+bw-x0]
        if min(roi.shape)<8:
            return None
        pts=cv2.goodFeaturesToTrack(roi,56,.012,max(3,min(bw,bh)//14))
        if pts is None or len(pts)<7:
            return None
        pts+=np.float32([x0,y0])
        kwargs=dict(winSize=(17,17),maxLevel=2)
        dst,valid,error=cv2.calcOpticalFlowPyrLK(before,after,pts,None,**kwargs)
        back,ok,_=cv2.calcOpticalFlowPyrLK(after,before,dst,None,**kwargs)
        mask=((valid[:,0]>0)&(ok[:,0]>0)&(error[:,0]<22)&
              (np.linalg.norm((back-pts)[:,0],axis=1)<1.25))
        if mask.sum()<max(7,.52*len(pts)):
            return None
        src=pts[mask,0]
        end=dst[mask,0]
        matrix,inliers=cv2.estimateAffinePartial2D(src,end,method=cv2.RANSAC,
                                                    ransacReprojThreshold=2.5,maxIters=80)
        if matrix is None or inliers.sum()<max(6,.50*len(pts)):
            return None
        if np.any(np.ptp(src[inliers[:,0]>0],axis=0)<np.array([bw,bh])*.24):
            return None
        scale=float(np.hypot(matrix[0,0],matrix[1,0]))
        if not .80<scale<1.21 or abs(matrix[1,0])>.3:
            return None
        cx,cy=matrix@np.array([x+bw/2,y+bh/2,1.])
        rect=(round(float(cx)-bw*scale/2),round(float(cy)-bh*scale/2),
              round(bw*scale),round(bh*scale))
        if min(rect[2:])<12 or _iou(rect,box)<.46:
            return None
        h,w=after.shape
        a,b,c,d=rect
        if min(a,b,w-a-c,h-b-d)<=2:
            return None
        return rect,float(inliers.sum()/len(pts))

    def recover_flow(self,frame,gray,old,d):
        if self.prev_gray is None or self.flow_steps>=24 or not old:
            return None
        estimate=self.flow_box(self.prev_gray,gray,old)
        if not estimate:
            return None
        rect,quality=estimate
        desc=self.signature(frame,rect)
        if self.compare(self.prev_desc,desc)<.66 or self._score_signature(rect, desc)<.37:
            return None
        self.flow_steps+=1
        self.last=rect
        self.age=self.stable=0
        self.tracker=None
        self.prev_desc=desc
        self.match=self._score_signature(rect, desc)
        x,y,bw,bh=rect
        d.update(position(rect,gray.shape[1],gray.shape[0]),state='tracked',
                 confidence=round(quality,5),action_hint='adjust_or_hold',ready_to_record=False,
                 laplacian_var=round(float(cv2.Laplacian(gray[y:y+bh,x:x+bw],cv2.CV_64F).var()),2))
        return rect

    def update(self,image):
        frame = cv2.cvtColor(image,cv2.COLOR_GRAY2BGR) if image.ndim==2 else image
        h,w = frame.shape[:2]
        self.rejects=[]
        self.weak_support=False
        self.centre_candidates=[]
        self.zoom_candidates=[]
        self.proposals=[]
        old = self.last if self.size==(w,h) else None
        gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
        self.match = None
        d = super().update(frame)
        if d["state"] != "tracked":
            self.weak_count=0
        raw = d['bbox']
        if raw:
            desc = self.signature(frame, raw)
            self.match = self._score_signature(raw, desc)
            x,y,bw,bh=raw
            if (min(bw,bh)<16 or (bw*bh)/(w*h)>.55 or self.match<.38 or
                    (old and _iou(old,raw)<.16)):
                self.reason = 'edge_or_mismatch'
                self.last=self.tracker=None
                self.age=self.stable=0
                d.update(position(None,w,h),state='searching',confidence=0.,
                         ready_to_record=False,action_hint='wait',laplacian_var=0.)
        using_flow=False
        if not d['visible'] and old:
            candidate=self.recover_flow(frame,gray,old,d)
            if candidate:
                raw=candidate
                using_flow=True
        if not using_flow:
            self.flow_steps=0
        if d['visible']:
            if (not using_flow and old and _iou(old,raw)>.45 and d["confidence"]>=.35
                    and self.reference is not None and self.compare(self.reference,desc)>=.35
                    and self.prev_desc is not None and self.compare(self.prev_desc,desc)>.55):
                self.adaptive=desc
            self.memory_box=tuple(raw)
            self.missed=0
            self.prev_gray=gray
            if not using_flow:
                self.prev_desc=desc
            self.update_transition(frame,old,raw,d)
            # A side template requires uninterrupted, centred tracking plus
            # a matching detector observation. Never replace the front template.
            if self.reference is not None and self.side_reference is None:
                ratio=raw[2]/raw[3]/self.reference[2]
                continuous=(old is not None and _iou(old,raw)>.65 and
                            max(abs(d['dx']),abs(d['dy']))<.24 and
                            self.match>=.58 and min(ratio,1/ratio)<.54)
                self.side_votes=self.side_votes+1 if continuous else 0
                if (self.side_votes>=6 and self.source in ('zoom','yolo') and
                        d['state']=='detected' and d['confidence']>=.44 and
                        self.compare(self.reference,self.prev_desc)>=.52):
                    self.side_reference=self.prev_desc
            self.reason='retry' if self.age>self.refresh or self.weak_support else 'locked'
            if using_flow:
                self.reason='flow'
            current=np.array(raw,dtype=float)
            if self.filtered is None:
                self.filtered=current
            else:
                # 滞回稳态滤波：目标静止/微抖(<2.5px 且尺寸变化<4%)时极强稳态阻尼(gain=0.12)，真正移动时迅速平滑跟上(最高0.80)
                center_move=np.linalg.norm((current[:2]+.5*current[2:])-(self.filtered[:2]+.5*self.filtered[2:]))
                size_ratio=np.max(np.abs(current[2:]-self.filtered[2:])/np.maximum(self.filtered[2:],1.0))
                if center_move < 2.5 and size_ratio < 0.04:
                    gain = 0.12
                else:
                    gain = min(.80, .20 + .60 * max(0., center_move - 2.0) / max(8., .07 * min(raw[2:])))
                self.filtered += gain * (current - self.filtered)
            d.update(position(np.rint(self.filtered).astype(int),w,h))
            if not d['in_center_60'] or self.reason=='retry' or self.weak_count or self.source=='geometry' or self.transition is not None:
                d.update(ready_to_record=False,action_hint='adjust_or_hold')
        else:
            self.missed+=1
            self.filtered=None
            self.prev_gray=self.prev_desc=None
            self.side_votes=0
            self.transition=None
            self.transition_votes=0
            # 若目标持续丢失超过 45 帧（约 3~4 秒），自动释放旧外观锁，防止换盒或初次误锁后永久锁死拒检！
            if self.missed>=45 and self.reference is not None:
                self.reference=None
                self.side_reference=None
                self.adaptive=None
                self.memory_box=None
                self.hue=None
                self.front_area=None
        d["appearance_rejections"]=self.rejects[:6]
        d.update(flow_steps=self.flow_steps,transition_active=self.transition is not None,side_template=self.side_reference is not None,centre_candidates=self.centre_candidates,zoom_candidates=self.zoom_candidates[:4],detection_source=self.source if d["visible"] else "none",reference_hue=self.hue,raw_bbox=raw,proposals=self.proposals,identity_score=self.match,lock_reason=self.reason)
        return d
