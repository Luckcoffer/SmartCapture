# 商品盒 YOLOv8n 实验版

保留原始 phone_runner.py 默认基线。实验版在命令中明确传入 --yolo，使用独立的 runs/yolo 目录和手机目录 ~/filming_robot_yolo。电脑端录制与手机端推理分别计时。实验期间没有启用摄像头、上传私人数据或更改手机环境。

## 训练与数据

图片来自 [Grocery Store Dataset](https://github.com/marcusklasson/GroceryStoreDataset)，作者为 Klasson、Zhang 和 Kjellström。逐图路径和 Git blob 见 sources.json。用 [Ultralytics YOLOv8n](https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov8n.pt) 初始化，224×224，冻结前 10 层，CPU 微调 12 轮。VitTrack 权重来自 SmartCapture 的 feature/chl-qa-and-bridge 分支，Git blob 为 99dd08d18b9c35082d30f6f6616d4578b1709430。训练数据、框架和权重各自遵循原来源的许可条件。

目标定义为单个主要纸盒商品 product_box，不识别商标、品名、正侧面或三维尺寸。原数据集提供分类信息，前景框根据实拍缩略图人工估计。21 款训练、5 款验证、5 款留出，款式互斥。239 张训练输入中有 21 张手持或货架实拍，168 张标准图旋转及背景合成，50 张果蔬负样本。数据相对偏向饮料和乳制品，背景和角度分布有限。不要据此推断药品、香皂、电子产品盒的识别率。

## 测试

- results.csv 是加入负样本后的训练日志。阈值 0.50 时，固定开发集误报从 4/15 降到 1/15，同时合格定位从 18/18 降至 16/18。见 before_negatives.json 和 threshold050.json。
- 最终阈值 0.25。evaluation.json 中 18 张单主体图有 17 张 IoU ≥ 0.50，15 张负样本有 1 张误报。另两张货架图只记录检测结果，不计入单主体指标。
- blind.json 是阈值冻结后另取的 15 张照片。10 张单主体中 9 张合格，5 张负样本没有误报。漏检 Yoggi-Strawberry-Yoghurt_005，计零后平均 IoU 0.649。这是小样本检查。
- smoke.json 使用公开实拍图模拟横移和 8 帧全遮挡。总计 54 帧，YOLO 检测 4 帧、VitTrack 跟踪 42 帧、丢失 8 帧，恢复可见时重新检测。该检查无法证明多目标遮挡后的身份一致。
- tmp/yolo_check 中的 offline_fixture 是公开图片生成的两段平移测试输入，验证剪辑及 JSON 格式。电脑端 QA 10/10 不能作为真机验收或真实正侧面拍摄证据。

## 接口

edge/yolo_vit.py 的 YoloVit.update(frame) 支持 BGR 和灰度图，优先保留颜色。每 12 帧或跟踪失败时调用 YOLO，OpenCV 只在轮廓与预测框重合度足够时校正。置信度在检测帧表示检测分数，在跟踪帧表示 VitTrack 分数。保留 bbox、center_norm、in_center_60、confidence、visible、laplacian_var。dx、dy 以画面宽高归一化，右正下正；dx_px、dy_px 为像素。目标丢失时坐标为空，控制端应暂停。ready_to_record 与 action_hint 为规则建议，未接入语言动作模型或执行器。

## 离线复现

从仓库根目录执行。仅做推理可直接使用 edge/models 下的 ONNX。训练使用 Python 3.11、torch 2.5.1、torchvision 0.20.1、ultralytics 8.3.152、onnx 1.17.0、requests、NumPy 和 OpenCV。将顶部链接的基础模型放到 tmp/yolov8n.pt。建议在独立工作树训练，train.py 会覆盖正式模型文件。获取公开素材需要网络。

~~~powershell
python training/fetch.py
python training/data.py
python training/train.py
python training/evaluate.py
python training/evaluate.py --blind
python training/smoke.py
python training/train_side.py
python training/compare_side.py
~~~

train_side.py 依赖主训练产生的 edge/models/carton.pt。用公开商品图合成小尺寸及窄侧面，在 224 像素输入上微调 8 轮。候选权重和训练缓存不纳入版本控制。[对比结果](side_comparison.json)显示合成测试集定位合格从 49/60 到 60/60，实拍开发集从 17/18 到 16/18，因而继续部署原模型。历史指标用于回归参考，重新训练可能出现浮动。

实时程序使用 ProductTracker 子类，叠加多帧确认、外观匹配、局部放大和光流。这里的静态评估只验证基础检测能力。
