# 本地端口、设备调试信息与最新改动说明

> 更新时间：2026-12-29  
> 分支：`feature/lwm-visual-workbench`（整合本机视觉工作台、双机通信、ESP32 机械臂驱动与端侧自动拍片改动）

---

## 一、全链路端口总表

| 端口 | 协议 | 监听方 | 作用与关键接口 |
|---|---|---|---|
| **8899** | TCP / HTTP | PC 本机（`workbench/workbench_server.py`） | 本机视觉工作台 Web UI 与 50 个控制/诊断 API（`http://127.0.0.1:8899/`） |
| **8765** | TCP / HTTP | 拍摄端手机（MiniCam APK） | `/v1/health`、`/v1/status`、`/v1/preview.jpg`、`/v1/record/start`、`/v1/record/stop`、`/v1/file`、`/v1/events`、0.7.0+ `/v1/auth/login` |
| **18765** | TCP / HTTP | PC 本机（工作台内置 Mock） | 离线模拟拍摄端（`mock_minicam.py`），无真机时联调全部按钮 |
| **8080** | TCP / HTTP | ESP32（`esp32_udp_arm.py` / `esp/heartbeat`） | `/api/ping?seq=N`、`/api/status`、`/api/servo`、`/api/vision`（注：`termux/liveview.py` 独立运行时也默认 8080） |
| **8091** | TCP / HTTP | 计算端手机 Termux（`edge/dual_phone.py`） | 本地视觉观测结果接口（`http://127.0.0.1:8091/result.json`），供 `edge/auto_film.py` 消费 |
| **8022** | TCP / SSH | 计算端手机 Termux（`sshd`） | 电脑 USB 调试通道：`adb forward tcp:8022 tcp:8022` → `ssh -p 8022 <user>@127.0.0.1` |
| **8766** | UDP 广播 | ESP32 → 局域网（每 2s） | `esp_heartbeat` 自动发现广播，`esp_link.py discover` 与工作台「UDP 发现」监听 |
| **9876** | UDP | ESP32（`esp32_udp_arm.py` / `esp/heartbeat`） | 跟拍与机械臂控制口：冻结协议 `servo_delta`、`vision_feedback` v1/v2、手动单轴 `servo_axis`、固定机位/归零 `move_to_viewpoint`、空间平移 `move_xyz`、真实角度回读 `read_state`、跟踪开关 `tracking`、卸力锁紧 `torque`、急停 `stop`、限位探边 |
| **9000** | UDP | ESP32（`esp/heartbeat` 固件） | 视觉反馈 v2 独立接收口（可选原样转发至 **UDP 9001**） |

---

## 二、真机实测局域网拓扑与当前调试配置

当前联调热点网段为 **`10.220.165.0/24`**（2.4GHz 热点；所有设备需在同一网段，跨网段会 `TIMEOUT`）：

| 设备 | 型号 / 标识 | 实测 IP:端口 | 备注 |
|---|---|---|---|
| 拍摄端手机 | Redmi `2312DRA50C`（MiniCam `0.2.0`） | `10.220.165.26:8765` | 保持前台亮屏；工作台配置保存在 `workbench/config.json` |
| ESP32 机械臂 | `esp32-arm`（`uart2_bus_servo_active`） | `10.220.165.209:8080` / UDP `9876` | UART2 115200 总线舵机，实测 RSSI `-39 ~ -41 dBm` |
| 计算端手机 | Redmi K40 Pro `M2012K11C`（ADB `e3d2b10`） | `10.220.165.206` | USB `adb forward tcp:8022 tcp:8022`，本地视觉接口 `:8091` |
| PC 控制端 | Windows 本机 | 切换至 `10.220.165.x` 热点 | 工作台监听 `http://127.0.0.1:8899/`，双击 `workbench/启动工作台.bat` 启动 |

---

## 三、机械臂关节映射与实测限位调试记录

详见 [`workbench/arm_limits.json`](workbench/arm_limits.json)：

- **0 号底座（Yaw）**：`-` 左转 / `+` 右转；安全软限位 `[603, 2150] us`（实测自动探边在 `578 us / -124.5°` 触发堵转，已自动回退 `25 us` 余量至 `603 us`）
- **1 号大臂（Shoulder / 前后伸缩）**：**`-` 往前伸（前倾）** / **`+` 往后收（直立归零 `+81°`）**；安全软限位 `[900, 2220] us`
- **2 号小臂（Elbow）**：`+` 抬升 / `-` 下探；安全软限位 `[900, 2100] us`
- **3 号腕部俯仰（Pitch）**：`+` 抬头（上）/ `-` 低头（下）；安全软限位 `[850, 1650] us`
- **4 号末端黑舵机（Cam Yaw）**：`+` 镜头左旋 / `-` 镜头右旋（平移跟拍时与 0 号反向联动锁正）；安全软限位 `[1200, 1800] us`
- **5 号爪子**：安全软限位 `[1100, 1900] us`

预设固定机位（`esp32_udp_arm.py` `VIEWPOINTS_DEG`）：
- `home`（安全归零，支持两阶段防碰撞回零）：`[0.0, 81.0, -0.7, -81.0, 0.0, 0.0]`
- `front`（正面机位）：`[0.0, 0.0, 9.6, -60.9, 0.0, 0.0]`
- `side`（右侧面机位）：`[-25.0, -56.3, -80.7, -81.0, 0.0, 0.0]`

---

## 四、已排查解决的关键联调坑（供复查）

1. **跨网段 `TIMEOUT`**：PC 默认连 `192.168.100.x` 时无法访问 `10.220.165.x` 热点；工作台 `/api/diagnostics/status` 与 `/api/diagnostics/reconnect` 已加入自动网段一致性检测并提示切换热点或走 USB 转发。
2. **手动控制被视觉流 `stale_seq` 拦截**：当计算端视觉流持续向 ESP32 9876 发送大 `seq` 的 `vision_feedback` 时，低 `seq` 的手动 `servo_delta` 会被丢弃并回 `{"ok":false,"reason":"stale_seq"}`。现已改为：
   - 手动上下左右 / 前伸后收 / 单轴微调优先走 `esp32_udp_arm.py` 的 **`servo_axis`**（不被视觉流 `seq` 拦截、不触发 300ms 看门狗）；
   - 工作台顶部提供 **「🎯 跟踪：开启/关闭」** 开关（`POST /api/esp/tracking` → `{"msg_type":"tracking","enable":bool}`），手动调姿或轨迹重播时可一键暂停视觉跟拍。
3. **实时预览偶发裂图**：前端改为 `fetch + Blob` 双缓冲拉帧，并在工作台后端重启后自动恢复拉流。

---

## 五、本分支最新改动清单

- **`workbench/`（新增完整本机视觉工作台）**：
  - `workbench_server.py`（50 个 HTTP API：MiniCam 预览/录片/0.7.0 单会话鉴权、内置 Mock、ESP32 发现/心跳/6轴控制/归零/急停/跟踪开关、轨迹录制重播、自动探边与限位保护、全设备链路诊断与重连自查）
  - `static/{index.html, app.js, style.css}`、`启动工作台.bat`、`config.json`、`arm_limits.json`、`trajectories.json`
- **`edge/`（最新端侧视觉与自动拍片改动）**：
  - 修改 `dual_phone.py`、`vision_contract.py`、`yolo_vit.py`
  - 新增 `auto_film.py`、`auto_film.sh`（全自动正侧面拍摄与成片导出调度器）、`multiview_depth.py`（机械臂正运动学已知基线多视角深度估计）
- **`esp32/`**：最新 `esp32_udp_arm.py`（含 `LIMITS_FILE` 限位持久化、`raw_bounds` 探边、`servo_axis`、两阶段安全回零、`read_state`、HTTP 8080 兼容）
- **`termux/` & `esp/heartbeat/`**：同步最新双机通信脚本、文档与 ESP-IDF 固件（UDP 9876 + UDP 9000 v2）
