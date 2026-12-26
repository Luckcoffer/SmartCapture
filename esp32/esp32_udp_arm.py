# -*- coding: utf-8 -*-
"""
ESP32 拍片机械臂控制器（MicroPython，可直接放进 Thonny 运行或存为 main.py 脱机自启）
================================================================================
适用硬件：众灵科技 3D 打印机械臂（ESP32 版，UART2 串口总线舵机，115200 波特率）
独立运行：不依赖厂家 factory 文件夹，只要板子刷了 MicroPython 固件即可单独跑！

【一套代码同时打通全队 4 个人的接口】
1. 视觉组（周明昊 feature/zmh-shibie）UDP v1 / v2 直连（端口 9876）：
   {"type":"vision_feedback","version":2,"seq":126,
    "dx":0.08,"dy":-0.02,"Roll":-0.7,"Pitch":4.6,"Yaw":2.0,
    "confidence":0.93,"valid":true,"pose_valid":true,"age_ms":45}
   - dx/dy 会自动经过【软死区 + 比例换算】变成各个舵机的微小角度增量
   - valid == false（目标丢了/被遮挡）→ 立刻急停，绝不沿用上一帧误差

2. 队长 & QA（李蔚民 / 陈汉理）冻结协议 servo_delta（端口 9876）：
   {"msg_type":"servo_delta","seq":108,"ts_ms":1797571330,
    "dx_norm":-0.082,"dy_norm":0.015,"yaw_delta_deg":1.48,"pitch_delta_deg":0.0,
    "in_box60":true,"conf":0.93,"state":"TRACKING"}
   - state != "TRACKING"（如 OCCLUDED_HOLD / NO_TARGET / STOP）→ 立刻急停
   - 超过 300ms (0.3s) 没收到有效追踪包 → 看门狗自动刹停（防止失联乱转）

3. 平移跟踪（0 号底座 + 4 号末端黑舵机同步反向联动）：
   - 开启 TRANSLATION_MODE = True 时：0 号底座转 +Δθ，4 号末端舵机同步反向转 -Δθ
     → 手机镜头近似纯横向平移，始终正对商品不转歪！
   - 还提供 move_xyz（修好原厂 bug 的 4 轴逆运动学 + 4 号锁正）用于大幅左右/上下平移

4. 电机真实位置回读（#00xPRAD!，用于 VLA 真实数据集导出 & 消除开机跳变）：
   - 开机自动读取 0~4 号舵机真实物理位置，不再盲猜 1500
   - 支持 UDP {"msg_type":"read_state"} 以及 HTTP GET :8080/api/servo 实时查询真实角度
   - 同时兼容队长 esp_link.py 的发现广播（UDP 8766）和心跳（HTTP 8080 /api/ping, /api/status）
"""

import json
import math
import network
import socket
import time

try:
    import gc
except ImportError:
    gc = None

from machine import UART


# ==================== 1. 纯净串口 2 收发器（控制舵机 + 读取真实角度） ====================
class CleanUART:
    """
    纯净 UART2 收发器（115200 波特率）。
    为什么不用厂家 factory/z_uart.py？
    因为厂家初始化时会往总线发一句 'uart2 init ok!'，容易让总线舵机上电抽搐。
    """

    def __init__(self, baud=115200):
        self.uart2 = UART(2, baud)
        self.uart2.init(baud, bits=8, parity=None, stop=1)

    def uart_send_str(self, s):
        """往串口总线发送一条字符串命令，例如 '#000P1500T0120!'"""
        self.uart2.write(s)

    def read_real_pwm(self, sid, timeout_ms=25):
        """
        向指定编号的舵机发 '#00xPRAD!'，读取舵机内部电位器的真实物理位置。
        成功返回整数（如 1498），超时或解析失败返回 None（绝不卡死程序）。
        """
        try:
            # 1. 先清空串口接收缓冲区里残留的旧字节，防止读到上一条的数据
            if self.uart2.any():
                self.uart2.read()

            # 2. 发送读取指令，例如 '#000PRAD!'
            self.uart2.write("#%03dPRAD!" % sid)

            # 3. 在 timeout_ms 毫秒内不断检查有没有收到以 '!' 结尾的完整回包
            buf = b""
            t0 = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), t0) < timeout_ms:
                if self.uart2.any():
                    chunk = self.uart2.read()
                    if chunk:
                        buf += chunk
                        # 舵机正常会返回类似 b'#000P1498!'
                        if b"!" in buf:
                            break
                time.sleep_ms(2)

            if not buf:
                return None

            # 4. 从回包里提取 '#00xP' 后面的 4 位数字
            text = buf.decode("utf-8", "ignore")
            tag = "#%03dP" % sid
            pos = text.find(tag)
            if pos < 0:
                return None
            end = text.find("!", pos)
            if end < 0:
                return None
            val_str = text[pos + len(tag):end]
            val = int(val_str)
            if 400 <= val <= 2600:
                return val
            return None
        except Exception:
            return None


# ==================== 2. 【联调只需要改这里】Wi-Fi 热点信息 ====================
# 注意：ESP32 只支持 2.4GHz Wi-Fi！
# 手机开热点时记得切到 2.4GHz（iPhone 打开“最大兼容性”，安卓用流量开热点选 2.4GHz）
# 提交到 GitHub 前，记得把下面两行改回占位符，别把真实密码传上网！
WIFI_SSID = "WIFI名"
WIFI_PASS = "密码"

UDP_PORT = 9876          # 接收跟拍/控制指令的 UDP 端口（全队冻结协议：9876）
DISCOVER_PORT = 8766     # 兼容队长 esp_link.py discover 的广播端口
HTTP_PORT = 8080         # 兼容队长 esp_link.py ping / status 和 /api/servo 的 HTTP 端口
DEVICE_NAME = "esp32-arm"

WATCHDOG_MS = 300        # 超过 0.3 秒没收到有效跟踪指令，看门狗自动刹停
SEQ_RESET_MS = 3000      # 超过 3 秒没发包后，允许发送端把 seq 序号重新从 1 开始（对齐队长规范）


# ==================== 3. 舵机编号、方向与平移联动配置 ====================
# 机械臂各轴编号（串口总线 ID，出厂已编好）：
#   0 号：底座水平旋转 (Yaw)
#   1 号：大臂前后摆动 (Shoulder)
#   2 号：小臂前后摆动 (Elbow)
#   3 号：腕部上下俯仰 (Pitch)
#   4 号：末端黑色旋转舵机（手机镜头挂在这里下面，用来在平移时反向回正镜头！）
#   5 号：爪子开合（挂手机支架时一般不用动）
YAW_ID = 0
SHOULDER_ID = 1
ELBOW_ID = 2
PITCH_ID = 3
CAM_YAW_ID = 4

# 【平移跟踪总开关】
# True  = 小幅横向平移模式：0 号底座转 +Δθ 时，4 号黑舵机同步反向转 -Δθ，保持手机正对商品不歪！
# False = 普通云台模式：只转 0 号底座，不动 4 号黑舵机
TRANSLATION_MODE = True

# 【方向正负号】（只能填 1 或 -1）
# 如果下午实测“目标在画面右边，机械臂却往左边跑”，把 YAW_DIR 正负号反过来即可！
# 如果实测“底座右转时，4 号镜头不但没回正反而歪得更厉害”，把 CAM_YAW_COMP_DIR 正负号反过来即可！
YAW_DIR = -1             # 0 号底座方向（出厂逆运动学里 0 号是减号）
CAM_YAW_COMP_DIR = 1     # 4 号末端反向补偿方向（默认与 YAW_DIR 相反，用来抵消底座旋转）
PITCH_DIR = 1            # 3 号腕部俯仰方向（目标偏下 dy > 0 时低头，反了就改 -1）

# 【视觉 v2 姿态角微调开关（Roll / Pitch / Yaw）】
# 说明：
#   - 刚联调时建议先 False，先把 dx/dy 位置平移跟拍调稳；
#   - 确认稳了以后再把 ENABLE_POSE_YAW_COMP 改成 True，让 4 号黑舵机顺便把歪斜的拍摄面掰正！
#   - 注意：本机械臂没有绕镜头光轴滚转的自由度，所以视觉传来的 Roll 只记录日志，不做机械动作。
ENABLE_POSE_YAW_COMP = False
ENABLE_POSE_PITCH_COMP = False
POSE_YAW_DIR = 1         # 若开启姿态 Yaw 补偿且方向反了，把 1 改 -1
POSE_PITCH_DIR = 1       # 若开启姿态 Pitch 补偿且方向反了，把 1 改 -1

# ==================== 4. 死区、比例增益与安全软限位 ====================
# 270 度舵机换算尺子：
#   人习惯的角度尺子：   -135°  ─────  0°（正中）  ─────  +135°
#                                       │ + 1500
#   舵机认的位置尺子：    500   ─────  1500（正中） ─────  2500
US_PER_DEG = 2000.0 / 270.0   # 每转 1 度约 7.407 us

# 死区阈值（对齐陈汉理规范 ±5%）：目标偏差落在 [-0.05, +0.05] 内时不动，防止画面噪点引起抽搐
DEADBAND_XY = 0.05
# 姿态角死区（度）：拍摄面歪斜小于 2.5° 时不瞎动
DEADBAND_POSE_DEG = 2.5

# 【视觉偏差 dx/dy → 舵机单帧增量角度】的比例系数（P 控制）
# 举个例子：当目标向右偏 15%（dx = 0.15），扣掉 0.05 死区剩 0.10，
# 乘上 KP_YAW_DEG = 12.0 → 这一帧底座转 1.2°（柔和跟过去，不会猛甩）
KP_YAW_DEG = 12.0
KP_PITCH_DEG = 10.0
KP_POSE_YAW = 0.15       # 视觉 Yaw 偏差每差 10°，4 号舵机这一帧轻轻补 1.5°
KP_POSE_PITCH = 0.12

MAX_STEP_DEG = 15.0        # 手动单条指令（test_udp_arm / servo_axis）最大允许变动角度
MAX_VISION_STEP_DEG = 2.0  # 30Hz 视觉实时跟拍时，单包最大允许角度增量（对齐队长规范 ±2°）

# 安全软限位（单位 us，厂家极限是 500~2500）
# 昨天实测开机静止时 1 号在 2164、3 号在 839，所以这里把 1 号和 3 号放宽到 700~2300，避免一开机就越界
SERVO_LIMITS = {
    0: (800, 2200),   # 0 号底座左右旋转安全范围（约 ±94.5°）
    1: (700, 2300),   # 1 号大臂前后安全范围（约 ±108°）
    2: (800, 2200),   # 2 号小臂前后安全范围（约 ±94.5°）
    3: (700, 2300),   # 3 号腕部俯仰安全范围（约 ±108°）
    4: (800, 2200),   # 4 号末端黑舵机旋转安全范围（约 ±94.5°）
    5: (1100, 1900),  # 5 号爪子开合安全范围
}

# 30Hz 连续跟踪时，每隔多少帧顺手向舵机回读一次真实物理位置（#00xPRAD!）
# - 设为 10：每秒约读 3 次真实闭环数据，完全不拖慢 30Hz 跟拍速度
# - 设为 1 ：每一帧都读真实位置（适合录高精度 VLA 数据集，单帧约多花 15~25ms）
# - 设为 0 ：跟拍时不主动读，只在开机和收到 read_state / HTTP 查询时读
READ_REAL_EVERY_N = 10

# 预设固定机位角度（相对 1500 中位的角度，下午实测时用 read_state 读出理想姿态填进来！）
VIEWPOINTS_DEG = {
    "home":  [0, 0, 0, 0, 0, 0],        # 直立复位
    "front": [0, 15, -15, 0, 0, 0],     # 正面机位初值（实测后再按 angle_deg 替换）
    "side":  [-35, 25, -20, 0, 35, 0],  # 右侧面机位初值（4 号配 +35 让镜头回正对准商品）
}

# 逆运动学连杆长度（单位 mm，来自厂家 factory/z_kinematics.py）
LINK_L0 = 120.0
LINK_L1 = 130.0
LINK_L2 = 130.0
LINK_L3 = 200.0


# ==================== 5. 基础数学与换算小函数 ====================
def clamp(val, low, high):
    """限幅函数：把 val 死死夹在 [low, high] 区间里，超界就拉回边界。"""
    if val < low:
        return low
    if val > high:
        return high
    return val


def soft_deadband(val, threshold):
    """
    软死区函数：
    - 落在 [-threshold, +threshold] 里面 → 直接返回 0.0（不动，抗抖动）
    - 跨出死区外 → 把 threshold 减掉当新零点，起步超级丝滑不突跳！
      例如 threshold=0.05 时，输入 +0.06 输出 +0.01，输入 -0.06 输出 -0.01
    """
    if val is None:
        return 0.0
    if val > threshold:
        return val - threshold
    if val < -threshold:
        return val + threshold
    return 0.0


def deg_to_pwm(deg):
    """把人习惯的角度（0°=正中）换算成舵机认的位置值（1500=正中，整数）。"""
    return int(round(1500 + deg * US_PER_DEG))


def pwm_to_deg(pwm):
    """把舵机位置值反算成角度（保留 1 位小数，方便打印给人看）。"""
    if pwm is None:
        return None
    return round((pwm - 1500) / US_PER_DEG, 1)


def solve_ik_4axis(x_mm, y_mm, z_mm, alpha_deg=0.0):
    """
    修好原厂 bug 的精简 4 轴逆运动学（用于 move_xyz 大幅左右/上下纯平移）：
    输入末端目标空间坐标 (x_mm, y_mm, z_mm)（单位毫米，y_mm > 0 表示在机械臂正前方），
    以及末端俯仰角 alpha_deg（0.0 表示手机保持水平平视，不抬头不低头）。
    成功返回 5 个舵机的目标脉宽 [pwm0, pwm1, pwm2, pwm3, pwm4]（4 号自动反向锁死正对前方！）；
    如果目标点超出机械臂臂展够不到，返回 None（绝不瞎动撞机）。
    """
    if y_mm <= 0:
        return None

    # 1. 算 0 号底座转角 theta0（单位：度）
    theta0 = math.atan(x_mm / y_mm) * 180.0 / math.pi

    # 2. 把三维坐标投影到机械臂所在的竖直平面 (r, z_eff)
    r = math.sqrt(x_mm * x_mm + y_mm * y_mm)
    alpha_rad = alpha_deg * math.pi / 180.0
    y_eff = r - LINK_L3 * math.cos(alpha_rad)
    z_eff = z_mm - LINK_L0 - LINK_L3 * math.sin(alpha_rad)

    dist = math.sqrt(y_eff * y_eff + z_eff * z_eff)
    if dist < 1e-3 or dist > (LINK_L1 + LINK_L2) or z_eff < -LINK_L0:
        return None

    # 3. 用余弦定理算大臂 (theta1) 和小臂 (theta2) 角度
    cos_b = (y_eff * y_eff + z_eff * z_eff + LINK_L1 * LINK_L1 - LINK_L2 * LINK_L2) / (2.0 * LINK_L1 * dist)
    cos_a = -(y_eff * y_eff + z_eff * z_eff - LINK_L1 * LINK_L1 - LINK_L2 * LINK_L2) / (2.0 * LINK_L1 * LINK_L2)
    if abs(cos_b) > 1.0 or abs(cos_a) > 1.0 or abs(y_eff / dist) > 1.0:
        return None

    ccc = math.acos(y_eff / dist)
    zf_flag = -1.0 if z_eff < 0 else 1.0
    theta5 = (ccc * zf_flag + math.acos(cos_b)) * 180.0 / math.pi
    theta4 = 180.0 - math.acos(cos_a) * 180.0 / math.pi
    theta3 = alpha_deg - theta5 + theta4

    if not (0.0 <= theta5 <= 180.0 and -135.0 <= theta4 <= 135.0 and -90.0 <= theta3 <= 90.0):
        return None

    ang0 = theta0
    ang1 = theta5 - 90.0
    ang2 = theta4
    ang3 = theta3
    # 关键：4 号末端黑舵机按 CAM_YAW_COMP_DIR 与 0 号反向联动，锁死镜头始终正对商品不歪！
    pwm0 = int(round(1500 + YAW_DIR * ang0 * US_PER_DEG))
    pwm1 = int(round(1500 + ang1 * US_PER_DEG))
    pwm2 = int(round(1500 + ang2 * US_PER_DEG))
    pwm3 = int(round(1500 + ang3 * US_PER_DEG))
    pwm4 = int(round(1500 + CAM_YAW_COMP_DIR * ang0 * US_PER_DEG))
    return [pwm0, pwm1, pwm2, pwm3, pwm4]


# ==================== 6. Wi-Fi 连接与底层舵机读写函数 ====================
def connect_wifi(ssid, password, timeout_s=20):
    """连上 2.4GHz 手机热点，返回 (wlan对象, ESP32的IP字符串)。"""
    wlan = network.WLAN(network.STA_IF)
    # ESP32 MicroPython v1.18 软重启后必须先复位网卡，否则容易报 Wifi Internal Error
    try:
        wlan.active(False)
        time.sleep_ms(300)
    except Exception:
        pass
    wlan.active(True)
    time.sleep_ms(300)

    if wlan.isconnected():
        wlan.disconnect()
        time.sleep_ms(200)

    print("[WIFI] Connecting to:", ssid)
    for attempt in range(3):
        try:
            wlan.connect(ssid, password)
            break
        except OSError as e:
            print("[WIFI] Retry %d after error: %s" % (attempt + 1, e))
            wlan.active(False)
            time.sleep_ms(500)
            wlan.active(True)
            time.sleep_ms(500)
    else:
        raise RuntimeError("WiFi failed to start connect() after 3 retries.")

    t0 = time.time()
    while not wlan.isconnected():
        if time.time() - t0 > timeout_s:
            raise RuntimeError("WiFi timeout! Make sure phone hotspot is 2.4GHz WPA2.")
        time.sleep(0.3)
    ip = wlan.ifconfig()[0]
    print("[WIFI] Connected! ESP32 IP =", ip)
    return wlan, ip


def move_servo_pwm(uart, sid, target_pwm, duration_ms=120, cur_pwm_list=None, err_norm=None):
    """
    安全地让指定编号舵机 (sid) 转到目标脉宽 target_pwm：
    - 如果传入了 err_norm 且落在死区 [-DEADBAND_XY, +DEADBAND_XY] 内 → 不发指令，返回 (原位置, False)
    - 否则先按 SERVO_LIMITS 限幅，再发 '#00xPxxxxTxxxx!' 到 UART2，返回 (新位置, True)
    """
    moved = False
    low, high = SERVO_LIMITS.get(sid, (500, 2500))
    cur_val = cur_pwm_list[sid] if (cur_pwm_list is not None and 0 <= sid < len(cur_pwm_list)) else 1500

    # 死区拦截：只有确实传了偏差值 (is not None) 并且偏差绝对值小于死区阈值时才拦住
    if (err_norm is not None) and (abs(err_norm) < DEADBAND_XY):
        return (cur_val, False)

    safe_pwm = clamp(int(round(target_pwm)), low, high)
    duration_ms = clamp(int(duration_ms), 20, 9999)
    cmd = "#%03dP%04dT%04d!" % (sid, safe_pwm, duration_ms)

    if cur_pwm_list is not None and 0 <= sid < len(cur_pwm_list):
        cur_pwm_list[sid] = safe_pwm

    try:
        uart.uart_send_str(cmd)
        print("[UART] ->", cmd)
        moved = True
    except Exception as e:
        print("[ERR] UART send:", e)
    return (safe_pwm, moved)


def stop_all_servos(uart):
    """急停：给 0~4 号舵机逐个发急停 + 广播 255 急停，确保立刻刹住不乱甩。"""
    try:
        for sid in (0, 1, 2, 3, 4):
            uart.uart_send_str("#%03dPDST!" % sid)
        uart.uart_send_str("#255PDST!")
        print("[UART] -> DST STOP ALL (0..4, 255)")
    except Exception as e:
        print("[ERR] UART stop:", e)


def read_all_real_pwm(uart, ids=(0, 1, 2, 3, 4)):
    """
    向 0~4 号总线舵机逐个查询真实物理位置（#00xPRAD!）。
    返回长度 6 的列表（读不到的轴填 None），例如 [1498, 2164, 1513, 839, 1502, None]。
    """
    real = [None, None, None, None, None, None]
    for sid in ids:
        real[sid] = uart.read_real_pwm(sid)
    return real


def sync_cur_from_real(cur_pwm, real_pwm):
    """用刚读回来的真实位置覆盖软件记账 cur_pwm，防止开环漂移。"""
    for i in range(min(len(cur_pwm), len(real_pwm))):
        if real_pwm[i] is not None:
            cur_pwm[i] = real_pwm[i]


def get_status(pwm_list):
    """把脉宽列表转成 (整数脉宽列表, 角度列表)，方便打包进 JSON 回执。"""
    pwms = [int(p) if p is not None else None for p in pwm_list]
    angles = [pwm_to_deg(p) for p in pwms]
    return pwms, angles


def get_free_heap():
    try:
        return gc.mem_free() if gc is not None else 0
    except Exception:
        return 0


def get_rssi(wlan):
    try:
        return wlan.status("rssi") if wlan is not None else 0
    except Exception:
        return 0


# ==================== 7. 兼容队长 esp_link.py 的轻量 HTTP(:8080) & 广播(:8766) ====================
def create_http_server(port):
    """开启非阻塞 HTTP 监听端口（8080），不卡慢 30Hz UDP 跟拍循环。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.listen(2)
        s.settimeout(0)  # 非阻塞：没请求立刻返回，0 阻塞！
        return s
    except Exception as e:
        print("[WARN] HTTP :%d disabled: %s" % (port, e))
        return None


def poll_http_once(http_sock, wlan, ip, start_ms, stats, uart, cur_pwm, real_pwm):
    """
    在主循环里顺手检查一次有没有来自队长 esp_link.py 的 HTTP 请求：
    - GET /api/ping?seq=N  → 回 pong（让 python esp_link.py ping 100% PASS！）
    - GET /api/status      → 回设备信息 + 当前真实电机角度
    - GET /api/servo       → 回 UDP 9876 收包统计 + 真实电机角度（对齐队长 SERVO_DELTA_UDP9876.md）
    """
    if http_sock is None:
        return
    try:
        conn, _ = http_sock.accept()
    except OSError:
        return

    try:
        conn.settimeout(0.2)
        req = conn.recv(512).decode("utf-8", "ignore")
        first_line = req.split("\r\n", 1)[0]
        parts = first_line.split(" ")
        path = parts[1] if len(parts) >= 2 else "/"
        uptime_ms = time.ticks_diff(time.ticks_ms(), start_ms)

        if path.startswith("/api/ping"):
            seq_val = 0
            idx = path.find("seq=")
            if idx >= 0:
                tail = path[idx + 4:].split("&")[0]
                try:
                    seq_val = int(tail)
                except Exception:
                    seq_val = 0
            body_obj = {
                "ok": True,
                "type": "pong",
                "seq": seq_val,
                "name": DEVICE_NAME,
                "ip": ip,
                "uptime_ms": uptime_ms,
                "rssi": get_rssi(wlan),
                "free_heap": get_free_heap(),
            }
        elif path.startswith("/api/servo"):
            # 顺便实时回读一次 0~4 号真实电机角度，方便随时通过浏览器/curl 核验！
            latest_real = read_all_real_pwm(uart)
            for i in range(len(real_pwm)):
                if latest_real[i] is not None:
                    real_pwm[i] = latest_real[i]
            cmd_p, cmd_a = get_status(cur_pwm)
            real_p, real_a = get_status(real_pwm)
            body_obj = {
                "ok": True,
                "mode": "uart2_bus_servo_active",
                "translation_mode": TRANSLATION_MODE,
                "holding": stats["holding"],
                "last_state": stats["last_state"],
                "rx_packets": stats["rx_packets"],
                "valid_packets": stats["valid_packets"],
                "invalid_packets": stats["invalid_packets"],
                "duplicate_packets": stats["duplicate_packets"],
                "holds": stats["holds"],
                "target_deg": {"pan": cmd_a[YAW_ID], "tilt": cmd_a[PITCH_ID], "cam_comp": cmd_a[CAM_YAW_ID]},
                "cmd_pwm": cmd_p,
                "cmd_deg": cmd_a,
                "real_pwm": real_p,
                "real_deg": real_a,
            }
        else:
            # 默认 /api/status
            cmd_p, cmd_a = get_status(cur_pwm)
            real_p, real_a = get_status(real_pwm)
            body_obj = {
                "ok": True,
                "name": DEVICE_NAME,
                "ip": ip,
                "port": HTTP_PORT,
                "udp_port": UDP_PORT,
                "uptime_ms": uptime_ms,
                "rssi": get_rssi(wlan),
                "free_heap": get_free_heap(),
                "translation_mode": TRANSLATION_MODE,
                "cmd_deg": cmd_a,
                "real_deg": real_a,
            }

        body = json.dumps(body_obj)
        resp = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: application/json\r\n"
            "Connection: close\r\n"
            "Content-Length: %d\r\n\r\n%s" % (len(body), body)
        )
        conn.sendall(resp.encode("utf-8"))
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def send_discover_heartbeat(bcast_sock, wlan, ip, start_ms):
    """每 2 秒往 UDP 8766 广播一次心跳，让队长的 esp_link.py discover 自动找到这台 ESP32。"""
    if bcast_sock is None:
        return
    try:
        hb = {
            "type": "esp_heartbeat",
            "name": DEVICE_NAME,
            "ip": ip,
            "port": HTTP_PORT,
            "udp_port": UDP_PORT,
            "uptime_ms": time.ticks_diff(time.ticks_ms(), start_ms),
            "rssi": get_rssi(wlan),
            "free_heap": get_free_heap(),
        }
        bcast_sock.sendto(json.dumps(hb).encode("utf-8"), ("255.255.255.255", DISCOVER_PORT))
    except Exception:
        pass


# ==================== 8. 核心动作执行：平移跟踪（0+4 联动） ====================
def execute_tracking_step(uart, cur_pwm, yaw_delta, pitch_delta, move_ms,
                          dx_norm=None, dy_norm=None,
                          pose_yaw_deg=None, pose_pitch_deg=None):
    """
    执行一次实时跟拍增量动作（同时被 servo_delta 和 vision_feedback 调用）：
    1. 水平方向（0 号底座 + 4 号末端黑舵机）：
       - TRANSLATION_MODE=True 时：0 号底座转 yaw_delta，4 号同步反向转 -yaw_delta，实现纯横向平移不歪镜头！
       - 若收到视觉 v2 的姿态 Yaw 且开启 ENABLE_POSE_YAW_COMP，则 4 号额外叠加微小正对校正。
    2. 竖直方向（3 号腕部）：
       - 负责画面上下纠偏（可选叠加姿态 Pitch 校正）。
    返回详情字典，直接放进 UDP 回执 JSON 里。
    """
    # --- 1) 0 号底座左右 ---
    new_yaw_pwm = cur_pwm[YAW_ID] + YAW_DIR * yaw_delta * US_PER_DEG
    p_yaw, moved_yaw = move_servo_pwm(uart, YAW_ID, new_yaw_pwm, move_ms, cur_pwm, err_norm=dx_norm)

    # --- 2) 4 号末端黑舵机（平移反向补偿 + 可选视觉 Yaw 姿态纠偏）---
    cam_delta = 0.0
    if TRANSLATION_MODE and moved_yaw:
        # 底座动了多少度，4 号就反向补多少度，锁住镜头始终朝正前方！
        cam_delta += yaw_delta
    if ENABLE_POSE_YAW_COMP and (pose_yaw_deg is not None):
        yaw_err = soft_deadband(float(pose_yaw_deg), DEADBAND_POSE_DEG)
        if yaw_err != 0.0:
            cam_delta += POSE_YAW_DIR * clamp(yaw_err * KP_POSE_YAW, -1.5, 1.5)

    p_cam = cur_pwm[CAM_YAW_ID]
    moved_cam = False
    if abs(cam_delta) > 0.01:
        new_cam_pwm = cur_pwm[CAM_YAW_ID] + CAM_YAW_COMP_DIR * cam_delta * US_PER_DEG
        p_cam, moved_cam = move_servo_pwm(uart, CAM_YAW_ID, new_cam_pwm, move_ms, cur_pwm)

    # --- 3) 3 号腕部上下 ---
    total_pitch_delta = pitch_delta
    if ENABLE_POSE_PITCH_COMP and (pose_pitch_deg is not None):
        pitch_err = soft_deadband(float(pose_pitch_deg), DEADBAND_POSE_DEG)
        if pitch_err != 0.0:
            total_pitch_delta += POSE_PITCH_DIR * clamp(pitch_err * KP_POSE_PITCH, -1.5, 1.5)

    new_pitch_pwm = cur_pwm[PITCH_ID] + PITCH_DIR * total_pitch_delta * US_PER_DEG
    p_pitch, moved_pitch = move_servo_pwm(uart, PITCH_ID, new_pitch_pwm, move_ms, cur_pwm, err_norm=dy_norm)

    return {
        "yaw_pwm": p_yaw,
        "pitch_pwm": p_pitch,
        "cam_pwm": p_cam,
        "yaw_deg": pwm_to_deg(p_yaw),
        "pitch_deg": pwm_to_deg(p_pitch),
        "cam_deg": pwm_to_deg(p_cam),
        "movedyaw": moved_yaw,
        "movedpitch": moved_pitch,
        "movedcam": moved_cam,
    }


# ==================== 9. 主程序循环 ====================
def main():
    start_ms = time.ticks_ms()
    uart = CleanUART(115200)
    cur_pwm = [1500, 1500, 1500, 1500, 1500, 1500]

    # 开机先读一遍 0~4 号舵机的真实物理位置（不强行回中，不会抽搐跳变！）
    real_pwm = read_all_real_pwm(uart)
    sync_cur_from_real(cur_pwm, real_pwm)
    print("[INIT] UART2 Bus Servo ready! Real PWM =", real_pwm)
    print("[INIT] Synced cur_pwm =", cur_pwm)

    wlan, ip = connect_wifi(WIFI_SSID, WIFI_PASS)

    # 1. 打开 UDP 9876（收视觉 / 控制指令）
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.settimeout(0.03)  # 30ms 非阻塞检查，确保看门狗、HTTP、广播都能准时响应
    print("[UDP] Listening on %s:%d ..." % (ip, UDP_PORT))

    # 2. 打开 UDP 8766 广播口（给队长 esp_link.py discover 自动发现用）
    bcast_sock = None
    try:
        bcast_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SO_BROADCAST"):
            bcast_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    except Exception:
        pass

    # 3. 打开非阻塞 HTTP 8080（给队长 esp_link.py ping/status 和 /api/servo 用）
    http_sock = create_http_server(HTTP_PORT)
    if http_sock is not None:
        print("[HTTP] Ready on http://%s:%d/api/servo" % (ip, HTTP_PORT))

    last_valid_ms = time.ticks_ms()   # 上一次收到有效 TRACKING 包的时间（喂看门狗用）
    last_pkt_ms = time.ticks_ms()     # 上一次收到任何包的时间（3 秒后重置 seq 用）
    last_hb_ms = 0                    # 上一次发 UDP 8766 发现广播的时间
    is_stopped = True
    last_seq = -1
    track_frame_cnt = 0

    stats = {
        "rx_packets": 0,
        "valid_packets": 0,
        "invalid_packets": 0,
        "duplicate_packets": 0,
        "holds": 0,
        "holding": True,
        "last_state": "INIT",
    }

    while True:
        now = time.ticks_ms()

        # ---------- A. 每 2 秒发一次 UDP 8766 发现心跳（兼容队长 esp_link.py） ----------
        if time.ticks_diff(now, last_hb_ms) >= 2000:
            send_discover_heartbeat(bcast_sock, wlan, ip, start_ms)
            last_hb_ms = now

        # ---------- B. 顺手处理一次 HTTP 8080 请求（不阻塞跟拍） ----------
        poll_http_once(http_sock, wlan, ip, start_ms, stats, uart, cur_pwm, real_pwm)

        # ---------- C. 看门狗：超过 300ms 没收到有效跟踪指令，立刻刹停 ----------
        if (not is_stopped) and time.ticks_diff(now, last_valid_ms) > WATCHDOG_MS:
            stop_all_servos(uart)
            is_stopped = True
            stats["holding"] = True
            stats["last_state"] = "TIMEOUT_HOLD"
            stats["holds"] += 1
            print("[WATCHDOG] Timeout > %dms -> ALL STOPPED!" % WATCHDOG_MS)

        # ---------- D. 尝试接收一条 UDP 9876 数据包 ----------
        try:
            data, addr = sock.recvfrom(1024)
        except OSError:
            continue

        stats["rx_packets"] += 1
        try:
            msg = json.loads(data.decode("utf-8"))
        except Exception as e:
            stats["invalid_packets"] += 1
            print("[ERR] Bad JSON:", e)
            continue

        # 超过 3 秒没通信时自动重置序号记忆，方便控制端重启脚本后重新从 seq=1 发包
        if time.ticks_diff(now, last_pkt_ms) > SEQ_RESET_MS:
            last_seq = -1
        last_pkt_ms = now

        seq = msg.get("seq", None)
        if isinstance(seq, int):
            if seq <= last_seq:
                stats["duplicate_packets"] += 1
                sock.sendto(
                    json.dumps({"ok": False, "reason": "stale_seq", "seq": seq}).encode("utf-8"),
                    addr,
                )
                continue
            last_seq = seq

        # 同时兼容两种消息标识字段：
        #   - 队长/陈汉理协议用 "msg_type"（如 "servo_delta" / "move_to_viewpoint" / "servo_axis"）
        #   - 周明昊视觉协议用 "type"（"vision_feedback"）
        msg_type = msg.get("msg_type", "") or msg.get("type", "")

        # ====================================================================
        # 分支 1：周明昊视觉直发协议 vision_feedback（UDP v1 / v2）
        # ====================================================================
        if msg_type == "vision_feedback":
            valid = bool(msg.get("valid", False))
            visible = bool(msg.get("visible", valid))
            pose_valid = bool(msg.get("pose_valid", False))
            dx = msg.get("dx", None)
            dy = msg.get("dy", None)

            # 视觉反馈无效、被遮挡、或 dx/dy 为 null → 立刻停止，绝不沿用上一帧误差！
            if (not valid) or (not visible) or (dx is None) or (dy is None):
                stop_all_servos(uart)
                is_stopped = True
                stats["holding"] = True
                stats["last_state"] = "VISION_INVALID_HOLD"
                stats["holds"] += 1
                cmd_p, cmd_a = get_status(cur_pwm)
                reply = {
                    "ok": True,
                    "action": "stopped",
                    "state": "VISION_INVALID_HOLD",
                    "seq": seq,
                    "cmd_pwm": cmd_p,
                    "cmd_deg": cmd_a,
                }
                sock.sendto(json.dumps(reply).encode("utf-8"), addr)
                continue

            stats["valid_packets"] += 1
            dx = float(dx)
            dy = float(dy)

            # 1. 把视觉归一化偏差 dx/dy 经过【软死区 + 比例系数】换算成本帧角度增量（限幅 ±2°）
            dx_eff = soft_deadband(dx, DEADBAND_XY)
            dy_eff = soft_deadband(dy, DEADBAND_XY)
            yaw_delta = clamp(dx_eff * KP_YAW_DEG, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)
            pitch_delta = clamp(dy_eff * KP_PITCH_DEG, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)

            # 2. 如果视觉发的是 v2 且 pose_valid=True，读取拍摄面姿态角
            pose_yaw = msg.get("Yaw", None) if pose_valid else None
            pose_pitch = msg.get("Pitch", None) if pose_valid else None
            pose_roll = msg.get("Roll", None) if pose_valid else None

            # 3. 执行平移跟踪（0 号底座 + 4 号末端反向回正 + 3 号腕部俯仰）
            res = execute_tracking_step(
                uart, cur_pwm, yaw_delta, pitch_delta, move_ms=60,
                dx_norm=dx, dy_norm=dy,
                pose_yaw_deg=pose_yaw, pose_pitch_deg=pose_pitch,
            )

            # 4. 每隔 READ_REAL_EVERY_N 帧回读一次真实电机位置，用于 VLA 数据导出 & 防漂移
            track_frame_cnt += 1
            if READ_REAL_EVERY_N > 0 and (track_frame_cnt % READ_REAL_EVERY_N == 0):
                latest_real = read_all_real_pwm(uart)
                for i in range(len(real_pwm)):
                    if latest_real[i] is not None:
                        real_pwm[i] = latest_real[i]

            last_valid_ms = now
            is_stopped = False
            stats["holding"] = False
            stats["last_state"] = "TRACKING"

            real_p, real_a = get_status(real_pwm)
            moved_any = res["movedyaw"] or res["movedpitch"] or res["movedcam"]
            reply = {
                "ok": True,
                "action": "moved" if moved_any else "hold_deadband",
                "source": "vision_feedback",
                "version": msg.get("version", 1),
                "seq": seq,
                "dx": dx,
                "dy": dy,
                "Roll": pose_roll,
                "Pitch": pose_pitch,
                "Yaw": pose_yaw,
                "yaw_delta_deg": round(yaw_delta, 2),
                "pitch_delta_deg": round(pitch_delta, 2),
                "yaw_pwm": res["yaw_pwm"],
                "pitch_pwm": res["pitch_pwm"],
                "cam_pwm": res["cam_pwm"],
                "yaw_deg": res["yaw_deg"],
                "pitch_deg": res["pitch_deg"],
                "cam_deg": res["cam_deg"],
                "movedyaw": res["movedyaw"],
                "movedpitch": res["movedpitch"],
                "movedcam": res["movedcam"],
                "conf": msg.get("confidence", "unknown"),
                "real_pwm": real_p,
                "real_deg": real_a,
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 2：队长 / 陈汉理冻结协议 servo_delta（兼容直接传角度增量或 dx_norm）
        # ====================================================================
        elif msg_type == "servo_delta":
            state = str(msg.get("state", "STOP")).upper()
            if state != "TRACKING":
                stop_all_servos(uart)
                is_stopped = True
                stats["holding"] = True
                stats["last_state"] = state
                stats["holds"] += 1
                cmd_p, cmd_a = get_status(cur_pwm)
                real_p, real_a = get_status(real_pwm)
                reply = {
                    "ok": True,
                    "action": "stopped",
                    "state": state,
                    "pwm": cmd_p,
                    "angle_deg": cmd_a,
                    "real_pwm": real_p,
                    "real_deg": real_a,
                }
                sock.sendto(json.dumps(reply).encode("utf-8"), addr)
                continue

            stats["valid_packets"] += 1
            dx_norm = msg.get("dx_norm")
            dy_norm = msg.get("dy_norm")
            move_ms = int(msg.get("time_ms", 120))

            # 如果发包方已经算好了 yaw_delta_deg，就用它；如果只发了 dx_norm 没发角度，自动帮忙换算！
            if "yaw_delta_deg" in msg:
                yaw_delta = clamp(float(msg.get("yaw_delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            else:
                yaw_delta = clamp(soft_deadband(dx_norm, DEADBAND_XY) * KP_YAW_DEG, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)

            if "pitch_delta_deg" in msg:
                pitch_delta = clamp(float(msg.get("pitch_delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            else:
                pitch_delta = clamp(soft_deadband(dy_norm, DEADBAND_XY) * KP_PITCH_DEG, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)

            res = execute_tracking_step(
                uart, cur_pwm, yaw_delta, pitch_delta, move_ms=move_ms,
                dx_norm=dx_norm, dy_norm=dy_norm,
            )

            track_frame_cnt += 1
            if READ_REAL_EVERY_N > 0 and (track_frame_cnt % READ_REAL_EVERY_N == 0):
                latest_real = read_all_real_pwm(uart)
                for i in range(len(real_pwm)):
                    if latest_real[i] is not None:
                        real_pwm[i] = latest_real[i]

            last_valid_ms = now
            is_stopped = False
            stats["holding"] = False
            stats["last_state"] = "TRACKING"

            real_p, real_a = get_status(real_pwm)
            moved_any = res["movedyaw"] or res["movedpitch"] or res["movedcam"]
            reply = {
                "ok": True,
                "action": "moved" if moved_any else "hold_deadband",
                "seq": seq,
                "yaw_pwm": res["yaw_pwm"],
                "pitch_pwm": res["pitch_pwm"],
                "cam_pwm": res["cam_pwm"],
                "yaw_deg": res["yaw_deg"],
                "pitch_deg": res["pitch_deg"],
                "cam_deg": res["cam_deg"],
                "conf": msg.get("conf", "unknown"),
                "movedyaw": res["movedyaw"],
                "movedpitch": res["movedpitch"],
                "movedcam": res["movedcam"],
                "real_pwm": real_p,
                "real_deg": real_a,
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 3：单轴点动调试（支持 0~5 号全部轴，不触发 300ms 看门狗打断）
        # ====================================================================
        elif msg_type == "servo_axis":
            state = str(msg.get("state", "TRACKING")).upper()
            if state != "TRACKING":
                stop_all_servos(uart)
                is_stopped = True
                cmd_p, cmd_a = get_status(cur_pwm)
                sock.sendto(json.dumps({"ok": True, "action": "stopped", "pwm": cmd_p, "angle_deg": cmd_a}).encode("utf-8"), addr)
                continue

            axis = int(msg.get("axis", 0))
            if axis < 0 or axis >= len(cur_pwm):
                sock.sendto(json.dumps({"ok": False, "reason": "invalid_axis", "axis": axis}).encode("utf-8"), addr)
                continue

            delta_deg = clamp(float(msg.get("delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            move_ms = int(msg.get("time_ms", 400))
            new_pwm = cur_pwm[axis] + delta_deg * US_PER_DEG
            p_axis, _ = move_servo_pwm(uart, axis, new_pwm, move_ms, cur_pwm)

            is_stopped = True
            cmd_p, cmd_a = get_status(cur_pwm)
            reply = {
                "ok": True,
                "action": "axis_moved",
                "seq": seq,
                "axis": axis,
                "delta_deg": delta_deg,
                "axis_pwm": p_axis,
                "axis_deg": pwm_to_deg(p_axis),
                "pwm": cmd_p,
                "angle_deg": cmd_a,
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 4：大幅三维空间平移（修好 bug 的 4 轴逆运动学 + 4 号自动锁正）
        # 示例：{"msg_type":"move_xyz","x":30,"y":320,"z":180,"alpha_deg":0,"time_ms":800}
        # ====================================================================
        elif msg_type == "move_xyz":
            x_mm = float(msg.get("x", 0.0))
            y_mm = float(msg.get("y", 320.0))
            z_mm = float(msg.get("z", 180.0))
            alpha_deg = float(msg.get("alpha_deg", 0.0))
            move_ms = int(msg.get("time_ms", 800))

            pwms_ik = solve_ik_4axis(x_mm, y_mm, z_mm, alpha_deg)
            if pwms_ik is None:
                sock.sendto(
                    json.dumps({"ok": False, "reason": "ik_unreachable", "x": x_mm, "y": y_mm, "z": z_mm}).encode("utf-8"),
                    addr,
                )
                continue

            for sid in range(5):
                move_servo_pwm(uart, sid, pwms_ik[sid], move_ms, cur_pwm)
            is_stopped = True
            cmd_p, cmd_a = get_status(cur_pwm)
            reply = {
                "ok": True,
                "action": "moved_xyz",
                "x": x_mm,
                "y": y_mm,
                "z": z_mm,
                "pwm": cmd_p,
                "angle_deg": cmd_a,
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 5：固定机位切换（home / front / side）
        # ====================================================================
        elif msg_type == "move_to_viewpoint":
            vp = str(msg.get("viewpoint", "home")).lower()
            move_ms = int(msg.get("time_ms", 1200))
            if vp not in VIEWPOINTS_DEG:
                sock.sendto(
                    json.dumps({"ok": False, "reason": "unknown_viewpoint", "viewpoint": vp}).encode("utf-8"),
                    addr,
                )
                continue
            target_degs = VIEWPOINTS_DEG[vp]
            for i in range(min(len(target_degs), len(cur_pwm))):
                move_servo_pwm(uart, i, deg_to_pwm(target_degs[i]), move_ms, cur_pwm)
            is_stopped = True
            cmd_p, cmd_a = get_status(cur_pwm)
            reply = {"ok": True, "action": "moving_to_viewpoint", "viewpoint": vp, "pwm": cmd_p, "angle_deg": cmd_a}
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 6：读取全部电机真实物理位置（学长 VLA 数据导出 & 标定机位神器！）
        # ====================================================================
        elif msg_type == "read_state":
            latest_real = read_all_real_pwm(uart)
            for i in range(len(real_pwm)):
                if latest_real[i] is not None:
                    real_pwm[i] = latest_real[i]
            # 只有明确传了 "sync": true 时才把真实位置同步覆盖到 cur_pwm
            if msg.get("sync", False):
                sync_cur_from_real(cur_pwm, real_pwm)
            cmd_p, cmd_a = get_status(cur_pwm)
            real_p, real_a = get_status(real_pwm)
            reply = {
                "ok": True,
                "action": "state",
                "ts_esp_ms": now,
                "cmd_pwm": cmd_p,
                "cmd_deg": cmd_a,
                "real_pwm": real_p,
                "real_deg": real_a,
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 7：卸力 / 恢复锁紧（手摆机位 & 手工示教采 VLA 数据用！）
        # ====================================================================
        elif msg_type == "torque":
            enable = bool(msg.get("enable", True))
            cmd_str = "#255PULR!" if enable else "#255PULK!"
            uart.uart_send_str(cmd_str)
            print("[UART] ->", cmd_str)
            is_stopped = True
            sock.sendto(json.dumps({"ok": True, "action": "torque", "enable": enable}).encode("utf-8"), addr)

        # ====================================================================
        # 分支 8：急停
        # ====================================================================
        elif msg_type == "stop":
            stop_all_servos(uart)
            is_stopped = True
            stats["holding"] = True
            stats["last_state"] = "STOP"
            stats["holds"] += 1
            sock.sendto(json.dumps({"ok": True, "action": "stopped"}).encode("utf-8"), addr)

        else:
            stats["invalid_packets"] += 1
            sock.sendto(json.dumps({"ok": False, "reason": "unknown_msg_type", "got": msg_type}).encode("utf-8"), addr)


if __name__ == "__main__":
    main()
