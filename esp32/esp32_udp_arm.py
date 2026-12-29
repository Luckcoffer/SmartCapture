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

    def read_real_pwm(self, sid, timeout_ms=15):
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
WIFI_SSID = "termux-hotspot"
WIFI_PASS = "12345678"

UDP_PORT = 9876          # 接收跟拍/控制指令的 UDP 端口（全队冻结协议：9876）
DISCOVER_PORT = 8766     # 兼容队长 esp_link.py discover 的广播端口
HTTP_PORT = 8080         # 兼容队长 esp_link.py ping / status 和 /api/servo 的 HTTP 端口
DEVICE_NAME = "esp32-arm"

WATCHDOG_MS = 550        # 超过 0.55 秒没收到有效跟踪指令，看门狗自动刹停（丢目标 valid=false 仍立刻 0ms 急停）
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
# False = 多关节协同云台跟拍模式（末端 4 号电机已取下/不抵消，由 0 号底座 + 1/2/3 号协同跟踪）
# True  = 0+4 联动平移模式（仅当 4 号末端电机连接手机镜头并需要反向锁正时开启）
TRANSLATION_MODE = False

# 【多关节上下联动总开关】
# True  = 1 号大臂 + 2 号小臂 + 3 号腕部协同联动跟拍（解决“大臂不动只有末端在动”和 3 号易顶限位问题）
# False = 仅 3 号腕部单轴上下俯仰
MULTI_JOINT_PITCH = True

# 【方向正负号】（只能填 1 或 -1，已通过真机相机画面 phaseCorrelate 实测校准！）
# 真机实测（正方向为 PWM 增大）：
#   - 0 号底座 PWM ↑ -> 画面场景向右移 (+55.5px/10°) -> 即镜头左转，能把画面左侧目标(dx<0)拉回中心！
#   - 1 号大臂 PWM ↑ -> 画面场景向下移 (+29.6px/12°) -> 即大臂上抬，能把画面上方目标(dy<0)拉回中心！
#   - 2 号小臂 PWM ↑ -> 画面场景向上移 (-1.7px/12°)  -> 即小臂下压，能把画面下方目标(dy>0)拉回中心！
#   - 3 号腕部 PWM ↑ -> 画面场景向下移 (+12.1px/10°) -> 即腕部抬头，能把画面上方目标(dy<0)拉回中心！
YAW_DIR = -1             # 0 号底座：dx < 0(目标在左) -> yaw_delta < 0 -> PWM 增大 -> 目标右移回中心
CAM_YAW_COMP_DIR = -1    # 4 号末端补偿（仅 TRANSLATION_MODE=True 时生效）
PITCH_DIR = 1            # 3 号腕部：+pitch_delta 对应抬头(PWM 增大)
SHOULDER_PITCH_DIR = 1   # 1 号大臂：+pitch_delta 对应大臂上抬(PWM 增大)
ELBOW_PITCH_DIR = -1     # 2 号小臂：+pitch_delta 对应小臂上抬(PWM 减小)
VISION_YAW_SIGN = 1      # 视觉 dx -> yaw_delta 符号（已真机实测验证）
VISION_PITCH_SIGN = -1   # 视觉 dy -> pitch_delta 符号（dy > 0 目标偏下 -> 负增量低头/下压）

# 多关节上下协同分配权重（1/2/3/4 号充分协同运动，同时柔控末端保护大手机框！）
PITCH_WEIGHT_SHOULDER = 0.78  # 1 号大臂主力抬升/下压（充分运动）
PITCH_WEIGHT_ELBOW = 0.58     # 2 号小臂大幅协同配合
PITCH_WEIGHT_WRIST = 0.35     # 3 号腕部平稳配合（顶限时自动向 1/2 号接力溢出）
MAX_WRIST_VISION_STEP_DEG = 1.6  # 末端 3 号单步最大角度限制在 ±1.6° 内，稳而不甩

# 4 号末端旋转轻柔协同辅助比例（0/1/2/3/4 五轴均可动，同时小步限幅保护大手机框不猛扭）
CAM_YAW_ASSIST_RATIO = 0.18
MAX_CAM_VISION_STEP_DEG = 1.0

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

# 迟滞死区（施密特触发，既跟手灵敏又消除边界反复抽搐！）：
# - 静止时偏差超过 DEADBAND_ENTER (5.5%) 立刻启动跟拍
# - 跟拍中一直追到 DEADBAND_EXIT (3.2%) 以内才停稳锁定，停稳后再回到 5.5% 门槛
DEADBAND_XY = 0.032
DEADBAND_ENTER = 0.055
DEADBAND_EXIT = 0.032
# 姿态角死区（度）：拍摄面歪斜小于 2.5° 时不瞎动
DEADBAND_POSE_DEG = 2.5

# 【快慢自适应低通滤波 + PD 阻尼控制 + 节流平滑参数】
# - 小偏差(|e|<0.12)用 EMA_ALPHA_SLOW=0.42 强抑抖；中大偏差(|e|>=0.12)自动提速至 EMA_ALPHA_FAST=0.75 及时跟拍！
# - KP/KD: 充分增益 + 微分刹车阻尼，既能大范围快速跟上，靠近中心又自动收住不过冲
# - TRACK_CMD_MIN_MS: 55ms (~18Hz) 及时响应；TRACK_MOVE_MS: 85ms 干脆平滑插值
EMA_ALPHA = 0.42
EMA_ALPHA_FAST = 0.75
KP_YAW_DEG = 18.0
KP_PITCH_DEG = 16.0
KD_YAW_DEG = 3.2
KD_PITCH_DEG = 2.8
KP_POSE_YAW = 0.15       # 视觉 Yaw 偏差每差 10°，4 号舵机这一帧轻轻补 1.5°
KP_POSE_PITCH = 0.12

TRACK_CMD_MIN_MS = 55
TRACK_MOVE_MS = 85

MAX_STEP_DEG = 15.0        # 手动单条指令（test_udp_arm / servo_axis）最大允许变动角度
MAX_VISION_STEP_DEG = 4.2  # 实时视觉跟拍单步最大角度增量（最高 ~75°/s，充分且顺滑！）

# 安全软限位（单位 us；给出充分可用活动行程，若闪存 /arm_limits.json 有工作台标定值则优先使用）
DEFAULT_SERVO_LIMITS = {
    0: (620, 2380),   # 0 号底座充分左右旋转范围（约 ±118°，实测下限可达 603）
    1: (820, 2240),   # 1 号大臂充分前后/上下摆动范围
    2: (780, 2220),   # 2 号小臂充分协同摆动范围（覆盖 side 与大范围跟踪）
    3: (720, 1850),   # 3 号腕部充分俯仰范围（home=888 往下仍有充足低头空间，且防后翻撞臂）
    4: (1100, 1900),  # 4 号末端旋转安全受控范围（可动且保护大手机框不剧烈甩扭）
    5: (1100, 1900),  # 5 号爪子（备用）
}
SERVO_LIMITS = dict(DEFAULT_SERVO_LIMITS)
LIMITS_FILE = "arm_limits.json"


def load_saved_limits():
    """开机尝试从 ESP32 闪存加载工作台下发保存的限位配置（无文件或损坏时沿用默认安全值）。"""
    try:
        with open(LIMITS_FILE, "r") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, pair in data.items():
                sid = int(k)
                if 0 <= sid <= 5 and isinstance(pair, (list, tuple)) and len(pair) == 2:
                    lo = clamp(int(pair[0]), 500, 2500)
                    hi = clamp(int(pair[1]), 500, 2500)
                    if lo < hi:
                        SERVO_LIMITS[sid] = (lo, hi)
            print("[LIMITS] Loaded from %s:" % LIMITS_FILE, SERVO_LIMITS)
    except Exception:
        pass


def save_limits_to_flash():
    """把当前 SERVO_LIMITS 写入 ESP32 闪存，断电重启依然有效。"""
    try:
        payload = {str(k): [int(v[0]), int(v[1])] for k, v in SERVO_LIMITS.items()}
        with open(LIMITS_FILE, "w") as f:
            json.dump(payload, f)
        return True
    except Exception as e:
        print("[LIMITS] Flash save skipped:", e)
        return False

# 30Hz 连续跟踪时，每隔多少帧顺手向舵机回读一次真实物理位置（#00xPRAD!）
# - 设为 10：每秒约读 3 次真实闭环数据，完全不拖慢 30Hz 跟拍速度
# - 设为 1 ：每一帧都读真实位置（适合录高精度 VLA 数据集，单帧约多花 15~25ms）
# - 设为 0 ：跟拍时不主动读，只在开机和收到 read_state / HTTP 查询时读
READ_REAL_EVERY_N = 20

# 预设固定机位角度（相对 1500 中位的实测角度；注意 1 号 +81° 才是后收归零，0° 是前伸！）
VIEWPOINTS_DEG = {
    "home":  [0.0, 81.0, -0.7, -81.0, 0.0, 0.0],        # 实测安全归零位（1号后收直立，不前伸）
    "front": [0.0, 0.0, 9.6, -60.9, 0.0, 0.0],          # 实测正面机位
    "side":  [-25.0, -56.3, -80.7, -81.0, 0.0, 0.0],    # 实测右侧面机位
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


def move_servo_pwm(uart, sid, target_pwm, duration_ms=120, cur_pwm_list=None, err_norm=None, raw_bounds=False):
    """
    安全地让指定编号舵机 (sid) 转到目标脉宽 target_pwm：
    - 如果传入了 err_norm 且落在死区 [-DEADBAND_XY, +DEADBAND_XY] 内 → 不发指令，返回 (原位置, False)
    - 否则先按 SERVO_LIMITS 限幅（仅自动探边 slow probe 时可传 raw_bounds=True 探到出厂安全边界 550~2450）
    """
    moved = False
    low, high = (550, 2450) if raw_bounds else SERVO_LIMITS.get(sid, (500, 2500))
    cur_val = cur_pwm_list[sid] if (cur_pwm_list is not None and 0 <= sid < len(cur_pwm_list)) else 1500

    # 死区拦截：只有确实传了偏差值 (is not None) 并且偏差绝对值小于死区阈值时才拦住
    if (err_norm is not None) and (abs(err_norm) < DEADBAND_XY):
        return (cur_val, False)

    safe_pwm = clamp(int(round(target_pwm)), low, high)
    if (err_norm is not None) and (safe_pwm == cur_val):
        return (cur_val, False)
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
                "servo_limits": {str(k): [v[0], v[1]] for k, v in SERVO_LIMITS.items()},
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
    old_yaw_pwm = cur_pwm[YAW_ID]
    p_yaw = old_yaw_pwm
    moved_yaw = False
    if abs(yaw_delta) > 0.01:
        new_yaw_pwm = old_yaw_pwm + YAW_DIR * yaw_delta * US_PER_DEG
        p_yaw, moved_yaw = move_servo_pwm(uart, YAW_ID, new_yaw_pwm, move_ms, cur_pwm, err_norm=dx_norm)

    # --- 2) 4 号末端黑舵机（平移反向补偿 / 受控轻柔协同辅助 / 姿态 Yaw 纠偏）---
    cam_delta = 0.0
    if TRANSLATION_MODE and moved_yaw:
        # 按 0 号实际移动量补偿（若 0 号顶到软限位没走满，4 号也不会多转扭歪镜头）
        actual_yaw_deg = (p_yaw - old_yaw_pwm) / (YAW_DIR * US_PER_DEG)
        cam_delta += actual_yaw_deg
    elif (not TRANSLATION_MODE) and (CAM_YAW_ASSIST_RATIO > 0.0) and abs(yaw_delta) > 0.35:
        # 温和协同：0 号大幅转或顶限时，4 号小步顺滑辅助（单步 ≤ ±1.0° 保护大手机框）
        assist_gain = CAM_YAW_ASSIST_RATIO if moved_yaw else min(0.45, CAM_YAW_ASSIST_RATIO * 2.0)
        cam_delta += clamp(-yaw_delta * assist_gain, -MAX_CAM_VISION_STEP_DEG, MAX_CAM_VISION_STEP_DEG)
    if ENABLE_POSE_YAW_COMP and (pose_yaw_deg is not None):
        yaw_err = soft_deadband(float(pose_yaw_deg), DEADBAND_POSE_DEG)
        if yaw_err != 0.0:
            cam_delta += POSE_YAW_DIR * clamp(yaw_err * KP_POSE_YAW, -1.5, 1.5)

    p_cam = cur_pwm[CAM_YAW_ID]
    moved_cam = False
    if abs(cam_delta) > 0.01:
        new_cam_pwm = cur_pwm[CAM_YAW_ID] + CAM_YAW_COMP_DIR * cam_delta * US_PER_DEG
        p_cam, moved_cam = move_servo_pwm(uart, CAM_YAW_ID, new_cam_pwm, move_ms, cur_pwm)

    # --- 3) 竖直方向：1 号大臂 + 2 号小臂 + 3 号腕部 多关节充分协同联动 + 顶限接力 ---
    total_pitch_delta = pitch_delta
    pose_pitch_active = False
    if ENABLE_POSE_PITCH_COMP and (pose_pitch_deg is not None):
        pitch_err = soft_deadband(float(pose_pitch_deg), DEADBAND_POSE_DEG)
        if pitch_err != 0.0:
            total_pitch_delta += POSE_PITCH_DIR * clamp(pitch_err * KP_POSE_PITCH, -1.5, 1.5)
            pose_pitch_active = True

    p_pitch = cur_pwm[PITCH_ID]
    p_shoulder = cur_pwm[SHOULDER_ID]
    p_elbow = cur_pwm[ELBOW_ID]
    moved_pitch = False
    moved_shoulder = False
    moved_elbow = False
    if abs(total_pitch_delta) > 0.01:
        pitch_err_guard = None if pose_pitch_active else dy_norm
        if MULTI_JOINT_PITCH:
            # 1 号大臂主力抬升/下压（记录实际走过的角度，顶限时把余量转嫁给 2 号小臂和 3 号腕部）
            old_sh_pwm = cur_pwm[SHOULDER_ID]
            shoulder_delta = clamp(total_pitch_delta * PITCH_WEIGHT_SHOULDER, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)
            actual_sh_deg = 0.0
            if abs(shoulder_delta) > 0.01:
                new_sh_pwm = old_sh_pwm + SHOULDER_PITCH_DIR * shoulder_delta * US_PER_DEG
                p_shoulder, moved_shoulder = move_servo_pwm(
                    uart, SHOULDER_ID, new_sh_pwm, move_ms, cur_pwm, err_norm=pitch_err_guard
                )
                actual_sh_deg = (p_shoulder - old_sh_pwm) / (SHOULDER_PITCH_DIR * US_PER_DEG)
            sh_shortfall = shoulder_delta - actual_sh_deg

            # 2 号小臂协同配合（若 1 号大臂顶限没走满，2 号自动接力补足）
            old_el_pwm = cur_pwm[ELBOW_ID]
            elbow_req = total_pitch_delta * PITCH_WEIGHT_ELBOW + sh_shortfall * 0.70
            elbow_delta = clamp(elbow_req, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)
            actual_el_deg = 0.0
            if abs(elbow_delta) > 0.01:
                new_el_pwm = old_el_pwm + ELBOW_PITCH_DIR * elbow_delta * US_PER_DEG
                p_elbow, moved_elbow = move_servo_pwm(
                    uart, ELBOW_ID, new_el_pwm, move_ms, cur_pwm, err_norm=pitch_err_guard
                )
                actual_el_deg = (p_elbow - old_el_pwm) / (ELBOW_PITCH_DIR * US_PER_DEG)
            el_shortfall = elbow_delta - actual_el_deg

            # 3 号腕部平滑辅助（若 1/2 号都顶限则适度补位，仍严格限制单步 ±1.6° 保护大手机框）
            wrist_req = total_pitch_delta * PITCH_WEIGHT_WRIST + (sh_shortfall + el_shortfall) * 0.35
            wrist_delta = clamp(wrist_req, -MAX_WRIST_VISION_STEP_DEG, MAX_WRIST_VISION_STEP_DEG)
            if abs(wrist_delta) > 0.01:
                new_pitch_pwm = cur_pwm[PITCH_ID] + PITCH_DIR * wrist_delta * US_PER_DEG
                p_pitch, moved_pitch = move_servo_pwm(
                    uart, PITCH_ID, new_pitch_pwm, move_ms, cur_pwm, err_norm=pitch_err_guard
                )
        else:
            new_pitch_pwm = cur_pwm[PITCH_ID] + PITCH_DIR * total_pitch_delta * US_PER_DEG
            p_pitch, moved_pitch = move_servo_pwm(
                uart, PITCH_ID, new_pitch_pwm, move_ms, cur_pwm, err_norm=pitch_err_guard
            )

    return {
        "yaw_pwm": p_yaw,
        "shoulder_pwm": p_shoulder,
        "elbow_pwm": p_elbow,
        "pitch_pwm": p_pitch,
        "cam_pwm": p_cam,
        "yaw_deg": pwm_to_deg(p_yaw),
        "shoulder_deg": pwm_to_deg(p_shoulder),
        "elbow_deg": pwm_to_deg(p_elbow),
        "pitch_deg": pwm_to_deg(p_pitch),
        "cam_deg": pwm_to_deg(p_cam),
        "movedyaw": moved_yaw,
        "movedshoulder": moved_shoulder,
        "movedelbow": moved_elbow,
        "movedpitch": moved_pitch,
        "movedcam": moved_cam,
    }


def resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm, ids=(0, 1, 2, 3, 4)):
    """
    从总线舵机回读真实物理位置并同步 cur_pwm。
    用于解决“先插 USB 启动 ESP32、后开机械臂主电源开关”或“急停/卸力/机位切换后”
    软件记账 cur_pwm 与真实物理角度不一致导致的突跳或突然前伸。
    返回 True 表示核心轴 (0, 1, 2, 3, 4) 中至少读到了有效位置且全部目标轴同步成功。
    """
    latest_real = read_all_real_pwm(uart, ids=ids)
    synced_all = True
    for sid in ids:
        if latest_real[sid] is not None:
            real_pwm[sid] = latest_real[sid]
            cur_pwm[sid] = latest_real[sid]
        else:
            synced_all = False
    return synced_all


# ==================== 9. 主程序循环 ====================
def main():
    start_ms = time.ticks_ms()
    load_saved_limits()
    uart = CleanUART(115200)
    # 兜底初值用实测安全 home 位（[1500, 2100, 1495, 900, 1500, 1500]），绝不用前伸的 1500 全中位！
    cur_pwm = [deg_to_pwm(d) for d in VIEWPOINTS_DEG["home"]]
    real_pwm = [None, None, None, None, None, None]

    # 开机先读一遍 0~4 号舵机的真实物理位置（不强行回中，不会抽搐跳变！）
    # 若此时机械臂主电源开关还没开，need_resync 会保持 True，等通电后收到动作前自动补同步！
    need_resync = not resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm)
    print("[INIT] UART2 Bus Servo ready! Real PWM =", real_pwm)
    print("[INIT] Synced cur_pwm =", cur_pwm, "need_resync =", need_resync)
    print("[INIT] Mode: YAW_DIR=%d TRANSLATION=%s MULTI_JOINT_PITCH=%s" % (YAW_DIR, TRANSLATION_MODE, MULTI_JOINT_PITCH))

    wlan, ip = connect_wifi(WIFI_SSID, WIFI_PASS)

    # 1. 打开 UDP 9876（收视觉 / 控制指令）
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.settimeout(0.03)  # 30ms 非阻塞检查，确保看门狗、HTTP、广播、分阶段回零都能准时响应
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

    last_valid_ms = time.ticks_ms()     # 上一次收到有效 TRACKING 包的时间（喂看门狗用）
    last_track_pkt_ms = time.ticks_ms() # 上一次被接受的跟拍包时间（3 秒后重置跟拍 seq 用）
    last_hb_ms = 0                      # 上一次发 UDP 8766 发现广播的时间
    last_move_ms = 0                    # 上一次下发舵机跟拍动作的时间（节流平滑防震荡）
    is_stopped = True
    last_track_seq = -1
    last_track_session = None
    track_frame_cnt = 0

    # 抗抖动滤波器状态（低通滤波 + 迟滞死区锁定状态 + 上一帧滤波值用于 D 项阻尼）
    flt = {
        "dx": None,
        "dy": None,
        "prev_dx": 0.0,
        "prev_dy": 0.0,
        "yaw_on": False,
        "pitch_on": False,
    }

    def reset_filter():
        flt["dx"] = None
        flt["dy"] = None
        flt["prev_dx"] = 0.0
        flt["prev_dy"] = 0.0
        flt["yaw_on"] = False
        flt["pitch_on"] = False

    # 固定机位/回零动作保护窗：执行 home/front/side/move_xyz 期间锁定跟拍包，防止被视觉流打断或猛甩！
    viewpoint_busy_until_ms = None
    # 分阶段安全回零的第 2 阶段任务：(触发时刻ms, [(sid, target_pwm), ...], duration_ms)
    pending_stage2 = None
    tracking_enabled = True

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

        # ---------- A0. 分阶段安全回零（Stage 2 触发）与保护窗结束同步 ----------
        if (pending_stage2 is not None) and (time.ticks_diff(now, pending_stage2[0]) >= 0):
            _, stage2_moves, stage2_ms = pending_stage2
            pending_stage2 = None
            for sid, target_p in stage2_moves:
                move_servo_pwm(uart, sid, target_p, stage2_ms, cur_pwm)
            print("[HOME] Stage 2 centering sent (%dms)" % stage2_ms)

        if (viewpoint_busy_until_ms is not None) and (time.ticks_diff(now, viewpoint_busy_until_ms) >= 0):
            viewpoint_busy_until_ms = None
            need_resync = not resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm)
            print("[VIEWPOINT] Done & resynced cur_pwm =", cur_pwm, "need_resync =", need_resync)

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
            need_resync = True
            reset_filter()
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

        # 同时兼容两种消息标识字段：
        #   - 队长/陈汉理协议用 "msg_type"（如 "servo_delta" / "move_to_viewpoint" / "servo_axis"）
        #   - 周明昊视觉协议用 "type"（"vision_feedback"）
        msg_type = msg.get("msg_type", "") or msg.get("type", "")
        seq = msg.get("seq", None)

        # 只对高频跟拍流（vision_feedback / servo_delta）做单调 seq 去重；
        # 急停/回零/点动/读状态等控制指令绝不被视觉流的 seq 拦截！
        # 且只有被接受的包才刷新 last_track_pkt_ms，防止重发小 seq 时永久死锁。
        if msg_type in ("vision_feedback", "servo_delta"):
            sess = msg.get("session_id", None)
            if sess is not None and sess != last_track_session:
                last_track_seq = -1
                last_track_session = sess
            if time.ticks_diff(now, last_track_pkt_ms) > SEQ_RESET_MS:
                last_track_seq = -1
            if isinstance(seq, int):
                if seq <= last_track_seq:
                    stats["duplicate_packets"] += 1
                    sock.sendto(
                        json.dumps({"ok": False, "reason": "stale_seq", "seq": seq}).encode("utf-8"),
                        addr,
                    )
                    continue
                last_track_seq = seq
            last_track_pkt_ms = now

        # ====================================================================
        # 分支 1：周明昊视觉直发协议 vision_feedback（UDP v1 / v2）
        # ====================================================================
        if msg_type == "vision_feedback":
            # 回零/固定机位动作进行中，或外部显式暂停跟拍时：绝不打断机械臂当前机位动作！
            if (viewpoint_busy_until_ms is not None) or (not tracking_enabled):
                reply = {
                    "ok": True,
                    "action": "busy_viewpoint" if viewpoint_busy_until_ms is not None else "tracking_paused",
                    "seq": seq,
                }
                sock.sendto(json.dumps(reply).encode("utf-8"), addr)
                continue

            valid = bool(msg.get("valid", False))
            visible = bool(msg.get("visible", valid))
            pose_valid = bool(msg.get("pose_valid", False))
            dx = msg.get("dx", None)
            dy = msg.get("dy", None)

            # 视觉反馈无效、被遮挡、或 dx/dy 为 null → 立刻停止（已停止时不重复刷串口）
            if (not valid) or (not visible) or (dx is None) or (dy is None):
                if not is_stopped:
                    stop_all_servos(uart)
                    is_stopped = True
                    need_resync = True
                    stats["holds"] += 1
                reset_filter()
                stats["holding"] = True
                stats["last_state"] = "VISION_INVALID_HOLD"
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

            # 从静止/急停/后开主电源切回跟拍前，先回读真实物理位置，消除开环跳变
            if need_resync and is_stopped:
                if resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm, ids=(YAW_ID, SHOULDER_ID, ELBOW_ID, PITCH_ID)):
                    need_resync = False

            stats["valid_packets"] += 1
            dx = float(dx)
            dy = float(dy)

            # 1. 快慢自适应指数低通滤波（EMA）：小偏差稳滤抑抖，大偏差提速立刻跟上！
            if flt["dx"] is None:
                flt["dx"] = dx
                flt["dy"] = dy
                flt["prev_dx"] = dx
                flt["prev_dy"] = dy
            else:
                flt["prev_dx"] = flt["dx"]
                flt["prev_dy"] = flt["dy"]
                ax_a = EMA_ALPHA_FAST if abs(dx) >= 0.12 else EMA_ALPHA
                ay_a = EMA_ALPHA_FAST if abs(dy) >= 0.12 else EMA_ALPHA
                flt["dx"] = flt["dx"] + ax_a * (dx - flt["dx"])
                flt["dy"] = flt["dy"] + ay_a * (dy - flt["dy"])

            fdx = flt["dx"]
            fdy = flt["dy"]

            # 2. 迟滞死区（施密特触发）：>7.5% 启动追，追进 <4.5% 立刻锁稳不动，根治边界抽搐
            if flt["yaw_on"]:
                if abs(fdx) < DEADBAND_EXIT:
                    flt["yaw_on"] = False
            elif abs(fdx) > DEADBAND_ENTER:
                flt["yaw_on"] = True

            if flt["pitch_on"]:
                if abs(fdy) < DEADBAND_EXIT:
                    flt["pitch_on"] = False
            elif abs(fdy) > DEADBAND_ENTER:
                flt["pitch_on"] = True

            # 3. 带微分阻尼的 PD 控制（靠近中心时轻踩刹车，消除过冲来回晃）
            dx_eff = soft_deadband(fdx, DEADBAND_EXIT) if flt["yaw_on"] else 0.0
            dy_eff = soft_deadband(fdy, DEADBAND_EXIT) if flt["pitch_on"] else 0.0
            d_dx = fdx - flt["prev_dx"]
            d_dy = fdy - flt["prev_dy"]
            raw_yaw = VISION_YAW_SIGN * (dx_eff * KP_YAW_DEG + d_dx * KD_YAW_DEG) if flt["yaw_on"] else 0.0
            raw_pitch = VISION_PITCH_SIGN * (dy_eff * KP_PITCH_DEG + d_dy * KD_PITCH_DEG) if flt["pitch_on"] else 0.0
            # 防止微分项把控制方向反拉（只做刹车阻尼，不反推）
            if flt["yaw_on"] and (raw_yaw * (VISION_YAW_SIGN * dx_eff) < 0):
                raw_yaw = 0.0
            if flt["pitch_on"] and (raw_pitch * (VISION_PITCH_SIGN * dy_eff) < 0):
                raw_pitch = 0.0
            yaw_delta = clamp(raw_yaw, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)
            pitch_delta = clamp(raw_pitch, -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)

            # 4. 如果视觉发的是 v2 且 pose_valid=True，读取拍摄面姿态角
            pose_yaw = msg.get("Yaw", None) if pose_valid else None
            pose_pitch = msg.get("Pitch", None) if pose_valid else None
            pose_roll = msg.get("Roll", None) if pose_valid else None

            # 5. 下发节流（TRACK_CMD_MIN_MS=90ms）：给机械臂留出平稳插值时间，消除过冲震荡
            throttled = (last_move_ms != 0) and (time.ticks_diff(now, last_move_ms) < TRACK_CMD_MIN_MS)
            if throttled:
                res = {
                    "yaw_pwm": cur_pwm[YAW_ID],
                    "shoulder_pwm": cur_pwm[SHOULDER_ID],
                    "elbow_pwm": cur_pwm[ELBOW_ID],
                    "pitch_pwm": cur_pwm[PITCH_ID],
                    "cam_pwm": cur_pwm[CAM_YAW_ID],
                    "yaw_deg": pwm_to_deg(cur_pwm[YAW_ID]),
                    "shoulder_deg": pwm_to_deg(cur_pwm[SHOULDER_ID]),
                    "elbow_deg": pwm_to_deg(cur_pwm[ELBOW_ID]),
                    "pitch_deg": pwm_to_deg(cur_pwm[PITCH_ID]),
                    "cam_deg": pwm_to_deg(cur_pwm[CAM_YAW_ID]),
                    "movedyaw": False,
                    "movedshoulder": False,
                    "movedelbow": False,
                    "movedpitch": False,
                    "movedcam": False,
                }
            else:
                res = execute_tracking_step(
                    uart, cur_pwm, yaw_delta, pitch_delta, move_ms=TRACK_MOVE_MS,
                    dx_norm=fdx if flt["yaw_on"] else 0.0,
                    dy_norm=fdy if flt["pitch_on"] else 0.0,
                    pose_yaw_deg=pose_yaw, pose_pitch_deg=pose_pitch,
                )
                if res["movedyaw"] or res["movedshoulder"] or res["movedelbow"] or res["movedpitch"] or res["movedcam"]:
                    last_move_ms = now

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
            moved_any = res["movedyaw"] or res["movedshoulder"] or res["movedelbow"] or res["movedpitch"] or res["movedcam"]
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
                "shoulder_pwm": res["shoulder_pwm"],
                "elbow_pwm": res["elbow_pwm"],
                "pitch_pwm": res["pitch_pwm"],
                "cam_pwm": res["cam_pwm"],
                "yaw_deg": res["yaw_deg"],
                "pitch_deg": res["pitch_deg"],
                "cam_deg": res["cam_deg"],
                "movedyaw": res["movedyaw"],
                "movedshoulder": res["movedshoulder"],
                "movedelbow": res["movedelbow"],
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
            if (viewpoint_busy_until_ms is not None) or (not tracking_enabled):
                reply = {
                    "ok": True,
                    "action": "busy_viewpoint" if viewpoint_busy_until_ms is not None else "tracking_paused",
                    "seq": seq,
                }
                sock.sendto(json.dumps(reply).encode("utf-8"), addr)
                continue

            state = str(msg.get("state", "STOP")).upper()
            if state != "TRACKING":
                if not is_stopped:
                    stop_all_servos(uart)
                    is_stopped = True
                    need_resync = True
                    stats["holds"] += 1
                stats["holding"] = True
                stats["last_state"] = state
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

            if need_resync and is_stopped:
                if resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm, ids=(YAW_ID, SHOULDER_ID, ELBOW_ID, PITCH_ID)):
                    need_resync = False

            stats["valid_packets"] += 1
            dx_norm = msg.get("dx_norm")
            dy_norm = msg.get("dy_norm")
            move_ms = int(msg.get("time_ms", 120))

            # 如果发包方已经算好了 yaw_delta_deg，就用它；如果只发了 dx_norm 没发角度，自动帮忙换算！
            if "yaw_delta_deg" in msg:
                yaw_delta = clamp(float(msg.get("yaw_delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            else:
                yaw_delta = clamp(VISION_YAW_SIGN * soft_deadband(dx_norm, DEADBAND_XY) * KP_YAW_DEG,
                                  -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)

            if "pitch_delta_deg" in msg:
                pitch_delta = clamp(float(msg.get("pitch_delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            else:
                pitch_delta = clamp(VISION_PITCH_SIGN * soft_deadband(dy_norm, DEADBAND_XY) * KP_PITCH_DEG,
                                    -MAX_VISION_STEP_DEG, MAX_VISION_STEP_DEG)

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
            moved_any = res["movedyaw"] or res["movedshoulder"] or res["movedelbow"] or res["movedpitch"] or res["movedcam"]
            reply = {
                "ok": True,
                "action": "moved" if moved_any else "hold_deadband",
                "seq": seq,
                "yaw_pwm": res["yaw_pwm"],
                "shoulder_pwm": res["shoulder_pwm"],
                "elbow_pwm": res["elbow_pwm"],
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
                pending_stage2 = None
                viewpoint_busy_until_ms = None
                stop_all_servos(uart)
                is_stopped = True
                need_resync = True
                cmd_p, cmd_a = get_status(cur_pwm)
                sock.sendto(json.dumps({"ok": True, "action": "stopped", "pwm": cmd_p, "angle_deg": cmd_a}).encode("utf-8"), addr)
                continue

            axis = int(msg.get("axis", 0))
            if axis < 0 or axis >= len(cur_pwm):
                sock.sendto(json.dumps({"ok": False, "reason": "invalid_axis", "axis": axis}).encode("utf-8"), addr)
                continue

            if need_resync:
                if resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm):
                    need_resync = False

            raw_bounds = bool(msg.get("raw_bounds", False))
            max_step = 6.0 if raw_bounds else MAX_STEP_DEG
            delta_deg = clamp(float(msg.get("delta_deg", 0.0)), -max_step, max_step)
            move_ms = int(msg.get("time_ms", 400))
            new_pwm = cur_pwm[axis] + delta_deg * US_PER_DEG
            p_axis, moved_axis = move_servo_pwm(uart, axis, new_pwm, move_ms, cur_pwm, raw_bounds=raw_bounds)
            lo_a, hi_a = SERVO_LIMITS.get(axis, (500, 2500))
            hit_limit = (not raw_bounds) and ((new_pwm < lo_a - 0.5) or (new_pwm > hi_a + 0.5))

            pending_stage2 = None
            viewpoint_busy_until_ms = None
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
                "hit_limit": hit_limit,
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
            move_ms = clamp(int(msg.get("time_ms", 800)), 200, 5000)

            pwms_ik = solve_ik_4axis(x_mm, y_mm, z_mm, alpha_deg)
            if pwms_ik is None:
                sock.sendto(
                    json.dumps({"ok": False, "reason": "ik_unreachable", "x": x_mm, "y": y_mm, "z": z_mm}).encode("utf-8"),
                    addr,
                )
                continue

            pending_stage2 = None
            for sid in range(5):
                move_servo_pwm(uart, sid, pwms_ik[sid], move_ms, cur_pwm)
            is_stopped = True
            viewpoint_busy_until_ms = time.ticks_add(now, move_ms + 250)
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
        # 分支 5：固定机位切换（home / front / side；home 支持分阶段安全后收 + 锁定防打断）
        # ====================================================================
        elif msg_type == "move_to_viewpoint":
            vp = str(msg.get("viewpoint", "home")).lower()
            move_ms = clamp(int(msg.get("time_ms", 1200)), 300, 5000)
            if vp not in VIEWPOINTS_DEG:
                sock.sendto(
                    json.dumps({"ok": False, "reason": "unknown_viewpoint", "viewpoint": vp}).encode("utf-8"),
                    addr,
                )
                continue

            # 切换机位前先回读真实角度，准确判断当前是否处于前伸/侧摆状态
            resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm)
            pending_stage2 = None
            target_degs = VIEWPOINTS_DEG[vp]
            target_pwms = [deg_to_pwm(d) for d in target_degs]

            staged = False
            total_ms = move_ms
            if vp == "home":
                cur_d0 = pwm_to_deg(cur_pwm[0]) or 0.0
                cur_d1 = pwm_to_deg(cur_pwm[1]) or 0.0
                cur_d2 = pwm_to_deg(cur_pwm[2]) or 0.0
                # 若当前大臂前倾(<35°)、小臂大角度弯折(<-20°)或底座偏转(|d0|>15°)：
                # 第 1 阶段先抬大臂(1号->+81°)+收腕部(3号->-81°)，绝不让小臂前探或底座横扫撞盒！
                if (cur_d1 < 35.0) or (cur_d2 < -20.0) or (abs(cur_d0) > 15.0):
                    staged = True
                    stage1_ms = max(600, (move_ms * 2) // 3)
                    stage2_ms = max(500, move_ms // 2)
                    total_ms = stage1_ms + stage2_ms
                    # 第 1 阶段：大臂先往后抬起撤离，腕部同步收平
                    move_servo_pwm(uart, 1, target_pwms[1], stage1_ms, cur_pwm)
                    move_servo_pwm(uart, 3, target_pwms[3], stage1_ms, cur_pwm)
                    stage2_moves = [(0, target_pwms[0]), (4, target_pwms[4]), (5, target_pwms[5])]
                    # 小臂若当前比目标高(cur_d2 >= -15°)，往 -0.7° 走是向上收，可同步；
                    # 若当前在 side 姿态(cur_d2 = -80.7°)，放第 2 阶段等大臂抬起后再展开，避免前伸！
                    if cur_d2 >= -15.0:
                        move_servo_pwm(uart, 2, target_pwms[2], stage1_ms, cur_pwm)
                    else:
                        stage2_moves.insert(0, (2, target_pwms[2]))
                    pending_stage2 = (time.ticks_add(now, stage1_ms + 80), stage2_moves, stage2_ms)
                    print("[HOME] Stage 1 retracting arm UP/BACK (%dms), Stage 2 in %dms" % (stage1_ms, stage1_ms + 80))

            if not staged:
                for i in range(min(len(target_pwms), len(cur_pwm))):
                    move_servo_pwm(uart, i, target_pwms[i], move_ms, cur_pwm)

            is_stopped = True
            stats["holding"] = True
            stats["last_state"] = "VIEWPOINT_" + vp.upper()
            # 在机位移动完成 + 300ms 稳定期内，屏蔽高频跟拍包，防止半路被视觉流打断！
            viewpoint_busy_until_ms = time.ticks_add(now, total_ms + 300)
            cmd_p, cmd_a = get_status(cur_pwm)
            reply = {
                "ok": True,
                "action": "moving_to_viewpoint",
                "viewpoint": vp,
                "staged": staged,
                "total_ms": total_ms,
                "pwm": cmd_p,
                "angle_deg": cmd_a,
            }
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
                need_resync = False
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
                "servo_limits": {str(k): [v[0], v[1]] for k, v in SERVO_LIMITS.items()},
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 7：卸力 / 恢复锁紧（手摆机位 & 手工示教采 VLA 数据用！）
        # ====================================================================
        elif msg_type == "torque":
            enable = bool(msg.get("enable", True))
            pending_stage2 = None
            viewpoint_busy_until_ms = None
            cmd_str = "#255PULR!" if enable else "#255PULK!"
            uart.uart_send_str(cmd_str)
            print("[UART] ->", cmd_str)
            is_stopped = True
            need_resync = True
            if enable:
                need_resync = not resync_cur_pwm_from_hardware(uart, cur_pwm, real_pwm)
            sock.sendto(json.dumps({"ok": True, "action": "torque", "enable": enable}).encode("utf-8"), addr)

        # ====================================================================
        # 分支 7.5：显式开启 / 暂停视觉跟拍开关（可选）
        # 示例：{"msg_type":"tracking","enable":false}
        # ====================================================================
        elif msg_type == "tracking":
            tracking_enabled = bool(msg.get("enable", True))
            reset_filter()
            if not tracking_enabled and not is_stopped:
                stop_all_servos(uart)
                is_stopped = True
                need_resync = True
            sock.sendto(json.dumps({"ok": True, "action": "tracking", "enable": tracking_enabled}).encode("utf-8"), addr)

        # ====================================================================
        # 分支 7.6：动态设置 / 查询各轴安全软限位（工作台标定或自动探边后实时同步）
        # 示例：{"msg_type":"set_limits","limits":{"0":[900,2100],"3":[880,1600]}}
        # ====================================================================
        elif msg_type == "set_limits":
            limits_in = msg.get("limits")
            updated = {}
            if isinstance(limits_in, dict):
                for k, pair in limits_in.items():
                    try:
                        sid = int(k)
                        if 0 <= sid <= 5 and isinstance(pair, (list, tuple)) and len(pair) == 2:
                            lo = clamp(int(pair[0]), 500, 2500)
                            hi = clamp(int(pair[1]), 500, 2500)
                            if lo < hi:
                                SERVO_LIMITS[sid] = (lo, hi)
                                updated[str(sid)] = [lo, hi]
                    except Exception:
                        pass
            saved = save_limits_to_flash() if bool(msg.get("persist", True)) else False
            reply = {
                "ok": True,
                "action": "limits_updated",
                "saved_flash": saved,
                "limits": {str(k): [v[0], v[1]] for k, v in SERVO_LIMITS.items()},
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        elif msg_type == "get_limits":
            reply = {
                "ok": True,
                "action": "limits",
                "limits": {str(k): [v[0], v[1]] for k, v in SERVO_LIMITS.items()},
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        # ====================================================================
        # 分支 8：急停（最高优先级：立刻取消回零/机位动作并刹停全部舵机）
        # ====================================================================
        elif msg_type == "stop":
            pending_stage2 = None
            viewpoint_busy_until_ms = None
            stop_all_servos(uart)
            is_stopped = True
            need_resync = True
            reset_filter()
            stats["holding"] = True
            stats["last_state"] = "STOP"
            stats["holds"] += 1
            sock.sendto(json.dumps({"ok": True, "action": "stopped"}).encode("utf-8"), addr)

        else:
            stats["invalid_packets"] += 1
            sock.sendto(json.dumps({"ok": False, "reason": "unknown_msg_type", "got": msg_type}).encode("utf-8"), addr)


if __name__ == "__main__":
    main()
