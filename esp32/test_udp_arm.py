#!/usr/bin/env python3
"""
PC-side UDP 9876 debug & test sender for ESP32 4-axis mechanical arm.
Supports:
  - Team tracking protocol (`servo_delta`): left, right, up, down, occluded
  - Direct 4-axis single-joint jogging (`servo_axis`):
      axis0_pos / axis0_neg   (0号轴:底座左右旋转)
      axis1_pos / axis1_neg   (1号轴:大臂前后摆动)
      axis2_pos / axis2_neg   (2号轴:小臂前后摆动)
      axis3_pos / axis3_neg   (3号轴:腕部上下俯仰)
  - Viewpoint presets (`move_to_viewpoint`): home, front, side
  - Emergency stop: stop

See esp32/ARM_DEBUG_GUIDE.md for the full command-to-direction lookup table.
"""

import argparse#负责解析 PowerShell 传进来的 --ip、--cmd 等参数。
import json    #负责把 Python 字典转成 JSON 文本
from pathlib import Path
import socket  #负责网络收发（发 UDP 包）
import time    #用来拿当前时间算包序号 seq

TRACE_PATH = Path(__file__).resolve().parent.parent / "runs" / "arm_trace.jsonl"


def append_trace(source: str, addr, payload: dict, recv_obj, rtt_ms: float, timed_out: bool) -> None:
    """黑匣子记录：把每次收发追加写进 runs/arm_trace.jsonl（每行一条 JSON）。"""
    TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts_ms": int(time.time() * 1000),
        "source": source,
        "target": f"{addr[0]}:{addr[1]}",
        "rtt_ms": round(rtt_ms, 2),
        "timeout": timed_out,
        "send": payload,
        "recv": recv_obj,
    }
    with TRACE_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


AXIS_MAP = {
    "axis0_pos": (0, +1),
    "axis0_neg": (0, -1),
    "axis1_pos": (1, +1),
    "axis1_neg": (1, -1),
    "axis2_pos": (2, +1),
    "axis2_neg": (2, -1),
    "axis3_pos": (3, +1),
    "axis3_neg": (3, -1),
}#键值对

ALL_CMDS = [
    "left", "right", "up", "down",
    "axis0_pos", "axis0_neg",
    "axis1_pos", "axis1_neg",
    "axis2_pos", "axis2_neg",
    "axis3_pos", "axis3_neg",
    "home", "front", "side",
    "occluded", "stop",
]#列出所有允许的 --cmd，敲错名字时 argparse 会直接报错


def send_and_print(sock: socket.socket, addr, payload: dict) -> None:
    data = json.dumps(payload).encode("utf-8")
    t0 = time.perf_counter()
    sock.sendto(data, addr)
    print(f"[SEND] {payload}")
    recv_obj = None
    timed_out = False
    try:
        resp, _ = sock.recvfrom(2048)
        text = resp.decode("utf-8", errors="replace")
        print(f"[RECV] {text}")
        try:
            recv_obj = json.loads(text)
        except Exception:
            recv_obj = text
    except socket.timeout:
        timed_out = True
        print("[RECV] (timeout - no reply)")
    rtt_ms = (time.perf_counter() - t0) * 1000.0
    append_trace("test_udp_arm", addr, payload, recv_obj, rtt_ms, timed_out)


def main() -> int:#结束返回0
    p = argparse.ArgumentParser(description="UDP 9876 4-axis debug sender for ESP32 arm")
    p.add_argument("--ip", required=True, help="ESP32 IP printed in Thonny Shell")
    p.add_argument("--port", type=int, default=9876)
    p.add_argument("--cmd", choices=ALL_CMDS, required=True, help="Command name")
    p.add_argument(
        "--deg",
        type=float,
        default=None,
        help="Step angle in degrees (default: 5 for left/right/up/down, 10 for axis0~3)",
    )
    p.add_argument(
        "--ms",
        type=int,
        default=None,
        help="Move duration in ms (default: 120 for servo_delta, 400 for axis0~3, 1200 for viewpoints)",
    )
    #解析命令行参数
    args = p.parse_args()#真正读取命令行，把值存进args.ip、args.cmd、args.deg里

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(2.0)
    addr = (args.ip, args.port)
    seq = int(time.time() * 100)

    if args.cmd in ("left", "right", "up", "down"):
        deg = 5.0 if args.deg is None else args.deg
        #没传就用5.0
        ms = 120 if args.ms is None else args.ms
        yaw = -deg if args.cmd == "left" else (deg if args.cmd == "right" else 0.0)
        #left对应-deg , right对应deg , 俯仰就置0.0
        pitch = deg if args.cmd == "up" else (-deg if args.cmd == "down" else 0.0)
        payload = {
            "msg_type": "servo_delta",
            "seq": seq,
            "yaw_delta_deg": yaw,
            "pitch_delta_deg": pitch,
            "time_ms": ms,
            "state": "TRACKING",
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
    elif args.cmd == "occluded":
        payload = {
            "msg_type": "servo_delta",
            "seq": seq,
            "yaw_delta_deg": 5.0,
            "pitch_delta_deg": 0.0,
            "state": "OCCLUDED",
        }
    else:
        payload = {"msg_type": "stop", "seq": seq}

    send_and_print(sock, addr, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
