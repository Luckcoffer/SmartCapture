"""Run with edge and the team's minicam_lib.py on PYTHONPATH. No camera required."""
import json
import sys
import threading
import time
import urllib.request as http
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"edge"))
import dual_phone as phone
import dual_debug as debug
from box_tracker import position

class Cam(BaseHTTPRequestHandler):
    seq=1
    def log_message(self,*args): pass
    def do_GET(self):
        seq=Cam.seq
        now=int(time.time()*1000)
        self.send_response(200)
        if self.path=="/v1/preview.jpg":
            data=cv2.imencode(".jpg",np.full((90,120,3),255 if seq==1 else 0,np.uint8))[1].tobytes()
            self.send_header("Content-Type","image/jpeg")
            for k,v in {"Seq":seq,"Epoch-Ms":now,"Mono-Ms":seq,"Rotation":90,"Width":120,"Height":90}.items():
                self.send_header("X-Frame-"+k,str(v))
        else:
            data=json.dumps({"clock":{"epoch_ms":now}}).encode()
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

class Model:
    def reset(self): pass
    def update(self,img):
        assert img.shape[:2]==(120,90)
        box=(45,20,20,30) if img.mean()>125 else None
        return dict(position(box,90,120),state="tracked" if box else "searching",
                    confidence=.9 if box else 0,ready_to_record=False,action_hint="wait",
                    laplacian_var=0)

def wait(state):
    for _ in range(100):
        try:
            with http.urlopen("http://127.0.0.1:8091/result.json",timeout=.5) as r:
                d=json.load(r)
            if d["state"]==state:
                return d
        except OSError: pass
        time.sleep(.025)
    raise AssertionError(state)

def check(mode):
    Cam.seq=1
    a=wait("tracked")
    assert (a["dx_px"],a["dy_px"],a["seq"])==(10,-25,1)
    assert http.urlopen("http://127.0.0.1:8091/frame.jpg").read().startswith(b"\xff\xd8")
    if mode=="debug":
        r=http.urlopen("http://127.0.0.1:8093/0")
        assert json.loads(r.headers["X-Result"])["seq"]==1 and r.read().startswith(b"\xff\xd8")
    Cam.seq=2
    b=wait("searching")
    assert b["dx"] is None and not b["visible"] and b["seq"]==2
    c=wait("waiting")
    assert c["seq"] is None and c["dx_px"] is None and not c["ready_to_record"]
    return set(a),set(b),set(c)

if __name__=="__main__":
    with ThreadingHTTPServer(("127.0.0.1",0),Cam) as cam:
        threading.Thread(target=cam.serve_forever,daemon=True).start()
        host="127.0.0.1"
        with TemporaryDirectory() as tmp, patch.object(sys,"argv",["test",host,"--port",str(cam.server_port),"--seconds","3"]),patch.object(debug,"YoloVit",Model),patch.object(debug,"Path",lambda f:Path(tmp)/f):
            t=threading.Thread(target=debug.main)
            t.start()
            debug_keys=check("debug")
            t.join(6)
            assert not t.is_alive()
        Cam.seq=1
        with phone.result_server():
            threading.Thread(target=phone.receive,args=(phone.MiniCamClient(host,cam.server_port),Model()),daemon=True).start()
            assert check("phone")==debug_keys
        cam.shutdown()
        print("PASS: identical keys, rotation, offsets, lost, stale, legacy JPEG and X-Result")
