# SmartCapture · K40 Pro 端侧商品视觉

周明昊维护的 Python 视觉分支 `feature/zmh-shibie`。计算手机接收 MiniCam 的 JPEG 预览，在 Termux 内定位和跟踪一个商品盒，输出中心偏差、拍摄面姿态、身份估计、清晰度及构图状态。控制组执行获准动作。

**当前状态**　已跑通电脑摄像头 → K40 Pro 推理 → 电脑回显。正面跟踪可用于联调，窄侧面、拿远、遮挡后仍会丢锁。最新版接口已做本地回归，真实双机网络、ESP32 机械臂和五轮整机盲测尚未验收。

[商品拍摄面四角点与姿态解算](docs/FACE_POSE.md) · [三组接口契约与示例](docs/VISION_INTERFACES.md) · [问题记录与实测结果](docs/VALIDATION.md) · [训练与数据来源](training/README.md) · [模型清单](edge/models/README.md)

## 本次更新

- [MiniCam 一镜到底](#minicam-从正面连续运镜到顶面)从正面停留到向上运镜、顶面停留全程只录一次。手机保留原片，电脑按原始帧时间处理防抖。
- [正面与顶面顺序拍摄](#k40-后摄手动框选正面和顶面)在电脑取景窗分别保存两张参考图。连续稳定录满 5 秒正面并校验文件后，再等待顶面就位。原来的正面、侧面和双机入口保持可用。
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
python tests/test_front_top.py
python tests/test_one_take.py
~~~

### MiniCam 从正面连续运镜到顶面

适用于小米 8 等运行 MiniCam 0.7.0 的拍摄手机。电脑需已安装上述依赖并运行过 `python tools/prepare_minicam.py`。打开手机 MiniCam，授权相机并保持横屏。仅连接一台已授权 USB 调试的手机时，在项目根目录运行以下命令。

~~~powershell
adb forward tcp:18765 tcp:8765
python host/one_take.py --port 18765 --move 5
adb forward --remove tcp:18765
~~~

也可通过 `--host <手机IP> --port 8765` 直连。连接密码在本机弹窗输入。使用上一次同款商品、同一机位的参考时，可追加 `--refs <含front_ref.png和top_ref.png的目录>`。小米 8 实测横拍文件附带旋转标记，若播放器中画面侧转，录制或处理时追加 `--native` 以保留原始像素方向。

1. **登记**　正对商品正面拖框、按 Enter，然后对顶面重复操作。R 重画当前框，录制前按 N 可从头登记。回到正面，让整个纸盒在画面中心，边缘留至少 10% 的余量。
2. **FRONT**　按空格倒计时 3 秒。正面匹配且稳定约 0.8 秒后启动手机原生录制。看到 REC 后保持 5 秒。
3. **MOVE UP**　让镜头沿竖直圆弧向上运动，始终对准商品，避免抬高之后才低头。跟随进度条缓起、平移、缓停。默认 5 秒，可用 `--move` 设为 3 至 12 秒。两张模板在斜视角都可能暂时失配，期间保持连续录制。
4. **TOP**　保持顶面清晰居中 5 秒。短于约 200 毫秒的移动或失配允许恢复，持续异常会重新评估顶面停留时间。顶面阶段最多录 11 秒。Q 或 Esc 提前结束，已开录时尝试取回原片。

拍摄距离改变较多时，可选 `--timed` 让操作者根据取景窗的十字中心和留白框把握构图。该选项保留端点匹配提示，按空格倒计时后固定录制正面 5 秒、运镜指定秒数、顶面 5 秒，不等待识别通过。MiniCam 的预览与原片长宽比可能不同，商品上下两边应多留空间。

每次取景单独保存在 `runs/arc_<时间戳>/`。程序用预览判断端点，收到匹配的 DONE 回执后取回手机录制的 `arc_raw.mp4`。正常完成后生成无声的 `front_to_top.mp4`，只做整段的平移与旋转防抖，固定放大不超过 1.10 倍，不拼接、不插帧。保留原片和逐帧观测。提前退出或顶面无法确认时检查原片，按需手动运行以下命令。

~~~powershell
python host/smooth_take.py <原片路径> --output <单独的输出路径.mp4>
~~~

后期可用 `--interval 0.65 16.60` 选择起止秒数，中间不剪切。默认 `--sigma 0.16` 为轨迹平滑的高斯核标准差（秒）。例如 `--max-zoom 1.052` 约束固定放大倍率，保留更多画面边缘。

`front_to_top.json` 记录输出帧数、时长、裁切倍率、运动估计失败帧和大于 100 毫秒的时间间隔。应回看商品是否完整、是否有急停、反向移动、反光或失焦。防抖只能减轻细小晃动，无法恢复遮挡、严重运动模糊或离开画面的商品。

**控制组对接**　当前进度条仅提示节奏，程序不驱动机械臂。移动进度按五次曲线 `10u³ − 15u⁴ + 6u⁵` 计算，`u` 为从 0 到 1 的归一化运镜时间。起止速度和加速度为零。观测日志用 `phase` 区分 FRONT、MOVE UP、TOP，`progress` 仅在 MOVE UP 阶段表示建议轨迹进度，不能作为实际到位反馈。

### K40 后摄手动框选正面和顶面

单手机模式使用 K40 后摄，电脑通过 USB 接收画面、识别和保存无叠加的 H.264 视频。手机开启 USB 调试并授权，关闭其他占用后摄的应用。电脑安装 scrcpy 和上面的 Python 依赖。在仓库根目录运行以下命令。

~~~powershell
python host/live_viewfinder.py --task-id box01 --face front-top
~~~

1. **登记正面**　商品保持静止。将后摄移到希望拍摄正面的位置，尽量正对、居中。看到 `SELECT FRONT` 后，按住左键拖框，紧贴正面边缘，保留清晰文字或图案，避免框入桌面。按下鼠标时画面冻结，松开后可重画。按 Enter 保存，按 R 取消当前框并恢复实时画面。
2. **登记顶面**　将镜头移到商品上方，正对顶面。看到 `SELECT TOP` 后同样拖框并按 Enter。两个面分别取图，顶面应尽量完整，避免只框到一条窄边。纯色无纹理、模糊、过小或与正面过于相似的框会被拒绝。
3. **拍正面**　回到正面机位，对照右上角的参考图调整距离和方向。出现 `1/2 FRONT`，正确匹配且居中稳定至少 350 毫秒后开始录制。看到 `REC` 时保持不动，进度条走满前不要换面。
4. **拍顶面**　看到 `2/2 TOP` 后再将手机移至顶面机位。移动过程不计入成片。顶面重新匹配并稳定后自动录制，默认也拍 5 秒，可追加 `--top-seconds 3` 改成 3 秒。两段保存后窗口自动关闭。Q 或 Esc 提前结束，保留已完成的片段。

每次运行创建独立的 `runs/<任务号>/front_top_<时间戳>/`，包含 `front_ref.png`、`top_ref.png`、`front_raw.mp4`、`top_raw.mp4` 和逐帧记录 `measurements.jsonl`。程序按电脑收到的解码帧时间写入视频并核对帧数与时长。连续帧间隔超过 250 毫秒、目标丢失、两面难以区分、明显模糊、偏离中心或相对起始位置漂移时，丢弃本次未完成片段，重新稳定后从零录制。

**使用边界**　[识别模块](edge/front_top.py)按参考图的外观匹配，搜索宽高约为登记时 85% 至 115% 的目标。若反复提示 `FIND TARGET`，先恢复登记时的距离和手机朝向。该模式由人或外部控制器移动手机，程序只切换待拍面，不下发机械臂运动指令，也不启动 MiniCam 双机服务。

日志中的 `dx`、`dy` 以当前框选面的中心为准。可追加 `--pose-config <标定文件路径>`，使用同一相机、分辨率和方向的标定参数，两个面分别学习宽高比。姿态有效时记录 `Roll`、`Pitch`、`Yaw`，无效时为 null。录制依据是图像匹配、清晰度、居中和稳定性，不能据此认定相机与商品面严格垂直。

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
