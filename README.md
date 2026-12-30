# SmartCapture · 双机通信五轴视觉拍摄机械臂系统

本仓库为 **SmartCapture 双机通信机械臂系统** 主分支（`main`），已完成 **K40 Pro 端侧视觉识别（正面/侧面/顶面三面中心与趋势）**、**ESP32 五轴总线机械臂伺服控制（小米 9 173g 惯量抑振）**、**MiniCam 拍摄手机双机通信**、**PC 视觉工作台（`http://127.0.0.1:8899/`）**、**纯命令行统一控制工具（`arm_cli.py`）** 以及 **全套标准正楷（KaiTi）LaTeX 技术手册与优化方案报告** 的全栈整合。

> 📘 **配套技术文档与正楷 LaTeX 手册（含 `.tex` 源码与对应 `.pdf` 正楷成品）**
> - 全套标准正楷 LaTeX 源码与 PDF：[docs/latex/](docs/latex/)
>   - 全面优化方案报告：[双机通信机械臂系统全面优化方案报告.tex](docs/latex/双机通信机械臂系统全面优化方案报告.tex) ｜ [PDF](docs/latex/双机通信机械臂系统全面优化方案报告.pdf)
>   - 命令行操作手册：[命令行操作手册.tex](docs/latex/命令行操作手册.tex) ｜ [PDF](docs/latex/命令行操作手册.pdf)
>   - PID 控制与算法技术手册：[PID控制与算法技术手册.tex](docs/latex/PID控制与算法技术手册.tex) ｜ [PDF](docs/latex/PID控制与算法技术手册.pdf)
>   - 算法与控制闭环说明：[算法与控制闭环说明.tex](docs/latex/算法与控制闭环说明.tex) ｜ [PDF](docs/latex/算法与控制闭环说明.pdf)
>   - 双机通信零基础教程：[双机通信零基础教程.tex](docs/latex/双机通信零基础教程.tex) ｜ [PDF](docs/latex/双机通信零基础教程.pdf)
>   - 剪辑状态文件格式：[剪辑状态文件格式.tex](docs/latex/剪辑状态文件格式.tex) ｜ [PDF](docs/latex/剪辑状态文件格式.pdf)
> - 项目任务书、周报 PPT、Schema 与适配说明：[docs/project_docs/](docs/project_docs/) · [docs/manuals/](docs/manuals/) · [docs/edit_states.schema.json](docs/edit_states.schema.json)
> - 拍摄端 Android 源码与安装包：[android_minicam/](android_minicam/)（含 `拍摄端手机版.apk`）
> - 原有专题文档：[商品拍摄面四角点与姿态解算](docs/FACE_POSE.md) · [三组接口契约与示例](docs/VISION_INTERFACES.md) · [问题记录与实测结果](docs/VALIDATION.md) · [本地端口与调试说明](PORTS_AND_DEBUG.md) · [训练与数据来源](training/README.md) · [模型清单](edge/models/README.md)

---

## 一、2026-12-30 本次全面升级与改动汇总（含精确改动位置）

本次更新完成了视觉识别、机械臂惯量控制、防丢框回溯、双端强一致急停/关跟随、双通道成片归档、工作台首屏排版重构以及全套正楷 LaTeX 文档化，具体改动清单与文件位置如下：

| 模块 | 核心改动内容 | 改动文件与代码位置 |
|---|---|---|
| **1. 三面几何中心追踪与面间趋势引导** | 全面支持长方体 **正面 / 顶面 / 侧面** 三面联合分割（含 $240\times320$ 低清小盒最高 $4\times$ 上采样）；用 Shoelace 面积质心公式为三面分别布置独立几何中心追踪点（`face_centers`），并实时输出 **`正面→侧面`、`正面→顶面`、`侧面→顶面`** 三条中心移动趋势向量与换面建议（`face_transitions`）；明确“顶面与侧面”同属非正面拍摄目标、互为智能回退。 | `edge/face_pose.py`（`_quad_centroid`, `_build_face_centers_and_transitions`, `detect_cuboid_faces`, `analyze_cuboid_geometry`, `draw_face`）<br>`edge/dual_phone.py`（K40 网页端三面模式选择与趋势显示）<br>`workbench/static/app.js`（SVG 三面中心准星、箭头与 `#face-trend-bar` HUD） |
| **2. 手动三面框选（5s 有效 + 运动即消）** | 手动框选支持 **三面全识别 / 正面 / 顶面 / 侧面 / 主物体 / 空间 / 已标记物** 七种模式，顶面与侧面互为回退；修复工作台本地抓帧 `_grab_upright_frame()` 调用 `MiniCamClient.preview()`；严格落实 **5 秒有效倒计时** 与 **开始运动立刻消除选框**。 | `edge/roi_marked_detector.py`（`ManualRoiController`, `inspect_roi_for_marked`, `update`）<br>`workbench/workbench_server.py`（`_grab_upright_frame`, `_render_roi_inspect_crop_b64`, `set_manual_roi`, `recognize_in_roi`） |
| **3. 小米 9 (173g) 负载惯量抑振与五阶 S 曲线** | 针对末端挂载小米 9（173g + 手机框 $\approx 240\text{ g}$，$J_0\approx0.0215\text{ kg}\cdot\text{m}^2$，微摆周期 $\sim 0.48\text{ s}$），将换面与点到点插补升级为 **五阶最小加加速度（Minimum-Jerk）曲线 $u(s)=10s^3-15s^4+6s^5$**（起止速度与加速度均为 0），换面到位强制稳停 `0.65 s` 消振；ESP32 底层加入 **480 ms 反转惯性刹车**、微分速度阻尼（`KD=2.6/2.2`）与更紧斜率限幅（`SLEW=0.55/0.50`），彻底消除换面与跟拍中的左右/上下反复旋转振荡。 | `esp32/esp32_udp_arm.py`（头部 `MI9_PAYLOAD_G` / `REV_COOLDOWN_MS=480` 参数、`rst_flt()`、`on_vision()` 反转惯性刹车）<br>`workbench/workbench_server.py`（`_interp_axes_to_pwm()`, `_safe_move_to_pwm_pose()`） |
| **4. 视觉守卫防前冲 + 历史轨迹 1+4 自动回溯** | 正$\to$侧换面拆分为 **带视觉守卫的分段柔顺圆弧**，仅记录真实到达节点与 `box_visible` 标记，中途丢框立刻停前冲并等惯性稳停后回溯；新增后台守护循环 `_background_guard_loop()`，正常跟踪丢框 $\ge 1.35\text{ s}$ 绝不原地呆停，自动沿真实历史轨迹退 **1 步 $\to$ 最多再退 4 步 $\to$ 末次可见锚点 `_last_visible_pwm`** 直到重现识别框。 | `workbench/workbench_server.py`（`_pose_history`, `_record_pose_history()`, `_recover_box_along_history()`, `_safe_move_to_pwm_pose(..., vision_guard=True)`, `_background_guard_loop()`） |
| **5. 合理居中容差 + 正面 5 秒稳拍门槛** | 正面识别接入 **连续稳定 5 秒硬门槛** 后才开始向顶/侧面移动；放宽合理构图容差（正面初对准 `±18%`、正面 5 秒稳拍 `±22%`、顶/侧面停拍 `±16%`），不再因过度苛求零像素误差而迟迟不敢转拍侧面；顶/侧面居中后自动停拍导出。 | `workbench/workbench_server.py`（`_wait_for_box_centered()`, `start_face_switch()`, `start_front_side_workflow()`） |
| **6. 跟随总开关双端强一致彻底关停** | 修复旧版关闭跟随偶尔失效/回弹问题：用户显式关闭时立即上锁 `user_tracking_locked_off=True` 并打断所有换面/连拍/回溯/ROI 线程；K40 重试 3 次关闭源头发包并补发三重停机包，ESP32 重试 5 次确认 ACK + 补发 2 次急停；后台每 `1.6 s` 巡检防止 K40 重启后默认恢复发包；恢复 `/api/esp/zero` 一键无阻塞即时归零。 | `workbench/workbench_server.py`（`set_tracking_enabled()`, `_background_guard_loop()`, `/api/esp/tracking`, `/api/esp/stop`, `/api/esp/zero`）<br>`edge/dual_phone.py`（`POST /vision/tracking`）<br>`workbench/static/app.js`（ROI 透传当前 `trackingEnabled`） |
| **7. MP4 双通道默认归档 + 本地选文件夹 + 累计历史** | 每次拍摄/导流完成后，默认同时 **① ADB 自动复制到手机相册（`/sdcard/DCIM/SmartCapture/` 并刷新 Android MediaStore）** 与 **② 带唯一时间戳自动保存到用户自选本地默认文件夹（绝不覆盖旧文件）**；新增 Windows 原生文件夹选择弹窗与打开目录按钮；重构 `list_runs()` 永久保留全部 MP4 历史不被抓拍挤删，前端新增 **累计视频播放列表** 并每 4 秒自动刷新。 | `workbench/workbench_server.py`（`save_video_to_local_dir()`, `pick_local_save_dir_dialog()`, `set_local_save_dir()`, `sync_video_to_phone_album()`, `list_runs()`, `/api/save_dir/{pick,set,open}`）<br>`workbench/static/index.html` & `app.js`（本地目录栏、`#fs-video-history`、`refreshRuns()`） |
| **8. 工作台首屏置顶与左右均衡排版** | 将核心「🚀 一键识别开始录制与自动导出中心」置顶移至左栏首屏，将「📋 实时操作日志与历史录制成品」移入左栏底部彻底填满原左下角空白，右栏首屏置顶「🦾 机械臂操控中心」，顶栏新增直达 K40 视觉页（`:8091`）快捷链接；全部 213 个 DOM ID 与静态/API 链接自动化校验零缺失。 | `workbench/static/index.html`<br>`workbench/static/style.css`<br>`workbench/static/app.js` |
| **9. ESP32 命令行分片烧录与 CLI / 正楷 LaTeX 文档** | 精简 `esp32_udp_arm.py` 并新增 384B 分片串口烧录器 `esp32/flash_esp32.py` 彻底消除 Thonny `MemoryError`；提供全功能纯命令行控制器 `tools/arm_cli.py`；将全部 Markdown 手册及综合优化方案报告重写为 **全套标准正楷（KaiTi）XeLaTeX `.tex` 源码** 及一键编译脚本。 | `esp32/flash_esp32.py`<br>`tools/arm_cli.py`<br>`docs/latex/*.tex` & `docs/latex/compile_all_xelatex.ps1`<br>`docs/manuals/*.md` |

---

## 二、系统架构与四端固定地址

| 设备 | 角色 | IP / 串口 / 序列号 | 端口 / 访问方式 |
|---|---|---|---|
| **ESP32 五轴机械臂** | 底层总线舵机伺服控制（MicroPython v1.18） | `10.220.165.209` / `COM5` | UDP `9876`（跟拍/控制）、HTTP `8080`（状态）、UDP `8766`（发现） |
| **Redmi K40 Pro** | 计算端（Termux + YOLOv8n/VitTrack/三面解算） | ADB USB `e3d2b10` | SSH `127.0.0.1:8022`、视觉 HTTP `127.0.0.1:8091` |
| **拍摄端 MiniCam** | 小米 9 (173g) 推流与原片录制 | `10.220.165.26` | HTTP `8765` |
| **PC 视觉工作台** | 网页总控、轨迹规划、历史回溯与双通道归档 | `127.0.0.1` | HTTP `8899`（网页 http://127.0.0.1:8899/ ） |

---

## 三、快速启动与纯命令行运维

### 3.1 ESP32 固件一键分片烧录（无需 Thonny，彻底避免 `MemoryError`）

关闭 Thonny 后在 PowerShell 执行（使用含 `pyserial` 的 Python）：

```powershell
python esp32/flash_esp32.py --port COM5
```

### 3.2 建立 K40 Pro USB 转发并启动三面视觉服务

```powershell
adb forward tcp:8022 tcp:8022
adb forward tcp:8091 tcp:8091
# 在 K40 Termux 执行：
cd ~/filming_robot_yolo
bash detect.sh 10.220.165.26 --port 8765 --esp32 10.220.165.209:9876 --feedback-version 2
```

### 3.3 启动本机 PC 视觉工作台与 CLI

```powershell
python workbench/workbench_server.py --host 127.0.0.1 --port 8899
# 浏览器打开 http://127.0.0.1:8899/ （若刚更新代码请按 Ctrl+F5 强制刷新）

# 或使用纯命令行统一操控：
python tools/arm_cli.py status
python tools/arm_cli.py track off          # 双端强一致彻底关闭跟随
python tools/arm_cli.py track on           # 开启跟随
python tools/arm_cli.py home --ms 2200     # 一键即时归零
python tools/arm_cli.py face film --front-sec 5 --side-sec 4
```

### 3.4 编译全套正楷（KaiTi）LaTeX 技术手册与优化方案报告

在已安装 TeX Live 或 MiKTeX 的机器上执行：

```powershell
cd docs/latex
.\compile_all_xelatex.ps1
```

---

## 四、视觉坐标系与三面测量约定

**位置看商品整体，姿态看当前识别到的矩形拍摄面，三面几何中心与趋势向量用于换面引导。** 坐标以校正画面方向后的拍摄相机为准，X 向右、Y 向下、Z 沿光轴向前。

| 输出字段 | 测量基准与含义 | 正方向 / 用途 |
|---|---|---|
| `dx` / `dy` | 商品框中心与画面中心的归一化偏差 | 向右 / 向下为正 |
| `Roll` / `Pitch` / `Yaw` | 拍摄面三维欧拉角（单位 °，由 PnP 解算） | 顺时针 / 下沿更远 / 右沿更近为正 |
| `cuboid_faces` | 长方体可见多边形集合（正面、顶面、左/右侧面） | 画面多边形实时渲染 |
| `face_centers` | 正面、侧面、顶面各自精确面积质心（含像素与归一化坐标） | 三面独立十字准星追踪点 |
| `face_transitions` | `正面→侧面`、`正面→顶面`、`侧面→顶面` 有向移动趋势向量 | 为手动与自动换面提供直观方向与轴控参考 |

---

## 五、仓库目录结构

| 目录 | 说明 |
|---|---|
| `edge/` | K40 Pro 端侧视觉服务：YOLOv8n+VitTrack（`yolo_vit.py`）、三面几何中心与趋势（`face_pose.py`）、手动三面框选与标记库（`roi_marked_detector.py`）、多视角三角测深（`multiview_depth.py`）、双机接收（`dual_phone.py`）、自动拍片与剪辑 QA |
| `esp32/` | ESP32 MicroPython 五轴总线舵机控制器（`esp32_udp_arm.py`，含小米 9 惯量阻尼与反转刹车）与分片串口烧录器（`flash_esp32.py`） |
| `workbench/` | PC 视觉工作台后端（`workbench_server.py`，含五阶 S 曲线、视觉守卫 1+4 历史回溯、双端强一致跟随总开关、双通道自动归档与原生文件夹选择）与均衡排版前端（`static/{index.html,style.css,app.js}`） |
| `tools/` | 统一命令行操控入口（`arm_cli.py`）、相机标定与 MiniCam 准备工具 |
| `termux/` | MiniCam 客户端库（`minicam_lib.py`）、Mock 模拟拍摄端、ESP 心跳工具与协议自测 |
| `docs/` | 接口契约、姿态解算、`docs/manuals/` 全部 Markdown 手册、`docs/latex/` 全套标准正楷 `.tex` 源码及对应 `.pdf` 文件、`docs/project_docs/` 任务书与周报 PPT、`docs/edit_states.schema.json` |
| `android_minicam/` | 拍摄端 Android MiniCam App 完整源码及 `拍摄端手机版.apk` 安装包 |
| `host/`、`tests/`、`training/` | 电脑桥接工具、自动化回归测试与模型训练脚本 |

> **安全与提交约定**：`.gitignore` 已自动排除 `keys/`、`runs/`、`tmp/`、本地录像 `.mp4` 与私钥文件，请勿将任何 SSH 密钥或现场大体积原片提交至远端仓库。
