# ESP 心跳 + 跟拍接收固件（ESP-IDF）

对象：计算端手机（Termux）+ 拍摄端手机（MiniCam）+ ESP32，三者在**同一个 2.4GHz 热点**里。
本固件做“心跳 + 回执 + 被发现”，并已加 **UDP 9876 接收 `servo_delta`**（解析、目标角累加、限位、超时保持、`/api/servo` 查询）和 **UDP 9000 接收 `vision_feedback` v2**（可选原样转发、`/api/vision` 查询）。
**我们这边只做通信层：不输出舵机 PWM，舵机驱动、机械限位、标定和运动控制由驱动同学接入。**

## 0. ESP-IDF 是什么

- ESP-IDF（Espressif IoT Development Framework）是乐鑫官方的 ESP32 系列固件开发框架，**用 C 语言写**，CMake + Ninja 构建，`idf.py` 是命令行入口。
- 它不是 Arduino。Arduino 是另一套封装；两者都能写 ESP32，但代码结构不同。
- 写固件的流程：建工程（`CMakeLists.txt` + `main/*.c`）→ `idf.py set-target <芯片>` → `idf.py menuconfig`（改配置）→ `idf.py build` → `idf.py -p COMx flash monitor`（烧录并看串口日志）。
- 本机已装好 ESP-IDF v6.1.1：`C:\esp\v6.1.1\esp-idf`，工具在 `C:\Espressif\tools`。
  每次新开终端要先激活环境（见下）。

## 1. 工程文件

| 文件 | 作用 |
|---|---|
| `CMakeLists.txt` | 工程入口，`project(esp_heartbeat)` |
| `main/CMakeLists.txt` | 注册源文件和依赖组件 |
| `main/Kconfig.projbuild` | `menuconfig` 里的配置项：热点 SSID/密码/端口/设备名 |
| `main/heartbeat_main.c` | Wi-Fi STA 连接 + HTTP 服务 + UDP 广播心跳 |

## 2. 三设备组网（计算端开热点）

1. **计算端手机**开个人热点：建议设 2.4GHz 频段、WPA2 密码（ESP32 只支持 2.4GHz）。
2. **拍摄端手机**连这个热点，打开 MiniCam，记下它在热点里的新 IP（`MINICAM_HOST` 要改成这个）。
3. **ESP32** 烧好本固件后也连这个热点，串口会打印 `Got IP: 192.168.4.x` 之类。
4. 计算端手机用 `esp_link.py discover` 或串口 IP 找到 ESP，然后 `ping`。

> 注意：手机开热点后 IP 会变。之前拍摄端是 `10.44.222.82`，换到热点后就不是这个地址了，要用 MiniCam 界面/系统 Wi-Fi 详情里新的 IP。

## 3. 构建前置：把工程拷到纯英文路径

**ESP-IDF 的 CMake 在含中文的路径下会崩溃**（日志里路径变成乱码，cmake 直接退出）。本仓库路径含中文，所以构建前先拷到纯英文目录：

```powershell
Remove-Item -Recurse -Force C:\esp\esp_heartbeat -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force C:\esp\esp_heartbeat | Out-Null
Copy-Item -Recurse -Force 'C:\Project\双机通信机械臂\esp\heartbeat\*' C:\esp\esp_heartbeat
```

以后改了源码，重新执行一次拷贝即可。

## 4. 激活 ESP-IDF 环境、配置、编译

打开 PowerShell（新窗口）：

```powershell
. 'C:\Espressif\tools\Microsoft.v6.1.1.PowerShell_profile.ps1'
$env:PYTHONUTF8 = '1'
cd C:\esp\esp_heartbeat
```

配置热点账号（交互菜单，方向键选择、回车确认）：

```powershell
idf.py set-target esp32      # 经典 ESP32；如果是 ESP32-S3 用 esp32s3，ESP32-C3 用 esp32c3
idf.py menuconfig
```

在菜单里进 **ESP heartbeat config**，改：

| 配置 | 说明 |
|---|---|
| `Hotspot SSID (compute phone, 2.4 GHz)` | 计算端手机热点的名字 |
| `Hotspot password` | 热点密码（空 = 开放热点） |
| `Device name` | 默认 `esp32-heartbeat` |
| `HTTP port` | 默认 `8080`（Termux `esp_link.py` 默认连这个） |
| `UDP heartbeat port` | 默认 `8766`（`esp_link.py discover` 听这个） |
| `UDP heartbeat interval (ms)` | 默认 `2000` |
| `Enable UDP servo_delta receiver` | 默认 `y`；只收不驱动 |
| `UDP servo command port` | 默认 `9876` |
| `Servo command timeout (ms)` | 默认 `300`；超时保持 |
| `Pan min/max angle (deg)` | 默认 `-30 / +30` |
| `Tilt min/max angle (deg)` | 默认 `-15 / +15` |
| `Max servo delta per packet (deg)` | 默认 `2`，单包限幅 |
| `Enable UDP vision_feedback v2 receiver` | 默认 `y`；只收/转发，不驱动 |
| `UDP vision_feedback port` | 默认 `9000` |
| `Forward vision_feedback v2 ...` | 默认 `n`；打开后原样转发 |
| `Vision forward target IPv4` / `UDP port` | 转发目标；默认空 / `9001`，启用时必须填 IP |
| `Vision feedback stale threshold (ms)` | 默认 `1000`，`/api/vision` 的 `stale` 判据 |

保存退出后编译：

```powershell
idf.py build
```

## 5. 烧录、看串口

1. 用能传数据的 USB 线把 ESP 开发板接到电脑。
2. 设备管理器 → 端口(COM 和 LPT) 看是哪个 COM 口（如 `COM5`）。没有的话装 USB 转串口驱动（CP210x / CH340 / CH343，按板子芯片）。
3. 烧录并打开串口监视器：

```powershell
idf.py -p COM5 flash monitor
```

- 退出监视器：`Ctrl + ]`
- 如果报 `Failed to connect`：按住板上 **BOOT** 键，短按一下 **EN/RST** 键，再松开 BOOT，重试。
- 启动日志应能看到：
  - `Wi-Fi STA started, SSID=...`
  - `Got IP: 192.168.x.x`
  - `HTTP server listening on port 8080`
  - 之后每 2 秒发一次 UDP 广播（无日志）。

## 6. 协议（Termux 端对应 `termux/esp_link.py`）

HTTP（端口 `8080`）：

| 方法/路径 | 响应示例 |
|---|---|
| `GET /` | `{"ok":true,"service":"esp-heartbeat","name":"esp32-heartbeat","ip":"192.168.x.x","port":8080,...}` |
| `GET /api/ping?seq=1` | `{"ok":true,"type":"pong","seq":1,"uptime_ms":12345,"free_heap":...,"rssi":-52}` |
| `GET /api/status` | 设备名、IP、端口、SSID、运行时间、剩余堆、RSSI、IDF 版本 |
| `GET /api/servo` | 跟拍接收状态：`mode=receive_only`、`holding`、`last_state`、`last_seq`、`last_rx_age_ms`、`target_deg`、`limits_deg`、计数和 `last_error` |
| `GET /api/vision` | 视觉反馈 v2 接收/转发状态：`mode`、`forward_active`、`stale`、五个测量值、`valid/pose_valid`、计数 |

UDP 广播（端口 `8766`，每 2 秒一条，`esp_link.py discover` 监听）：

```json
{"type":"esp_heartbeat","name":"esp32-heartbeat","ip":"192.168.x.x","port":8080,"uptime_ms":12345,"rssi":-52,"free_heap":150000}
```

### UDP 9876 跟拍接收（冻结协议 v1，receive_only，不输出 PWM）

ESP 作为接收端监听 `9876`；**只接受 QA W2 文档 `servo_delta` 字段，不再兼容其它分支别名**（字段冻结，改动须升版本并同步全组）：

```json
{"msg_type":"servo_delta","seq":108,"ts_ms":1797571330,"dx_norm":-0.082,"dy_norm":0.015,
 "yaw_delta_deg":1.48,"pitch_delta_deg":0.0,"in_box60":true,"conf":0.93,"state":"TRACKING"}
```

行为：

- `state` 不是 `TRACKING`（如 `OCCLUDED_HOLD`）→ `holding=true`，不更新目标角；
- 只有 `TRACKING` 才把 `yaw_delta_deg/pitch_delta_deg` 累加到 `target_deg`，单包限幅 `2°`，总角度夹在 pan `±30°`、tilt `±15°`；
- 同一/旧 `seq`（3 秒内）丢弃；3 秒内重复包计数到 `duplicate_packets`；
- 超过 `300 ms` 没收到新的 `TRACKING` 包 → 自动 `holding=true`、`last_state=TIMEOUT_HOLD`；
- `rx_packets / valid_packets / invalid_packets / duplicate_packets / holds` 方便现场排查；
- **目前没有 PWM 输出**，`/api/servo` 的 `mode` 是 `receive_only`；加舵机时再根据引脚接 LEDC。

在计算端手机上手工发包测试（IP 换成 ESP 当前地址）：

```sh
python - <<'PY'
import json, socket, time
ip = "10.220.165.244"   # 换成 ESP 串口 Got IP 或 esp_link.py discover 的结果
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for i in range(1, 6):
    pkt = {"msg_type": "servo_delta", "seq": i, "ts_ms": int(time.time() * 1000),
           "dx_norm": 0.0, "dy_norm": 0.0, "yaw_delta_deg": 0.5, "pitch_delta_deg": 0.0,
           "in_box60": True, "conf": 0.9, "state": "TRACKING"}
    s.sendto(json.dumps(pkt).encode(), (ip, 9876))
    time.sleep(0.1)
print("sent 5 packets")
PY
curl -s http://10.220.165.244:8080/api/servo
```

预期 `target_deg.pan` 增加约 `2.5°`、`last_state=TRACKING`、`holding=false`；停发超过 300 ms 后 `/api/servo` 里变 `holding=true`、`TIMEOUT_HOLD`。测试时舵机还没接，**不会真的动**。

### UDP 9000 视觉反馈 v2 接收/转发（与 9876 并列的独立通信口）

ESP 另外监听 `9000`，用于接收视觉分支的 `vision_feedback` v2（只接收/校验/可选转发，不驱动舵机、不把测量值换算成运动指令）：

```json
{"type":"vision_feedback","version":2,"task_id":"T001","session_id":"s1","target_id":"BOX01",
 "seq":126,"observation_id":"s1-7","dx":0.03125,"dy":-0.041667,
 "Roll":-0.7,"Pitch":4.6,"Yaw":2.0,"area_ratio":0.125,
 "visible":true,"identity_ok":true,"confidence":0.93,"clipped":false,
 "valid":true,"pose_valid":true,"age_ms":45}
```

- 只接受 `type=vision_feedback`、`version=2`、有 `seq` 的包；其他计入 `invalid_packets`；
- 保存最新五项测量值、`valid/pose_valid`、`task_id/session_id/target_id/observation_id/age_ms`；
- `GET /api/vision` 查看最新状态、`stale`（默认 1000 ms）、收包计数和转发计数；
- 转发：`CONFIG_VISION_FORWARD_ENABLED=y` 后，每个合法 v2 包**原样**通过 UDP 发到 `CONFIG_VISION_FORWARD_HOST:CONFIG_VISION_FORWARD_PORT`；默认关闭（目标 IP 为空时打开会报错并保持不转发）；
- 该口与 `9876 servo_delta` 独立：视觉 v2 是测量值/姿态，`servo_delta` 是控制增量；两套不要混用。

视觉侧启动示例（在识别分支的 `detect.sh` 命令后加）：

```sh
bash ~/filming_robot_yolo/detect.sh <拍摄端IP> --port 8765 \
  --esp32 <ESP-IP>:9000 --feedback-version 2
```

ESP 侧验证：

```sh
# 直接发一条 v2 测试包（用 Python，不依赖 curl）
python - <<'PY'
import json, socket, time
ip = "10.220.165.244"
pkt = {"type":"vision_feedback","version":2,"task_id":"T001","session_id":"s1","target_id":"BOX01",
       "seq":1,"observation_id":"s1-1","dx":0.03,"dy":-0.04,"Roll":-0.7,"Pitch":4.6,"Yaw":2.0,
       "area_ratio":0.125,"visible":True,"identity_ok":True,"confidence":0.93,"clipped":False,
       "valid":True,"pose_valid":True,"age_ms":45}
socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(json.dumps(pkt).encode(), (ip, 9000))
print("sent")
PY
python - <<'PY'
import urllib.request
print(urllib.request.urlopen("http://10.220.165.244:8080/api/vision", timeout=3).read().decode())
PY
```

转发目标如果不在这块 ESP 上，需要在 `menuconfig` 里打开 `Forward vision_feedback v2` 并填目标 IPv4/端口，然后重新编译烧录。

## 7. 在计算端手机上验证

```sh
cd ~/minicam
# 先把 esp_link.py 从电脑推到 /sdcard/Download/termux/ 再 cp 过来（见 termux/README.md）

# 方式一：不知道 ESP IP，先监听广播
python esp_link.py discover --duration 10

# 方式二：已知 IP（串口 Got IP 里看到）
export ESP_HOST=192.168.43.123
python esp_link.py ping --count 5
python esp_link.py status
```

`ping` 成功输出示例：

```
seq=1 ok rtt_ms=23 uptime_ms=4567 rssi=-55 free_heap=162000
...
ESP PING SUMMARY ok=True sent=5 received=5 lost=0 rtt_avg_ms=25.2
```

失败时看 `fail_reason`：`TIMEOUT`（IP 不对/不在同一网络/ESP 没连上）、`CONNECTION_REFUSED`（HTTP 服务没起或端口不对）、`SEQ_MISMATCH`/`NOT_PONG`（返回内容不对）。

## 8. 常见问题

| 现象 | 排查 |
|---|---|
| 串口一直 `Wi-Fi disconnected` | SSID/密码不对；热点是 5GHz（ESP32 只支持 2.4GHz）；热点没开；密码是 WPA3-only（先用 WPA2） |
| 串口没打印 | 波特率默认 115200；`idf.py -p COMx monitor` 或串口工具看；确认板子供电/USB 数据线 |
| 烧录失败 `Failed to connect` | COM 口选错；驱动没装；按住 BOOT 再按 EN 进入下载模式；换数据线/USB 口 |
| `idf.py build` 报 cmake 崩溃 / 路径乱码 | 工程在中文路径下。拷到 `C:\esp\esp_heartbeat` 再编译 |
| `idf.py` 不是命令 | 没激活环境：`. 'C:\Espressif\tools\Microsoft.v6.1.1.PowerShell_profile.ps1'`（或从开始菜单打开 ESP-IDF PowerShell） |
| `esp_link.py discover` 找不到 | ESP 没连上热点/固件没跑；`ping` 广播被手机热点过滤时改用串口上的 IP 直接 `--esp` |
| `ping` 超时 | ESP 与计算端不在同一热点网段；IP 看错；ESP 被 5GHz/AP 隔离网络隔开 |
| 手机看不了实时预览 | 那是 `termux/README.md` 的 `live` 子命令，和 ESP 无关；可同时运行。ESP 的 8080 在 ESP 自己的 IP 上，`live` 的 8080 在计算端手机上（不同主机，不冲突）；若计算端本机 8080 被占，`live` 换 `--http-port 8090` |

> 端口提示：ESP 的 `8080` 在**ESP 自己的 IP**上；`live` 的 `8080` 在**计算端手机**上（`127.0.0.1:8080`），两者不冲突。

## 9. 本固件的验证范围

- **心跳版**已在 ESP-IDF v6.1.1 下对 ESP32（经典）目标编译通过（纯英文工程路径），并已烧录到实物、连上计算端热点；2026-12-25 确认 Termux `esp_link.py` 已连通（串口曾显示 Got IP `10.220.165.244`）。建议把 `ping/status` 输出留档到 `esp-runs/`。
- **UDP 9876 + UDP 9000 版本**（接收 `servo_delta` / `vision_feedback` v2；可选原样转发 v2；无 PWM）已于 2026-12-26 在纯英文路径 `C:\esp\esp_heartbeat` 编译通过，产物 `build\esp_heartbeat.bin`（836,336 字节）；**还没烧到实物验证**，需要你重新 `idf.py -p COMx flash monitor` 后按上面发包测试。
- 还没接任何舵机/电机，也没有 PWM 输出；**驱动同学负责 PWM/舵机执行/限位/标定**。我们交付的通信接口是：UDP 9876 收 `servo_delta`、UDP 9000 收 `vision_feedback` v2（`/api/vision` 查询，可原样 UDP 转发）、以及 `/api/servo` 状态查询。若驱动同学使用自己的板子/固件，只需按这两份协议接收。
