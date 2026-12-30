# 单个矩形拍摄面的四角点与姿态

适用于基本直立、轮廓清楚、同一平面四角都可见的长方体包装。绿色框和 dx、dy 仍表示商品整体。蓝线和黄色 A、B、C、D 表示候选拍摄面。原有 tilt_deg 是画面内的二维直线角，和 PnP 的 roll_deg 分开使用。

## 先检查四角

部署时使用原有的 `python host/phone_runner.py --yolo deploy`。新版部署清单含 face_pose.py。直接按原方法启动 detect.sh 即可检测四角。没有标定时仍可查看 /frame.jpg 和 /result.json，检测到角点时 pose_reason 为 NO_CALIBRATION。

检查蓝线是否落在同一面的外边缘。印刷标签、背景矩形和两个面拼成的轮廓都可能造成误检。当前算法在跟踪框附近按轮廓、四边支持度和占比选择一个矩形。外轮廓断开时，尝试拟合四条边并求交点。已知比例时，如果俯拍包含盒盖，程序还会检查盒盖接缝、侧边收敛方向和重投影误差。程序不能辨认正面和右侧面的语义，也不能保证换视角后仍为同一面。大幅横滚可能导致角点重新排序。当前阶段仅用于观测和验证。

## 标定拍摄手机

使用实际拍摄端、镜头、焦段、预览尺寸、裁剪与画面方向。用 /raw.jpg 保存不同距离、位置和倾斜角度的棋盘格图像，覆盖画面中心和边缘。使用未画框、已纠正方向的预览。工具要求至少 8 张成功检测，建议采集 15 至 25 个不同视角。不要混用镜头或画面方向。

下例假定预览报告 rotation 为 0，棋盘格横向 9 个、纵向 6 个**内角点**。请按实际值替换。校正后的图像不再额外旋转。

~~~powershell
python tools/calibrate_preview.py runs/board --inner 9 6 --rotation 0 --out runs/camera.json
adb push runs/camera.json /sdcard/Download/camera.json
~~~

输出含 width、height、rotation、fx、fy、cx、cy、distortion 及各张图的像素重投影误差。剔除模糊和明显偏差图，检查内参是否合理，用独立的已知角度复核。程序检查尺寸和旋转值，无法自动发现同尺寸下的变焦或防抖裁剪变化。电脑摄像头测试必须使用电脑摄像头自己的标定文件。

## 选择一种比例来源

在有存储权限的计算手机 Termux 中执行。下例拍摄面的宽高比为 2∶3，宽度和高度必须使用同一个单位。填写 100 150 与 2 3 解算的角度相同。程序只使用比例，不输出毫米距离。

~~~bash
bash ~/filming_robot_yolo/detect.sh 192.168.1.101 --port 8765 \
  --pose-config /sdcard/Download/camera.json --face-size 2 3
~~~

未知宽高时，启动前让镜头正对目标面，改用以下选项。四角去畸变后，程序检查对边长度与相邻边正交性，并由归一化单应矩阵的前两列估计宽高比。连续 5 次合格且比例变化不超过 3% 时锁定中位数。弱透视下斜拍也可能通过检查，起始机位需人工确认。换商品时调用 /vision/reset，自动学习的比例会清除。显式指定的固定比例要在重启时修改。

~~~bash
bash ~/filming_robot_yolo/detect.sh 192.168.1.101 --port 8765 \
  --pose-config /sdcard/Download/camera.json --learn-front-ratio
~~~

## 读取观测

从 /result.json、/vision/observe 或调试 positions.jsonl 读取。UDP v1 保持原位置协议，传输五个量时启用 [UDP v2](VISION_INTERFACES.md#udp-v2-五个测量值)。预览上的 R、P、Y 来自该帧计算，使用时仍需检查实时 JSON 的会话、帧龄和有效性。

| 字段 | 约定 |
|---|---|
| face_corners_px | 在纠正方向后的像素坐标中，依次为左上、右上、右下、左下。未检测到时为 null |
| face_aspect | 当前面宽度除以高度 |
| pose_valid、pose_reason | 姿态是否有效及无效原因。无效时三个角度和法向量均为 null |
| dx、dy | 商品整体框中心减画面中心再分别除以宽、高，向右和向下为正 |
| Roll、Pitch、Yaw | 拍摄面相对于相机的姿态角，单位为度。HTTP 同时保留 roll_deg、pitch_deg、yaw_deg |
| tilt_deg | 二维辅助量。提取框内直线段，将互相垂直的边视为同一方向，按长度加权估计相对最近水平或垂直方向的偏角。每隔 90° 重复，顺时针为正 |
| normal_cam | 指向盒外的表面法向量。正对时约为 [0,0,-1] |
| reprojection_error_px | 四角点重投影距离的均方根，单位为像素。小误差不能证明识别到正确的面 |

相机坐标轴 X 向右，Y 向下，Z 向前。拍摄面局部 X 自 A 指向 B，Y 自 A 指向 D，Z 指向盒内。物体到相机的旋转矩阵采用 Rz(roll) Ry(yaw) Rx(pitch)。正对且面内方向与相机对齐时，三个角接近零。参考帧学习宽高比，不对角度做首帧归零。这里没有使用重力传感器或机械臂基座坐标。单轴正转时，横滚为画面顺时针，俯仰为下沿远离镜头，偏航为右沿靠近镜头。控制组需要结合轨迹和手眼标定再转换，不能直接把角度当关节指令。

程序使用 IPPE 求候选解，逐个做 LM 优化。姿态候选重投影误差过大、深度或朝向不合理、两个不同法向量的解释相近时撤销姿态。无效原因还包括 NO_QUAD、MULTIPLE_FACES、CALIBRATION_MISMATCH、WAIT_FRONT、UNTRUSTED_TARGET、FRAME_STALE 等。不要用上一帧角度或零补缺。

## 本地验证

在仓库根目录运行，先准备 MiniCam 依赖。

~~~powershell
python tools/prepare_minicam.py
$env:PYTHONPATH = (Resolve-Path tmp/minicam).Path
python tests/test_face_pose.py -v
~~~

合成投影和 JPEG 测试用于验证几何和接口。实际精度还需在目标手机上用不同角度、距离和光照独立测量。
