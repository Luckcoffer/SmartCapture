"""Manual motion test. Preview and measurements only."""
import argparse
import json
from pathlib import Path
import sys
import time
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from edge.face_tracking import Tracker
from edge.face_pose import Calibration
from edge.front_top import Reference, similarity
from host.front_top_capture import Selection
from host.one_take import connect, get_frame


def load_refs(path):
    crops = {}
    for name in ('front','top'):
        payload = (Path(path)/(name+'_ref.png')).read_bytes()
        crops[name] = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_COLOR)
        if crops[name] is None:
            raise ValueError('Invalid reference '+name)
    return crops


def live(client, refs=None, camera=None):
    folder = ROOT/'runs'/time.strftime('tracking_%Y%m%d_%H%M%S')
    folder.mkdir(parents=True)
    print(folder, flush=True)
    win = 'Manual tracking | SPACE test / restart | N select | Q stop'
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, 880, 660)
    crops = load_refs(refs) if refs else {}
    selection = Selection()
    tracker = None
    testing = False
    trial = 0
    seq = None
    last = time.monotonic()
    def mouse(event,x,y,flags,param):
        if len(crops) < 2 and selection.live is not None:
            scale = selection.live.shape[1]/880
            selection.mouse(event, round(x*scale), round(y*scale), flags, param)
    cv2.setMouseCallback(win, mouse)
    try:
        with (folder/'measurements.jsonl').open('w',encoding='utf8',buffering=1) as log:
            while True:
                key = cv2.waitKey(5)&255
                if key in (27,81,113) or cv2.getWindowProperty(win,cv2.WND_PROP_VISIBLE)<1:
                    break
                if key in (78,110):
                    selection, crops, tracker, testing = Selection(), {}, None, False
                if key in (82,114):
                    selection = Selection()
                if len(crops)<2 and key in (10,13) and selection.rect and not selection.start:
                    try:
                        ref = Reference(selection.frozen, selection.rect)
                        if crops and similarity(cv2.cvtColor(crops['front'],cv2.COLOR_BGR2GRAY),ref.gray) >= .80:
                            raise ValueError('Duplicate face')
                        name = 'top' if crops else 'front'
                        crops[name] = ref.crop
                        selection = Selection()
                    except ValueError as exc:
                        selection.error = str(exc)
                if key==32 and tracker:
                    trial += 1
                    tracker.reset()
                    testing = True
                    print('Trial',trial,flush=True)
                image,m = get_frame(client)
                now=time.monotonic()
                if image is None or seq==m.get('seq'):
                    if now-last>3:
                        raise RuntimeError('Preview lost')
                    if now-last>.25:
                        cv2.imshow(win,np.zeros((660,880,3),np.uint8))
                    time.sleep(.01)
                    continue
                seq,last=m['seq'],now
                if len(crops)<2:
                    selection.live=image
                    frame=selection.frozen if selection.frozen is not None else image
                    vis=frame.copy()
                    if selection.rect:
                        cv2.rectangle(vis,selection.rect,(40,255,65),1)
                    title=selection.error or ('Select TOP' if crops else 'Select FRONT')
                    detail='Drag | ENTER confirm | R unfreeze'
                else:
                    if tracker is None:
                        tracker=Tracker(crops,image.shape[1],camera)
                    d=tracker.update(image,m['mono_ms'])
                    if testing:
                        print(json.dumps(dict(d,trial=trial,seq=seq,time_ms=m['mono_ms']),allow_nan=False),file=log)
                    vis=image.copy()
                    if d['bbox']:
                        cv2.rectangle(vis,d['bbox'],(50,255,80) if d['valid'] else (0,205,255),2)
                    face=(d['face'] or '--').upper()
                    title=('TEST '+str(trial) if testing else 'SPACE to start')+'    '+face+'   '+d['state'].upper()
                    detail='Front %.2f   Top %.2f'%(d['scores']['front'],d['scores']['top'])
                    if d['valid']:
                        detail+=f"   dx {d['dx']:+.2f}  dy {d['dy']:+.2f}"
                        if d['tilt_deg'] is not None:
                            title+=f"   Tilt {d['tilt_deg']:+.1f} deg"
                display=cv2.resize(vis,(880,round(880*vis.shape[0]/vis.shape[1])))
                h=display.shape[0]
                cv2.drawMarker(display,(440,h//2),(0,220,255),cv2.MARKER_CROSS,18,2)
                for y,text in [(0,title),(h-44,detail)]:
                    cv2.rectangle(display,(0,y),(880,y+44),(30,24,20),-1)
                    cv2.putText(display,text,(10,y+31),0,.77,(230,246,250),2,cv2.LINE_AA)
                cv2.imshow(win,display)
    finally:
        cv2.destroyAllWindows()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host',default='127.0.0.1')
    p.add_argument('--port',type=int,default=8765)
    p.add_argument('--refs',type=Path)
    p.add_argument('--pose-config',type=Path)
    args=p.parse_args()
    camera=Calibration.load(args.pose_config) if args.pose_config else None
    client=connect(args.host,args.port)
    try:
        live(client,args.refs,camera)
    finally:
        client.logout()


if __name__=='__main__':
    main()
