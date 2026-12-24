# SmartCapture · K40 Pro 端侧商品视觉

周明昊维护的 Python 视觉分支 `feature/zmh-shibie`。计算手机接收 MiniCam 的 JPEG 预览，在 Termux 内定位和跟踪一个商品盒，输出中心偏差、身份估计、清晰度及构图状态。调度组决定是否拍摄，控制组执行获准动作，剪辑组读取原片候选区间。

**当前状态**　已跑通电脑摄像头 → K40 Pro 推理 → 电脑回显。正面跟踪可用于联调，窄侧面、拿远、遮挡后仍会丢锁。最新版接口已做本地回归，真实双机网络、ESP32 机械臂和五轮整机盲测尚未验收。

[三组接口契约与示例](docs/VISION_INTERFACES.md) · [问题记录与实测结果](docs/VALIDATION.md) · [训练与数据来源](training/README.md) · [模型清单](edge/models/README.md)

## 先按角色选择入口

| 对接方 | 使用入口 | 约定 |
|---|---|---|
| 双机通信组 | [MiniCam 客户端](https://github.com/Luckcoffer/SmartCapture/tree/37b8ec26cb0395eb547bdfeb42109bd20b175ab9) | 从拍摄端 8765 拉取 /v1/preview.jpg，按帧号去重并校正方向。新版拍摄端如要求令牌，需先对齐鉴权 |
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
~~~

## 2. 部署到已配置的计算手机

电脑需有 ADB、scrcpy、OpenSSH 客户端。手机开启 USB 调试并授权电脑。Termux 需要 sshd、Python、NumPy、带 DNN 和 TrackerVit 的 OpenCV，原片处理还需 FFmpeg 和 ffprobe。当前 K40 的启动脚本支持独立依赖目录和 Python 3.14。全新手机需自行配置兼容运行库，部署脚本只同步项目文件。

~~~powershell
python host/phone_runner.py info
# 仅在已有 Termux 环境、电脑还未配对时运行下一行
python host/phone_runner.py init-phone --pair-only
~~~

若执行配对，在手机 Termux 检查并执行 bash /sdcard/Download/k40_pair.sh。确认 sshd 正运行。首次准备 MiniCam 时执行下列传输，在已有队友环境时先核对版本，不覆盖对方修改。

~~~powershell
adb push tmp/minicam/minicam_lib.py /sdcard/Download/minicam_lib.py
~~~

在 Termux 已授权存储访问的前提下执行以下命令。已有文件时 cp -n 保留原文件。

~~~bash
mkdir -p ~/minicam
cp -n /sdcard/Download/minicam_lib.py ~/minicam/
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
bash ~/filming_robot_yolo/detect.sh 192.168.1.101 --port 8765 --task-id T004 --target-id BOX01
~~~

浏览器打开 http://127.0.0.1:8091/ ，本机控制程序读取 http://127.0.0.1:8091/result.json 。Ctrl+C 停止。两种模式不能同时占用 8091。ESP32 反馈默认关闭，完成接收端空载检查后再按[接口文档](docs/VISION_INTERFACES.md)配置。

**原片与剪辑**　上述视觉服务不启动录制。已有同一任务的 front_raw.mp4 和 side_raw.mp4 时，放到 runs/yolo/T005/ 后运行 python host/phone_runner.py --yolo produce --task-id T005。保留原片和失败报告。

## 4. 仓库结构与开发约定

| 目录 | 内容 |
|---|---|
| edge/ | 手机上的接收服务、模型、视觉状态、剪辑和 QA。baseline/ 保留历史基线 |
| host/ | 部署、电脑摄像头桥接、显示与离线分析工具 |
| tests/ | HTTP、UDP、模拟 MiniCam 与兼容性回归 |
| tools/ | 跨分支依赖准备 |
| training/ | 数据清单、训练、评估和实验结果 |
| docs/ | 联调协议、问题记录及验收说明 |

团队按人分支开发，本分支沿用 demo_redmi_k40_pro 的工程基础。提交前执行快速验证。改协议时同步更新接口文档和兼容性测试。不要提交 keys/、runs/、tmp/、用户原片、训练缓存或本机配置。模型变更需记录来源、哈希和对照指标。旧版 C++ 独立维护在 [feature/zmh-nanotrack-cpp](https://github.com/Luckcoffer/SmartCapture/tree/feature/zmh-nanotrack-cpp)。
