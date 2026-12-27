# ESP32 机械臂 UDP 9876 控制与 `photo` 拍摄动作指南

> 适用硬件：众灵科技 3D 打印机械臂（ESP32 版，UART2 串口总线舵机，115200 波特率）  
> 适用仓库：`Luckcoffer/SmartCapture`（基于 `demo_redmi_k40_pro` / PR #3 增量更新）  
> 核心文件：[test_udp_arm.py](./test_udp_arm.py) · [ARM_DEBUG_GUIDE.md](./ARM_DEBUG_GUIDE.md) · [esp32_udp_arm.py](./esp32_udp_arm.py)

---

## 1. 本次更新内容

1. **新增一键组合拍摄动作 `--cmd photo`**（[test_udp_arm.py](./test_udp_arm.py)）：
   - 将实测标定好的“从 `front` 正面绕至长方体右侧面 + 4 号电机左转对准右侧面” 13 步防撞动作封装为 `PHOTO_STEPS` 与 `run_photo_sequence()`；
   - 自动按步递增 `seq` 序号并等待每步到位，避免 UDP `stale_seq` 拒包或动作抢跑。
2. **同步更新调试对照表**（[ARM_DEBUG_GUIDE.md](./ARM_DEBUG_GUIDE.md)）：补充 `photo` 动作入口。

---

## 2. 运行前检查清单

1. **打开机械臂主电源开关**（USB 线仅给 ESP32 芯片供电，无法驱动舵机）。
2. **电脑与 ESP32 连入同一 2.4GHz Wi-Fi / 热点**（如 `GGBOMMING`）。
3. **在 Thonny 中运行 ESP32 控制脚本**，在 Shell 中确认看到：
   ```text
   [WIFI] Connected! ESP32 IP = <你的ESP32_IP>
   [UDP] Listening on <你的ESP32_IP>:9876 ...
   ```
4. **打开电脑 CMD 或 PowerShell**，切换到仓库根目录 `SmartCapture`：
   ```cmd
   cd /d "<你的路径>\SmartCapture"
   ```

---

## 3. 快速使用：`front` → `photo` 拍摄流程

> 示例 IP 为 `10.182.169.209`，如热点分配的 IP 变化，只需替换 `--ip` 参数，无需改代码。

1. **先让机械臂进入正面机位 `front`（对准目标正中心）**：
   ```cmd
   python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd front
   ```
2. **执行一键 `photo` 组合动作（绕至右侧面并对准右侧面）**：
   ```cmd
   python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd photo
   ```
3. **随时急停 / 复位**：
   ```cmd
   python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd stop
   python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd home
   ```

> **防撞提示**：从 `photo` 结束位置退回 `front` 前，建议先收回 1/2 号轴或先回 `home`，避免机械臂直接横扫撞到目标物体。

---

## 4. `photo` 动作 13 步拆解与实测方向

为满足固件单包 `MAX_STEP_DEG = 15°` 限制并避开长方体右前棱角，`--cmd photo` 按以下顺序自动下发 UDP 指令：

| 步骤 | 动作说明 | UDP 协议类型 | 核心参数 | 步后等待 |
| :---: | :--- | :--- | :--- | :---: |
| 1 | 0 号底座右转 15°（避障） | `servo_axis` | `axis=0, delta_deg=-15, time_ms=500` | `0.55s` |
| 2 | 0 号底座右转 10°（到达 -25°） | `servo_axis` | `axis=0, delta_deg=-10, time_ms=400` | `0.45s` |
| 3 | 沿右侧前伸切入 `side` 机位 | `move_to_viewpoint` | `viewpoint="side", time_ms=1500` | `1.60s` |
| 4 | 1 号大臂微降 8° | `servo_axis` | `axis=1, delta_deg=-8, time_ms=400` | `0.45s` |
| 5 | 2 号小臂下压 15° | `servo_axis` | `axis=2, delta_deg=+15, time_ms=500` | `0.55s` |
| 6~13 | 4 号电机连续左转 `8 × 15°` | `servo_axis` | `axis=4, delta_deg=-15, time_ms=400` | 每步 `0.45s` |

### 实测各轴物理方向速查

| 轴编号 | 部位 | `*_pos`（PWM 增大） | `*_neg`（PWM 减小） |
| :---: | :--- | :--- | :--- |
| 0 | 底座水平旋转 | 主视往左 | 主视往右 |
| 1 | 1 号大臂 | 关节往上抬 | 关节往下压 |
| 2 | 2 号小臂 | 关节往下压 | 关节往上抬 |
| 3 | 3 号腕部俯仰 | 关节往上抬头 | 关节往下低头 |
| 4 | 4 号末端旋转 | 往右转（实测修正） | 往左转（实测修正） |

---

## 5. 常用命令速查

| 分类 | 命令示例（均加 `--ip <ESP32_IP>`） | 说明 |
| :--- | :--- | :--- |
| 组合拍摄 | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd photo` | 从 `front` 绕至右侧面并左转 4 号轴对准 |
| 固定机位 | `--cmd home` / `--cmd front` / `--cmd side` | 切换预设机位，可加 `--ms 1500` 调速 |
| 单轴点动 | `--cmd axis0_pos` ~ `--cmd axis4_neg` | 默认 `±10° / 400ms`，可加 `--deg`（最大 15）和 `--ms` |
| 跟拍测试 | `--cmd left` / `right` / `up` / `down` / `occluded` | `servo_delta` 协议测试，0.3s 后看门狗自动急停 |
| 紧急停止 | `--cmd stop` | 广播 `#255PDST!` 立刻刹停全部舵机 |
| 扩展调试* | `--cmd read_state` / `unlock` / `lock` / `move_xyz` | 需 ESP32 运行新版 `esp32/esp32_udp_arm.py` |

---

## 6. 调参与注意事项

1. **微调 `photo` 姿态**：直接编辑 `esp32/test_udp_arm.py` 顶部的 `PHOTO_STEPS` 列表即可修改任意一步的角度、耗时或等待时间，无需重刷 ESP32。
2. **4 号轴软限位说明**：
   - 若 ESP32 端 `SERVO_LIMITS[4]` 仍为 `(800, 2200)`，最大左转会被限制在约 `-94.5°`（第 7~8 步会被软限位截断）；
   - 如需完整转满 `115°~120°` 以抵消底座 `-25°` 偏角，可将 ESP32 代码中 4 号轴软限位放宽至出厂范围 `4: (600, 2400)`。
3. **提交安全提醒**：上传代码到 GitHub 前，请确保 ESP32 脚本中不包含个人 Wi-Fi 真实账号与密码。
