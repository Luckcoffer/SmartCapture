#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
机械臂真实电机轨迹采集与导出脚本（供学长洗数据 / VLA 模型训练用）
====================================================================
纯 Python 标准库编写，Windows 电脑 和 计算手机 Termux 都能直接运行！
会把采集到的【时间戳 + 指令动作 + 0~4 号舵机真实物理位置/角度】逐行保存为 .jsonl 文件
（保存在 runs/ 目录下，runs/ 已加入 .gitignore，不会误传垃圾大文件到 GitHub）。

【两种常用模式】
1. 实时监控/示教采集模式（推荐给学长展示真实电机反馈！）：
   python esp32/record_arm_dataset.py --ip 172.20.10.5 --mode monitor --hz 10 --seconds 15
   → 每秒读取 10 次 0~4 号舵机真实角度（#00xPRAD!），导出到 runs/arm_vla_xxxx.jsonl
   → 甚至可以先发 --cmd unlock 卸力，用手扶着机械臂丝滑运镜 15 秒，直接录下人类示教真实轨迹！

2. 30Hz 模拟视觉跟拍 + 自动录数据模式（验证平移跟踪 + 死区 + 遮挡急停 + 看门狗）：
   python esp32/record_arm_dataset.py --ip 172.20.10.5 --mode sim30
   → 连续 2 秒以 30Hz 发送模拟视觉包：
      前 0.8 秒向右平移跟拍 → 中间 0.5 秒模拟手遮挡急停 → 后 0.7 秒恢复跟拍 → 结束触发 0.3s 看门狗
   → 全程自动把每帧指令与回读到的电机真实数据写入 .jsonl！
"""

import argparse
import json
import os
import socket
import time


def make_output_path(out_arg, mode):
    if out_arg:
        parent = os.path.dirname(out_arg)
        if parent:
            os.makedirs(parent, exist_ok=True)
        return out_arg
    os.makedirs("runs", exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return os.path.join("runs", "arm_vla_%s_%s.jsonl" % (mode, stamp))


def record_monitor(ip, port, hz, seconds, out_path):
    """以固定频率持续读取 0~4 号舵机真实物理角度并保存为 JSONL。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.5)
    addr = (ip, port)
    interval = 1.0 / max(1.0, hz)
    seq = int(time.time() * 100)
    t_end = time.time() + seconds
    saved = 0

    print("[REC] 开始采集真实电机状态 -> %s (%.1f Hz, %.1f 秒, Ctrl+C 可提前停止)" % (out_path, hz, seconds))
    with open(out_path, "a", encoding="utf-8") as fh:
        try:
            while time.time() < t_end:
                t0 = time.time()
                req = {"msg_type": "read_state", "seq": seq}
                seq += 1
                sock.sendto(json.dumps(req).encode("utf-8"), addr)
                try:
                    raw, _ = sock.recvfrom(4096)
                    resp = json.loads(raw.decode("utf-8", errors="replace"))
                    row = {
                        "ts_wall_ms": int(time.time() * 1000),
                        "mode": "monitor_real_state",
                        "seq": req["seq"],
                        "real_pwm": resp.get("real_pwm"),
                        "real_deg": resp.get("real_deg"),
                        "cmd_pwm": resp.get("cmd_pwm"),
                        "cmd_deg": resp.get("cmd_deg"),
                    }
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    fh.flush()
                    saved += 1
                    print("[#%03d] real_deg=%s  real_pwm=%s" % (saved, row["real_deg"], row["real_pwm"]))
                except socket.timeout:
                    print("[WARN] 本帧超时未收到回执")

                cost = time.time() - t0
                if cost < interval:
                    time.sleep(interval - cost)
        except KeyboardInterrupt:
            print("\n[REC] 手动提前结束采集")

    print("[DONE] 共保存 %d 条真实电机状态数据 -> %s" % (saved, out_path))


def record_sim30(ip, port, out_path):
    """模拟周明昊视觉手机 30Hz 发送 vision_feedback v2，同时把全过程记录成 JSONL。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.05)
    addr = (ip, port)
    seq = int(time.time() * 100)
    saved = 0

    print("[SIM30] 开始 30Hz 模拟视觉流 -> %s (共 60 帧 ≈ 2 秒)" % out_path)
    with open(out_path, "a", encoding="utf-8") as fh:
        for i in range(60):
            t0 = time.time()
            # 模拟 3 幕戏：
            #   0~24 帧：目标偏右 12%（正常横向平移跟拍）
            #  25~39 帧：模拟手挡住镜头（valid=False，立刻急停！）
            #  40~59 帧：手拿开，目标偏左 12%（往回平移跟拍）
            if 25 <= i < 40:
                msg = {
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
                    "age_ms": 35,
                }
            else:
                dx = 0.12 if i < 25 else -0.12
                msg = {
                    "type": "vision_feedback",
                    "version": 2,
                    "seq": seq,
                    "dx": dx,
                    "dy": 0.0,
                    "Roll": 0.0,
                    "Pitch": 0.0,
                    "Yaw": 0.0,
                    "visible": True,
                    "valid": True,
                    "pose_valid": True,
                    "confidence": 0.93,
                    "age_ms": 30,
                }
            seq += 1
            sock.sendto(json.dumps(msg).encode("utf-8"), addr)

            resp = None
            try:
                raw, _ = sock.recvfrom(4096)
                resp = json.loads(raw.decode("utf-8", errors="replace"))
            except socket.timeout:
                pass

            row = {
                "ts_wall_ms": int(time.time() * 1000),
                "mode": "sim30_vision_v2",
                "frame": i,
                "send": msg,
                "recv": resp,
            }
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            saved += 1

            if i in (0, 10, 25, 40, 59):
                print("[i=%02d] action=%s yaw_deg=%s cam_deg=%s real_deg=%s" % (
                    i,
                    resp.get("action") if resp else "TIMEOUT",
                    resp.get("yaw_deg") if resp else None,
                    resp.get("cam_deg") if resp else None,
                    resp.get("real_deg") if resp else None,
                ))

            cost = time.time() - t0
            if cost < 0.033:
                time.sleep(0.033 - cost)

    print("[DONE] 30Hz 模拟完成！共记录 %d 条 -> %s（等 0.3s 后 ESP32 看门狗会自动刹停）" % (saved, out_path))


def main():
    p = argparse.ArgumentParser(description="ESP32 机械臂真实电机状态采集器（导出 JSONL 给 VLA）")
    p.add_argument("--ip", required=True, help="ESP32 当前 IP")
    p.add_argument("--port", type=int, default=9876)
    p.add_argument("--mode", choices=["monitor", "sim30"], default="monitor",
                   help="monitor=定时采真实角度；sim30=跑30Hz模拟视觉流并录数据")
    p.add_argument("--hz", type=float, default=10.0, help="monitor 模式采样频率（默认 10Hz）")
    p.add_argument("--seconds", type=float, default=15.0, help="monitor 模式采样时长（默认 15秒）")
    p.add_argument("--out", default="", help="输出 JSONL 文件路径（默认自动存到 runs/）")
    args = p.parse_args()

    out_path = make_output_path(args.out, args.mode)
    if args.mode == "monitor":
        record_monitor(args.ip, args.port, args.hz, args.seconds, out_path)
    else:
        record_sim30(args.ip, args.port, out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
