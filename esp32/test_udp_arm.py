#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
电脑 / 手机 Termux 通用 UDP 9876 调试与联调测试工具（仅用 Python 标准库，0 第三方依赖！）
====================================================================================
既可以在 Windows 电脑跑，也可以直接拷到计算手机 Termux 里测试【手机 ↔ ESP32】通信！

支持测试全部 5 类功能：
1. 团队跟拍协议 servo_delta（会触发 0+4 平移联动）：
   left / right / up / down / occluded
2. 模拟周明昊视觉手机直发协议 vision_feedback v2（带 dx/dy/Roll/Pitch/Yaw）：
   vision_right / vision_left / vision_deadband / vision_invalid
3. 0~4 号五轴单轴点动调试（标定各轴真实方向）：
   axis0_pos / axis0_neg  (0 号底座左右)
   axis1_pos / axis1_neg  (1 号大臂前后)
   axis2_pos / axis2_neg  (2 号小臂前后)
   axis3_pos / axis3_neg  (3 号腕部俯仰)
   axis4_pos / axis4_neg  (4 号末端黑舵机——控制镜头朝向)
4. 固定机位、组合拍摄动作与空间平移：
   home / front / side / photo / move_xyz
5. 读取真实电机状态与安全操作（学长 VLA 数据 & 手摆机位）：
   read_state / unlock（卸力，记得托住机械臂！）/ lock（恢复锁紧）/ stop
"""

import argparse
import json
import socket
import time


# 单轴点动映射表：命令名 -> (舵机编号, 方向正负)
AXIS_MAP = {
    "axis0_pos": (0, +1),
    "axis0_neg": (0, -1),
    "axis1_pos": (1, +1),
    "axis1_neg": (1, -1),
    "axis2_pos": (2, +1),
    "axis2_neg": (2, -1),
    "axis3_pos": (3, +1),
    "axis3_neg": (3, -1),
    "axis4_pos": (4, +1),
    "axis4_neg": (4, -1),
}

ALL_CMDS = [
    "left", "right", "up", "down",
    "vision_right", "vision_left", "vision_deadband", "vision_invalid",
    "axis0_pos", "axis0_neg",
    "axis1_pos", "axis1_neg",
    "axis2_pos", "axis2_neg",
    "axis3_pos", "axis3_neg",
    "axis4_pos", "axis4_neg",
    "home", "front", "side", "photo", "move_xyz",
    "read_state", "unlock", "lock",
    "occluded", "stop",
]

# photo 组合动作（需从 front 姿态出发）：先右摆避障 -> 切到 side -> 1/2 轴微调 -> 4 号轴左转 8x15°
PHOTO_STEPS = [
    ("0号底座右转 15°（避障）", {"msg_type": "servo_axis", "axis": 0, "delta_deg": -15.0, "time_ms": 500, "state": "TRACKING"}, 0.55),
    ("0号底座右转 10°（到位 -25°）", {"msg_type": "servo_axis", "axis": 0, "delta_deg": -10.0, "time_ms": 400, "state": "TRACKING"}, 0.45),
    ("切换右侧面机位 side", {"msg_type": "move_to_viewpoint", "viewpoint": "side", "time_ms": 1500}, 1.60),
    ("1号大臂微降 8°", {"msg_type": "servo_axis", "axis": 1, "delta_deg": -8.0, "time_ms": 400, "state": "TRACKING"}, 0.45),
    ("2号小臂下压 15°", {"msg_type": "servo_axis", "axis": 2, "delta_deg": 15.0, "time_ms": 500, "state": "TRACKING"}, 0.55),
] + [
    (f"4号电机左转 15° ({i}/8)", {"msg_type": "servo_axis", "axis": 4, "delta_deg": -15.0, "time_ms": 400, "state": "TRACKING"}, 0.45)
    for i in range(1, 9)
]


def send_and_print(sock, addr, payload):
    """把字典打包成 UTF-8 JSON 字节发出去，并等最多 2 秒打印 ESP32 回执。"""
    data = json.dumps(payload).encode("utf-8")
    sock.sendto(data, addr)
    print("[SEND]", payload)
    try:
        resp, _ = sock.recvfrom(4096)
        print("[RECV]", resp.decode("utf-8", errors="replace"))
    except socket.timeout:
        print("[RECV] (timeout - no reply)")


def run_photo_sequence(sock, addr, seq):
    """从 front 姿态执行组合拍摄动作 photo：绕至长方体右侧面并旋转 4 号轴对准右侧面。"""
    total = len(PHOTO_STEPS)
    for idx, (desc, base_payload, wait_s) in enumerate(PHOTO_STEPS, start=1):
        seq = max(seq + 1, int(time.time() * 100))
        payload = dict(base_payload)
        payload["seq"] = seq
        print(f"\n[STEP {idx}/{total}] {desc}")
        send_and_print(sock, addr, payload)
        if wait_s > 0:
            time.sleep(wait_s)
    print("\n[DONE] photo 动作执行完成。")


def main():
    p = argparse.ArgumentParser(description="UDP 9876 机械臂测试工具（电脑 / 手机 Termux 通用）")
    p.add_argument("--ip", required=True, help="ESP32 的 IP（看 Thonny 打印或 esp_link.py discover）")
    p.add_argument("--port", type=int, default=9876, help="UDP 端口（默认 9876）")
    p.add_argument("--cmd", choices=ALL_CMDS, required=True, help="要测试的命令名")
    p.add_argument("--deg", type=float, default=None, help="角度步长（默认 left/right=5°, axis=10°）")
    p.add_argument("--ms", type=int, default=None, help="运动耗时毫秒（默认 servo_delta=120, axis=400, 机位=1200）")
    p.add_argument("--x", type=float, default=0.0, help="move_xyz 目标 X 坐标（mm，左右）")
    p.add_argument("--y", type=float, default=320.0, help="move_xyz 目标 Y 坐标（mm，前伸，建议 280~380）")
    p.add_argument("--z", type=float, default=180.0, help="move_xyz 目标 Z 坐标（mm，高度）")
    args = p.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(2.0)
    addr = (args.ip, args.port)
    # 去掉之前的 % 100000，避免每 16.7 分钟归零触发 stale_seq
    seq = int(time.time() * 100)
    ts_ms = int(time.time() * 1000)

    if args.cmd in ("left", "right", "up", "down"):
        deg = 5.0 if args.deg is None else args.deg
        ms = 120 if args.ms is None else args.ms
        yaw = -deg if args.cmd == "left" else (deg if args.cmd == "right" else 0.0)
        pitch = deg if args.cmd == "up" else (-deg if args.cmd == "down" else 0.0)
        payload = {
            "msg_type": "servo_delta",
            "seq": seq,
            "ts_ms": ts_ms,
            "yaw_delta_deg": yaw,
            "pitch_delta_deg": pitch,
            "time_ms": ms,
            "state": "TRACKING",
        }
    elif args.cmd == "vision_right":
        # 模拟周明昊视觉手机 v2：商品偏右 15% (dx=+0.15)
        payload = {
            "type": "vision_feedback",
            "version": 2,
            "seq": seq,
            "dx": 0.15,
            "dy": 0.0,
            "Roll": 0.0,
            "Pitch": 0.0,
            "Yaw": 5.0,
            "visible": True,
            "valid": True,
            "pose_valid": True,
            "confidence": 0.93,
            "age_ms": 35,
        }
    elif args.cmd == "vision_left":
        # 模拟周明昊视觉手机 v2：商品偏左 15% (dx=-0.15)
        payload = {
            "type": "vision_feedback",
            "version": 2,
            "seq": seq,
            "dx": -0.15,
            "dy": 0.0,
            "Roll": 0.0,
            "Pitch": 0.0,
            "Yaw": -5.0,
            "visible": True,
            "valid": True,
            "pose_valid": True,
            "confidence": 0.93,
            "age_ms": 35,
        }
    elif args.cmd == "vision_deadband":
        # 模拟目标稳稳停在画面中心 ±5% 死区内：ESP32 应该拦截不动！
        payload = {
            "type": "vision_feedback",
            "version": 2,
            "seq": seq,
            "dx": 0.02,
            "dy": -0.01,
            "Roll": 0.0,
            "Pitch": 0.0,
            "Yaw": 0.5,
            "visible": True,
            "valid": True,
            "pose_valid": True,
            "confidence": 0.95,
            "age_ms": 30,
        }
    elif args.cmd == "vision_invalid":
        # 模拟目标被手遮挡/跟丢：valid=False，ESP32 立刻急停！
        payload = {
            "type": "vision_feedback",
            "version": 2,
            "seq": seq,
            "dx": None,
            "dy": None,
            "Roll": None,
            "Pitch": None,
            "Yaw": None,
            "visible": False,
            "valid": False,
            "pose_valid": False,
            "confidence": 0.0,
            "age_ms": 40,
        }
    elif args.cmd in AXIS_MAP:
        axis, sign = AXIS_MAP[args.cmd]
        deg = 10.0 if args.deg is None else args.deg
        ms = 400 if args.ms is None else args.ms
        payload = {
            "msg_type": "servo_axis",
            "seq": seq,
            "axis": axis,
            "delta_deg": sign * deg,
            "time_ms": ms,
            "state": "TRACKING",
        }
    elif args.cmd in ("front", "side", "home"):
        ms = 1200 if args.ms is None else args.ms
        payload = {
            "msg_type": "move_to_viewpoint",
            "seq": seq,
            "viewpoint": args.cmd,
            "time_ms": ms,
        }
    elif args.cmd == "photo":
        run_photo_sequence(sock, addr, seq)
        return 0
    elif args.cmd == "move_xyz":
        ms = 800 if args.ms is None else args.ms
        payload = {
            "msg_type": "move_xyz",
            "seq": seq,
            "x": args.x,
            "y": args.y,
            "z": args.z,
            "alpha_deg": 0.0,
            "time_ms": ms,
        }
    elif args.cmd == "read_state":
        payload = {"msg_type": "read_state", "seq": seq, "sync": True}
    elif args.cmd == "unlock":
        payload = {"msg_type": "torque", "seq": seq, "enable": False}
    elif args.cmd == "lock":
        payload = {"msg_type": "torque", "seq": seq, "enable": True}
    elif args.cmd == "occluded":
        payload = {
            "msg_type": "servo_delta",
            "seq": seq,
            "ts_ms": ts_ms,
            "yaw_delta_deg": 5.0,
            "pitch_delta_deg": 0.0,
            "state": "OCCLUDED_HOLD",
        }
    else:
        payload = {"msg_type": "stop", "seq": seq}

    send_and_print(sock, addr, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
