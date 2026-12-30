# 双机通信（Termux 计算端 ↔ MiniCam 拍摄端）

适用对象：任务书第 3/5/7 章的“计算端手机（Termux）+ 拍摄端手机（`拍摄端手机版.apk`，包名 `com.recorder.minicam`）”。
两机同一 Wi-Fi，拍摄端监听 `0.0.0.0:8765`，HTTP 明文。
本目录只用 Python 标准库，Termux 上不需要 `pip install`。

**兼容两版拍摄端**：
- **0.2.0**：无鉴权，直接请求即可（现有真机证据基于 0.2.0）。
- **0.7.0+**：除 `/v1/auth/login`、`/v1/auth/logout` 外所有 `/v1/*` 需要在请求头带 `X-Session-Token`（单会话）。
  本目录已支持自动登录：设置环境变量 `MINICAM_PASSWORD`（或全局 `--password`），首次遇到 `401 AUTH_REQUIRED` 时会自动 `POST /v1/auth/login` 并带令牌重放原请求；**单会话限制见 9.1.9**。
  0.7.0 出厂管理员密码是 `123456`（建议在拍摄端改掉）；对 0.2.0 设置密码也不会触发登录，保持兼容。

接口契约以 `../SmartCapture-liuzhiyanzx-/README.md` 和
`../SmartCapture-liuzhiyanzx-/app/src/main/java/com/recorder/minicam/MainActivity.kt` 为准
（0.7.0 鉴权按仓库 `liuzhiyanzx-（手机拍摄端）` 分支提交 `3de7b8a` 的代码核对）。
**完整 API 参考见文末 [九、API 参考](#九api-参考)**：拍摄端 HTTP 接口、0.7.0 鉴权、计算端 Python 库、连续帧消费接口、CLI。

## 文件

| 文件 | 作用 |
|---|---|
| `minicam_lib.py` | 通信库：HTTP 客户端、超时/断连判定、幂等重试、状态对账、原片校验、证据落盘、`record_clip`/`watch`/`observe`/`iter_frames` |
| `minicam.py` | 命令行入口：`health` `status` `preview` `events` `start` `stop` `fetch` `record` `watch` `observe` `live` |
| `mock_minicam.py` | 本地模拟拍摄端（假 MP4），用于 `selftest.py` 和没有手机时的离线联调 |
| `selftest.py` | 20 个协议用例（双机通信、0.7.0 鉴权/单会话、连续取帧、实时预览、ESP 心跳等），不需要手机 |
| `frames_example.py` | 连续帧消费示例：识别/置信度/门控同学从这里接入 |
| `liveview.py` | 本地实时预览网页服务：`live` 子命令用，把拍摄端连续帧转给浏览器看 |
| `esp_link.py` | 计算端 ↔ ESP32 心跳/回执：`discover`（UDP 8766 广播）、`ping`（HTTP `/api/ping` 心跳）、`status`；固件在 `../esp/heartbeat/` |

## 一、Termux 上准备

在“计算端”手机上安装 Termux（本脚本在 Termux 的 Python 3 下运行；Windows 上同样可跑，用于离线自测）。

```sh
pkg update -y
pkg install -y python
# 可选但建议：安装后 fetch 会用 ffprobe 做真实可解码校验
pkg install -y ffmpeg
termux-setup-storage
```

把本目录拷进手机，例如从电脑执行：

```sh
adb push termux /sdcard/Download/termux
```

然后在 Termux 里：

```sh
termux-setup-storage
mkdir -p ~/minicam
cp -r /sdcard/Download/termux/* ~/minicam/
cd ~/minicam
```

## 二、拍摄端准备

1. 在“拍摄端”手机安装 `拍摄端手机版.apk`，首次启动允许相机权限。
2. 打开 MiniCam，**保持应用在前台、屏幕常亮**；退到后台或锁屏后相机解绑，预览会停在最后一帧。
3. 记下应用界面显示的 `IP:端口`（端口固定 `8765`）。
4. 两台手机连同一个 Wi-Fi；若路由器开了“AP 隔离/客户端隔离”，需关闭，否则互 ping 不通。
5. 计算端先确认能到拍摄端：

```sh
ping -c 2 192.168.1.23      # 换成拍摄端显示的 IP
```

## 三、先跑通通信（建议按顺序）

Termux 里 `cd ~/minicam`，先设环境变量省得每次写 `--host`：

```sh
export MINICAM_HOST=192.168.1.23     # 换成拍摄端 IP
export MINICAM_OUT_DIR=~/minicam/runs
# 0.7.0+ 拍摄端需要管理员密码（出厂 123456）；0.2.0 可不设
export MINICAM_PASSWORD=123456

python minicam.py health             # 设备/相机/权限/存储/时钟，确认链路
python minicam.py status             # state 应为 IDLE（或上一次的 DONE/FAILED）
python minicam.py preview            # 存 preview.jpg + 帧头信息（seq/时间戳/旋转角）
```

- 不想用环境变量也可以写全局参数：`python minicam.py --host ... --password 123456 health`（全局参数在子命令**前面**）。
- 0.7.0+ 是**单会话**：新客户端登录会把旧会话顶掉（旧端收 `401 SESSION_REPLACED`）。本客户端**不会自动重新登录抢回**；同一时刻只让一个控制进程持有令牌（详见 9.1.9）。
- 没装 `ffmpeg` 也能跑，只是不调用 `ffprobe`。

### 离线自测（不用手机）

```sh
python selftest.py
```

预期最后一行 `RESULT passed=20 failed=0`。它验证的是通信/状态机/校验逻辑，Mock 的 mp4 是假文件（所以 selftest 对 Mock 强制关闭 ffprobe 真解码校验），不能当验收原片。真机 `minicam.py record` 默认会在装了 `ffprobe` 时做真实解码校验。

### 录一条并取回原片

```sh
python minicam.py record --task t20261218 --segment s001 --duration-ms 10000
```

一条命令依次做：`health` → `POST /v1/record/start`（等待回执 `state=RECORDING`）→ 轮询 `status` 到时长 →
`POST /v1/record/stop`（或发现相机已自停）→ 校验回执 `DONE` → `GET /v1/file` 下载 →
核对 `X-Clip-State=DONE`、`X-Clip-Sha256`、回执里的 sha256、`size_bytes`、时长、MP4 `ftyp` 头（有 `ffprobe` 时再解码校验）。
退出码 0 才算成功；失败时 `fail_reason` 给出原因，`summary.json` 里有完整时间线。

`task` / `segment` 只能用 `[A-Za-z0-9_-]`，`task` ≤ 40 字符，`segment` ≤ 16 字符，且由你（计算端）生成；
**每次录制用新的 segment_id**，重复会被拍摄端以 `409 SEGMENT_EXISTS` 拒绝，这是保护而不是 bug。

### 单独发开始/停止（调试用）

```sh
python minicam.py start --task t20261218 --segment s002 --max-ms 20000
python minicam.py status
python minicam.py stop  --task t20261218 --segment s002
python minicam.py fetch --task t20261218 --segment s002     # 下载并校验
python minicam.py events --tail 100                          # 拍摄端事件日志
```

### 断连与预览停滞检测

```sh
python minicam.py watch --duration 10 --interval 1
python minicam.py watch --duration 10 --interval 1 --no-preview
```

`watch` 每秒拉 `health + status + preview`，写 `heartbeat.jsonl`；连续 `--link-lost-polls` 次失败判为 `link_lost`；
有预览时 `X-Frame-Seq` 连续多轮不变判为 `preview_stalled`。两者都会让退出码非 0。
拔掉/关闭拍摄端 Wi‑Fi、或让 MiniCam 退后台，可用它留下“系统如何知道没拍成/没画面”的证据。

### 连续取帧：`observe` 与 `iter_frames`

本目录**只负责把连续的新帧 + 时间戳/元数据交出去**；识别、置信度、构图就绪、丢目标策略由使用帧的同学自己实现。

```sh
python minicam.py observe --duration 10          # 保存 frames/*.jpg + frames.jsonl
python minicam.py observe --duration 0           # 一直跑到 Ctrl+C 或断连
python minicam.py observe --duration 10 --no-save  # 只写索引，不保存 JPEG
```

- 循环 `GET /v1/preview.jpg`，按 `X-Frame-Seq` 去重，只保存/交付新帧；重复帧只计数；
- 每个新帧存 `frames/frame-000001.jpg` ...，同时 `frames.jsonl` 每行一条元数据：
  `seq`、`epoch_ms`、`mono_ms`、`width`、`height`、`rotation`、`fetch_ms`、`ts_wall_ms`、`frame_age_ms`、`jpeg_bytes`、`saved`；
- 传输层事件写 `events.jsonl`：`preview_link_error`、`preview_unavailable`、`preview_stale`、`preview_resumed`、`link_lost`、`stopped_by_user`；
- 连续 `--link-lost-polls` 次传输失败判 `link_lost`；预览 503 或超过 `--stale-seconds` 没有新帧写 `preview_stale`（只提示，不替别人判断“目标是否在框”）；
- 给识别模块的编程入口（直接拿内存里的 JPEG，不用读文件）：

```python
from minicam_lib import MiniCamClient, iter_frames
client = MiniCamClient("10.185.248.58", 8765)
for frame in iter_frames(client, duration_s=30):
    jpeg = frame["jpeg"]      # bytes
    # frame 里还有 seq/epoch_ms/mono_ms/width/height/rotation/frame_age_ms/ts_wall_ms/fetch_ms
```

示例见 `frames_example.py`。`rotation` 表示展示前要顺时针旋转多少度，交给识别模块自行处理。

### 实时查看画面：`live`（计算端手机浏览器看直播）

```sh
python minicam.py --host 10.185.248.58 live --http-port 8080
```

然后：

- **计算端手机**浏览器打开 `http://127.0.0.1:8080/`；
- 同一局域网的**电脑/其他手机**打开 `http://<计算端IP>:8080/`（服务默认监听 `0.0.0.0`，无鉴权，仅限可信局域网）；
- 如果计算端手机 Termux 做了 `adb forward tcp:8080 tcp:8080`，电脑也能用 `http://127.0.0.1:8080/` 看；
- 加 `--open` 会尝试用 `termux-open-url` 直接在弹出的浏览器打开（需系统支持）。

页面会显示连续画面，并按 `X-Frame-Rotation` 自动旋转；顶部状态栏显示相机在线/异常、`seq`、分辨率、帧率、帧龄。
`live` 的本地接口：`/`（页面）、`/frame.jpg`（最新帧）、`/status.json`（状态）、`/stream`（MJPEG 连续流，`--fps` 控上限）。
拍摄端必须保持 MiniCam 前台亮屏；`live` 只是显示，不做识别/门控，也不写证据目录（`--json` 只打印地址，`Ctrl+C` 停止）。

### 和 ESP32 通信（先只做心跳+回执）

ESP 固件在 `../esp/heartbeat/`（ESP-IDF 工程，只做 Wi-Fi 连接 + HTTP 心跳 + UDP 广播，不驱动舵机）。三设备组网：**计算端手机开 2.4GHz 热点 → 拍摄端手机和 ESP 都连这个热点**；拍摄端换网络后 IP 会变，`MINICAM_HOST` 要跟着改。

```sh
# 计算端 Termux
python esp_link.py discover --duration 10        # 听 ESP 的 UDP 8766 广播，找 IP
export ESP_HOST=192.168.43.123                   # 或用串口日志里的 Got IP
python esp_link.py ping --count 5                # GET /api/ping?seq=N，校验 pong + seq
python esp_link.py status                        # GET /api/status
```

- `ping` 每次写 `esp-runs/ping-*/ping.jsonl`，结束写 `summary.json`（sent/received/lost/rtt）；`--count 0` 一直 ping 到 Ctrl+C。
- ESP 端协议：`GET /api/ping?seq=N` 回 `{"ok":true,"type":"pong","seq":N,"uptime_ms":...,"rssi":...}`；每 2 秒 UDP 8766 广播 `{"type":"esp_heartbeat","ip":...,"port":8080,...}`。
- 固件编译/烧录/配热点账号、串口 `Got IP`、看烧录日志：见 `../esp/heartbeat/README.md`（**工程要拷到纯英文路径再 `idf.py build`**，中文路径下 CMake 会崩）。
- 当前只验证了“心跳+回执”，舵机/云台控制还没做；以后在 ESP 加 `/api/pan`、`/api/tilt` 和 LEDC PWM 即可，计算端沿用 `esp_link.py` 的 HTTP 方式。

## 四、证据文件（每次命令一个 run 目录）

默认在 `./runs/{record,watch,preview,...}-YYYYmmdd-HHMMSS-xxxxxx/`，对应任务书第 7.2 节
“分别保存请求、设备回执及最终状态”：

| 文件 | 内容 |
|---|---|
| `messages.jsonl` | 每条请求（tx）和响应（rx），含 HTTP 状态、错误码、耗时、请求体 |
| `receipts.jsonl` | 拍摄端返回的回执 JSON（start/stop/成功回执与拒绝回执） |
| `status.jsonl` | 所有 `/v1/status` 响应 |
| `health.jsonl` | 所有 `/v1/health` 响应 |
| `timeline.jsonl` | 计算端状态机时间线（health/start_request/started/stop_request/receipt_done/finish…） |
| `summary.json` | 最终结论：`ok`、`state`、`fail_reason`、起止 request_id、回执、文件校验结果、link 信息 |
| `camera-events.jsonl` | 录制结束后从拍摄端 `/v1/events?tail=2000` 拉回的事件日志 |
| `<segment>.mp4` | 取回的原片（`record`/`fetch`） |
| `preview.jpg` + `preview.jpg.json` | 预览帧及帧头信息（`preview`） |
| `heartbeat.jsonl` | 周期采样结果（`watch`） |
| `frames/frame-000001.jpg` ... | 连续取帧保存的 JPEG（`observe`，`--no-save` 时不生成） |
| `frames.jsonl` | 每帧索引（`observe`）：`index/seq/epoch_ms/mono_ms/width/height/rotation/fetch_ms/ts_wall_ms/frame_age_ms/jpeg_bytes/saved` |
| `events.jsonl` | 取帧传输事件（`observe`）：`observe_start`/`preview_link_error`/`preview_unavailable`/`preview_stale`/`preview_resumed`/`link_lost`/`stopped_by_user` |

## 五、超时/断连语义（与任务书对应）

- **`accepted` 不等于完成**：`record` 只有看到 start 回执 `accepted=true 且 state=RECORDING` 才开始计时；
  stop 以 `state=DONE` 且 `file.decodable=true`、文件取回校验通过为成功。
- **start 超时/断链**：用**同一个 `request_id`** 幂等重发一次（拍摄端 `processed` 表保证不会二次开录），
  再用 `/v1/status` 对账 `state=RECORDING` 且 `current.task_id/segment_id` 匹配才继续；否则 `START_TIMEOUT` 或
  `LINK_LOST_START_UNKNOWN`，不推进下一步。
- **录制中断链**：连续 `--link-lost-polls` 次 `status` 失败即判 `link_lost`；会尝试重连并在相机仍录制时补发 stop
  留证，但本次结论固定为失败 `LINK_LOST_DURING_RECORDING`，不伪造成功。
- **stop 超时/回包丢失**：同一 `request_id` 重发一次（幂等），再用 `/v1/status.last_receipt` 对账；
  仍拿不到匹配回执则 `STOP_TIMEOUT_UNKNOWN`/`FINALIZE_TIMEOUT`。
- **文件校验**：`X-Clip-State` 必须 `DONE`；计算端重算 sha256 三方对齐（响应头 + 回执 + 本地）；大小/时长/MP4 头；
  装有 `ffprobe` 时默认做真实解码校验（`--no-ffprobe` 可关）。
- **拒绝类回执**（直接失败并记录）：`PERMISSION_DENIED` 403、`CAMERA_NOT_BOUND` 503、`STORAGE_LOW` 507、
  `ALREADY_RECORDING`/`SEGMENT_EXISTS` 409、`START_TIMEOUT` 503、`NOT_RECORDING` 409。

对应任务书：

| 任务书要求 | 本目录对应 |
|---|---|
| 3.1 计算端获取低分辨率预览/时间戳，向拍摄端发录制请求 | `preview`/`observe`（`/v1/preview.jpg` + `X-Frame-*`）、`start`/`stop` |
| 3.2 看得见、控得住（启停/回执/拒绝/断连/存储不足）、取得到原片 | `preview`、`live`（实时看画面）、回执错误码、`watch`、`fetch` 校验 |
| 5.1 W2 请求、回执、超时处理 | `messages.jsonl`/`receipts.jsonl`；同 `request_id` 幂等重发 + `status` 对账 |
| 7.2 分别保存请求、设备回执及最终状态；`accepted` 仅表示收到 | `messages.jsonl`、`receipts.jsonl`、`summary.json`；`state` 为准；`observe` 的 `frames.jsonl`/`events.jsonl` |
| 3.2 断连必须可发现 | `watch` 的 `link_lost`；`record`/`observe` 中断链判失败 |
| 3.1/7.1 低分辨率预览、时间戳、目标偏移 | `observe`/`iter_frames` 持续交付新帧 + `epoch_ms/mono_ms/seq/rotation`；识别、置信度、构图就绪由视觉模块自行实现 |
| 8.3 权限拒绝、超时、断连可先离线验证 | `selftest.py` 的 20 个 Mock 用例；真机再复测 |

## 六、不在本目录范围内

- 识别、置信度、构图就绪、丢目标策略：本目录**只负责连续给帧**（`observe` CLI / `iter_frames()` / `FrameFeed`）。
  目标检测/跟踪模型与这些判定由周明昊/黄峥等使用帧的同学自己实现；`--precondition` 只是把 JSON 透传给拍摄端回执，
  **拍摄端不校验**，不要用它伪造“构图就绪”。
- 云台控制、`move_to_viewpoint`、机械臂、剪辑拼接：后续在计算端 Agent/剪辑层接入；本脚本只负责“双机消息 + 拍摄回执 + 原片回收”。
- iOS：拍摄端只有 Android APK，不能宣称全平台。

## 七、常见问题

| 现象 | 排查 |
|---|---|
| `CAMERA_UNREACHABLE`/`CAMERA_TIMEOUT` | IP/端口不对；两机不在同一 Wi-Fi；路由器 AP 隔离；拍摄端 App 没开或没在前台 |
| `health` 里 `permission.camera=false` / start 403 `PERMISSION_DENIED` | 拍摄端未授相机权限，去系统设置授权后重开 App |
| `camera.bound=false` / 503 `CAMERA_NOT_BOUND` | MiniCam 不在前台或相机被占用，切回前台并亮屏 |
| 409 `ALREADY_RECORDING` | 拍摄端正在录（可能是上一次没停），先 `status` 看 `current`，确认后等它自停或发 `stop` |
| 409 `SEGMENT_EXISTS` | 该 `task_id` 下 `segment_id` 已存在，换新 segment_id |
| 507 `STORAGE_LOW` | 拍摄端剩余空间 < 500MB，清理后重试 |
| 503 `START_TIMEOUT` / 504 `FINALIZE_TIMEOUT` | 相机启动/收尾超时；看 `status.last_receipt` 与 `camera-events.jsonl`，不要直接判成功 |
| `fetch` 返回 `NO_PREVIEW` | 拍摄端还没有分析帧：确认前台、权限、相机绑定 |
| 想换运行目录 | `export MINICAM_OUT_DIR=~/minicam/runs` 或在**子命令之前**加 `--out-dir DIR` |
| 参数报错 | `--host/--port/--out-dir/--poll-interval/...` 等全局参数要写在子命令**前面**，如 `python minicam.py --host 192.168.1.23 record --task t1 --segment s001` |

## 八、本次实际验证范围

- 已在 Windows（Python 3.12，仅标准库实现）跑通 `python selftest.py`：20/20 通过；并用 Mock 做了 CLI 冒烟（health/preview/status/record/fetch/events/watch/observe/live 本地页面与 /frame.jpg、/status.json、`--password` 场景）。ESP 心跳的 Termux 侧（`esp_link.py` ping/status/discover 解析）也在自测里用假 HTTP/UDP 验证。0.7.0 鉴权（自动登录、token 复用、SESSION_REPLACED 不抢会话、密码错/5 次 429）在 Mock 上验证，**尚未在真实 0.7.0 手机上跑**。
- **ESP 固件已编译并烧录、实物已连上计算端热点**：ESP-IDF v6.1.1、目标 esp32、纯英文路径 `C:\esp\esp_heartbeat`，产物 `build\esp_heartbeat.bin`（827,056 字节）；2026-12-25 确认 Termux `esp_link.py` 已连通 ESP（串口曾显示 Got IP `10.220.165.244`）。**下一步才是舵机/云台控制，当前固件仍只做心跳与回执**。
- **真机已验证一次完整链路**：计算端 Termux（Python 3.14.10）+ 拍摄端 Redmi 2312DRA50C / Android 16 / MiniCam 0.2.0，`health → preview → record` 成功；`s001.mp4` 时长 9.89 s、约 24 MB，sha256 三方一致，`ffprobe` 解码通过。证据在 `runs/record-20261218-200541-5afa8a/`。
- **真机尚未验证**：`observe` 连续取帧与 `live` 实时预览（Mock 上已验证）、真机故障用例（重复 segment / 断连 / 权限拒绝）、第二台不同型号手机、计算端高通型号与温升记录、ESP 舵机/云台控制（心跳链路已连通）。
- 真机验收还必须补：真实商品盒、正面/侧面构图、画面中目标中心在中央 60% 区域的占比等视觉指标（本目录只提供连续帧与时间戳；识别、置信度、构图就绪由视觉模块实现）。

---

## 九、API 参考

> 拍摄端权威来源：`../SmartCapture-liuzhiyanzx-/app/src/main/java/com/recorder/minicam/MainActivity.kt`（MiniCam 0.2.0，接口版本 `1.0`，回执 schema `recorder-receipt/1.0`）。
> 计算端：`termux/minicam_lib.py`、`termux/minicam.py`。

### 9.1 拍摄端 HTTP API（端口 8765）

#### 通用约定

| 项 | 值 |
|---|---|
| 基地址 | `http://<拍摄端IP>:8765`，`ServerSocket(PORT)` 绑定全网卡 `0.0.0.0` |
| 协议 | HTTP/1.1 明文（`usesCleartextTraffic=true`）；每个响应带 `Connection: close` |
| 鉴权 | 0.2.0：无；0.7.0+：`POST /v1/auth/login` 换 token，其余 `/v1/*` 需 `X-Session-Token`（单会话；见 9.1.9）。无论哪版都只限可信局域网，不要暴露到公网 |
| 请求 JSON | UTF-8，`Content-Type: application/json; charset=utf-8` |
| 响应类型 | JSON `application/json; charset=utf-8`；预览 `image/jpeg`；原片 `video/mp4`；事件 `text/plain; charset=utf-8` |
| 时钟 | `epoch_ms`=墙钟毫秒（两台设备可能有偏差）；`mono_ms`=`SystemClock.elapsedRealtime()`（仅同一设备/同次开机内可比） |
| 并发 | 每连接一个线程；start/stop 由 `cmdLock` 串行化；socket 读超时 5 s |
| 错误回执形状 | `{"receipt_schema":"recorder-receipt/1.0","accepted":false,"state":"<当前状态>","fail_reason":"<原因>","request_id"?,"task_id"?,"segment_id"?,"now_epoch_ms":<毫秒>}` |
| 核心原则 | `accepted:true` 只表示“请求被接受”；是否完成看 `state`（`RECORDING` / `DONE` / `FAILED`） |

**端点总表**

| 方法 | 路径 | 成功响应 | 用途 |
|---|---|---|---|
| GET | `/v1/health` | 200 JSON | 设备/应用/相机/权限/存储/时钟 |
| GET | `/v1/status` | 200 JSON | 状态机 `state`、`current`、`last_receipt` |
| GET | `/v1/preview.jpg` | 200 JPEG + `X-Frame-*` 头 | 最新分析帧（低分辨率预览） |
| GET | `/v1/file?task_id=&segment_id=` | 200 MP4 + `X-Clip-*` 头 | 下载原片 |
| GET | `/v1/events?tail=N` | 200 文本（JSON 行） | 设备事件日志 |
| POST | `/v1/record/start` | 200 start 回执（`state=RECORDING`） | 开始录制 |
| POST | `/v1/record/stop` | 200 stop 回执（`state=DONE/FAILED`） | 停止录制并等收尾 |

**状态机**

```
IDLE ──start 请求──▶ STARTING ──CameraX Start 事件──▶ RECORDING
                                                          │
      stop 请求 / 达到 max_duration_ms(自停)                ▼
                                                    FINALIZING
                                                          │ 文件写完+校验
                                                          ▼
                                                  DONE 或 FAILED
```

- `status.current` 只在 `STARTING / RECORDING / FINALIZING` 时非 null，其余为 `null`。
- start 失败（`failStart`）直接置 `FAILED`。
- 启动时若发现上次未正常收尾的 `active.json`，会置 `FAILED`，`last_receipt.fail_reason=RECOVERED_NO_RECEIPT`（残留文件**不能**当原片）。
- **注意**：start 超时（503 `START_TIMEOUT`）时设备状态可能仍是 `STARTING`，之后 CameraX 的 Start 事件仍可能到来并变成 `RECORDING`。所以客户端超时后**必须查 `/v1/status` 对账**，不能只看一次响应。

#### 9.1.1 GET /v1/health

响应字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `ok` | bool | 恒为 `true` |
| `device.brand` / `model` | string | 厂商 / 型号（如 `Redmi` / `2312DRA50C`） |
| `device.android` / `sdk` | string / int | 系统版本 / API 级别 |
| `device.rom` | string | `Build.MANUFACTURER` 大写 |
| `app.version` / `interface_version` / `receipt_schema` | string | `0.2.0` / `1.0` / `recorder-receipt/1.0` |
| `camera.id` / `facing` | string | `"0"` / `"back"` |
| `camera.bound` | bool | 相机是否已绑定（recorder 与 videoCapture 非空） |
| `camera.preview` | string | 预览分辨率，如 `320x240`（设备决定，可低于请求的 640×360） |
| `camera.preview_rotation` | int | 展示该帧需顺时针旋转的角度（0/90/180/270，含重力姿态补偿） |
| `permission.camera` | bool | 相机权限是否已授 |
| `permission.audio` | string | 恒为 `not_requested`（不录音频） |
| `state` | string | `IDLE/STARTING/RECORDING/FINALIZING/DONE/FAILED` |
| `ip` / `port` | string / int | 应用选出的局域网 IP / 8765 |
| `storage_free_bytes` | int | 可用空间（字节）；< 500 MB 时 start 会被拒（507） |
| `clock.epoch_ms` / `clock.mono_ms` | int | 设备时钟 |
| `auth.required` / `auth.single_session` / `auth.connected` | bool | **仅 0.7.0+**：是否需要鉴权、是否单会话、当前是否已有会话（0.2.0 无此字段） |

真实响应示例（节选）：

```json
{
  "ok": true,
  "device": {"brand": "Redmi", "model": "2312DRA50C", "android": "16", "sdk": 36, "rom": "XIAOMI"},
  "app": {"version": "0.2.0", "interface_version": "1.0", "receipt_schema": "recorder-receipt/1.0"},
  "camera": {"id": "0", "facing": "back", "bound": true, "preview": "320x240", "preview_rotation": 90},
  "permission": {"camera": true, "audio": "not_requested"},
  "state": "IDLE", "ip": "10.185.248.58", "port": 8765,
  "storage_free_bytes": 9515106304,
  "clock": {"epoch_ms": 1797595540639, "mono_ms": 5778069047}
}
```

#### 9.1.2 GET /v1/status

响应字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `state` | string | 当前状态 |
| `current` | object 或 null | 仅 `STARTING/RECORDING/FINALIZING` 时非空：`task_id`、`segment_id`、`max_duration_ms`、`elapsed_ms`（从真正开始录制算起） |
| `last_receipt` | object 或 null | 最近一次回执（启动回执 / 收尾回执 / 拒绝回执 / 恢复回执） |
| `permission.camera` | bool | 相机权限 |
| `storage_free_bytes` | int | 可用空间 |
| `now_epoch_ms` / `now_mono_ms` | int | 设备当前时钟 |

`last_receipt` 用于断连/超时后的对账：检查 `task_id`、`segment_id` 是否匹配，`state` 是否 `DONE/FAILED`。

#### 9.1.3 GET /v1/preview.jpg

成功：`200`，`Content-Type: image/jpeg`，JPEG 字节（YUV→JPEG 质量 60）。

响应头：

| 头 | 说明 |
|---|---|
| `X-Frame-Mono-Ms` | 帧的 `elapsedRealtime()` 毫秒 |
| `X-Frame-Epoch-Ms` | 帧的墙钟毫秒 |
| `X-Frame-Width` / `X-Frame-Height` | 原始缓冲宽高（竖拍时仍是横的） |
| `X-Frame-Seq` | 帧序号，每分析出一帧递增；**用它对去重** |
| `X-Frame-Rotation` | 展示时顺时针旋转角度（0/90/180/270） |

失败：

| HTTP | 响应 JSON | 触发 |
|---|---|---|
| 500 | `{"fail_reason":"PREVIEW_ENCODE_FAILED"}` | JPEG 编码异常 |
| 503 | `{"fail_reason":"NO_PREVIEW","state":"<state>"}` | 还没有帧（相机未绑定/未出帧/应用在后台） |

说明：只返回**最新一帧**，不排队、不推流。应用退后台或锁屏后 CameraX 解绑，接口会一直返回最后一帧（`X-Frame-Seq` 不再变化）。用 `seq` 连续不变可以识别“画面停滞”。

#### 9.1.4 GET /v1/file

查询参数：

| 参数 | 必填 | 规则 |
|---|---|---|
| `task_id` | 是 | `[A-Za-z0-9_-]{1,40}` |
| `segment_id` | 是 | `[A-Za-z0-9_-]{1,16}` |

成功：`200`，`Content-Type: video/mp4`，`Content-Length`=文件字节数，响应体为文件内容。响应头：

| 头 | 说明 |
|---|---|
| `X-Clip-Sha256` | 设备端对文件现算的 SHA-256（小写十六进制） |
| `X-Clip-Duration-Ms` | 设备端 `MediaMetadataRetriever` 读到的时长；读不到为 `-1` |
| `X-Clip-State` | `DONE` / `FAILED` / `UNVERIFIED`。仅当 `last_receipt` 的 `task_id/segment_id` 与请求匹配时返回其状态，否则 `UNVERIFIED` |

失败：`400 {"fail_reason":"INVALID_ARG"}`；`404 {"fail_reason":"SEGMENT_NOT_FOUND"}`。

**重要**：`X-Clip-State` 只看得到**最近一次回执**。如果之后又录了别的片段，再回来下旧片段会得到 `UNVERIFIED`（不代表文件坏了，而是“设备当前没有该片段的 DONE 回执”）。客户端验收必须要求 `DONE`，不能把 `UNVERIFIED` 当成功。

对应设备本地路径：`getExternalFilesDir(Environment.DIRECTORY_MOVIES)/clips/<task_id>/<segment_id>.mp4`；回执里的 `file.path` 就是该绝对路径。

#### 9.1.5 GET /v1/events

查询参数：`tail`（默认 200，范围 1..2000；越界会被夹到范围内）。

响应：`200 text/plain; charset=utf-8`，每行一个 JSON 事件（无尾部空行）：

```json
{"seq": 18, "mono_ms": 1540234, "epoch_ms": 1797592875344, "type": "START_ACCEPTED", "request_id": "start-...", "task_id": "t20261218", "segment_id": "s001", "detail": {...}}
```

| 字段 | 说明 |
|---|---|
| `seq` | 本次进程内递增的事件序号 |
| `mono_ms` / `epoch_ms` | 事件时间 |
| `type` | 事件类型 |
| `request_id` / `task_id` / `segment_id` | 可选 |
| `detail` | 事件附加信息（对象） |

常见 `type`：`HTTP_LISTEN`、`HTTP_RECV`、`HTTP_SERVER_ERROR`、`PERMISSION_RESULT`、`START_ACCEPTED`、`START_REJECTED`、`START_IDEMPOTENT`、`REC_START`、`REC_STATUS`、`AUTO_STOP`、`REC_FINALIZE`、`FILE_VERIFY`、`RESP_SENT`、`STOP_ACCEPTED`、`STOP_REJECTED`、`STOP_IDEMPOTENT`、`ERROR`、`RECOVERED_NO_RECEIPT`。事件文件每次应用启动新建（`filesDir/events-<启动时间>.jsonl`）。

#### 9.1.6 POST /v1/record/start

请求体：

| 字段 | 必填 | 类型/约束 | 说明 |
|---|---|---|---|
| `request_id` | 是 | `[A-Za-z0-9._-]{1,64}` | 命令唯一编号；重试同一条命令必须复用 |
| `task_id` | 是 | `[A-Za-z0-9_-]{1,40}` | 任务编号 |
| `segment_id` | 是 | `[A-Za-z0-9_-]{1,16}` | 片段编号；同一 task 下已存在同名文件会被拒 |
| `max_duration_ms` | 否 | 默认 20000；越界会被夹到 5000..60000 | 最长录制时长；到点自动停止 |
| `precondition` | 否 | 任意 JSON 值（通常是对象） | 原样回显到回执，**设备不校验** |

成功（`200`）start 回执字段：

| 字段 | 说明 |
|---|---|
| `receipt_schema` | `recorder-receipt/1.0` |
| `receipt_type` | `start` |
| `request_id` / `task_id` / `segment_id` | 原样回显 |
| `accepted` | `true` |
| `state` | `RECORDING`（只有 CameraX Start 事件真正发生后才返回成功） |
| `fail_reason` | `null` |
| `recv_epoch_ms` / `recv_mono_ms` | 设备收到请求的时间 |
| `recording_started_epoch_ms` / `recording_started_mono_ms` | 实际开始录制的时间 |
| `start_to_recording_ms` | 上面两者之差 |
| `max_duration_ms` | 实际生效上限 |
| `auto_stopped` | 恒为 `false`（开始回执） |
| `precondition` | 请求里的值或 `null` |
| `file` | `{"name":"<segment_id>.mp4","dir":"clips/<task_id>"}` |
| `app` | `{"version":"0.2.0","interface_version":"1.0"}` |

失败/拒绝：

| HTTP | `fail_reason` | 触发 | 是否进幂等缓存 |
|---|---|---|---|
| 400 | `BAD_JSON` | 请求体不是合法 JSON | 否 |
| 400 | `INVALID_ARG` | `request_id/task_id/segment_id` 不合法 | 否 |
| 403 | `PERMISSION_DENIED` | 无相机权限 | 否 |
| 409 | `ALREADY_RECORDING` | 状态为 `STARTING/RECORDING/FINALIZING` | 否 |
| 409 | `SEGMENT_EXISTS` | `clips/<task_id>/<segment_id>.mp4` 已存在 | 否 |
| 500 | `START_FAILED` | CameraX 启动失败（回执另有 `detail`） | 否 |
| 500 | `INTERNAL`（`detail: "mkdir failed"`） | 建目录失败 | 否 |
| 503 | `CAMERA_NOT_BOUND` | recorder/videoCapture 为空 | 否 |
| 503 | `START_TIMEOUT` | 等待 CameraX Start 事件超过 4 s；`reject` 回执 | **是** |
| 507 | `STORAGE_LOW` | 存储 < 500 MB（回执附带 `storage_free_bytes`） | 否 |

幂等说明：

- 同一个 `request_id` 已在 `processed` 表里时，直接返回缓存回执，**HTTP 200**。注意缓存里也可能是之前被拒的回执（如 `START_TIMEOUT` 的 `accepted:false`）——所以**不能只看 HTTP 200，要看 `accepted` 与 `state`**。
- `processed` 表由 start/stop **共用**，最多 300 条，满后淘汰最早的。每条新命令用新的 `request_id`；只有同一条命令的超时重试才复用。
- 客户端默认超时：start 请求 8 s（设备内部最多等 4 s 出 Start 事件），stop 20 s（设备内部最多等 12 s 收尾）。

#### 9.1.7 POST /v1/record/stop

请求体：

| 字段 | 必填 | 说明 |
|---|---|---|
| `request_id` | 是 | `[A-Za-z0-9._-]{1,64}`；stop 设备只强校验这个字段 |
| `task_id` | 建议 | 用于日志/拒绝回执回显；成功回执取的是设备当前任务 |
| `segment_id` | 建议 | 同上 |

成功（`200`）stop 回执字段：

| 字段 | 说明 |
|---|---|
| `receipt_schema` | `recorder-receipt/1.0` |
| `receipt_type` | `stop` |
| `request_id` | 手停 = stop 请求的 `request_id`；自停 = 开始录制的 `request_id` |
| `task_id` / `segment_id` | 当前录制的任务/片段 |
| `accepted` | `true`（即使 `state=FAILED` 也为 `true`） |
| `state` | `DONE` 或 `FAILED` |
| `fail_reason` | 成功 `null`；失败 `FINALIZE_ERROR` / `FILE_MISSING_OR_EMPTY` / `NOT_DECODABLE` |
| `recv_mono_ms` | 收到 stop 的时刻（自停时为自动停止时刻） |
| `recording_started_mono_ms` / `recording_started_epoch_ms` | 开始录制时间 |
| `finalized_mono_ms` / `finalized_epoch_ms` | 收尾完成时间 |
| `stop_to_done_ms` | 收尾耗时 |
| `auto_stopped` | 是否因达到 `max_duration_ms` 自动停止 |
| `recorder` | `{"duration_ms":..., "bytes":..., "finalize_error_code":...}` |
| `file` | `{"name","dir","path","size_bytes","sha256","duration_ms","decodable","mtime_epoch_ms"}`；文件不存在时为 `null` |
| `app` | `{"version":"0.2.0","interface_version":"1.0"}` |

失败/拒绝：

| HTTP | `fail_reason` | 触发 |
|---|---|---|
| 400 | `BAD_JSON` / `INVALID_ARG` | JSON 非法 / `request_id` 非法 |
| 409 | `NOT_RECORDING` | 当前状态不是 `RECORDING` 且不在 `FINALIZING` |
| 500 | `UNKNOWN`（`detail: "recording is null"`） | 状态是 RECORDING 但 recording 对象为空 |
| 504 | `FINALIZE_TIMEOUT` | 等待收尾超过 12 s（或 `FINALIZING` 时等待超过 12 s） |

幂等说明：成功收尾的回执按 `request_id` 缓存；同 id 重发返回缓存（200）。`FINALIZE_TIMEOUT`（504）不进缓存；若状态是 `FINALIZING` 时又有 stop 进来，设备会等 `finalLatch`，成功后把回执复制一份、把 `request_id` 换成新请求并缓存。

**自动停止**：录制中 `elapsed >= max_duration_ms` 时设备自行置 `FINALIZING`、`auto_stopped=true` 并收尾，`last_receipt` 出现；其 `request_id` 是开始录制的 id。客户端此时不必也不能“补 stop 成功”，只需查 `/v1/status` 的 `last_receipt` 对账。

#### 9.1.8 ID 与输入约束汇总

| 字段 | 正则 | 长度 |
|---|---|---|
| `request_id` | `^[A-Za-z0-9._-]+$` | 1..64 |
| `task_id` | `^[A-Za-z0-9_-]+$` | 1..40 |
| `segment_id` | `^[A-Za-z0-9_-]+$` | 1..16 |

- 不允许中文/空格；`request_id` 允许点号，task/segment 不允许。
- 设备端不校验 `precondition` 内容。
- `max_duration_ms` 非数字时按默认 20000 处理（`optLong("max_duration_ms", 20000L)`），再夹到 5000..60000。

#### 9.1.9 鉴权（0.7.0+，单会话）

> 0.2.0 没有这些接口，直接请求即可；下面只对 0.7.0+ 生效。按仓库拍摄端分支 `3de7b8a` 的 `MainActivity.kt` 核对。

除 `POST /v1/auth/login`、`POST /v1/auth/logout` 外，所有 `/v1/*` 必须带请求头：

```http
X-Session-Token: <token>
```

| 情况 | HTTP | JSON `fail_reason` | 说明 |
|---|---|---|---|
| 没有任何会话 / 会话已清空 | 401 | `AUTH_REQUIRED` | 需要先登录 |
| 带了 token 但对不上（被新设备顶掉） | 401 | `SESSION_REPLACED` | 旧控制端被下线 |
| 密码错误 | 401 | `WRONG_PASSWORD` | 带 `attempts_left`；**5 次错误锁 30 秒** |
| 锁定期间仍尝试 | 429 | `TOO_MANY_ATTEMPTS` | 带 `retry_after_ms` |

登录：

```http
POST /v1/auth/login
Content-Type: application/json

{"password":"123456","device":{"id":"termux-u0_a293","name":"Termux 计算端","type":"control"}}
```

成功（200）：

```json
{"accepted":true,"token":"<64位hex>","client":{"id","name","type","type_cn","ip","connected_epoch_ms"},
 "replaced":null,"device":{"brand","model"},"single_session":true}
```

- 登录成功会立即签发新 token，**原有会话被替换并下线**（`replaced` 非空时给出被顶掉设备的名称）。
- `POST /v1/auth/logout` 只下线自己。
- 拍摄端进程重启/清会话后 token 失效；再用旧 token 会收到 `AUTH_REQUIRED`，重新登录即可。
- **单会话并发限制**：同一时刻只能有一个有效的控制端 token。若 `live`、`observe`、识别服务 `dual_phone.py`、`record` 是**不同进程各自登录**，后登录的会把先登录的顶掉（先登录的收到 `SESSION_REPLACED`）。本客户端对 `SESSION_REPLACED` **不会自动重新登录**（避免互相顶掉死循环），只报告失败。要并发做“预览/识别 + 录制”，需要：
  1. 一个进程持有 token 统一调度（推荐，例如把录制控制并入识别服务/本地代理）；或
  2. 只让一个控制进程运行；或
  3. 多人/多端控制时接受“同一时刻单控制端”。
- 另一个坑：0.7.0 的 `health.app.version` 仍报 `0.6.0`（与 `versionName 0.7.0` 不一致），`interface_version` 仍为 `1.0`、`receipt_schema` 仍为 `recorder-receipt/1.0`。
- 0.7.0 新增了 `/v1/clips`、`/v1/photos`、`/v1/photo/capture`、`/v1/photo/file`、`/v1/gallery/save`、`/v1/preview/config` 等接口，本目录目前未使用（只使用原 7 个核心接口）；这些接口同样需要 `X-Session-Token`。
- `MINICAM_PASSWORD` / `--password` 是给**计算端**用的；登录请求和回执不会把密码/token 写进 `messages.jsonl`（`log_body=False`，只记 `AUTH_REQUIRED` 等状态）。

### 9.2 计算端 Python 库 API（minicam_lib.py）

#### `MiniCamClient`

```python
MiniCamClient(host, port=8765, timeout=5.0, on_event=None,
              password=None, token=None, auto_auth=True,
              device_id=None, device_name=None)
```

- `password`：0.7.0+ 管理员密码；`None` 时读环境变量 `MINICAM_PASSWORD`。
- `token`：可直接复用已有会话令牌；`None` 时读 `MINICAM_TOKEN`。多个本机脚本想共用同一会话时，可由一个进程登录后通过环境变量/参数把 token 传给它们（注意 token 仍会被他人新登录顶掉）。
- `auto_auth=True`：请求收到 `401 AUTH_REQUIRED` 且配置了密码时，自动 `POST /v1/auth/login` 一次，成功后带上 `X-Session-Token` 重放原请求；`SESSION_REPLACED` 不自动登录；登录失败（`WRONG_PASSWORD`/`TOO_MANY_ATTEMPTS`）直接返回登录失败的 `HttpResult`（`error_detail` 以 `AUTH_LOGIN_FAILED:` 开头）。
- `device_id`/`device_name`：登录时上报的设备信息（`MINICAM_DEVICE_ID` / `MINICAM_DEVICE_NAME`）。
- 0.2.0（无鉴权）不会触发登录，行为与之前一致。

| 方法 | 返回 | 说明 |
|---|---|---|
| `health(timeout=None)` | `(HttpResult, dict|None)` | GET /v1/health |
| `status(timeout=None)` | `(HttpResult, dict|None)` | GET /v1/status |
| `preview(timeout=None)` | `(HttpResult, jpeg_bytes, meta)` | meta 含 `mono_ms/epoch_ms/width/height/seq/rotation/content_type/bytes`；非 200 时 `jpeg_bytes=b""` |
| `events(tail=200, timeout=None)` | `(HttpResult, text)` | tail 自动夹到 1..2000 |
| `start(task_id, segment_id, max_duration_ms=20000, precondition=None, request_id=None, timeout=None)` | `(request_id, request_body, HttpResult, receipt|None)` | 本机先校验 ID 与 5000..60000；不合法抛 `ValueError`；网络错误在 `HttpResult.error` |
| `stop(task_id, segment_id, request_id=None, timeout=None)` | 同上 | 设备只强校验 request_id |
| `fetch_file(task_id, segment_id, dest_path, expect_sha256=None, use_ffprobe=True, timeout=60.0)` | `dict` | 下载到 `dest_path`（先 `.part` 再改名）并校验；关键字段见下表 |
| `request(method, path, json_body=None, body_bytes=None, timeout=None, tag="", log_body=True, _skip_auth=False)` | `HttpResult` | 底层方法；所有方法都不抛网络异常；`401 AUTH_REQUIRED` 自动登录（见上） |
| `login(password=None, timeout=None)` | `(HttpResult, dict|None)` | 主动登录（通常不用手动调） |
| `logout(timeout=None)` | `HttpResult` | `POST /v1/auth/logout`；成功后清空本地 token |

`HttpResult` 字段：`status`（无响应为 `None`）、`headers`（小写 key）、`body`（bytes）、`error`、`error_detail`、`elapsed_ms`、`method`、`path`；方法 `json()`、`text()`。

`HttpResult.error` 取值：`TIMEOUT`、`CONNECTION_REFUSED`、`DNS_ERROR`、`DISCONNECTED`、`UNREACHABLE`（`None`=HTTP 响应已收到）。

`fetch_file()` 返回关键字段：`ok`、`fail_reason`、`http_status`、`error`、`path`、`written`、`size_bytes`、`header_state`、`header_sha256`、`computed_sha256`、`sha256_ok`、`expect_sha256_ok`、`header_duration_ms`、`mp4_header_ok`、`ffprobe_used`、`ffprobe_ok`、`ffprobe_detail`、`decode_verified_by`；失败时 `fail_reason` 例：`SEGMENT_NOT_FOUND`、`FETCH_TIMEOUT`、`EMPTY_FILE`、`CLIP_STATE_UNVERIFIED`、`SHA256_MISMATCH`、`RECEIPT_SHA256_MISMATCH`、`DURATION_INVALID`、`MP4_HEADER_INVALID`、`FFPROBE_FAILED`、`FILE_WRITE_FAILED`。

#### 高层函数

```python
record_clip(client, task_id, segment_id, max_duration_ms=20000, stop_after_ms=None,
            run_dir=None, logger=None, precondition=None, use_ffprobe=True,
            poll_interval=0.5, start_timeout=8.0, stop_timeout=20.0,
            status_timeout=2.0, link_lost_polls=3, reconcile_timeout=15.0,
            recover_timeout=5.0, fetch_timeout=60.0) -> dict
```
返回 `summary`（同时写 `summary.json`）：`ok`、`state`、`fail_reason`、`detail`、`task_id`、`segment_id`、`start_request_id`、`stop_request_id`、`start_receipt`、`stop_receipt`、`stop_source`、`auto_stopped`、`file`、`health`、`link`、`warnings`、`timeline`、`evidence`、`started_epoch_ms`、`finished_epoch_ms`。
`stop_after_ms` 默认等于 `max_duration_ms`；小于它相当于“手动提前停”。

```python
watch(client, run_dir, logger=None, duration_s=10.0, interval=1.0, want_preview=True,
      status_timeout=2.0, link_lost_polls=3, preview_stall_polls=3) -> dict
```
周期 health+status(+preview)，写 `heartbeat.jsonl`；连续失败判 `link_lost`；`seq` 多轮不变判 `preview_stalled`；返回 `ok`、`samples`、`link_lost`、`preview_stalled` 等。

```python
iter_frames(client, duration_s=0.0, poll_interval=0.0, status_timeout=2.0,
            link_lost_polls=3, stale_seconds=2.0, max_frames=None,
            on_event=None) -> generator
```
生成器：不断拉 `/v1/preview.jpg`，按 `X-Frame-Seq` 去重，**只 yield 新帧**（dict）：
`kind="frame"`、`seq`、`epoch_ms`、`mono_ms`、`width`、`height`、`rotation`、`jpeg`（bytes）、`jpeg_bytes`、`fetch_ms`、`ts_wall_ms`、`frame_age_ms`。
传输层事件经 `on_event(dict)` 回调：`preview_link_error`、`preview_unavailable`、`preview_stale`、`preview_resumed`、`link_lost`。
**不做识别、置信度、构图门控**。`duration_s=0` 表示一直运行到断连、`max_frames` 或调用方 `break`。

```python
observe(client, run_dir=None, logger=None, duration_s=10.0, poll_interval=0.0,
        status_timeout=2.0, link_lost_polls=3, stale_seconds=2.0,
        save_frames=True, max_frames=None, progress=None) -> dict
```
连续取帧并落盘：`frames/frame-000001.jpg`... + `frames.jsonl`（每帧元数据）+ `events.jsonl`（传输事件）+ `messages.jsonl` + `summary.json`。
返回 `ok`、`state`、`fail_reason`（`LINK_LOST`/`NO_PREVIEW`/`NO_NEW_FRAMES` 或 `null`）、`frames_new`、`frames_duplicate`、`preview_errors`、`frames_saved`、`polls`、`fps_new_frames`、`avg_fetch_ms`、`clock_offset_ms`、`link_lost`、`stopped_by_user`、`warnings`、`evidence`。
`duration_s=0` 表示一直运行到 Ctrl+C 或断连。

#### 辅助类/函数

| 名称 | 说明 |
|---|---|
| `FrameFeed(client, poll_interval=0.0, status_timeout=2.0, link_lost_polls=3, stale_seconds=2.0, on_event=None)` | 连续取帧器：`.iter_frames(duration_s=0.0, max_frames=None)` 生成新帧；统计属性 `polls/frames_new/frames_duplicate/preview_errors/fetch_ms_total/consecutive_fail/link_lost/clock_offset_ms`；`iter_frames()` 是它的简单包装 |
| `iter_frames(...)` | 见上，给识别/门控模块消费连续帧的最简入口 |
| `liveview.LiveViewServer(client, bind="0.0.0.0", port=8080, fps_cap=15.0, status_timeout=2.0, link_lost_polls=3, stale_seconds=2.0)` | 实时预览本地网页服务：`.start()` / `.stop()`；`LiveHub` 后台用 `FrameFeed` 持续取帧并保存最新一帧，供浏览器 `/frame.jpg` 与 `/stream` 使用 |
| `RunLogger(run_dir)` | `append(name, obj)` 写 JSONL；`event(ev)` 写 `messages.jsonl` 并按类型归入 `receipts/status/health.jsonl`；`timeline(step, **info)` 写 `timeline.jsonl` |
| `HttpResult` | 见上 |
| `new_request_id(kind="req")` | 生成 `req-<epoch_ms>-<12位十六进制>`；`kind` 可用 `start`/`stop` |
| `validate_request_id/task_id/segment_id` | 不合法抛 `ValueError` |
| `receipt_matches(receipt, task_id, segment_id)` | 检查回执是否匹配且为 `DONE/FAILED` |

#### 计算端 `fail_reason` 速查（record/observe）

| 分类 | 取值 |
|---|---|
| 本机/网络 | `INVALID_ARG`、`CAMERA_UNREACHABLE`、`CAMERA_TIMEOUT`、`LINK_LOST_START_UNKNOWN`、`LINK_LOST_DURING_RECORDING`、`STOP_TIMEOUT_UNKNOWN`、`STOP_LINK_UNKNOWN` |
| 拍摄端拒绝 | `PERMISSION_DENIED`、`CAMERA_NOT_BOUND`、`STORAGE_LOW`、`ALREADY_RECORDING`、`SEGMENT_EXISTS`、`START_TIMEOUT`、`NOT_RECORDING`、`START_FAILED`、`BAD_JSON`、`INTERNAL`、`FINALIZE_TIMEOUT`、`UNKNOWN` |
| 状态/回执 | `CAMERA_BUSY_OTHER_TASK`、`STATE_CHANGED`、`NO_STOP_RECEIPT`、`RECEIPT_ID_MISMATCH`、`RECEIPT_NOT_ACCEPTED`、`RECORD_FAILED`、`RECEIPT_FILE_MISSING`、`FINAL_FILE_NOT_DECODABLE`、`FINAL_DURATION_INVALID` |
| 文件校验 | `CLIP_STATE_UNVERIFIED`、`SHA256_HEADER_MISSING`、`SHA256_MISMATCH`、`RECEIPT_SHA256_MISMATCH`、`DURATION_INVALID`、`MP4_HEADER_INVALID`、`FFPROBE_FAILED`、`FETCH_TIMEOUT`、`FETCH_CONNECTION_REFUSED`、`FETCH_HTTP_<code>`、`FILE_WRITE_FAILED`、`FILE_SIZE_MISMATCH` |
| observe | `LINK_LOST`、`NO_PREVIEW`、`NO_NEW_FRAMES` |

### 9.3 连续帧消费接口（给识别/置信度/门控同学）

本目录只交付**连续帧 + 时间戳/元数据**；识别、置信度、构图就绪、丢目标策略由使用帧的同学自己实现。两种消费方式：

**方式 A：Python 直接拿内存 JPEG（推荐）**

```python
from minicam_lib import MiniCamClient, iter_frames

client = MiniCamClient("10.185.248.58", 8765)
for frame in iter_frames(client, duration_s=30):
    jpeg = frame["jpeg"]          # JPEG bytes
    # 在此处做你的识别/置信度/构图就绪/丢目标策略
    # frame 同时含 seq/epoch_ms/mono_ms/width/height/rotation/frame_age_ms/ts_wall_ms/fetch_ms
```

**方式 B：CLI 落盘，离线处理/留证**

```sh
python minicam.py observe --duration 10
# runs/observe-*/frames/frame-000001.jpg ... + frames.jsonl
```

帧 dict 字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | string | 恒为 `"frame"` |
| `seq` | int | 拍摄端分析帧序号（`X-Frame-Seq`）；同一帧去重后不会重复给你；拍摄端应用重启会从 1 重新计数 |
| `epoch_ms` | int | 帧的拍摄端墙钟时间（`X-Frame-Epoch-Ms`） |
| `mono_ms` | int | 帧的拍摄端单调时钟（`X-Frame-Mono-Ms`，仅拍摄端内可比） |
| `width` / `height` | int | 原始 JPEG 宽高 |
| `rotation` | int | 展示需顺时针旋转角度（0/90/180/270）；要不要旋转、坐标怎么换算由使用方决定 |
| `jpeg` | bytes | JPEG 原始字节（`observe()` 落盘时写入 `frames/*.jpg`，`frames.jsonl` 里不存字节） |
| `jpeg_bytes` | int | JPEG 字节数 |
| `fetch_ms` | int | 本次 HTTP 取帧耗时 |
| `ts_wall_ms` | int | 计算端收到帧的墙钟时间 |
| `frame_age_ms` | int 或 null | `ts_wall_ms + clock_offset_ms - epoch_ms`；health 不可达时为 null |

约定：

- 只 yield **新帧**（按 `seq` 去重）；重复帧只计入 `frames_duplicate`，不交给使用方。
- 传输事件需关注：`preview_stale`（长时间没有新帧）、`link_lost`（连续失败）——此时不要把上一帧继续当“当前帧”用。
- `frame_age_ms` 只用于估算帧新不新；`epoch_ms`/`mono_ms` 分别是两台设备各自的时间基准，跨设备比较大小时注意时钟差。
- 中央 60% 区域占比、置信度阈值、连续稳定时长、目标丢失/恢复策略、识别模型与推理后端全部由使用方实现；本目录不写这些字段。
- 可运行示例见 `frames_example.py`。

### 9.4 本地实时预览接口（`live` 子命令启动的网页服务）

默认监听 `0.0.0.0:8080`（可用 `--bind` / `--http-port` 改；无鉴权，仅限可信局域网）。

| 路径 | 响应 | 说明 |
|---|---|---|
| `GET /` | `text/html` | 实时预览页面：轮询 `/frame.jpg` 显示画面，按 `rotation` 自动旋转，顶部显示状态 |
| `GET /frame.jpg` | `image/jpeg` 或 503 JSON `{"fail_reason":"NO_FRAME"}` | 计算端缓存的最新一帧；带 `X-Frame-Seq`、`X-Frame-Rotation` 头 |
| `GET /status.json` | JSON | `ok`、`running`、`link_lost`、`stale`、`error`、`frames`、`sent`、`fps_recent`、`fps_cap`、`last_frame`（`seq/epoch_ms/mono_ms/width/height/rotation/ts_wall_ms/frame_age_ms/fetch_ms`）、`last_frame_age_ms`、`last_event`、`started_epoch_ms`、`now_epoch_ms` |
| `GET /stream` | `multipart/x-mixed-replace; boundary=frame` | MJPEG 连续流，帧率上限 `--fps`（默认 15）；不含旋转（由客户端决定是否旋转） |

说明：

- 页面默认用 `/frame.jpg` 轮询（加载完上一帧再请求下一帧，约 8 帧/秒，取决于取帧耗时），兼容性最好；`/stream` 给能播放 MJPEG 的客户端用。
- `/status.json` 中 `ok = 有帧 且 没断连 且 未停滞`；`stale=true` 表示超过 `--stale-seconds` 没有新帧（`error` 会显示 `STALE`）。
- `live` 只负责显示；断连后会显示错误并后台重试重连（每 0.5 秒重建取帧），但不会替识别/门控做任何判断。
- 拍摄端断开、MiniCam 退后台、预览 `seq` 停止增长时，页面顶部会显示异常/停滞，不会把旧帧伪装成实时画面（`帧龄` 会变大）。

### 9.5 ESP 心跳链路（`esp_link.py`）

ESP 固件见 `../esp/heartbeat/`；这里只列计算端侧与协议。网络：计算端手机开 2.4GHz 热点，ESP 和拍摄端都连它。

`esp_link.py` 全局参数：`--esp`（或环境变量 `ESP_HOST`）、`--port`（默认 8080，或 `ESP_PORT`）、`--timeout`（默认 2.0 秒）、`--out-dir`（默认 `esp-runs` 或 `ESP_OUT_DIR`）。

| 子命令 | 行为 | 成功/退出码 |
|---|---|---|
| `discover --udp-port 8766 --duration 10 [--json]` | 绑定 UDP 8766 监听 ESP 广播，按 (ip,port) 去重打印并返回列表 | 至少发现 1 台 → 0；否则 1 |
| `ping --count 5 --interval 1.0 --seq-start 1` | 每次 `GET /api/ping?seq=N`，校验 HTTP 200、`ok=true`、`type=pong`、`seq` 一致；写 `esp-runs/ping-*/ping.jsonl` 与 `summary.json` | 全部收到回执 → 0；有丢失 → 1；`--count 0` 直到 Ctrl+C |
| `status` | `GET /api/status`，打印 JSON | `ok=true` → 0 |

ESP 固件 HTTP（端口 8080，ESP 自己的 IP）与 UDP 广播：

| 接口 | 响应 |
|---|---|
| `GET /` | `{"ok":true,"service":"esp-heartbeat","name":"esp-heartbeat","ip":"192.168.x.x","port":8080,"uptime_ms":...,"free_heap":...,"rssi":...}` |
| `GET /api/ping?seq=N` | `{"ok":true,"type":"pong","seq":N,"uptime_ms":...,"free_heap":...,"rssi":...}` |
| `GET /api/status` | `{"ok":true,"name","ip","port","ssid","uptime_ms","free_heap","rssi","idf_version"}` |
| UDP 8766 每 2 秒 | `{"type":"esp_heartbeat","name":"...","ip":"...","port":8080,"uptime_ms":...,"rssi":...,"free_heap":...}` |

计算端 `ping_once()` 的失败原因：`TIMEOUT`、`CONNECTION_REFUSED`、`DNS_ERROR`、`DISCONNECTED`、`UNREACHABLE`、`HTTP_<code>`、`BAD_JSON`、`NOT_PONG`、`SEQ_MISMATCH`。

### 9.6 命令行 API（CLI）

全局参数（写在子命令**之前**）或环境变量：

| 参数 | 环境变量 | 默认 | 说明 |
|---|---|---|---|
| `--host` | `MINICAM_HOST` | 无（必填） | 拍摄端 IP |
| `--port` | `MINICAM_PORT` | `8765` | 拍摄端端口 |
| `--password` | `MINICAM_PASSWORD` | 无 | 0.7.0+ 拍摄端管理员密码（出厂默认 123456）；0.2.0 可省略 |
| `--out-dir` | `MINICAM_OUT_DIR` | `runs` | 证据根目录 |
| `--timeout` | — | `5.0` | health/status/preview/events 请求超时秒 |
| `--start-timeout` | — | `8.0` | start 超时 |
| `--stop-timeout` | — | `20.0` | stop 超时 |
| `--poll-interval` | — | `0.5` | record 轮询 status 间隔 |
| `--link-lost-polls` | — | `3` | 连续失败判断连次数 |
| `--reconcile-timeout` | — | `15.0` | status 对账最长等待 |
| `--no-ffprobe` | — | 关 | 不调用 ffprobe |
| `--json` | — | 关 | 只打印一行 JSON |

子命令：

| 子命令 | 关键参数 | 成功条件/退出码 0 |
|---|---|---|
| `health` | — | HTTP 200 且 `ok=true` |
| `status` | — | HTTP 200 |
| `preview` | `--out PATH` | HTTP 200 且 JPEG 非空 |
| `events` | `--tail N --save PATH` | HTTP 200 |
| `start` | `--task --segment --max-ms --precondition` | HTTP 200、`accepted=true`、`state=RECORDING` |
| `stop` | `--task --segment` | HTTP 200 且拿到收尾回执（`state` 可能是 `DONE` 或 `FAILED`，退出码 0 只表示“拿到回执”，录制是否成功看 `state`） |
| `fetch` | `--task --segment --dest --fetch-timeout` | 同 `fetch_file` 的 `ok` |
| `record` | `--task --segment --duration-ms --stop-after-ms --precondition` | summary `ok=true` |
| `watch` | `--duration --interval --no-preview` | 没断连、没预览停滞 |
| `observe` | `--duration --interval --stale-seconds --no-save` | `frames_new>0` 且没断连（保存 `frames/*.jpg` + `frames.jsonl`）；`duration=0` 一直跑 |
| `live` | `--http-port --bind --fps --stale-seconds --open` | 网页服务启动即跑，`Ctrl+C` 退出；不写证据目录 |

退出码：`0` 成功，`1` 失败（原因看输出 JSON 的 `fail_reason` 或 `summary.json`），`2` 参数错误（argparse）。`--json` 时成功/失败都输出一行 JSON。
