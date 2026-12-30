#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Termux 计算端命令行：MiniCam 拍摄端（com.recorder.minicam 0.2.0, 端口 8765）。

用法示例（Termux）:
  python minicam.py --host 192.168.1.23 health
  python minicam.py --host 192.168.1.23 record --task t20261218 --segment s001 --duration-ms 10000
  python minicam.py --host 192.168.1.23 status
  python minicam.py --host 192.168.1.23 events --tail 200

所有命令的输出证据落在 --out-dir（默认 ./runs）下的 run 目录里。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

from minicam_lib import (
    DEFAULT_PORT, MiniCamClient, RunLogger, new_request_id,
    observe, record_clip, watch,
)


def _safe_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def make_run_dir(args: argparse.Namespace, kind: str) -> Path:
    path = Path(args.out_dir).expanduser() / ("%s-%s-%s" % (
        kind, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6]))
    path.mkdir(parents=True, exist_ok=True)
    return path


def emit(args: argparse.Namespace, obj: object, title: str = "") -> None:
    if args.json:
        print(json.dumps(obj, ensure_ascii=False, default=str))
        return
    if title:
        print(title)
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def make_client(args: argparse.Namespace, logger: RunLogger = None) -> MiniCamClient:
    client = MiniCamClient(args.host, args.port, timeout=args.timeout,
                           password=getattr(args, "password", None))
    if logger is not None:
        client.on_event = logger.event
    return client


def save_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def parse_precondition(raw: str):
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except Exception as exc:
        raise SystemExit("--precondition 不是合法 JSON: %s" % exc)


# ---------------------------------------------------------------------- 子命令

def cmd_health(args: argparse.Namespace) -> int:
    client = make_client(args)
    r, data = client.health(timeout=args.timeout)
    ok = (r.error is None and r.status == 200 and isinstance(data, dict) and data.get("ok") is True)
    body = r.json() if r.body else None
    emit(args, {"ok": ok, "http_status": r.status, "error": r.error,
                "error_detail": r.error_detail,
                "fail_reason": (body.get("fail_reason") if isinstance(body, dict) else None),
                "elapsed_ms": r.elapsed_ms, "health": data},
         "HEALTH")
    return 0 if ok else 1


def cmd_status(args: argparse.Namespace) -> int:
    client = make_client(args)
    r, data = client.status(timeout=args.timeout)
    ok = r.error is None and r.status == 200 and isinstance(data, dict)
    body = r.json() if r.body else None
    emit(args, {"ok": ok, "http_status": r.status, "error": r.error,
                "error_detail": r.error_detail,
                "fail_reason": (body.get("fail_reason") if isinstance(body, dict) else None),
                "elapsed_ms": r.elapsed_ms, "status": data},
         "STATUS")
    return 0 if ok else 1


def cmd_preview(args: argparse.Namespace) -> int:
    run_dir = make_run_dir(args, "preview")
    logger = RunLogger(run_dir)
    client = make_client(args, logger)
    r, jpeg, meta = client.preview(timeout=args.timeout)
    out_path = Path(args.out).expanduser() if args.out else run_dir / "preview.jpg"
    ok = r.status == 200 and r.error is None and bool(jpeg)
    if ok:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(jpeg)
        meta_path = out_path.with_suffix(out_path.suffix + ".json")
        save_json(meta_path, {"saved_at": out_path.name, **meta,
                              "http_status": r.status, "run_dir": str(run_dir)})
    else:
        meta_path = None
    emit(args, {"ok": ok, "http_status": r.status, "error": r.error,
                "error_detail": r.error_detail, "fail_reason":
                ((r.json() or {}).get("fail_reason") if isinstance(r.json(), dict) else None),
                "saved": str(out_path) if ok else None,
                "meta_saved": str(meta_path) if meta_path else None,
                "frame": meta}, "PREVIEW")
    return 0 if ok else 1


def cmd_events(args: argparse.Namespace) -> int:
    run_dir = make_run_dir(args, "events")
    logger = RunLogger(run_dir)
    client = make_client(args, logger)
    r, text = client.events(tail=args.tail, timeout=args.timeout)
    ok = r.error is None and r.status == 200
    save_to = Path(args.save).expanduser() if args.save else run_dir / "camera-events.jsonl"
    if ok:
        save_to.parent.mkdir(parents=True, exist_ok=True)
        save_to.write_text(text if (not text or text.endswith("\n")) else text + "\n",
                           encoding="utf-8")
    if args.json:
        emit(args, {"ok": ok, "saved": str(save_to) if ok else None,
                    "lines": len(text.splitlines()) if ok else 0,
                    "tail": text[-2000:] if ok else None, "error": r.error,
                    "http_status": r.status})
    else:
        print("EVENTS ok=%s saved=%s" % (ok, save_to if ok else "-"))
        if ok:
            print(text[-4000:])
        else:
            print("error=%s http=%s" % (r.error, r.status))
    return 0 if ok else 1


def cmd_start(args: argparse.Namespace) -> int:
    run_dir = make_run_dir(args, "start")
    logger = RunLogger(run_dir)
    client = make_client(args, logger)
    precondition = parse_precondition(args.precondition)
    rid = new_request_id("start")
    try:
        rid, body, r, data = client.start(args.task, args.segment, max_duration_ms=args.max_ms,
                                          precondition=precondition, request_id=rid,
                                          timeout=args.start_timeout)
    except ValueError as exc:
        emit(args, {"ok": False, "fail_reason": "INVALID_ARG", "detail": str(exc)}, "START")
        return 1
    ok = (r.error is None and r.status == 200 and isinstance(data, dict)
          and data.get("accepted") is True and data.get("state") == "RECORDING")
    if data is not None:
        save_json(run_dir / "receipt-start.json", data)
    save_json(run_dir / "request.json", {"request_id": rid, "body": body,
                                         "http_status": r.status, "error": r.error})
    emit(args, {"ok": ok, "request_id": rid, "http_status": r.status, "error": r.error,
                "error_detail": r.error_detail, "state": (data or {}).get("state") if isinstance(data, dict) else None,
                "fail_reason": (data or {}).get("fail_reason") if isinstance(data, dict) else None,
                "receipt": data, "run_dir": str(run_dir)}, "START")
    return 0 if ok else 1


def cmd_stop(args: argparse.Namespace) -> int:
    run_dir = make_run_dir(args, "stop")
    logger = RunLogger(run_dir)
    client = make_client(args, logger)
    try:
        rid, body, r, data = client.stop(args.task, args.segment, timeout=args.stop_timeout)
    except ValueError as exc:
        emit(args, {"ok": False, "fail_reason": "INVALID_ARG", "detail": str(exc)}, "STOP")
        return 1
    ok = (r.error is None and r.status == 200 and isinstance(data, dict)
          and data.get("state") in ("DONE", "FAILED"))
    if data is not None:
        save_json(run_dir / "receipt-stop.json", data)
    save_json(run_dir / "request.json", {"request_id": rid, "body": body,
                                         "http_status": r.status, "error": r.error})
    emit(args, {"ok": ok, "request_id": rid, "http_status": r.status, "error": r.error,
                "error_detail": r.error_detail,
                "state": (data or {}).get("state") if isinstance(data, dict) else None,
                "fail_reason": (data or {}).get("fail_reason") if isinstance(data, dict) else None,
                "receipt": data, "run_dir": str(run_dir)}, "STOP")
    return 0 if ok else 1


def cmd_fetch(args: argparse.Namespace) -> int:
    run_dir = make_run_dir(args, "fetch")
    logger = RunLogger(run_dir)
    client = make_client(args, logger)
    dest = Path(args.dest).expanduser() if args.dest else run_dir / (args.segment + ".mp4")
    try:
        result = client.fetch_file(args.task, args.segment, dest, use_ffprobe=not args.no_ffprobe,
                                   timeout=args.fetch_timeout)
    except ValueError as exc:
        emit(args, {"ok": False, "fail_reason": "INVALID_ARG", "detail": str(exc)}, "FETCH")
        return 1
    save_json(run_dir / "file.json", result)
    emit(args, {"ok": result.get("ok"), "fail_reason": result.get("fail_reason"),
                "file": result, "run_dir": str(run_dir)}, "FETCH")
    return 0 if result.get("ok") else 1


def cmd_record(args: argparse.Namespace) -> int:
    run_dir = make_run_dir(args, "record")
    logger = RunLogger(run_dir)
    client = make_client(args)
    precondition = parse_precondition(args.precondition)
    summary = record_clip(
        client, args.task, args.segment,
        max_duration_ms=args.duration_ms,
        stop_after_ms=args.stop_after_ms if args.stop_after_ms is not None else args.duration_ms,
        run_dir=run_dir, logger=logger, precondition=precondition,
        use_ffprobe=not args.no_ffprobe, poll_interval=args.poll_interval,
        start_timeout=args.start_timeout, stop_timeout=args.stop_timeout,
        status_timeout=args.timeout, link_lost_polls=args.link_lost_polls,
        reconcile_timeout=args.reconcile_timeout)
    brief = {
        "ok": summary.get("ok"), "state": summary.get("state"),
        "fail_reason": summary.get("fail_reason"), "detail": summary.get("detail"),
        "task_id": summary.get("task_id"), "segment_id": summary.get("segment_id"),
        "start_request_id": summary.get("start_request_id"),
        "stop_request_id": summary.get("stop_request_id"),
        "stop_source": summary.get("stop_source"), "auto_stopped": summary.get("auto_stopped"),
        "file": summary.get("file"), "warnings": summary.get("warnings"),
        "link": summary.get("link"), "run_dir": str(run_dir),
        "summary": summary.get("evidence", {}).get("summary"),
        "clip": (summary.get("file") or {}).get("path"),
        "camera_events": summary.get("evidence", {}).get("camera_events"),
    }
    emit(args, brief, "RECORD")
    return 0 if summary.get("ok") else 1


def cmd_watch(args: argparse.Namespace) -> int:
    run_dir = make_run_dir(args, "watch")
    logger = RunLogger(run_dir)
    client = make_client(args, logger)
    summary = watch(client, run_dir, logger=logger, duration_s=args.duration,
                    interval=args.interval, want_preview=not args.no_preview,
                    status_timeout=args.timeout, link_lost_polls=args.link_lost_polls)
    emit(args, summary, "WATCH")
    return 0 if summary.get("ok") else 1


def cmd_observe(args: argparse.Namespace) -> int:
    """连续取帧：保存 frames/*.jpg + frames.jsonl（不识别、不门控）。"""
    run_dir = make_run_dir(args, "observe")
    logger = RunLogger(run_dir)
    client = make_client(args, logger)

    def progress(rec: dict) -> None:
        print("frame=%(index)s seq=%(seq)s %(width)sx%(height)s rot=%(rotation)s "
              "jpeg=%(jpeg_bytes)sB fetch_ms=%(fetch_ms)s age_ms=%(frame_age_ms)s "
              "saved=%(saved)s" % rec, flush=True)

    summary = observe(
        client, run_dir, logger=logger, duration_s=args.duration,
        poll_interval=args.interval, status_timeout=args.timeout,
        link_lost_polls=args.link_lost_polls, stale_seconds=args.stale_seconds,
        save_frames=not args.no_save,
        progress=None if args.json else progress)
    emit(args, summary, "OBSERVE")
    return 0 if summary.get("ok") else 1


def cmd_live(args: argparse.Namespace) -> int:
    """本地起一个网页实时预览：浏览器看拍摄端连续画面（Ctrl+C 停止）。"""
    from liveview import LiveViewServer, guess_local_ip, open_in_termux_browser

    client = MiniCamClient(args.host, args.port, timeout=args.timeout,
                           password=getattr(args, "password", None))
    server = LiveViewServer(client, bind=args.bind, port=args.http_port,
                            fps_cap=args.fps, status_timeout=args.timeout,
                            link_lost_polls=args.link_lost_polls,
                            stale_seconds=args.stale_seconds)
    server.start()
    urls = ["http://127.0.0.1:%d/" % server.port]
    local_ip = guess_local_ip(args.host, args.port)
    if local_ip and local_ip not in ("127.0.0.1", "0.0.0.0"):
        urls.append("http://%s:%d/" % (local_ip, server.port))
    if args.json:
        print(json.dumps({"ok": True, "urls": urls, "bind": args.bind,
                          "port": server.port, "camera": "%s:%s" % (args.host, args.port)},
                         ensure_ascii=False), flush=True)
    else:
        print("LIVE 实时预览已启动（Ctrl+C 停止）")
        print("计算端手机浏览器打开: %s" % urls[0])
        for url in urls[1:]:
            print("同一局域网其他设备打开: %s" % url)
        print("拍摄端: %s:%s  监听: %s:%s  /stream 最高 %s 帧/秒"
              % (args.host, args.port, args.bind, server.port, args.fps))
        print("接口: / 页面  /frame.jpg 最新帧  /status.json 状态  /stream MJPEG")
    if args.open:
        opened = open_in_termux_browser(urls[0])
        if not opened and not args.json:
            print("（没找到 termux-open-url，请在浏览器手动打开上面的地址）")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nLIVE 已停止", flush=True)
    finally:
        server.stop()
    return 0


# ---------------------------------------------------------------------- argparse

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Termux 计算端 -> MiniCam 拍摄端 双机通信 CLI（stdout 为 UTF-8 文本/JSON）")
    parser.add_argument("--host", default=os.environ.get("MINICAM_HOST"),
                        help="拍摄手机 IPv4/主机名（或环境变量 MINICAM_HOST）")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("MINICAM_PORT", DEFAULT_PORT)))
    parser.add_argument("--out-dir", default=os.environ.get("MINICAM_OUT_DIR", "runs"),
                        help="运行证据根目录（默认 ./runs）")
    parser.add_argument("--timeout", type=float, default=5.0,
                        help="health/status/preview/events 请求超时秒数（默认 5）")
    parser.add_argument("--start-timeout", type=float, default=8.0,
                        help="start 请求超时秒数（拍摄端最多等 4s 起录，默认 8）")
    parser.add_argument("--stop-timeout", type=float, default=20.0,
                        help="stop 请求超时秒数（拍摄端最多等 12s 收尾，默认 20）")
    parser.add_argument("--poll-interval", type=float, default=0.5)
    parser.add_argument("--link-lost-polls", type=int, default=3,
                        help="连续多少次 health/status 失败判定断连（默认 3）")
    parser.add_argument("--reconcile-timeout", type=float, default=15.0,
                        help="超时后用 /v1/status 对账的最长等待秒数")
    parser.add_argument("--no-ffprobe", action="store_true",
                        help="不调用 ffprobe（默认 PATH 有 ffprobe 就用）")
    parser.add_argument("--password", default=os.environ.get("MINICAM_PASSWORD"),
                        help="拍摄端管理员密码（0.7.0+ 需要；或环境变量 MINICAM_PASSWORD；"
                             "旧 0.2.0 可省略）")
    parser.add_argument("--json", action="store_true", help="只打印一行 JSON")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("health", help="GET /v1/health")
    p.set_defaults(func=cmd_health)

    p = sub.add_parser("status", help="GET /v1/status")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("preview", help="GET /v1/preview.jpg 并存帧+帧信息")
    p.add_argument("--out", default=None, help="JPEG 保存路径（默认 run 目录）")
    p.set_defaults(func=cmd_preview)

    p = sub.add_parser("events", help="GET /v1/events")
    p.add_argument("--tail", type=int, default=200)
    p.add_argument("--save", default=None)
    p.set_defaults(func=cmd_events)

    p = sub.add_parser("start", help="POST /v1/record/start（只发开始）")
    p.add_argument("--task", required=True, help="task_id: [A-Za-z0-9_-]{1,40}")
    p.add_argument("--segment", required=True, help="segment_id: [A-Za-z0-9_-]{1,16}")
    p.add_argument("--max-ms", type=int, default=20000, help="max_duration_ms 5000..60000")
    p.add_argument("--precondition", default=None, help="可选 JSON 对象，透传给拍摄端回执")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="POST /v1/record/stop（只发停止）")
    p.add_argument("--task", required=True)
    p.add_argument("--segment", required=True)
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("fetch", help="GET /v1/file 并校验 sha256/MP4/时长")
    p.add_argument("--task", required=True)
    p.add_argument("--segment", required=True)
    p.add_argument("--dest", default=None)
    p.add_argument("--fetch-timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("record", help="完整流程：health -> start -> 等待 -> stop/自停 -> 回执 -> 下载校验")
    p.add_argument("--task", required=True)
    p.add_argument("--segment", required=True)
    p.add_argument("--duration-ms", type=int, default=20000,
                   help="发给拍摄端的 max_duration_ms（5000..60000，默认 20000）")
    p.add_argument("--stop-after-ms", type=int, default=None,
                   help="可选：计算端等待多少毫秒后主动 stop；默认等于 --duration-ms")
    p.add_argument("--precondition", default=None)
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("watch", help="周期 health+status(+preview) 采样，检测断连/预览停滞")
    p.add_argument("--duration", type=float, default=10.0, help="采样总时长秒")
    p.add_argument("--interval", type=float, default=1.0)
    p.add_argument("--no-preview", action="store_true", help="不拉预览帧（只看 health/status）")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("observe", help="连续取帧并保存（frames/*.jpg + frames.jsonl，不做识别/门控）")
    p.add_argument("--duration", type=float, default=10.0,
                   help="取帧时长秒；0=一直运行到 Ctrl+C 或断连")
    p.add_argument("--interval", type=float, default=0.0,
                   help="每轮额外等待秒数（默认 0=尽快拉；相机侧 seq 去重）")
    p.add_argument("--stale-seconds", type=float, default=2.0,
                   help="多久没有新帧记为预览停滞（默认 2 秒）")
    p.add_argument("--no-save", action="store_true",
                   help="只写 frames.jsonl 索引，不保存 JPEG 文件")
    p.set_defaults(func=cmd_observe)

    p = sub.add_parser("live", help="本地网页实时预览：浏览器看拍摄端连续画面（Ctrl+C 停止）")
    p.add_argument("--http-port", type=int, default=8080,
                   help="计算端网页服务端口（默认 8080）")
    p.add_argument("--bind", default="0.0.0.0",
                   help="网页服务监听地址（默认 0.0.0.0；只给本机看可设 127.0.0.1）")
    p.add_argument("--fps", type=float, default=15.0, help="/stream 的帧率上限（默认 15）")
    p.add_argument("--stale-seconds", type=float, default=2.0,
                   help="超过多少秒没新帧算画面停滞（默认 2）")
    p.add_argument("--open", action="store_true",
                   help="尝试用 termux-open-url 在计算端手机打开浏览器")
    p.set_defaults(func=cmd_live)

    return parser


def main(argv=None) -> int:
    _safe_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.host:
        parser.error("必须给 --host <拍摄手机IP> 或设置环境变量 MINICAM_HOST")
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
