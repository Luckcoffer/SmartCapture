# ESP32 四轴机械臂 UDP 9876 调试对照表

> 适用硬件：众灵科技 3D 打印机械臂（ESP32 版，`UART2` 串口总线舵机，`115200` 波特率）  
> 对应程序：[esp32_udp_arm.py](esp32_udp_arm.py)（ESP32 端） / [test_udp_arm.py](test_udp_arm.py)（电脑端）  
> 示例 IP：`10.182.169.209`（如果换了 Wi-Fi/热点，看 Thonny Shell 打印的 `[WIFI] Connected! ESP32 IP = ...`，**不用改代码**，只把命令里的 `--ip` 换掉即可）

---

## 一、快速检查清单

1. 机械臂**主电源开关已打开**（USB 线只给 ESP32 芯片供电，带不动舵机）。
2. **电脑和 ESP32 连的是同一个 Wi-Fi / 热点**（如 `GGBOMMING`）。
3. Thonny 里已点击绿色运行键运行 `esp32_udp_arm.py`，并显示 `[UDP] Listening on <IP>:9876 ...`。
4. PowerShell 当前目录在 `C:\Users\78773\.gemini\antigravity\scratch\filming_robot_edge`。

---

## 二、四轴结构与软限位

| 轴编号 | 部位说明 | PWM 中位 | 安全软限位 (us) | 单次最大步长 |
| :---: | :--- | :---: | :---: | :---: |
| **0 号轴** | 底座水平旋转（Yaw） | `1500` | `800 ~ 2200` | `±15°` |
| **1 号轴** | 大臂前后摆动（Shoulder） | `1500` | `900 ~ 2100` | `±15°` |
| **2 号轴** | 小臂前后摆动（Elbow） | `1500` | `900 ~ 2100` | `±15°` |
| **3 号轴** | 腕部上下俯仰（Wrist Pitch） | `1500` | `900 ~ 2100` | `±15°` |

> 换算关系：270° 舵机约 `7.407 us / 1°`。  
> - `axis*_pos` = PWM **增大**（往 `+` 方向走，默认 `+10°`，耗时 `400ms`）  
> - `axis*_neg` = PWM **减小**（往 `-` 方向走，默认 `-10°`，耗时 `400ms`）

---

## 三、四轴单轴调试命令对照表（点动，不触发 300ms 看门狗）

| 轴 | 命令名 | 直接复制运行（PowerShell） | 实际发出的 UART2 变化 | 实测物理方向（你边测边填） |
| :---: | :--- | :--- | :--- | :--- |
| 0 | `axis0_pos` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis0_pos` | `#000P<+74>T0400!` | 底座往主视往左 |
| 0 | `axis0_neg` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis0_neg` | `#000P<-74>T0400!` | 底座往主视往右|
| 1 | `axis1_pos` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis1_pos` | `#001P<+74>T0400!` | 第一个关节往上 |
| 1 | `axis1_neg` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis1_neg` | `#001P<-74>T0400!` | 第一个关节往下 |
| 2 | `axis2_pos` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis2_pos` | `#002P<+74>T0400!` | 第二个关节往下 |
| 2 | `axis2_neg` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis2_neg` | `#002P<-74>T0400!` | 第二个关节往上 |
| 3 | `axis3_pos` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis3_pos` | `#003P<+74>T0400!` | 第三个关节往上 |
| 3 | `axis3_neg` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis3_neg` | `#003P<-74>T0400!` | 第三个关节往下|

> **想调幅度或快慢？** 在命令后面加 `--deg`（最大 `15`）和 `--ms`（毫秒）：  
> 示例：`python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd axis1_pos --deg 15 --ms 600`

---

## 四、团队跟拍协议命令对照表（`servo_delta`，带 300ms 看门狗）

| 命令名 | 模拟场景 | 直接复制运行（PowerShell） | 预期现象 |
| :--- | :--- | :--- | :--- |
| `right` | 目标偏右，右跟 `5°` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd right` | 0号轴按 `YAW_DIR` 转约 `5°`，0.3s 后看门狗打印 `ALL STOPPED!` |
| `left` | 目标偏左，左跟 `5°` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd left` | 0号轴反方向转约 `5°`，0.3s 后看门狗打印 `ALL STOPPED!` |
| `up` | 目标偏上，抬腕 `5°` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd up` | 3号轴按 `PITCH_DIR` 抬头约 `5°`，0.3s 后看门狗打印 `ALL STOPPED!` |
| `down` | 目标偏下，低腕 `5°` | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd down` | 3号轴反方向低头约 `5°`，0.3s 后看门狗打印 `ALL STOPPED!` |
| `occluded` | 目标被遮挡（急停） | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd occluded` | 不运动，立刻发 `#000PDST!`~`#003PDST!` 和 `#255PDST!` |

> **方向反了怎么改？**  
> 如果发 `right` 底座却往左转，打开 `esp32/esp32_udp_arm.py`，把 `YAW_DIR = -1` 改成 `1`；  
> 如果发 `up` 腕部却往下低，把 `PITCH_DIR = 1` 改成 `-1`。

---

## 五、固定机位与急停命令

| 命令名 | 作用 | 直接复制运行（PowerShell） |
| :--- | :--- | :--- |
| `home` | 回到直立中位（全轴 `1500`） | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd home` |
| `front` | 切换到正面拍摄机位示例 | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd front` |
| `side` | 切换到右侧面拍摄机位示例 | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd side` |
| `photo` | 从 `front` 绕至右侧面并让 4 号轴左转对准右侧面（13 步组合动作） | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd photo` |
| `stop` | 立刻急停所有轴 | `python esp32/test_udp_arm.py --ip 10.182.169.209 --cmd stop` |

---

## 六、常见现象排查

| 现象 | 原因 | 解决办法 |
| :--- | :--- | :--- |
| `[RECV] (timeout - no reply)` | IP 填错，或电脑/ESP32 不在同一个 Wi-Fi | 核对 Thonny 打印的 IP 和电脑 Wi-Fi 名称 |
| 某条命令后只听到“咔”一声不动 | 该轴已到达安全软限位（如 `800`/`2200`） | 改发反方向命令，或先发 `home` 复位 |
| Thonny 有 `[UART] ->` 打印但真机不动 | 机械臂主电源开关没开或接触不良 | 检查电源开关、电池电量、舵机排线 |
| `axis1_pos` 方向和预期相反 | 实测正方向与代码符号相反 | 先在上面表格记录下来，后续按需调整 `VIEWPOINTS_DEG` / `YAW_DIR` / `PITCH_DIR` |

> **安全提醒**：`esp32/esp32_udp_arm.py` 里如果填了个人热点密码，上传 GitHub 前请务必先改回占位符。
