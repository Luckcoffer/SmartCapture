"""Fine-tune a separate side-view candidate. Run from workspace root."""
import os, json, shutil
from pathlib import Path
import cv2
import numpy as np

BASE = Path(__file__).resolve().parents[1]
ROOT = Path("tmp/side_cartons")
IMAGES = Path("tmp/grocery")
RNG = np.random.default_rng(603)
os.environ.update(YOLO_OFFLINE="true",YOLO_AUTOINSTALL="false",
                  YOLO_CONFIG_DIR=str(Path("tmp/yolo-config").resolve()))


def render(art,bg,i):
    n=320
    frame=cv2.resize(bg,(n,n))
    frame=cv2.GaussianBlur(frame,(9,9),3)
    # The thin face uses a single colour sampled from the package plus printed stripes.
    long=RNG.uniform(56,156) if i%2==0 else RNG.uniform(88,205)
    short=long*RNG.uniform(.19,.37) if i%3!=2 else long*RNG.uniform(.43,.67)
    short=max(16,short)
    u=RNG.uniform(.1,.52) if i%3==1 else 0.
    width=short*(1+u)
    angle=RNG.uniform(-9,9)+(90 if i%4==3 else 0)
    quad=cv2.boxPoints(((0,0),(width,long),angle))
    quad-=quad.min(axis=0)
    quad+=RNG.uniform(6,n-6-quad.max(axis=0))
    quad+=RNG.uniform(-.04,.04,(4,2))*short
    h,w=art.shape[:2]
    texture=art.copy()
    if u:
        cut=max(1,int(w*u))
        texture[:,:cut]=(art[:,:cut]*.65).astype(np.uint8)
        texture[::max(2,h//50),:cut]//=2
    if i%5==0:
        texture=cv2.flip(texture,1)
    mat=cv2.getPerspectiveTransform(np.float32([[0,h],[0,0],[w,0],[w,h]]),quad)
    cv2.warpPerspective(texture,mat,(n,n),dst=frame,borderMode=cv2.BORDER_TRANSPARENT)
    if i%3==0:
        frame=cv2.GaussianBlur(frame,(3,3),.9)
    return frame,np.r_[quad.min(0),quad.max(0)]/n


def prepare():
    for split in ("train","val","test"):
        for k in ("images","labels"):
            d=ROOT/k/split
            d.mkdir(parents=True,exist_ok=True)
            if split!="test":
                for f in (Path("tmp/cartons")/k/split).glob("*"):
                    shutil.copyfile(f,d/f.name)
    backgrounds=sorted((IMAGES/"background").glob("*.jpg"))
    for row in json.loads((BASE/"training/samples.json").read_text()):
        split,name=row["split"],row["product"]
        art=cv2.imread(str(IMAGES/(name+"_Iconic.jpg")))
        x,y,w,h=cv2.boundingRect((art.min(2)<222).astype(np.uint8))
        art=art[y:y+h,x:x+w]
        for i in range(10 if split=="train" else 12):
            if split=="train":
                bg=cv2.imread(str(backgrounds[RNG.integers(len(backgrounds))]))
            else:
                bg=RNG.integers(15,246,(6,6,3),dtype=np.uint8)
            image,(x1,y1,x2,y2)=render(art,bg,i)
            tag=f"side_{name}_{i}"
            cv2.imwrite(str(ROOT/"images"/split/(tag+".jpg")),image)
            (ROOT/"labels"/split/(tag+".txt")).write_text(
                f"0 {(x1+x2)/2} {(y1+y2)/2} {x2-x1} {y2-y1}\n")
    (ROOT/"data.yaml").write_text(f"path: {ROOT.resolve().as_posix()}\ntrain: images/train\nval: images/val\ntest: images/test\nnames: [product_box]\n",encoding="utf8")


if __name__=="__main__":
    import torch
    from ultralytics import YOLO
    torch.set_num_threads(6)
    prepare()
    model=YOLO(BASE/"edge/models/carton.pt")
    model.train(data=str(ROOT/"data.yaml"),epochs=8,imgsz=224,batch=16,freeze=10,workers=0,
                device="cpu",optimizer="AdamW",lr0=.00045,amp=False,seed=603,plots=False,
                mosaic=.1,close_mosaic=2,scale=.12,translate=.07,fliplr=.35,cache=False,
                project=str(Path("tmp/fit").resolve()),name="side_candidate",exist_ok=True)
    trained=YOLO(model.trainer.best)
    exported=trained.export(format="onnx",opset=12,simplify=False,imgsz=224,dynamic=False)
    shutil.copy2(exported,BASE/"training/side_candidate.onnx")
