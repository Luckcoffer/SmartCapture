# SmartCapture · K40 Pro 端侧商品视觉

周明昊维护的 Python 视觉分支 `feature/zmh-shibie`。计算手机接收 MiniCam 的 JPEG 预览，在 Termux 内定位和跟踪一个商品盒，输出中心偏差、拍摄面姿态、身份估计、清晰度及构图状态。控制组执行获准动作。

**当前状态**　已跑通电脑摄像头 → K40 Pro 推理 → 电脑回显。正面跟踪可用于联调，窄侧面、拿远、遮挡后仍会丢锁。最新版接口已做本地回归，真实双机网络、ESP32 机械臂和五轮整机盲测尚未验收。

[商品拍摄面四角点与姿态解算](docs/FACE_POSE.md) · [三组接口契约与示例](docs/VISION_INTERFACES.md) · [问题记录与实测结果](docs/VALIDATION.md) · [训练与数据来源](training/README.md) · [模型清单](edge/models/README.md)

## 本次更新

- [商品跟踪](edge/yolo_vit.py)加入短时外观参考和近距离重捕获，首次锁定时用检测结果核对轮廓，降低背景误锁风险。
- [拍摄面识别](edge/face_pose.py)在商品框附近找四角，轮廓断开时拟合四条边。俯拍时结合盒盖接缝与透视关系检查正面上沿。可输入宽高比，也可在正对商品时学习比例。
- [标定工具](tools/calibrate_preview.py)从同一取图模式的棋盘格图像生成相机参数。[双机接收端](edge/dual_phone.py)支持显示四角和姿态。MiniCam 客户端更新至 `a375450`，支持 0.7.0 自动登录。
- [控制组接口](docs/VISION_INTERFACES.md)保留 HTTP 原字段和 UDP v1。HTTP 与可选 UDP v2 均提供 `dx`、`dy`、`Roll`、`Pitch`、`Yaw`。部署命令会同步新增的姿态模块，标定文件需按拍摄设备单独配置。

### 倾斜相对什么测量

**位置看商品整体，姿态看当前识别到的矩形拍摄面。** 坐标以校正画面方向后的拍摄相机为准，X 向右、Y 向下、Z 沿光轴向前。拍摄面平行于成像面、上边水平且文字朝上时，三个姿态角接近 0°。首帧只用于识别目标或学习比例，不会把初始斜拍角度扣掉。

| 输出 | 测量基准 | 正方向（单轴变化） |
|---|---|---|
| `dx` | 商品框中心与画面中心的水平像素差除以画面宽度 | 向右为正 |
| `dy` | 商品框中心与画面中心的垂直像素差除以画面高度 | 向下为正 |
| `Roll` | 绕 Z 轴横滚，单位 ° | 画面中顺时针为正 |
| `Pitch` | 绕 X 轴俯仰，单位 ° | 拍摄面下沿比上沿离镜头更远为正 |
| `Yaw` | 绕 Y 轴偏航，单位 ° | 拍摄面右沿比左沿更靠近镜头为正 |

例如，机械臂斜拍时仍可将商品放在画面正中，此时 `dx`、`dy` 接近零，`Yaw` 可以明显偏离零。控制组应结合目标机位和手眼标定使用观测值，不能把三个角直接当作关节调整量。它们不代表重力水平或机械臂基座姿态。

三维角度由拍摄面四角、宽高比和相机标定参数经 PnP 解算。画面中的 `Tilt`（`tilt_deg`）只表示框内主要直线相对最近水平轴或垂直轴的二维偏角，不能代替三维姿态。详见[坐标系、标定与失效原因](docs/FACE_POSE.md)。

**实测范围**　K40 Pro 后摄 1280×720 实拍后在手机上抽帧回放。正面片段 68 帧中 57 帧姿态有效，变换机位片段 178 帧中 67 帧有效，其中 84 帧未锁定目标。前者自动学习宽高比，后者沿用同一盒子的比例。结果仅说明这些样本上的解算情况，尚未验证绝对角度精度、连续换面和机械臂实时闭环。

## 先按角色选择入口

| 对接方 | 使用入口 | 约定 |
|---|---|---|
| 双机通信组 | [MiniCam 客户端](https://github.com/Luckcoffer/SmartCapture/tree/a375450a4327c0eeda35fc7bd0ca7dc28ced3e4c) | 从拍摄端 8765 拉取 /v1/preview.jpg，按帧号去重并校正方向。兼容 0.2.0 无鉴权和 0.7.0+ 自动登录 |
| VLA / 调度 | GET /result.json，POST /vision/observe、/vision/reset | 本机 8091。用 observation_id 取同帧图片。收到真实 arrived 后重新观测，accepted 不能代替到位 |
| ESP32 | 可选 UDP JSON 单播 | 只发测量值。valid=false 或超时停止使用偏差，设备侧负责权限、限位及停止保护 |
| 剪辑 | contract_<任务号>.json 中 edit_manifest[].usable_intervals | 对应原片时间轴。空列表代表没有合格候选，需复核素材 |
| QA | [测试记录](docs/VALIDATION.md) | 带框率、定位准确率和居中率分别统计。每次换盒建立新任务 |

## 1. 电脑端快速验证

从分支根目录打开 PowerShell。推荐 Python 3.11，需安装 Git。准备脚本读取队友分支的固定提交，校验后写入 tmp/minicam，不切换分支。以下测试不开摄像头，不驱动设备。请保证本机 8091 和 8093 空闲。

~~~powershell
git clone --branch feature/zmh-shibie https://github.com/Luckcoffer/SmartCapture.git
cd SmartCapture
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python tools/prepare_minicam.py
$env:PYTHONPATH = (Resolve-Path tmp/minicam).Path
python edge/check_box.py
python tests/test_vision_api.py
python tests/test_observations.py
python tests/test_face_pose.py
~~~

## 2. 部署到已配置的计算手机

电脑需有 ADB、scrcpy、OpenSSH 客户端。手机开启 USB 调试并授权电脑。Termux 需要 sshd、Python、NumPy、带 DNN 和 TrackerVit 的 OpenCV，原片处理还需 FFmpeg 和 ffprobe。当前 K40 的启动脚本支持独立依赖目录和 Python 3.14。全新手机需自行配置兼容运行库，部署脚本只同步项目文件。

~~~powershell
python host/phone_runner.py info
# 仅在已有 Termux 环境、电脑还未配对时运行下一行
python host/phone_runner.py init-phone --pair-only
~~~

若执行配对，在手机 Termux 检查并执行 bash /sdcard/Download/k40_pair.sh。确认 sshd 正运行。首次安装或更新 MiniCam 时执行下列传输，在已有队友环境时先核对版本，不覆盖对方修改。

~~~powershell
adb push tmp/minicam/minicam_lib.py /sdcard/Download/minicam_lib.py
~~~

在 Termux 已授权存储访问的前提下执行以下命令。更新会覆盖旧版，请先备份本地修改。确认输出包含 password、token 和 auto_auth。

~~~bash
mkdir -p ~/minicam
cp /sdcard/Download/minicam_lib.py ~/minicam/minicam_lib.py
PYTHONPATH="$HOME/minicam" python -c "import inspect, minicam_lib; print(inspect.signature(minicam_lib.MiniCamClient.__init__))"
~~~

回到电脑验证 SSH 和部署。必须带 --yolo，省略时使用另一套基线。部署目录为 ~/filming_robot_yolo。

~~~powershell
python host/phone_runner.py --yolo check-ssh
python host/phone_runner.py --yolo deploy
~~~

## 3. 选择一种运行方式

**只有计算手机时**，电脑提供摄像头和显示窗口，K40 Pro 运行视觉模型。以下命令任选其一。R 更换商品，Q 退出。调试数据回收到 runs/yolo/dual_时间戳/，默认不录视频。

~~~powershell
python host/webcam_to_k40.py --seconds 30 --task-id T001 --camera-id PC
python host/webcam_to_k40.py --guide --task-id T002 --camera-id PC
python host/webcam_to_k40.py --side --task-id T003 --camera-id PC
~~~

**真实双机时**，两机接入可互访的可信局域网，拍摄手机前台打开拍摄端 App 并保持亮屏。在 K40 Termux 执行，替换示例地址。

~~~bash
# 仅 0.7.0+ 需要以下两行，在 Bash 中输入拍摄端管理员密码
IFS= read -rs -p "MiniCam 密码  " MINICAM_PASSWORD && echo
export MINICAM_PASSWORD
bash ~/filming_robot_yolo/detect.sh 192.168.1.101 --port 8765 --task-id T004 --target-id BOX01
~~~

0.7.0+ 首次返回 AUTH_REQUIRED 时，客户端自动登录并携带 X-Session-Token 重试。拍摄端只允许一个控制会话。识别期间请勿另开预览、录制或控制台登录。若出现 SESSION_REPLACED，客户端不会自动抢回会话。请先退出其他控制端，再重启识别服务。

浏览器打开 http://127.0.0.1:8091/ ，本机控制程序读取 http://127.0.0.1:8091/result.json 。Ctrl+C 停止。两种模式不能同时占用 8091。ESP32 反馈默认关闭，完成接收端空载检查后再按[接口文档](docs/VISION_INTERFACES.md)配置。

### 读取五个测量值

在计算手机使用与拍摄端镜头、分辨率、裁剪、方向匹配的标定文件。已知拍摄面宽高比时，可将下方 `--learn-front-ratio` 换成 `--face-size 2 3`（示例宽高比 2∶3）。自动学习时先正对商品并保持四角可见。

~~~bash
bash ~/filming_robot_yolo/detect.sh 192.168.1.101 --port 8765 \
  --pose-config /sdcard/Download/camera.json --learn-front-ratio
~~~

在计算手机读取 `GET /result.json` 或 `POST /vision/observe`。HTTP 的 `roll_deg`、`pitch_deg`、`yaw_deg` 分别与 `Roll`、`Pitch`、`Yaw` 同值。角度只在 `pose_valid=true` 时使用，失效时为 `null`。仅有商品框也可能输出有效位置。

需要通过 UDP 联调时，在启动命令末尾追加 `--esp32 192.168.1.103:9000 --feedback-version 2`，替换为接收端地址。只指定 `--esp32` 时沿用 v1，省略地址时不发包。接收端按[接口文档](docs/VISION_INTERFACES.md)分别检查位置和姿态有效性。

**原片与剪辑**　上述视觉服务不启动录制。已有同一任务的 front_raw.mp4 和 side_raw.mp4 时，放到 runs/yolo/T005/ 后运行 python host/phone_runner.py --yolo produce --task-id T005。保留原片和失败报告。

## 4. 仓库结构与开发约定

| 目录 | 内容 |
|---|---|
| edge/ | 手机上的接收服务、模型、视觉状态、剪辑和 QA。baseline/ 保留历史基线 |
| host/ | 部署、电脑摄像头桥接、显示与离线分析工具 |
| tests/ | HTTP、UDP、模拟 MiniCam 与兼容性回归 |
| tools/ | MiniCam 客户端准备、棋盘格相机标定 |
| training/ | 数据清单、训练、评估和实验结果 |
| docs/ | 联调协议、问题记录及验收说明 |

团队按人分支开发，本分支沿用 demo_redmi_k40_pro 的工程基础。提交前执行快速验证。改协议时同步更新接口文档和兼容性测试。不要提交 keys/、runs/、tmp/、用户原片、训练缓存或本机配置。模型变更需记录来源、哈希和对照指标。
