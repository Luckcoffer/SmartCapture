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
    def __init__(self, threshold=.25, refresh=12):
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
            if (ok and .45<=score<=1 and min(rect[2:])>8
                    and rect[2]*rect[3] >= .85*bw*bh and _iou(rect,self.last)>.3):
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
        return min(x,w-x-bw)>.018*w and min(y,h-y-bh)>.018*h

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

    def detect(self,frame,prior=None):
        h,w=frame.shape[:2]
        anchor=prior if prior is not None else self.last
        options=[]
        self.reason='no_match'
        proposals=self.candidates(frame)
        self.proposals=[(b,round(p,3)) for b,p in proposals[:4]]
        self.search_count+=1

        def consider(rect,prob,source):
            x,y,bw,bh=rect
            small=bw*bh<.012*w*h
            if bw*bh<.0025*w*h or min(bw,bh)<10:
                return
            off=max(abs((x+bw/2)/w-.5),abs((y+bh/2)/h-.5))
            if anchor:
                if _iou(rect,anchor)<.29:
                    return
            elif off>(.30 if self.reference is None else .38) or not self.interior(rect,w,h):
                return
            weak=prob<.5 and source!='contour'
            if weak and not anchor and off>.23:
                return
            box=rect if source=='contour' or small else refine(frame,rect)
            if not anchor and not self.interior(box,w,h):
                return
            sim=self.similarity(frame,box)
            overlap=_iou(box,anchor) if anchor else 0.
            if source=='contour':
                if not anchor and (off>.24 or sim<.62):
                    return
                if sim<.52:
                    return
                prob=sim
            elif sim<(.50 if anchor else .58):
                self.rejects.append([source,"appearance",round(sim,3)])
                return
            if anchor and weak and (overlap<.5 or sim<.60):
                return
            rank=prob+.7*sim+(overlap if anchor else -.85*off)
            if source=='contour':
                rank-=.25
            options.append((rank,box,prob,sim,source))

        for rect,prob in proposals:
            consider(rect,prob,'yolo')
        if self.reference is not None:
            for colour in ([True,False] if self.hue is not None else [False]):
                for rect in self.side_regions(frame,colour):
                    consider(rect,0.,'contour')
        zoom_due=anchor is not None or self.search_count%2==0 or self.hits>0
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
                if min(x,y,crop.shape[1]-x-bw,crop.shape[0]-y-bh)>2 and prob>(.26 if anchor else .40):
                    self.zoom_candidates.append(([x+x0,y+y0,bw,bh],round(prob,3)))
                    consider((x+x0,y+y0,bw,bh),prob,'zoom')
        if not options and self.reference is None:
            # Geometry-only acquisition needs a distinct, centred rectangle.
            for x,y,bw,bh in self.centre_rectangles(frame):
                # Require detector corroboration before seeding a permanent identity.
                if not any(_iou((x,y,bw,bh),b)>.42 for b,_ in self.proposals+self.zoom_candidates):
                    continue
                if (max(abs(x+bw/2-w/2)/w,abs(y+bh/2-h/2)/h)>.115 or
                        min(bw,bh)<14 or bw*bh>.26*w*h or max(bw,bh)>8*min(bw,bh)):
                    continue
                tile=frame[y:y+bh,x:x+bw]
                rim=frame[y-4:y+bh+4,x-4:x+bw+4]
                inner=np.mean(tile,axis=(0,1))
                border=(np.sum(rim,axis=(0,1),dtype=float)-inner*bw*bh)/((bw+8)*(bh+8)-bw*bh)
                if np.linalg.norm(inner-border)<32:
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
            self.hits=self.hits+1 if self.candidate and _iou(box,self.candidate)>.55 else 1
            self.candidate=box
            votes=sum(any(_iou(b,box)>.58 for b in boxes) for boxes in self.recent)
            local = (self.memory_box and self.missed<=12 and source in ("yolo","zoom")
                     and prob>=.45 and self.match>=.58 and _iou(box,self.memory_box)>.45)
            required = 5 if source=="geometry" else 4 if prob<.50 or source=="contour" else 3
            if max(self.hits,votes)<(2 if local else required):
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
        # Retry YOLO on each subsequent frame for at most three frames.
        if self.age >= self.refresh+3 or conf<.68 or _iou(self.last,box)<=.60:
            return False
        sim = self.similarity(frame,box)
        if sim<.57:
            return False
        # A weak detection may corroborate an existing track, never start one.
        if (self.weak_count<6 and conf>=.82 and sim>=.72 and self.age==self.refresh and
                any(.25<=score<.35 and _iou(box,rect)>.75 for rect,score in self.proposals)):
            self.age = self.refresh-4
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
            if (min(x,y,w-x-bw,h-y-bh)<=1 or self.match<.51 or
                    (old and _iou(old,raw)<.26)):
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
            if (not using_flow and old and _iou(old,raw)>.65 and d["confidence"]>=.65
                    and self.reference is not None and self.compare(self.reference,desc)>=.54
                    and self.prev_desc is not None and self.compare(self.prev_desc,desc)>.74):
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
                move=np.linalg.norm((current-self.filtered)[:2]+.5*(current-self.filtered)[2:])
                gain=min(.9,.18+.72*move/max(10,.09*min(raw[2:])))
                self.filtered+=gain*(current-self.filtered)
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
        d["appearance_rejections"]=self.rejects[:6]
        d.update(flow_steps=self.flow_steps,transition_active=self.transition is not None,side_template=self.side_reference is not None,centre_candidates=self.centre_candidates,zoom_candidates=self.zoom_candidates[:4],detection_source=self.source if d["visible"] else "none",reference_hue=self.hue,raw_bbox=raw,proposals=self.proposals,identity_score=self.match,lock_reason=self.reason)
        return d
