# W2 双机型实测兼容矩阵、原片对账表与双机/三端通信技术栈定稿

- **文档版本**：`Contract v1.0 / recorder-receipt/1.0`（字节码级对齐 `MiniCam 0.2.0`）
- **实测时间**：`2026-12-18 13:23+08:00`（W2D1，北京时间）
- **联合核验**：陈汉理（5.2 设计对照 · 独立验收） × 刘智研（6.2 拍摄端 `MiniCam`）

---

## 一、拍摄手机多机型实测兼容矩阵（任务书 3.3 & 17 页汇报模板 P12）

> 严格执行任务书 3.3 铁律：逐台如实填写实测机型、系统、接口、预览、启停时延、文件回收与未覆盖项；iOS 未测保留空项，绝不声明全平台兼容。

| 角色与序号 | 手机型号 | 芯片 / 系统版本 | 应用与契约版本 | 实时预览 `/v1/preview.jpg` | 远程启停与 `DONE` 三条件 | 原片回收与解码级核验 | 发现差异与处置结论 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **拍摄端 #01**（刘智研实测） | **小米 9** (`MI 9`) | 高通骁龙 855 / Android 11 (SDK 30) | `MiniCam 0.2.0` / `recorder-receipt/1.0` | **PASS**（`320×240` JPEG） | **30/30 PASS**（`start→rec` P50 `6 ms`，`stop→DONE` P50 `164–235 ms`） | HTTP `/v1/file` 自动拉回约 41 条 `1920×1080` H.264 原片 | 竖拍带 `90° tkhd` 旋转矩阵；本机未装 `ffprobe` 时现已由 `mp4_decode_verifier.py` 补齐逐帧硬解码 |
| **拍摄端 #02**（陈汉理实测） | **Redmi Note 14 Pro+** (`24115RA8EC`) | 高通骁龙 7s Gen 3 (`SM7635`) / Android 14 (SDK 34) | `MiniCam 0.2.0` / `recorder-receipt/1.0` | **PASS**（`320×240` JPEG，拉取 `7.81 ms`） | **F00–F06 7/7 实机 PASS**（`start→rec` `11 ms`，`stop→DONE` `136 ms`） | HTTP `/v1/file` 自动拉回 + 免 `ffprobe` OpenCV 67/67 帧硬解码与 `X-Clip-Sha256` 100% 吻合 | 同样回退 `320×240` 预览且竖拍写 `90° tkhd`（`[0,1,-1,0]`）；确认全组夹具统一采用 **方案 A 横装手机** |
| **对照端 / iOS** | Blackmagic / iOS 设备 | *未测保留空项* | —— | *未测留空* | *未测留空* | *未测留空* | 按任务书 3.3 如实留空，不声明全平台兼容 |

---

## 二、Redmi Note 14 Pro+ 真机任务片段与 `X-Clip-Sha256` 解码对账抽样表

| 任务编号 (`task_id`) | 片段 (`segment_id`) | 状态码 | 实测字节数 | 容器 `mvhd` / 解码时长 | 编码缓冲与 `tkhd` 旋转 | 首/中/尾拉普拉斯清晰度 | `X-Clip-Sha256` 对账 |
| :--- | :--- | :---: | ---: | :---: | :--- | :---: | :--- |
| `W2D1_F00_327709` | `front_01` | `DONE` | `5,455,153 B` | `2.233 s`（67/67 帧 @ `30.01 FPS`） | `1920×1080` + `90° tkhd` → 自动扶正 `1080×1920` | `100.47 / 115.84 / 119.01`（均值 `117.43 ≥ 45`） | `52629a2f999f0be2...` **100% 匹配** |
| `W2D1_F05_438000` | `seg_dup`（首次） | `DONE` | `1,102,606 B` | `1.433 s` | `1920×1080` H.264 | 解码通过 | `0a8ea44224b9748d...` **落盘留证** |
| `W2D1_F05_438000` | `seg_dup`（异 `request_id` 重入） | `HTTP 409` | 拒覆盖保护生效 | 原文件未受破坏 | `fail_reason: "SEGMENT_EXISTS"` | —— | 防覆盖铁律真机验证通过 |

---

## 三、双机 + ESP32 三端通信数据格式与开发语言定稿

### 1. 四条数据链路的精确格式

1. **计算手机 ⇄ 拍摄手机（低频任务控制与状态回执）**
   - **传输**：同热点 Wi-Fi 下 **HTTP/1.1 REST**（拍摄端 `MiniCam` 固定 `:8765`；QA 评测台固定 `:8788`）。
   - **格式**：**One-by-One Step JSON（`recorder-receipt/1.0`）**。
   - **开录请求 (`POST /v1/record/start`)**：
     ```json
     {
       "request_id": "req_W2D1_001_start",
       "task_id": "W2D1_RUN01",
       "segment_id": "front_01",
       "max_duration_ms": 20000,
       "precondition": "desktop_B:framing_ready:consecutive=5"
     }
     ```
     *注：`task_id` 与 `segment_id` 仅限 `[A-Za-z0-9_-]`（不含小数点 `.`）；桌面路线未满足中央 60% 连续稳定 `framing_ready` 前由计算端前置门控硬拦截，绝不发请求、绝不伪造 `arrived`。*
   - **停录回执 (`POST /v1/record/stop`)**：必须同时满足 `state == "DONE"`、`recorder.finalize_error_code == 0`、`file.size_bytes > 0`、`file.duration_ms > 0`、`file.decodable == true`。

2. **拍摄手机 → 计算手机（实时取景预览流）**
   - **传输**：`GET http://<拍摄手机IP>:8765/v1/preview.jpg`（实测单帧 `320×240` 约 `8–10 KB`，拉取耗时 `7.81 ms`）。
   - **格式**：**JPEG 二进制字节流 + HTTP 帧元数据响应头**（`X-Frame-Seq`、`X-Frame-Mono-Ms`、`X-Frame-Epoch-Ms`、`X-Frame-Width`、`X-Frame-Height`）。遮住拍摄镜头时计算端自动检出画面亮度 `< 22` 且香农熵 `< 2.2 bits`，满足任务书 3.2-02“看得见”现场验源要求。

3. **计算手机 → ESP32 云台/机械臂（30Hz 实时跟拍伺服流）**
   - **传输**：同热点 **Wi-Fi UDP**（控制端监听 `:9876`，实测 P50 耗时 `0.81 ms`）。
   - **格式**：**单行紧凑 JSON（`\n` 结尾）**：
     ```json
     {"msg_type":"servo_delta","seq":108,"ts_ms":1797571330,"dx_norm":-0.082,"dy_norm":0.015,"yaw_delta_deg":1.48,"pitch_delta_deg":0.0,"in_box60":true,"conf":0.93,"state":"TRACKING"}
     ```
     *遮挡保护：当目标被挡或疑似切向干扰物时，`state` 置为 `"OCCLUDED_HOLD"`，`yaw_delta_deg = 0.0`，ESP32 立即驻留原位不乱甩。*

4. **原片拉取、自动剪辑与具身训练轨迹导出**
   - **原片拉取**：`GET /v1/file?task_id=...&segment_id=...`，返回 **MP4 二进制流** + `X-Clip-Sha256` / `X-Clip-Duration-Ms` / `X-Clip-State` 头；
   - **剪辑溯源与离线日志**：剪辑清单采用 `edit_manifest.json`（严格校验 `source_task_id` 防旧片补位），设备日志采用 JSONL（`/v1/events?tail=200`），具身操作轨迹同步支持导出 **RLDS (`.jsonl`)** 与 **ROS 2** 消息格式。

---

### 2. 三台设备上分别用什么语言与环境开发？

| 物理设备 | 开发语言与运行环境 | 职责与工程位置 |
| :--- | :--- | :--- |
| **拍摄手机**（小米 9 / Redmi Note 14 Pro+） | **Kotlin + Android CameraX 1.3.4**（独立编译 `MiniCam.apk`） | 前台常亮运行 `ServerSocket(8765)`，管理相机授权、H.264 1080p 录制落盘、`409` 防覆盖与 `SHA-256` 记账（分支 `liuzhiyanzx-（手机端）`） |
| **计算手机**（Redmi K40 Pro / Redmi Note 14 Pro+） | **底层视觉：无依赖静态 `ARM64` C++17 / ONNX 原生程序**<br>**上层编排：`Termux` + `Python 3`** | C++17 跑 `U2Netp` 首帧自动起框 + `VitTrack` 高频跟踪（单帧 `11.99 ms`）；Termux Python 跑 `framing_ready` 状态机、调 `MiniCam :8765` HTTP 接口、发 ESP32 `:9876` UDP 偏角并调用自动拼接与 `mp4_decode_verifier.py` 硬解码验片 |
| **控制主控板**（ESP32 + 二轴云台 / 验证机械臂） | **C++（Arduino / PlatformIO，`WiFiUDP` + `ArduinoJson`）** | 接收 `:9876` 单行 UDP `servo_delta`，执行 `±5%` 死区滤波、PD 舵机/串口驱动以及 `OCCLUDED_HOLD` / 300ms 断连驻留保护 |
