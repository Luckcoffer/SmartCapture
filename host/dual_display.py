"""Display phone-rendered frames over an ADB forward, without local inference."""
import http.client
import sys
import json
import time
import cv2
import numpy as np

win="K40 Pro | R = new product | Q = stop"
cv2.namedWindow(win,cv2.WINDOW_NORMAL)
cv2.resizeWindow(win,880,640)
index=0
last=time.monotonic()
conn=http.client.HTTPConnection("127.0.0.1",18093,timeout=1)
try:
    while time.monotonic()-last < (3 if index else 18):
        key=cv2.waitKey(4)&255
        if key in (27,113) or cv2.getWindowProperty(win,cv2.WND_PROP_VISIBLE)<1:
            break
        try:
            if key in (82,114):
                conn.request("POST","/reset",headers={"X-K40":"reset"})
                conn.getresponse().read()
            conn.request("GET","/"+str(index))
            r=conn.getresponse()
            data=r.read()
        except (OSError,http.client.HTTPException):
            conn.close()
            time.sleep(.1)
            continue
        if r.status!=200:
            if time.monotonic()-last>1:
                cv2.imshow(win,cv2.putText(np.zeros((360,640,3),np.uint8),"Waiting for MiniCam...",(40,170),0,1,(180,220,245),2))
            time.sleep(.01)
            continue
        d=json.loads(r.getheader("X-Result"))
        index=d["index"]
        last=time.monotonic()
        img=cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_COLOR)
        offset=f"dx {d['dx_px']:+.1f}  dy {d['dy_px']:+.1f} px" if d["visible"] else "dx --   dy --"
        lines=[f"#{d['seq']}  {d['state']}  {offset}  {'EDGE' if d['clipped'] else ''}",
               f"conf {d['confidence']:.2f}   fetch {d['fetch_ms']} ms   infer {d['inference_ms']} ms",
               f"frames {index}   missed {d['miss']}   seq gaps {d['total_gaps']}"]
        view=cv2.copyMakeBorder(img,0,88,0,0,cv2.BORDER_CONSTANT,value=(34,29,23))
        for i,line in enumerate(lines):
            cv2.putText(view,line,(6,len(img)+22+i*27),0,min(.62,img.shape[1]/875),(184,245,215),1,cv2.LINE_AA)
        if "--guide" in sys.argv:
            elapsed=d["guide_s"] if d["guide_s"] is not None else 0.
            cues=[(10,"1  HOLD BOX IN CENTER"),(19,"2  REMOVE BOX COMPLETELY"),(30,"3  RETURN BOX TO CENTER")]
            if "--side" in sys.argv:
                cues=[(5,"1  FRONT"),(10,"2  TURN SLOWLY TO SIDE"),(17,"3  HOLD SIDE"),(24,"4  SIDE FARTHER AWAY"),(30,"5  BACK TO FRONT")]
            for until,cue in cues:
                if elapsed<until:
                    break
            if d["guide_s"] is None:
                cue="WAIT  CENTER THE BOX"
                until=max(0,45-d["elapsed_s"])
            view=cv2.copyMakeBorder(view,50,0,0,0,cv2.BORDER_CONSTANT,value=(60,46,26))
            cv2.putText(view,f"{cue}   {until-elapsed:.1f}s",(10,33),0,.82,(80,242,255),2,cv2.LINE_AA)
        cv2.imshow(win,view)
finally:
    conn.close()
    cv2.destroyAllWindows()
