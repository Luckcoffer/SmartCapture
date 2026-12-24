from pathlib import Path
import numpy as np, cv2, random, json, shutil
root=Path('.')
src=root/'tmp/grocery'
dest=root/'tmp/cartons'
# Main foreground product only, xyxy on a 145x145 reference grid.
labels=[(33,6,118,142),(7,6,85,133),(21,0,92,141),(46,6,104,130),(50,5,143,135),(49,33,106,122),(41,12,96,143),
 (68,24,129,145),(37,2,111,119),(25,18,109,124),(35,0,117,135),(40,40,110,116),(56,16,128,139),(4,14,122,145),
 (0,6,90,145),(44,42,107,120),(18,8,101,134),(34,15,87,137),(0,12,101,145),(19,9,91,144),(33,42,83,126),
 (24,0,88,145),(69,10,131,143),(10,0,96,145),(21,0,75,145),(14,16,105,145),(20,10,79,145),(20,20,111,145),
 (7,13,65,144),(8,12,125,145),(28,17,120,143)]
random.seed(309)
rng=np.random.default_rng(309)
items=sorted(src.glob('*_001.jpg'))
assert len(items)==31
manifest=[]
for i,path in enumerate(items):
 split='test' if i in {2,7,15,23,29} else 'val' if i in {0,13,18,22,27} else 'train'
 name=path.stem[:-4]
 manifest.append(dict(product=name,split=split,xyxy_145=labels[i]))
 images=dest/'images'/split
 labs=dest/'labels'/split
 for d in [images,labs]:d.mkdir(exist_ok=True,parents=True)
 def save(tag,im,box):
  cv2.imwrite(str(images/(tag+'.jpg')),im)
  x,y,r,b=box
  (labs/(tag+'.txt')).write_text('0 %f %f %f %f\n'%((x+r)/2,(y+b)/2,r-x,b-y))
 real=cv2.imread(str(path))
 save(name,real,np.array(labels[i])/145)
 if split=='test':continue
 # Generate labeled composites using only the downloaded catalog photographs.
 art=cv2.imread(str(src/(name+'_Iconic.jpg')))
 h,w=art.shape[:2]
 mask=(art.min(2)<222).astype('uint8')
 x,y,bw,bh=cv2.boundingRect(mask)
 art=art[y:y+bh,x:x+bw]
 for j in range(8 if split=='train' else 2):
  n=320
  X,Y=np.meshgrid(np.linspace(0,1,n),np.linspace(0,1,n))
  base=rng.uniform(35,225,3)
  frame=np.clip(base+X[...,None]*rng.uniform(-40,40)+rng.normal(0,4,(n,n,1)),0,255).astype('uint8')
  frame[:random.randrange(30,180)]=rng.integers(55,230,3)
  hh=random.randint(116,263); ww=int(hh*random.uniform(.34,.76))
  angle=random.uniform(-32,32)+(90 if j%3==2 else 0)
  pts=cv2.boxPoints(((0,0),(ww,hh),angle))
  pts-=pts.min(0)
  pts+=rng.uniform(0,n-pts.max(0))
  M=cv2.getPerspectiveTransform(np.float32([[0,bh],[0,0],[bw,0],[bw,bh]]),pts)
  cv2.warpPerspective(art,M,(n,n),dst=frame,borderMode=cv2.BORDER_TRANSPARENT)
  save(name+'-mix'+str(j),frame,np.r_[pts.min(0),pts.max(0)]/n)
(dest/'data.yaml').write_text('path: '+dest.resolve().as_posix()+'\ntrain: images/train\nval: images/val\ntest: images/test\nnames: [product_box]\n',encoding='utf8')
Path(__file__).with_name('samples.json').write_text(json.dumps(manifest,indent=2))


for neg in sorted((src/'background').glob('*.jpg')):
 tag='negative_'+neg.stem
 shutil.copyfile(neg,dest/'images/train'/(tag+'.jpg'))
 (dest/'labels/train'/(tag+'.txt')).write_text('')
