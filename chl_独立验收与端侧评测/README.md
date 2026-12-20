# 陈汉理（任务书 5.2 设计对照 · 独立验收与安全建模）— SmartCapture 归档工程

> **所属分支**：`feature/chl-qa-and-bridge`（每人独立分支与独立文件夹，与主仓其他成员目录不冲突）
> **更新时间**：2026-12-21（周一，北京时间 `UTC+8`）
> **第二周测试用例清单**：[W2_test_cases.json](./W2_test_cases.json)
> **Redmi Note 14 Pro+ 真机测试结果数据**：[W2_real_device_results.json](./W2_real_device_results.json)（原始运行记录位于 `03_filming_robot_qa_studio/runs/`）
> **个人展示网站**：https://charlie1552818.github.io/filming-robot-qa-studio/

---

## 一、目录结构与职责归档

```text
chl_独立验收与端侧评测/
├── 01_comparison_vision_model/      # 25 组端侧视觉方案（11 首帧免手选 + 14 连续跟踪）高通真机/C++17 ARM64 基准套件
├── 02_three_device_bridge_redmi_exp/# 摄影-计算-控制三端最小可行 HTTP/UDP 桥接（含 One-by-One Step JSON / RLDS / ROS2 导出与 126.38s 压测）
└── 03_filming_robot_qa_studio/      # W1-W4 独立验收工作台 (:8788) + MiniCam v1.0 适配器 + 免 ffprobe 解码验片器 + W2 七类故障注入套件
```

---

## 二、全组端口与接口对齐约定（W2 联调必读）

| 模块 | 默认端口 | 说明 |
| :--- | :---: | :--- |
| **拍摄手机 `MiniCam`（刘智研 6.2）** | `:8765` | 手机内 `ServerSocket(8765)` 提供 `/v1/health`、`/v1/status`、`/v1/record/start`、`/v1/record/stop`、`/v1/preview.jpg`、`/v1/file`、`/v1/events` 共 7 个端点 |
| **独立验收评测台 `QA Studio`（陈汉理 5.2）** | `:8788` | 已从 `8765` 迁至 `8788`，彻底消除与 `MiniCam` 的端口冲突；内置 `/api/minicam/probe` 与 `/api/minicam/verify-clip` |
| **端侧视觉实时控制桥（周明昊/吴世轩/陈汉理）** | HTTP `:8790` / UDP `:9876` | 低频任务与回执走 HTTP `One-by-One Step JSON`（P50 `6.67 ms`），30Hz 云台偏角走紧凑单行 UDP（P50 `0.81 ms`） |

---

## 三、W2 核心新增能力与一键联调命令

进入 `03_filming_robot_qa_studio/` 后即可直接运行：

### 1. 免 `ffprobe` 的 MP4 `tkhd` 旋转矩阵 + OpenCV 逐帧硬解码核验
解决本机未安装 `ffprobe` 导致解码级校验 `SKIP`，以及竖拍 `1920×1080 + 90° tkhd` 旋转标签在 OpenCV 下躺倒的问题：
```bash
python -m backend.cli verify-clip <原片路径.mp4> --sha256 <X-Clip-Sha256回执哈希>
```
- 纯 Python 解析 ISO-BMFF 顶层 box（`ftyp`/`moov`/`mdat`）、`mvhd` 时长与视频轨 `tkhd` 3×3 定点旋转矩阵（自动识别 `0°/90°/180°/270°` 并建议夹具横装方案 A）；
- 调用 `cv2.VideoCapture` 逐帧硬解码并按 `tkhd` 自动扶正画面后，实测可解码总帧数、首/中/尾拉普拉斯方差清晰度（`≥ 45`）、中央 60% 构图在框率（`≥ 80%`）、过曝像素占比（`< 45%`）与 `X-Clip-Sha256` 对账。

### 2. W2 七类故障注入与实机/仿真分表复核套件（任务书 5.2 / 7.2 / 3.2 & 17 页模板 P06）
每次运行均在 `runs/W2D1_<case_id>_<北京时间ts>/` 下新建独立空目录（非空拒覆盖），自动保存 `request.json`、`device_receipt.json`、`final_state.json`，并在 `runs/W2_fault_audit_report.md` 中将 **`REAL`（真机）与 `SIM`（仿真）严格分表输出**：

```bash
# 本地协议与真 MP4 编解码自测（SIM 单列，不计入实机分母）
python w2_fault_harness.py --mode sim

# 连上小米 9 / Redmi 拍摄手机同一 Wi-Fi 热点后直跑真机故障复核（自动写入 REAL 实机台账）
python w2_fault_harness.py --mode real --minicam http://<拍摄手机IP>:8765
```

覆盖七大必测用例：
- **`F00`**：桌面“构图就绪 (`framing_ready`)”连续稳定达标 → `start(RECORDING)` + `request_id` 幂等重发 → `stop(DONE 三条件)` → `/v1/file` 拉片 + `90° tkhd` 扶正与 OpenCV 逐帧解码对账；
- **`F01`**：构图/移动到位超时 → 转 `UNCONFIRMED`，硬断言 `/v1/record/start` 调用次数严格为 `0`；
- **`F02`**：机位无效（越界偏航角 `+138°`）与桌面伪造 `arrived` → 立即 `REJECTED`，零录制触发；
- **`F03`**：拍摄端相机/存储权限拒绝（`/v1/health` 权限缺失或 HTTP `403`）→ 主控立即中止并记录故障日志；
- **`F04`**：录制中途局域网断连失联 → 心跳/停止超时转 `UNCONFIRMED`，严禁伪造 `DONE`；
- **`F05`**：零字节/截断无 `moov` 损坏 MP4 回读拦截 + 同任务号异 `request_id` 触发 HTTP `409 SEGMENT_EXISTS` 防覆盖；
- **`F06`**：任务书 3.2-02“看得见”遮住镜头实时检出预览帧亮度与信息熵骤降（证明真流非回放）+ 跟拍遮挡进入 `OCCLUDED_HOLD` 云台零乱甩并基于外观余弦相似度拦截切向旁边干扰水杯。

### 3. 运行全套 16 项自动化单元测试与启动 `:8788` 评测服务
```bash
python -m unittest discover -s tests -v
python -m backend.cli serve --port 8788
```
