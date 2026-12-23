# -*- coding: utf-8 -*-
"""
ESP32 拍片机械臂 UDP 9876 控制器（MicroPython，可直接放进 Thonny 运行）
=================================================================
适用硬件：众灵科技 3D 打印机械臂（ESP32 版，PRJ25098）
依赖文件：直接复用出厂文件夹里的 factory/z_servo.py 和 factory/global.txt
        （不要擦除出厂固件！只需把这个文件上传到 ESP32 根目录或在 Thonny 里点运行即可）

完全对齐 309 方向二群内协议（陈汉理 / 李蔚民）：
1. 实时跟拍协议（UDP 9876）：
   {"msg_type":"servo_delta","yaw_delta_deg":5.0,"pitch_delta_deg":0.0,"state":"TRACKING"}
   - 收到 state != "TRACKING"（如 OCCLUDED/LOST/STOP）→ 立刻刹停
   - 超过 300ms (0.3s) 没收到新消息 → 看门狗自动刹停（防止失联乱转）
2. 固定机位切换协议（同样走 UDP 9876）：
   {"msg_type":"move_to_viewpoint","viewpoint":"front","time_ms":1200}
   可选机位："home"（直立中位）、"front"（正面拍）、"side"（右侧面拍）
3. 返回回执 JSON（方便队长总控/黄峥核验）：
   {"ok":true,"state":"...","seq":...,"pwm":[...],"angle_deg":[...]}
"""

import json
import network
import socket
import time
import re

from machine import UART
from factory.z_servo import ZL_SERVO
from factory.z_file import ZL_FILE


class CleanUART:
    """纯净 UART2 发送器，避免出厂 ZL_UART 初始化时往总线发 'uart2 init ok!' 导致舵机抽搐。"""

    def __init__(self, baud=115200):
        self.uart2 = UART(2, baud)
        self.uart2.init(baud, bits=8, parity=None, stop=1)

    def uart_send_str(self, s):
        self.uart2.write(s)

# ==================== 【只需要改这里】Wi-Fi 信息 ====================
WIFI_SSID = "WiFi名称"
WIFI_PASS = "WiFi密码"
UDP_PORT = 9876
WATCHDOG_MS = 300  # 超过 0.3 秒没收到新指令就自动刹停

# ==================== 舵机编号与方向对照（坐标转换核心） ====================
# 出厂 z_servo.py 引脚：
#   0号(GPIO32): 底座左右旋转 (yaw)
#   1号(GPIO33): 1号大臂前后
#   2号(GPIO25): 2号小臂前后
#   3号(GPIO26): 3号腕部上下俯仰 (pitch)
#   4号(GPIO27): 爪子左右旋转
#   5号(GPIO14): 爪子开合
YAW_ID = 0
PITCH_ID = 3

# 方向正负号：如果实测“画面右偏却往左转”，把对应数字从 1 改成 -1 即可！
# （出厂 z_kinematics.py 里：0号底座是减号，1/2/3号是加号）
YAW_DIR = -1
PITCH_DIR = 1

# ==================== 安全软限位（PWM 单位 us，范围 500~2500，中位 1500） ====================
# 270度舵机换算：2000 us ≈ 270度 -> 1度 ≈ 7.407 us
US_PER_DEG = 2000.0 / 270.0
MAX_STEP_DEG = 15.0  # 单条指令最大允许变动角度，防止异常大跳变撞机

SERVO_LIMITS = {
    0: (800, 2200),   # 底座左右旋转安全范围
    1: (900, 2100),   # 大臂前后安全范围
    2: (900, 2100),   # 小臂前后安全范围
    3: (900, 2100),   # 腕部俯仰安全范围
    4: (800, 2200),   # 爪子旋转安全范围
    5: (1100, 1900),  # 爪子开合安全范围
}

# ==================== 预设机位角度（实测后按需微调这 6 个数） ====================
# 单位为“相对直立中位(1500us)的角度”，0度就是中位直立
VIEWPOINTS_DEG = {
    "home":  [0, 0, 0, 0, 0, 0],        # 直立复位
    "front": [0, 15, -15, 0, 0, 0],     # 正面机位（示例初值，通电实测后再微调）
    "side":  [-35, 25, -20, 0, 0, 0],   # 右侧面机位（示例初值，通电实测后再微调）
}


def clamp(val, low, high):
    if val < low:
        return low
    if val > high:
        return high
    return val


def deg_to_pwm(deg):
    return int(round(1500 + deg * US_PER_DEG))


def pwm_to_deg(pwm):
    return round((pwm - 1500) / US_PER_DEG, 1)


def load_factory_bias(servo):
    """读取出厂 factory/global.txt 里存好的机械偏差值，保证中位是正的。"""
    try:
        f = ZL_FILE("factory/global.txt")
        idx = 1
        splitter = re.compile("[s=]")
        while True:
            line = f.readline(idx)
            if not line:
                break
            parts = splitter.split(line)
            if len(parts) > 2:
                sid = int(parts[1])
                bias = int(parts[2])
                if 0 <= sid < servo.servo_num:
                    servo.servo_dict["bias"][sid] = bias
            idx += 1
        print("[INIT] Loaded servo bias:", servo.servo_dict["bias"])
    except Exception as e:
        print("[WARN] Skip bias load:", e)


def connect_wifi(ssid, password, timeout_s=20):
    wlan = network.WLAN(network.STA_IF)
    # ESP32 MicroPython v1.18 软重启后必须先 reset 网卡，否则容易报 Wifi Internal Error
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
            raise RuntimeError("WiFi connection timed out! Make sure iPhone hotspot has 'Maximize Compatibility' (2.4GHz) ON.")
        time.sleep(0.3)
    ip = wlan.ifconfig()[0]
    print("[WIFI] Connected! ESP32 IP =", ip)
    return ip


def move_servo_pwm(servo, uart, sid, target_pwm, duration_ms=120, cur_pwm_list=None):
    low, high = SERVO_LIMITS.get(sid, (500, 2500))
    safe_pwm = clamp(int(target_pwm), low, high)
    duration_ms = clamp(int(duration_ms), 20, 9999)
    # 实测本机底座为 UART2 串口总线舵机（#000P1300T0500!），以串口总线指令为主
    cmd = "#%03dP%04dT%04d!" % (sid, safe_pwm, duration_ms)
    if cur_pwm_list is not None and 0 <= sid < len(cur_pwm_list):
        cur_pwm_list[sid] = safe_pwm
    if servo is not None:
        servo.servo_set(sid, safe_pwm, duration_ms)
    try:
        uart.uart_send_str(cmd)
        print("[UART] ->", cmd)
    except Exception as e:
        print("[ERR] UART send:", e)
    return safe_pwm


def stop_all_servos(servo, uart):
    if servo is not None:
        for i in range(servo.servo_num):
            servo.servo_stop(i)
    try:
        # 同时发 4 轴单机急停 + 广播急停，确保串口总线舵机立刻停住
        for sid in (0, 1, 2, 3):
            uart.uart_send_str("#%03dPDST!" % sid)
        uart.uart_send_str("#255PDST!")
        print("[UART] -> DST STOP ALL (0,1,2,3,255)")
    except Exception as e:
        print("[ERR] UART stop:", e)


def get_status(cur_pwm_list):
    pwms = [int(p) for p in cur_pwm_list]
    angles = [pwm_to_deg(p) for p in pwms]
    return pwms, angles


def main():
    # 实测为 UART2 串口总线舵机，不再启动无用的 Timer(0) PWM 定时器，避免干扰/抖动
    # 改用 CleanUART，避免出厂 ZL_UART 启动时向总线发送乱码字符引起上电抽搐
    servo = None
    uart = CleanUART(115200)
    cur_pwm = [1500, 1500, 1500, 1500, 1500, 1500]

    # 开机不再强行全轴回中（#255P1500T1000!），避免每次点运行都猛抖/抽搐；
    # 需要复位直立时，请手动发送 --cmd home
    print("[INIT] UART2 Bus Servo ready (no auto-home twitch)")

    ip = connect_wifi(WIFI_SSID, WIFI_PASS)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.settimeout(0.05)  # 50ms 非阻塞检查，确保看门狗准时触发
    print("[UDP] Listening on %s:%d ..." % (ip, UDP_PORT))

    last_valid_ms = time.ticks_ms()
    is_stopped = True
    last_seq = -1

    while True:
        now = time.ticks_ms()

        # ---------- 看门狗：超过 0.3 秒没收到有效跟踪指令，立刻刹停 ----------
        if (not is_stopped) and time.ticks_diff(now, last_valid_ms) > WATCHDOG_MS:
            stop_all_servos(servo, uart)
            is_stopped = True
            print("[WATCHDOG] Timeout > 300ms -> ALL STOPPED!")

        try:
            data, addr = sock.recvfrom(1024)
        except OSError:
            continue

        try:
            msg = json.loads(data.decode("utf-8"))
        except Exception as e:
            print("[ERR] Bad JSON:", e)
            continue

        msg_type = msg.get("msg_type", "")
        seq = msg.get("seq", None)

        # 防过期/乱序包（如果发送方带了 seq 序号）
        if isinstance(seq, int):
            if seq <= last_seq:
                sock.sendto(
                    json.dumps({"ok": False, "reason": "stale_seq", "seq": seq}).encode("utf-8"),
                    addr,
                )
                continue
            last_seq = seq

        if msg_type == "servo_delta":
            state = str(msg.get("state", "STOP")).upper()
            if state != "TRACKING":
                stop_all_servos(servo, uart)
                is_stopped = True
                pwms, angles = get_status(cur_pwm)
                reply = {"ok": True, "action": "stopped", "state": state, "pwm": pwms, "angle_deg": angles}
                sock.sendto(json.dumps(reply).encode("utf-8"), addr)
                continue

            yaw_delta = clamp(float(msg.get("yaw_delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            pitch_delta = clamp(float(msg.get("pitch_delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            move_ms = int(msg.get("time_ms", 120))

            new_yaw_pwm = cur_pwm[YAW_ID] + YAW_DIR * yaw_delta * US_PER_DEG
            new_pitch_pwm = cur_pwm[PITCH_ID] + PITCH_DIR * pitch_delta * US_PER_DEG

            p_yaw = move_servo_pwm(servo, uart, YAW_ID, new_yaw_pwm, move_ms, cur_pwm)
            p_pitch = move_servo_pwm(servo, uart, PITCH_ID, new_pitch_pwm, move_ms, cur_pwm)

            last_valid_ms = now
            is_stopped = False
            reply = {
                "ok": True,
                "action": "moved",
                "seq": seq,
                "yaw_pwm": p_yaw,
                "pitch_pwm": p_pitch,
                "yaw_deg": pwm_to_deg(p_yaw),
                "pitch_deg": pwm_to_deg(p_pitch),
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        elif msg_type == "servo_axis":
            # 单轴点动调试指令（支持 0~3 号主轴，以及 4~5 号爪子）
            state = str(msg.get("state", "TRACKING")).upper()
            if state != "TRACKING":
                stop_all_servos(servo, uart)
                is_stopped = True
                pwms, angles = get_status(cur_pwm)
                reply = {"ok": True, "action": "stopped", "state": state, "pwm": pwms, "angle_deg": angles}
                sock.sendto(json.dumps(reply).encode("utf-8"), addr)
                continue

            axis = int(msg.get("axis", 0))
            if axis < 0 or axis >= len(cur_pwm):
                sock.sendto(
                    json.dumps({"ok": False, "reason": "invalid_axis", "axis": axis}).encode("utf-8"),
                    addr,
                )
                continue

            delta_deg = clamp(float(msg.get("delta_deg", 0.0)), -MAX_STEP_DEG, MAX_STEP_DEG)
            move_ms = int(msg.get("time_ms", 400))
            new_pwm = cur_pwm[axis] + delta_deg * US_PER_DEG
            p_axis = move_servo_pwm(servo, uart, axis, new_pwm, move_ms, cur_pwm)

            # 手动单轴点动调试不触发 300ms 看门狗打断，避免动作没走完就被中途急停
            is_stopped = True
            pwms, angles = get_status(cur_pwm)
            reply = {
                "ok": True,
                "action": "axis_moved",
                "seq": seq,
                "axis": axis,
                "delta_deg": delta_deg,
                "axis_pwm": p_axis,
                "axis_deg": pwm_to_deg(p_axis),
                "pwm": pwms,
                "angle_deg": angles,
            }
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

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
                move_servo_pwm(servo, uart, i, deg_to_pwm(target_degs[i]), move_ms, cur_pwm)
            # 固定机位动作不需要 300ms 看门狗打断，发完重置为已停止待机态
            is_stopped = True
            pwms, angles = get_status(cur_pwm)
            reply = {"ok": True, "action": "moving_to_viewpoint", "viewpoint": vp, "pwm": pwms, "angle_deg": angles}
            sock.sendto(json.dumps(reply).encode("utf-8"), addr)

        elif msg_type == "stop":
            stop_all_servos(servo, uart)
            is_stopped = True
            sock.sendto(json.dumps({"ok": True, "action": "stopped"}).encode("utf-8"), addr)

        else:
            sock.sendto(json.dumps({"ok": False, "reason": "unknown_msg_type"}).encode("utf-8"), addr)


if __name__ == "__main__":
    main()
