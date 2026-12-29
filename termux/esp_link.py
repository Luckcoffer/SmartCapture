#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""计算端 <-> ESP32 心跳/回执通信（仅标准库）。

ESP 固件：../esp/heartbeat（ESP-IDF）。ESP 连上计算端手机开的 2.4GHz 热点后：
  - 每 2 秒 UDP 广播发现包到 8766 端口（esp_link.py discover 监听这个端口）；
  - HTTP 服务默认 8080：GET /api/ping?seq=N 回 {"ok":true,"type":"pong","seq":N,...}
                            GET /api/status 回设备/网络信息

用法（Termux）：
  python esp_link.py discover --duration 10
  export ESP_HOST=192.168.43.123        # ESP 的 IP（discover 或 ESP 串口日志里看）
  python esp_link.py ping --count 5
  python esp_link.py ping --count 0     # 一直 ping 到 Ctrl+C
  python esp_link.py status

全局参数（--esp/--port/--timeout/--out-dir）要写在子命令之前。
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_ESP_PORT = 8080
DEFAULT_UDP_PORT = 8766


def now_ms() -> int:
    return int(time.time() * 1000)


def _safe_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _get(host: str, port: int, path: str, timeout: float) -> Dict[str, Any]:
    t0 = time.monotonic()
    out: Dict[str, Any] = {"status": None, "body": b"", "rtt_ms": 0,
                           "error": None, "error_detail": ""}
    conn = http.client.HTTPConnection(host, int(port), timeout=float(timeout))
    try:
        conn.request("GET", path, headers={"Connection": "close", "Accept": "application/json"})
        resp = conn.getresponse()
        out["status"] = resp.status
        out["body"] = resp.read()
    except (socket.timeout, TimeoutError) as exc:
        out["error"], out["error_detail"] = "TIMEOUT", repr(exc)
    except ConnectionRefusedError as exc:
        out["error"], out["error_detail"] = "CONNECTION_REFUSED", repr(exc)
    except socket.gaierror as exc:
        out["error"], out["error_detail"] = "DNS_ERROR", repr(exc)
    except (BrokenPipeError, ConnectionResetError, http.client.RemoteDisconnected) as exc:
        out["error"], out["error_detail"] = "DISCONNECTED", repr(exc)
    except (OSError, http.client.HTTPException) as exc:
        out["error"], out["error_detail"] = "UNREACHABLE", repr(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    out["rtt_ms"] = int((time.monotonic() - t0) * 1000)
    return out


def _parse_json(body: bytes) -> Optional[Any]:
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        return None


def ping_once(host: str, port: int = DEFAULT_ESP_PORT, seq: int = 1,
              timeout: float = 2.0) -> Dict[str, Any]:
    """发一次心跳（HTTP GET /api/ping?seq=N）并校验回执。"""
    raw = _get(host, port, "/api/ping?seq=%d" % int(seq), timeout)
    out: Dict[str, Any] = {"seq": int(seq), "ok": False, "fail_reason": None,
                           "rtt_ms": raw["rtt_ms"], "http_status": raw["status"],
                           "error": raw["error"], "error_detail": raw["error_detail"],
                           "resp": None}
    if raw["error"] is not None:
        out["fail_reason"] = raw["error"]
        return out
    if raw["status"] != 200:
        data = _parse_json(raw["body"])
        out["resp"] = data
        out["fail_reason"] = (data.get("fail_reason") if isinstance(data, dict) else None) \
            or ("HTTP_%s" % raw["status"])
        return out
    data = _parse_json(raw["body"])
    out["resp"] = data
    if not isinstance(data, dict):
        out["fail_reason"] = "BAD_JSON"
        return out
    if data.get("ok") is not True or data.get("type") != "pong":
        out["fail_reason"] = "NOT_PONG"
        return out
    if data.get("seq") != int(seq):
        out["fail_reason"] = "SEQ_MISMATCH"
        return out
    out["ok"] = True
    return out


def get_status(host: str, port: int = DEFAULT_ESP_PORT, timeout: float = 2.0) -> Dict[str, Any]:
    raw = _get(host, port, "/api/status", timeout)
    out: Dict[str, Any] = {"ok": False, "fail_reason": None, "rtt_ms": raw["rtt_ms"],
                           "http_status": raw["status"], "error": raw["error"],
                           "error_detail": raw["error_detail"], "data": None}
    if raw["error"] is not None:
        out["fail_reason"] = raw["error"]
        return out
    if raw["status"] != 200:
        out["fail_reason"] = "HTTP_%s" % raw["status"]
        out["data"] = _parse_json(raw["body"])
        return out
    data = _parse_json(raw["body"])
    out["data"] = data
    if not isinstance(data, dict) or data.get("ok") is not True:
        out["fail_reason"] = "BAD_STATUS"
        return out
    out["ok"] = True
    return out


def parse_heartbeat(payload: bytes) -> Optional[Dict[str, Any]]:
    """解析 ESP 广播的 UDP 心跳；不是 esp_heartbeat 就返回 None。"""
    data = _parse_json(payload)
    if not isinstance(data, dict) or data.get("type") != "esp_heartbeat":
        return None
    ip = data.get("ip")
    if not isinstance(ip, str) or not ip:
        return None
    try:
        port = int(data.get("port", DEFAULT_ESP_PORT))
    except Exception:
        port = DEFAULT_ESP_PORT
    out = {"type": "esp_heartbeat", "name": str(data.get("name", "")), "ip": ip,
           "port": port, "uptime_ms": data.get("uptime_ms"),
           "rssi": data.get("rssi"), "free_heap": data.get("free_heap")}
    # 保留固件以后新增的任意字段（向后兼容：旧脚本不理解也能忽略）
    for key, value in data.items():
        if key not in out:
            out[key] = value
    return out


def discover(udp_port: int = DEFAULT_UDP_PORT, duration_s: float = 10.0,
             bind: str = "0.0.0.0", print_fn=print):
    """监听 ESP 的 UDP 广播，返回发现的设备列表（按首次出现去重）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind, int(udp_port)))
    sock.settimeout(0.3)
    deadline = time.monotonic() + duration_s if duration_s > 0 else None
    devices: Dict[Any, Dict[str, Any]] = {}
    try:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                break
            try:
                payload, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            hb = parse_heartbeat(payload)
            if hb is None:
                continue
            key = (hb["ip"], hb["port"])
            if key not in devices:
                devices[key] = dict(hb)
                devices[key]["from"] = addr[0]
                devices[key]["last_seen_wall_ms"] = now_ms()
                print_fn("FOUND esp name=%s ip=%s port=%s rssi=%s uptime_ms=%s" % (
                    hb["name"], hb["ip"], hb["port"], hb.get("rssi"), hb.get("uptime_ms")))
            else:
                devices[key]["last_seen_wall_ms"] = now_ms()
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
    return list(devices.values())


# ---------------------------------------------------------------------- CLI

def cmd_discover(args: argparse.Namespace) -> int:
    try:
        devs = discover(args.udp_port, args.duration,
                        print_fn=lambda s: None if args.json else print(s, flush=True))
    except OSError as exc:
        print("DISCOVER failed: %s" % exc)
        return 1
    if args.json:
        print(json.dumps({"ok": bool(devs), "devices": devs}, ensure_ascii=False))
    else:
        print("DISCOVER devices=%d (udp_port=%d, %.1fs)" % (len(devs), args.udp_port, args.duration))
        if devs:
            print(json.dumps(devs, ensure_ascii=False, indent=2))
        else:
            print("没有收到 esp_heartbeat 广播：确认 ESP 已连上计算端热点、固件在运行；"
                  "也可以看 ESP 串口日志里的 Got IP，然后直接 --esp <ip> ping")
    return 0 if devs else 1


def cmd_ping(args: argparse.Namespace) -> int:
    if not args.esp:
        print("需要 --esp <ESP的IP>，或先 export ESP_HOST=<IP>（不知道 IP 就先 discover）")
        return 2
    out_root = Path(args.out_dir).expanduser()
    run_dir = out_root / ("ping-%s-%s" % (time.strftime("%Y%m%d-%H%M%S"),
                                         uuid.uuid4().hex[:6]))
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "ping.jsonl"
    started = now_ms()
    sent = received = 0
    rtts = []
    seq = args.seq_start
    try:
        while args.count == 0 or sent < args.count:
            res = ping_once(args.esp, args.port, seq, args.timeout)
            res["ts_wall_ms"] = now_ms()
            sent += 1
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(res, ensure_ascii=False) + "\n")
            if res["ok"]:
                received += 1
                rtts.append(res["rtt_ms"])
                resp = res.get("resp") or {}
                print("seq=%d ok rtt_ms=%s uptime_ms=%s rssi=%s free_heap=%s" % (
                    seq, res["rtt_ms"], resp.get("uptime_ms"), resp.get("rssi"),
                    resp.get("free_heap")), flush=True)
            else:
                print("seq=%d FAIL fail_reason=%s rtt_ms=%s error=%s" % (
                    seq, res.get("fail_reason"), res.get("rtt_ms"), res.get("error")),
                    flush=True)
            seq += 1
            if args.count == 0 or sent < args.count:
                time.sleep(max(0.0, args.interval))
    except KeyboardInterrupt:
        print("\nping stopped by user", flush=True)

    finished = now_ms()
    lost = sent - received
    summary = {
        "ok": sent > 0 and received == sent,
        "sent": sent, "received": received, "lost": lost,
        "loss_percent": round(lost * 100.0 / sent, 1) if sent else 0.0,
        "rtt_min_ms": min(rtts) if rtts else None,
        "rtt_avg_ms": round(sum(rtts) / len(rtts), 1) if rtts else None,
        "rtt_max_ms": max(rtts) if rtts else None,
        "esp": args.esp, "port": args.port,
        "started_epoch_ms": started, "finished_epoch_ms": finished,
        "evidence": {"dir": str(run_dir), "log": str(log_path),
                     "summary": str(run_dir / "summary.json")},
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("ESP PING SUMMARY ok=%s sent=%d received=%d lost=%d rtt_avg_ms=%s" % (
        summary["ok"], sent, received, lost, summary["rtt_avg_ms"]))
    print("evidence: %s" % (run_dir / "summary.json"))
    return 0 if summary["ok"] else 1


def cmd_status(args: argparse.Namespace) -> int:
    if not args.esp:
        print("需要 --esp <ESP的IP>，或先 export ESP_HOST=<IP>")
        return 2
    res = get_status(args.esp, args.port, args.timeout)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="计算端 Termux <-> ESP32 心跳/回执（串口之外的最小无线链路）")
    parser.add_argument("--esp", default=os.environ.get("ESP_HOST"),
                        help="ESP 的 IP（或环境变量 ESP_HOST）")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("ESP_PORT", DEFAULT_ESP_PORT)),
                        help="ESP HTTP 端口（默认 8080，和固件 CONFIG_ESP_HTTP_PORT 一致）")
    parser.add_argument("--timeout", type=float, default=2.0, help="单次请求超时秒数")
    parser.add_argument("--out-dir", default=os.environ.get("ESP_OUT_DIR", "esp-runs"),
                        help="ping 证据根目录（默认 esp-runs）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("discover", help="监听 UDP 8766 广播，找出 ESP 的 IP")
    p.add_argument("--udp-port", type=int, default=DEFAULT_UDP_PORT)
    p.add_argument("--duration", type=float, default=10.0, help="监听秒数；0=一直监听")
    p.add_argument("--json", action="store_true", help="只输出 JSON")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("ping", help="GET /api/ping?seq=N 心跳 + 回执校验")
    p.add_argument("--count", type=int, default=5, help="次数；0=一直 ping 到 Ctrl+C")
    p.add_argument("--interval", type=float, default=1.0, help="两次 ping 间隔秒")
    p.add_argument("--seq-start", type=int, default=1)
    p.set_defaults(func=cmd_ping)

    p = sub.add_parser("status", help="GET /api/status")
    p.set_defaults(func=cmd_status)
    return parser


def main(argv=None) -> int:
    _safe_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
