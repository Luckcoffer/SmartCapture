from pathlib import Path
import os,shutil
os.environ.update(YOLO_OFFLINE='true',YOLO_AUTOINSTALL='false',YOLO_CONFIG_DIR=str(Path('tmp/yolo-config').resolve()))
import torch
torch.set_num_threads(6)
from ultralytics import YOLO
if __name__=='__main__':
    model=YOLO('tmp/yolov8n.pt')
    model.train(data='tmp/cartons/data.yaml', epochs=12,imgsz=224,batch=12,freeze=10,workers=0,
                device='cpu',optimizer='AdamW',lr0=.001,amp=False,seed=309,plots=False,
                mosaic=.25,close_mosaic=3,scale=.23,translate=.10,fliplr=.3,cache=False,
                project=str(Path('tmp/fit').resolve()),name='carton_bg',exist_ok=True)
    path=model.trainer.best
    trained=YOLO(path)
    saved=trained.export(format='onnx',opset=12,simplify=False,imgsz=224,dynamic=False)
    for src in (path,Path(saved)):
        shutil.copy2(src,Path('edge/models')/('carton'+src.suffix))
    trained.val(data='tmp/cartons/data.yaml',split='test',imgsz=224,batch=5,workers=0,plots=False,device='cpu',project='tmp/fit',name='heldout')
