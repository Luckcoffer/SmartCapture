"""Offline integration check. Never open the camera or previous user recordings."""
import cv2,json,sys,numpy as np
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from edge.yolo_vit import YoloVit
from edge.edge_pipeline import analyze_video
out=Path('tmp/yolo_check')
out.mkdir(exist_ok=True)
src=Path('tmp/grocery/check/Alpro-Shelf-Soy-Milk_003.jpg')
f=cv2.imread(str(src))
t=YoloVit()
test=t.update(cv2.cvtColor(f,cv2.COLOR_BGR2GRAY))
assert {'bbox','center_norm','in_center_60','confidence','visible','laplacian_var'}<=test.keys()
video=out/'occlusion.avi'
writer=cv2.VideoWriter(str(video),cv2.VideoWriter_fourcc(*'MJPG'),30,(348,348))
assert writer.isOpened()
for i in range(54):
 frame=cv2.warpAffine(f,np.float32([[1,0,round(15*np.sin(i/7))],[0,1,0]]),(348,348),borderMode=cv2.BORDER_REPLICATE)
 if 22<=i<30: frame[:]=0
 writer.write(frame)
writer.release()
result=analyze_video(video,yolo=True)
rows=result['frames']
states=Counter(r['state'] for r in rows)
print(states)
print('lost',[(r['frame_idx'],r['visible']) for r in rows[22:31]])
assert states['tracked'] and states['detected']
assert all(not r['visible'] and r['dx'] is None for r in rows[22:30])
assert any(r['visible'] for r in rows[30:33])
Path(__file__).with_name('smoke.json').write_text(json.dumps(dict(source=str(src),states=states,rows=rows),indent=1))
