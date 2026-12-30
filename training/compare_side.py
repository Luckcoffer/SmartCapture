from pathlib import Path
import sys,json,cv2,numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from edge.yolo_vit import YoloVit,_iou
cv2.setNumThreads(3)
model=YoloVit()
reports={}
for path in ("edge/models/carton.onnx","training/side_candidate.onnx"):
    model.net=cv2.dnn.readNetFromONNX(np.fromfile(path,dtype=np.uint8))
    def run(f):
        box,_=model.detect(f)
        return box
    data={}
    for split in ("val","test"):
        scores=[]
        for p in Path("tmp/side_cartons/images",split).glob("side_*.jpg"):
            x,y,w,h=np.loadtxt(str(p).replace("images","labels").replace(".jpg",".txt"))[1:]*320
            b=run(cv2.imread(str(p)))
            scores.append(_iou(b,(x-w/2,y-h/2,w,h)) if b else 0.)
        data[split]=[sum(int(v>=.5) for v in scores),len(scores)]
    for tag in ("evaluation","blind"):
        good=fp=pos=neg=0
        for row in json.load(open("training/"+tag+".json"))["cases"]:
            if row["gt"]=="shelf":continue
            p=next(Path("tmp/grocery").rglob(row["sample"]),Path("tmp/cartons/images/test")/row["sample"])
            im=cv2.imread(str(p))
            h,w=im.shape[:2]
            b=run(im)
            if row["gt"] is None:
                fp+=int(b is not None)
                neg+=1
            else:
                x,y,r,t=np.array(row["gt"])*[w,h,w,h]/160
                good+=int(b is not None and _iou(b,(x,y,r-x,t-y))>=.50)
                pos+=1
        data[tag]=dict(good=good,total=pos,false_positives=fp,negatives=neg)
    reports[path]=data
print(reports)
Path("training/side_comparison.json").write_text(json.dumps(reports,indent=2))
