"""Use a USB-connected K40 as MiniCam client and inference host."""
import argparse
import shlex
import json
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import phone_runner as runner
sys.path.insert(0,str(runner.EDGE_DIR))
import vision_contract as vc


class Camera(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_GET(self):
        frame = self.server.frame
        if self.path == "/v1/health":
            data=json.dumps({"ok":True,"clock":{"epoch_ms":time.time_ns()//1000000}}).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
        elif self.path == "/v1/preview.jpg" and frame:
            meta,data=frame
            self.send_response(200)
            self.send_header("Content-Type","image/jpeg")
            for key,value in meta.items():
                self.send_header("X-Frame-"+key,str(value))
        else:
            return self.send_error(503)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(data)


def publish(server,cam,done):
    seq=0
    while not done.is_set():
        ok,img=cam.read()
        if not ok:
            return
        seq+=1
        h,w=img.shape[:2]
        meta={"Seq":seq,"Epoch-Ms":time.time_ns()//1000000,
              "Mono-Ms":time.monotonic_ns()//1000000,"Rotation":0,"Width":w,"Height":h}
        ok,jpg=cv2.imencode(".jpg",img,[cv2.IMWRITE_JPEG_QUALITY,85])
        if ok:
            server.frame=meta,jpg.tobytes()


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--seconds",type=int,default=30)
    p.add_argument("--camera",type=int,default=0)
    p.add_argument("--guide",action="store_true")
    p.add_argument("--side",action="store_true",help="Guided front, side, small side, return test")
    vc.arguments(p)
    args=p.parse_args()
    if args.side:
        args.guide=True
    if args.guide:
        args.seconds=30
    if args.seconds<1:
        p.error("positive duration required")
    adb,_=runner.find_scrcpy_and_adb()
    serial=runner.detect_serial(adb,"")
    runner.setup_usb_ssh_forward(adb,serial)
    device=[adb,"-s",serial]
    subprocess.run(device+["forward","tcp:18093","tcp:8093"],check=True)
    done=threading.Event()
    display=proc=thread=cam=None
    with ThreadingHTTPServer(("127.0.0.1",0),Camera) as server:
        server.frame=None
        subprocess.run(device+["reverse","--no-rebind","tcp:18765",f"tcp:{server.server_port}"],check=True)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        forwarded=False
        try:
            forwards=subprocess.check_output([adb,"forward","--list"],text=True)
            if [serial,"tcp:8091","tcp:8091"] not in [line.split() for line in forwards.splitlines()]:
                subprocess.run(device+["forward","--no-rebind","tcp:8091","tcp:8091"],check=True)
                forwarded=True
            cam=cv2.VideoCapture(args.camera,cv2.CAP_DSHOW)
            if not cam.isOpened():
                cam.open(args.camera,cv2.CAP_MSMF)
            if not cam.isOpened():
                raise RuntimeError("Camera unavailable")
            cam.set(cv2.CAP_PROP_FRAME_WIDTH,640)
            cam.set(cv2.CAP_PROP_FRAME_HEIGHT,480)
            thread=threading.Thread(target=publish,args=(server,cam,done),daemon=True)
            thread.start()
            for _ in range(100):
                if server.frame:
                    break
                time.sleep(.05)
            if not server.frame:
                raise RuntimeError("No webcam frames")
            print(server.frame[0],flush=True)
            cmd=f"bash ~/filming_robot_yolo/dual_debug.sh 127.0.0.1 --port 18765 --seconds {args.seconds}"
            cmd+=f" --task-id {args.task_id} --target-id {args.target_id} --camera-id {args.camera_id}"
            if args.pose_config:
                cmd+=" --pose-config "+shlex.quote(args.pose_config)
            if args.face_size:
                cmd+=f" --face-size {args.face_size[0]} {args.face_size[1]}"
            if args.learn_front_ratio:
                cmd+=" --learn-front-ratio"
            if args.esp32:
                cmd+=f" --esp32 {args.esp32[0]}:{args.esp32[1]} --feedback-version {args.feedback_version}"
            if args.guide:
                cmd+=" --guide"
            proc=subprocess.Popen(["ssh",*runner.ssh_base_args(),"127.0.0.1",cmd],
                                  stdout=subprocess.PIPE,text=True,encoding="utf8")
            folder=proc.stdout.readline().strip()
            if not re.fullmatch(r"runs/dual_[0-9]{8}_[0-9]{6}",folder):
                raise RuntimeError("Phone startup failed: "+folder)
            print(folder,flush=True)
            display=subprocess.Popen([sys.executable,str(Path(__file__).with_name("dual_display.py")),*(["--guide"] if args.guide else []),*(["--side"] if args.side else [])])
            deadline=time.monotonic()+args.seconds+35
            while proc.poll() is None and display.poll() is None and time.monotonic()<deadline:
                time.sleep(.1)
        finally:
            done.set()
            if forwarded:
                subprocess.run(device+["forward","--remove","tcp:8091"])
            if thread:
                thread.join(2)
            if cam is not None:
                cam.release()
            server.shutdown()
            subprocess.run(device+["reverse","--remove","tcp:18765"])
            if display and display.poll() is None:
                display.terminate()
            if proc:
                output,_=proc.communicate(timeout=10)
                print(output)
        dest=runner.RUNS_DIR/"yolo"/Path(folder).name
        dest.mkdir(parents=True,exist_ok=True)
        for file in ("summary.json","positions.jsonl","debug.csv"):
            runner.scp_from_phone(f"filming_robot_yolo/{folder}/{file}",dest/file)
        print(dest)


if __name__=="__main__":
    main()
