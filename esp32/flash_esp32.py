#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯命令行烧录/重启/监控 ESP32 MicroPython 固件（彻底告别 Thonny MemoryError）。

用法示例：
  # 1) 烧录 esp32_udp_arm.py 到 ESP32 /main.py 并软重启查看 IP 与堆内存
  python flash_esp32.py --port COM5

  # 2) 仅软重启 ESP32 并查看启动日志
  python flash_esp32.py --port COM5 --reset-only

  # 3) 仅打开串口监控日志（Ctrl+C 退出）
  python flash_esp32.py --port COM5 --monitor-only

  # 4) 列出当前可用串口
  python flash_esp32.py --list-ports
"""
import argparse
import base64
import sys
import time
from pathlib import Path

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    print(
        "[ERROR] 缺少 pyserial。请使用 Thonny 内置 Python 运行，或执行 pip install pyserial：\n"
        r'  & "C:\Users\liweimin\AppData\Local\Programs\Thonny\python.exe" flash_esp32.py --port COM5',
        file=sys.stderr,
    )
    sys.exit(1)


def enter_raw_repl(ser: serial.Serial) -> None:
    ser.write(b"\r\x03\x03")
    time.sleep(0.25)
    ser.reset_input_buffer()
    ser.write(b"\x01")  # Ctrl-A -> Raw REPL
    deadline = time.time() + 3.0
    buf = b""
    while time.time() < deadline:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            buf += chunk
            if b"raw REPL; CTRL-B to exit" in buf or buf.endswith(b">"):
                return
        time.sleep(0.03)
    raise RuntimeError(f"未能进入 MicroPython Raw REPL（串口响应: {buf!r}）。请确认已关闭 Thonny 且未占用串口。")


def raw_exec(ser: serial.Serial, code: str, timeout: float = 5.0) -> tuple[str, str]:
    ser.reset_input_buffer()
    ser.write(code.encode("utf-8") + b"\x04")
    buf = b""
    deadline = time.time() + timeout
    while time.time() < deadline:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            buf += chunk
            if buf.count(b"\x04") >= 2:
                break
        else:
            time.sleep(0.02)
    if not buf.startswith(b"OK"):
        raise RuntimeError(f"Raw REPL 执行异常: {buf!r}")
    parts = buf[2:].split(b"\x04")
    out = parts[0].decode("utf-8", "replace") if len(parts) > 0 else ""
    err = parts[1].decode("utf-8", "replace") if len(parts) > 1 else ""
    if err.strip():
        raise RuntimeError(f"ESP32 执行报错:\n{err.strip()}")
    return out, err


def flash_file(ser: serial.Serial, src: Path, dest: str, chunk_bytes: int = 384) -> None:
    # 统一转为 LF 换行，进一步减小闪存与编译开销
    raw_text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
    data = raw_text.encode("utf-8")
    total = len(data)
    print(f"[FLASH] 正在写入 {src.name} ({total} bytes) -> ESP32:{dest} ...")
    enter_raw_repl(ser)
    raw_exec(ser, f"import ubinascii, gc\nf = open({dest!r}, 'wb')\ngc.collect()\n")
    sent = 0
    while sent < total:
        chunk = data[sent : sent + chunk_bytes]
        b64 = base64.b64encode(chunk).decode("ascii")
        raw_exec(ser, f"f.write(ubinascii.a2b_base64({b64!r}))\n")
        sent += len(chunk)
        pct = int(sent * 100 / max(1, total))
        print(f"\r[FLASH] 进度 {sent}/{total} bytes ({pct}%)", end="", flush=True)
    raw_exec(ser, "f.close()\nimport os\nprint('SIZE=', os.stat(%r)[6])\n" % dest)
    print("\n[FLASH] 写入完成！退出 Raw REPL 并软重启...")
    ser.write(b"\x02")  # Ctrl-B -> Normal REPL
    time.sleep(0.15)
    ser.write(b"\x04")  # Ctrl-D -> Soft Reboot (运行 /main.py)


def monitor_serial(ser: serial.Serial, seconds: float, stop_on_ready: bool = True) -> None:
    print(f"[MON] 监听串口输出（最长 {seconds:.0f}s，Ctrl+C 可提前退出）...")
    t0 = time.time()
    buf = ""
    try:
        while seconds <= 0 or (time.time() - t0 < seconds):
            n = ser.in_waiting
            if n:
                txt = ser.read(n).decode("utf-8", "replace")
                sys.stdout.write(txt)
                sys.stdout.flush()
                buf += txt
                if stop_on_ready and ("[READY]" in buf or "[HTTP] Ready" in buf):
                    time.sleep(0.5)
                    if ser.in_waiting:
                        sys.stdout.write(ser.read(ser.in_waiting).decode("utf-8", "replace"))
                        sys.stdout.flush()
                    print("\n[OK] ESP32 已联网并就绪！")
                    return
            else:
                time.sleep(0.05)
    except KeyboardInterrupt:
        print("\n[MON] 已手动退出监控。")


def main() -> int:
    ap = argparse.ArgumentParser(description="ESP32 MicroPython 命令行烧录与串口监控工具")
    ap.add_argument("--port", default="COM5", help="串口名，默认 COM5")
    ap.add_argument("--baud", type=int, default=115200, help="波特率，默认 115200")
    ap.add_argument("--file", default=str(Path(__file__).resolve().parent / "esp32_udp_arm.py"), help="本地固件文件路径")
    ap.add_argument("--dest", default="/main.py", help="ESP32 目标路径，默认 /main.py")
    ap.add_argument("--wait", type=float, default=18.0, help="重启后等待联网日志秒数（0=持续监控）")
    ap.add_argument("--reset-only", action="store_true", help="仅软重启不烧录")
    ap.add_argument("--monitor-only", action="store_true", help="仅查看串口输出（持续监控）")
    ap.add_argument("--list-ports", action="store_true", help="列出所有可用串口")
    args = ap.parse_args()

    if args.list_ports:
        ports = list(list_ports.comports())
        if not ports:
            print("未检测到任何串口设备。")
        for p in ports:
            print(f"  {p.device}\t{p.description}")
        return 0

    try:
        ser = serial.Serial(args.port, args.baud, timeout=0.2)
    except Exception as exc:
        print(
            f"[ERROR] 无法打开串口 {args.port}: {exc}\n"
            "  提示：若报「拒绝访问 / PermissionError」，请先关闭 Thonny（或点击 Thonny 红色 Stop 后断开串口），再重试！",
            file=sys.stderr,
        )
        return 2

    try:
        if args.monitor_only:
            monitor_serial(ser, seconds=0, stop_on_ready=False)
        elif args.reset_only:
            ser.write(b"\r\x03\x03")
            time.sleep(0.2)
            ser.write(b"\x04")
            monitor_serial(ser, seconds=args.wait, stop_on_ready=True)
        else:
            src = Path(args.file)
            if not src.is_file():
                print(f"[ERROR] 找不到固件文件: {src}", file=sys.stderr)
                return 3
            flash_file(ser, src, args.dest)
            monitor_serial(ser, seconds=args.wait, stop_on_ready=True)
    finally:
        ser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
