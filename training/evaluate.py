"""Run from workspace root. Human-estimated boxes use a 160x160 labeling grid."""
from pathlib import Path
import json,cv2,sys
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from edge.yolo_vit import YoloVit, _iou
extra=[(56,20,128,153),(38,13,105,142),(6,12,89,146),(24,14,109,130),(10,4,111,160),
 (41,30,102,160),None,None,'shelf',(6,2,121,160),'shelf',None,None,None,(0,0,87,160),
 (13,1,87,154),(2,0,98,154),(46,5,105,153),(23,26,121,160),(31,15,145,146)]
images=sorted(Path('tmp/grocery/check').glob('*.jpg'))
assert len(images)==20
cases=list(zip(images,extra))
cases.extend((p,None) for p in sorted(Path("tmp/grocery/neg").glob("*.jpg")))
for p in sorted(Path('tmp/cartons/images/test').glob('*.jpg')):
 x,y,w,h=np.loadtxt(str(p).replace("images","labels").replace(".jpg",".txt"))[1:]
 cases.append((p,[(x-w/2)*160,(y-h/2)*160,(x+w/2)*160,(y+h/2)*160]))
if '--blind' in sys.argv:
 images=sorted(Path("tmp/grocery/blind").glob("*.jpg"))
 labels=[(25,30,137,151),(19,12,104,157),(45,16,110,159),(45,14,123,92),
         None,None,(16,29,102,159),(53,24,149,144),None,None,None,
         (14,14,154,158),(11,6,119,159),(24,30,142,145),(48,32,101,160)]
 assert len(images)==len(labels)
 cases=list(zip(images,labels))
t=YoloVit()
rows=[]
for p,gt in cases:
 f=cv2.imread(str(p))
 h,w=f.shape[:2]
 t.reset()
 r=t.update(f)
 iou=err=None
 if gt and gt!='shelf':
  x,y,a,b=np.array(gt)*[w,h,w,h]/160
  iou=_iou(r['bbox'],(x,y,a-x,b-y)) if r['visible'] else 0.
  if r['visible']:
   err=float(np.linalg.norm((np.array(r['center_px'])-[(a+x)/2,(b+y)/2])/[w,h]))
 rows.append(dict(sample=p.name,gt=gt,box=r['bbox'],score=r['confidence'],iou=iou,error=err))
 print(p.name,r['confidence'],round(iou or 0,2))
pos=[r for r in rows if r['iou'] is not None]
neg=[r for r in rows if r['gt'] is None]
report=dict(positives=len(pos),iou50=sum(int(r['iou']>=.5) for r in pos),mean_iou=np.mean([r['iou'] for r in pos]),
            negatives=len(neg),false_positive=sum(r['box'] is not None for r in neg))
print(report)
Path(__file__).with_name('blind.json' if '--blind' in sys.argv else 'evaluation.json').write_text(json.dumps(dict(summary=report,cases=rows),indent=2))
