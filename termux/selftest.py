#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线自测：用本地 MockMiniCam 覆盖正常/拒绝/超时/断连/文件校验等协议用例。

运行:
  python selftest.py
不需要手机；Mock 的“原片”是假 MP4，只验通信与校验逻辑。
"""

from __future__ import annotations

import http.client
import json
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.parse
from pathlib import Path

import esp_link
from liveview import LiveViewServer
from minicam_lib import (
    FrameFeed, MiniCamClient, RunLogger, iter_frames, new_request_id, observe,
    record_clip, watch,
)
from mock_minicam import MockMiniCam


def _client(mock: MockMiniCam, logger: RunLogger = None, timeout: float = 2.0) -> MiniCamClient:
    return MiniCamClient(mock.host, mock.port, timeout=timeout,
                         on_event=logger.event if logger else None)


def _record(tmp: str, mock: MockMiniCam, **overrides):
    logger = RunLogger(tmp)
    client = _client(mock, logger)
    # Mock 的 mp4 是假的（ftyp + mdat），必须关掉 ffprobe 真解码校验，
    # 否则装了 ffmpeg 的手机上 selftest 会把“假文件解不出来”判成失败。
    params = dict(max_duration_ms=5000, stop_after_ms=150, run_dir=tmp, logger=logger,
                  poll_interval=0.05, start_timeout=3.0, stop_timeout=3.0,
                  status_timeout=1.0, link_lost_polls=2, reconcile_timeout=2.0,
                  recover_timeout=0.5, use_ffprobe=False)
    params.update(overrides)
    return record_clip(client, "task-a", "seg-01", **params)


def _fail_brief(s):
    return {k: s.get(k) for k in ("ok", "state", "fail_reason", "detail", "stop_source", "warnings")}


# ---------------------------------------------------------------------- 用例

def test_health_status_preview_events(tmp: str) -> None:
    with MockMiniCam() as m:
        c = _client(m)
        r, h = c.health()
        assert r.status == 200 and h["ok"] is True, (r.status, r.error)
        assert h["app"]["interface_version"] == "1.0"
        assert h["camera"]["bound"] is True and h["permission"]["camera"] is True
        r, s = c.status()
        assert r.status == 200 and s["state"] == "IDLE"
        r, jpeg, meta = c.preview()
        assert r.status == 200 and jpeg[:2] == b"\xff\xd8" and jpeg[-2:] == b"\xff\xd9"
        assert meta["width"] == 640 and meta["height"] == 360
        assert isinstance(meta["seq"], int) and meta["rotation"] == 0
        r, text = c.events(tail=10)
        assert r.status == 200 and "HTTP_RECV" in text


def test_record_normal(tmp: str) -> None:
    with MockMiniCam() as m:
        s = _record(tmp, m)
        assert s["ok"] is True and s["state"] == "DONE", _fail_brief(s)
        assert s["stop_source"] == "stop_api", s["stop_source"]
        assert s["started"] is True
        assert s["start_request_id"] and s["stop_request_id"]
        assert s["stop_receipt"]["request_id"] == s["stop_request_id"]
        clip = Path(tmp) / "seg-01.mp4"
        assert clip.exists() and clip.read_bytes()[4:8] == b"ftyp"
        f = s["file"]
        assert f["ok"] and f["sha256_ok"] and f["expect_sha256_ok"], f
        assert (Path(tmp) / "summary.json").exists()
        assert (Path(tmp) / "camera-events.jsonl").exists()
        receipts = [json.loads(x) for x in (Path(tmp) / "receipts.jsonl").read_text(encoding="utf-8").splitlines()
                    if x.strip()]
        types = [(rec.get("body") or {}).get("receipt_type") for rec in receipts
                 if isinstance(rec.get("body"), dict)]
        assert "start" in types and "stop" in types, types
        msgs = [json.loads(x) for x in (Path(tmp) / "messages.jsonl").read_text(encoding="utf-8").splitlines()]
        assert any(x.get("kind") == "request" and x.get("path") == "/v1/record/start" for x in msgs)
        assert any(x.get("kind") == "response" and x.get("path") == "/v1/record/stop" for x in msgs)
        events, _ = _client(m).events(tail=2000)
        assert events.status == 200


def test_idempotency_and_state_reject(tmp: str) -> None:
    with MockMiniCam() as m:
        c = _client(m)
        rid = new_request_id("start")
        _, _, r, d1 = c.start("task-a", "seg-01", request_id=rid, timeout=2)
        assert r.status == 200 and d1["accepted"] is True and d1["state"] == "RECORDING"
        _, _, r2, d2 = c.start("task-a", "seg-01", request_id=rid, timeout=2)
        assert r2.status == 200 and d2["state"] == "RECORDING" and d2["request_id"] == rid
        _, _, r3, d3 = c.start("task-a", "seg-02", request_id=new_request_id("start"), timeout=2)
        assert r3.status == 409 and d3["fail_reason"] == "ALREADY_RECORDING", (r3.status, d3)
        srid = new_request_id("stop")
        _, _, r4, d4 = c.stop("task-a", "seg-01", request_id=srid, timeout=2)
        assert r4.status == 200 and d4["state"] == "DONE"
        _, _, r5, d5 = c.stop("task-a", "seg-01", request_id=srid, timeout=2)
        assert r5.status == 200 and d5["state"] == "DONE" and d5["request_id"] == srid
        _, _, r6, d6 = c.stop("task-a", "seg-01", request_id=new_request_id("stop"), timeout=2)
        assert r6.status == 409 and d6["fail_reason"] == "NOT_RECORDING", (r6.status, d6)


def test_invalid_args(tmp: str) -> None:
    c = MiniCamClient("127.0.0.1", 9, timeout=0.2)
    for args in (("task-a", "bad seg"), ("task a", "seg-01")):
        try:
            c.start(args[0], args[1], request_id="req-1")
            raise AssertionError("expected ValueError for %r" % (args,))
        except ValueError:
            pass
    try:
        c.start("task-a", "seg-01", max_duration_ms=1000, request_id="req-1")
        raise AssertionError("expected ValueError for max_duration_ms")
    except ValueError:
        pass
    try:
        c.start("task-a", "seg-01", request_id="bad id")
        raise AssertionError("expected ValueError for request_id")
    except ValueError:
        pass
    logger = RunLogger(tmp)
    c.on_event = logger.event
    s = record_clip(c, "task-a", "bad seg", max_duration_ms=5000, stop_after_ms=150,
                    run_dir=tmp, logger=logger)
    assert s["ok"] is False and s["fail_reason"] == "INVALID_ARG", _fail_brief(s)


def test_device_rejections(tmp: str) -> None:
    cases = [
        ("no_permission", "PERMISSION_DENIED"),
        ("camera_not_bound", "CAMERA_NOT_BOUND"),
        ("storage_low", "STORAGE_LOW"),
        ("busy", "ALREADY_RECORDING"),
        ("start_timeout", "START_TIMEOUT"),
    ]
    for i, (mode, reason) in enumerate(cases):
        sub = Path(tmp) / ("case_%d" % i)
        sub.mkdir(parents=True, exist_ok=True)
        with MockMiniCam(mode) as m:
            s = _record(str(sub), m)
            assert s["ok"] is False and s["fail_reason"] == reason, (mode, _fail_brief(s))
    sub = Path(tmp) / "segment_exists"
    sub.mkdir(parents=True, exist_ok=True)
    with MockMiniCam("normal") as m:
        m.state.files[("task-a", "seg-01")] = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        s = _record(str(sub), m)
        assert s["ok"] is False and s["fail_reason"] == "SEGMENT_EXISTS", _fail_brief(s)


def test_start_timeout_reconcile(tmp: str) -> None:
    with MockMiniCam("slow_start", slow_start_s=1.0) as m:
        s = _record(tmp, m, start_timeout=0.4, stop_timeout=3.0, poll_interval=0.05)
        assert s["ok"] is True and s["state"] == "DONE", _fail_brief(s)
        assert s["started"] is True


def test_stop_response_lost_retry(tmp: str) -> None:
    with MockMiniCam("stop_drop_first") as m:
        s = _record(tmp, m, stop_timeout=2.0)
        assert s["ok"] is True, _fail_brief(s)
        assert s["stop_source"] == "stop_api_retry", s["stop_source"]


def test_stop_timeout_reconcile(tmp: str) -> None:
    with MockMiniCam("stop_delay", stop_delay_s=0.8) as m:
        s = _record(tmp, m, stop_timeout=0.4, poll_interval=0.05, reconcile_timeout=3.0)
        assert s["ok"] is True, _fail_brief(s)
        assert s["stop_source"] in ("stop_api_retry", "status_last_receipt"), s["stop_source"]


def test_link_lost_during_recording(tmp: str) -> None:
    with MockMiniCam("link_lost_after_start") as m:
        s = _record(tmp, m, stop_after_ms=5000, poll_interval=0.1, status_timeout=0.3,
                    link_lost_polls=2, recover_timeout=0.5)
        assert s["ok"] is False and s["fail_reason"] == "LINK_LOST_DURING_RECORDING", _fail_brief(s)
        assert s["link"]["lost"] is True


def test_unreachable(tmp: str) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    logger = RunLogger(tmp)
    c = MiniCamClient("127.0.0.1", port, timeout=0.5, on_event=logger.event)
    s = record_clip(c, "task-a", "seg-01", max_duration_ms=5000, stop_after_ms=150,
                    run_dir=tmp, logger=logger, status_timeout=0.5)
    # Windows 对关闭端口可能重试 SYN 直到超时（CAMERA_TIMEOUT），Termux 上通常快速拒绝
    assert s["ok"] is False and s["fail_reason"] in ("CAMERA_UNREACHABLE", "CAMERA_TIMEOUT"), _fail_brief(s)


def test_auto_stop(tmp: str) -> None:
    with MockMiniCam("normal", auto_stop_factor=50) as m:
        s = _record(tmp, m, stop_after_ms=5000, poll_interval=0.05)
        assert s["ok"] is True and s["state"] == "DONE", _fail_brief(s)
        assert s["stop_source"] == "status_last_receipt", s["stop_source"]
        assert s["auto_stopped"] is True
        assert s["stop_request_id"] is None
        assert s["stop_receipt"]["request_id"] == s["start_request_id"]


def test_file_verification_failures(tmp: str) -> None:
    sub1 = Path(tmp) / "bad_sha"
    sub1.mkdir(parents=True, exist_ok=True)
    with MockMiniCam("file_bad_sha") as m:
        s = _record(str(sub1), m)
        assert s["ok"] is False and s["fail_reason"] == "SHA256_MISMATCH", _fail_brief(s)
    sub2 = Path(tmp) / "not_mp4"
    sub2.mkdir(parents=True, exist_ok=True)
    with MockMiniCam("file_not_mp4") as m:
        s = _record(str(sub2), m)
        assert s["ok"] is False and s["fail_reason"] == "MP4_HEADER_INVALID", _fail_brief(s)


def test_fetch_missing(tmp: str) -> None:
    with MockMiniCam() as m:
        c = _client(m)
        res = c.fetch_file("task-a", "seg-x", Path(tmp) / "x.mp4", use_ffprobe=False)
        assert res["ok"] is False and res["fail_reason"] == "SEGMENT_NOT_FOUND", res


def test_watch(tmp: str) -> None:
    with MockMiniCam() as m:
        logger = RunLogger(tmp)
        c = _client(m, logger)
        s = watch(c, tmp, logger=logger, duration_s=0.35, interval=0.08, want_preview=True,
                  status_timeout=0.5, link_lost_polls=2)
        assert s["ok"] is True and not s["link_lost"] and not s["preview_stalled"], s
        assert s["samples"] >= 2, s
        assert (Path(tmp) / "heartbeat.jsonl").exists()


def test_iter_frames_generator(tmp: str) -> None:
    with MockMiniCam() as m:
        c = _client(m)
        frames = list(iter_frames(c, duration_s=2.0, poll_interval=0.01,
                                  status_timeout=0.5, link_lost_polls=2, max_frames=3))
        assert len(frames) == 3, len(frames)
        assert all(fr["kind"] == "frame" and fr["jpeg"][:2] == b"\xff\xd8" for fr in frames)
        assert all(isinstance(fr["seq"], int) for fr in frames)
        seqs = [fr["seq"] for fr in frames]
        assert len(set(seqs)) == 3, seqs
        assert frames[0]["width"] == 640 and frames[0]["rotation"] == 0

        # 重复 seq 去重：前两次都返回同一个 seq，应只交付一次
        c2 = _client(m)
        orig = c2.preview
        counter = {"n": 0}

        def dup_preview(timeout=None):
            r, jpeg, meta = orig(timeout=timeout)
            counter["n"] += 1
            if counter["n"] <= 2:
                meta["seq"] = 999999
            return r, jpeg, meta

        c2.preview = dup_preview
        feed = FrameFeed(c2, poll_interval=0.01, status_timeout=0.5, link_lost_polls=2)
        got = list(feed.iter_frames(duration_s=2.0, max_frames=2))
        assert len(got) == 2, len(got)
        assert feed.frames_duplicate >= 1, feed.frames_duplicate
        assert got[0]["seq"] == 999999 and got[1]["seq"] != 999999


def test_observe_saves_frames(tmp: str) -> None:
    with MockMiniCam() as m:
        logger = RunLogger(tmp)
        c = _client(m, logger)
        s = observe(c, tmp, logger=logger, duration_s=0.5, poll_interval=0.02,
                    status_timeout=0.5, link_lost_polls=2, stale_seconds=1.0)
        assert s["ok"] is True, _fail_brief(s)
        assert s["frames_new"] >= 2 and s["frames_saved"] == s["frames_new"], s
        jpgs = sorted((Path(tmp) / "frames").glob("*.jpg"))
        assert len(jpgs) == s["frames_new"], len(jpgs)
        assert all(p.read_bytes()[:2] == b"\xff\xd8" for p in jpgs)
        idx = [json.loads(x) for x in
               (Path(tmp) / "frames.jsonl").read_text(encoding="utf-8").splitlines()
               if x.strip()]
        assert len(idx) == s["frames_new"]
        assert all("jpeg" not in rec and rec["jpeg_bytes"] > 0 and rec["saved"]
                   for rec in idx)
        assert (Path(tmp) / "summary.json").exists() and (Path(tmp) / "events.jsonl").exists()


def test_observe_link_lost(tmp: str) -> None:
    with MockMiniCam() as m:
        logger = RunLogger(tmp)
        c = _client(m, logger)

        def kill_link():
            m.state.link_dead = True

        timer = threading.Timer(0.15, kill_link)
        timer.start()
        try:
            s = observe(c, tmp, logger=logger, duration_s=3.0, poll_interval=0.03,
                        status_timeout=0.3, link_lost_polls=2, stale_seconds=1.0)
        finally:
            timer.cancel()
        assert s["ok"] is False and s["fail_reason"] == "LINK_LOST", _fail_brief(s)
        assert s["link_lost"] is True
        events = [json.loads(x) for x in
                  (Path(tmp) / "events.jsonl").read_text(encoding="utf-8").splitlines()
                  if x.strip()]
        assert any(e.get("event") == "link_lost" for e in events), events


def test_live_view_server(tmp: str) -> None:
    with MockMiniCam() as m:
        c = _client(m)
        srv = LiveViewServer(c, bind="127.0.0.1", port=0, fps_cap=100.0,
                             status_timeout=0.5, link_lost_polls=2, stale_seconds=1.0)
        srv.start()
        try:
            status = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=1)
                conn.request("GET", "/status.json")
                resp = conn.getresponse()
                body = resp.read()
                conn.close()
                status = json.loads(body.decode("utf-8"))
                if status.get("last_frame"):
                    break
                time.sleep(0.05)
            assert status and status.get("last_frame"), status
            assert status["frames"] >= 1 and status["ok"] is True, status

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)
            conn.request("GET", "/frame.jpg")
            resp = conn.getresponse()
            jpeg = resp.read()
            conn.close()
            assert resp.status == 200 and jpeg[:2] == b"\xff\xd8" and jpeg[-2:] == b"\xff\xd9"
            assert resp.getheader("X-Frame-Seq") is not None

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)
            conn.request("GET", "/")
            resp = conn.getresponse()
            html = resp.read().decode("utf-8")
            conn.close()
            assert resp.status == 200 and "/frame.jpg" in html and "/status.json" in html

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)
            conn.request("GET", "/stream")
            resp = conn.getresponse()
            assert resp.status == 200
            assert "multipart/x-mixed-replace" in (resp.getheader("Content-Type") or "")
            data = resp.read(300)
            conn.close()
            assert b"--frame" in data and b"\xff\xd8" in data, data[:120]
        finally:
            srv.stop()


def test_esp_link_ping_and_heartbeat(tmp: str) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/ping":
                q = urllib.parse.parse_qs(parsed.query)
                seq = int((q.get("seq") or ["-1"])[0])
                body = json.dumps({"ok": True, "type": "pong", "seq": seq,
                                   "uptime_ms": 1234, "rssi": -50,
                                   "free_heap": 100000}).encode("utf-8")
            elif parsed.path == "/api/status":
                body = json.dumps({"ok": True, "name": "fake-esp"}).encode("utf-8")
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever,
                          kwargs={"poll_interval": 0.05}, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        res = esp_link.ping_once("127.0.0.1", port, seq=7, timeout=2.0)
        assert res["ok"] is True and res["resp"]["seq"] == 7 and res["rtt_ms"] >= 0, res
        st = esp_link.get_status("127.0.0.1", port, timeout=2.0)
        assert st["ok"] is True and st["data"]["name"] == "fake-esp", st
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=2)

    hb = esp_link.parse_heartbeat(
        b'{"type":"esp_heartbeat","name":"x","ip":"192.168.43.5","port":8080,'
        b'"rssi":-60,"battery":88,"extra":{"a":1}}')
    assert hb and hb["ip"] == "192.168.43.5" and hb["port"] == 8080, hb
    # 新增字段应原样保留（向后兼容）
    assert hb.get("battery") == 88 and hb.get("extra") == {"a": 1}, hb
    assert esp_link.parse_heartbeat(b"not json") is None
    assert esp_link.parse_heartbeat(b'{"type":"other"}') is None

    # UDP discover: send one heartbeat datagram to the local UDP port
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    udp_port = probe.getsockname()[1]
    probe.close()
    found = []

    def run_discover():
        found.extend(esp_link.discover(udp_port=udp_port, duration_s=1.0,
                                       bind="127.0.0.1",
                                       print_fn=lambda *a, **k: None))

    t = threading.Thread(target=run_discover, daemon=True)
    t.start()
    time.sleep(0.2)
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender.sendto(b'{"type":"esp_heartbeat","name":"x","ip":"192.168.43.5","port":8080}',
                  ("127.0.0.1", udp_port))
    sender.close()
    t.join(timeout=3)
    assert found and found[0]["ip"] == "192.168.43.5", found


def test_auth_0_7_login_token_single_session(tmp: str) -> None:
    # 0.2.0（无鉴权）：带密码也不会触发登录，保持兼容
    with MockMiniCam() as m:
        c = MiniCamClient(m.host, m.port, timeout=2.0, password="123456")
        r, h = c.health()
        assert r.status == 200 and h["ok"] is True
        assert c.token is None and c.login_count == 0

    # 0.7.0 鉴权：AUTH_REQUIRED -> 自动登录 -> 带 token 重放；录一条全流程
    with MockMiniCam(auth_password="123456") as m:
        c = MiniCamClient(m.host, m.port, timeout=2.0, password="123456")
        r, h = c.health()
        assert r.status == 200 and h["ok"] is True and c.token, (r.status, r.error_detail)
        assert c.login_count == 1 and h["auth"]["required"] is True
        r2, s = c.status()
        assert r2.status == 200 and s["state"] == "IDLE"
        logger = RunLogger(tmp)
        c.on_event = logger.event
        summary = record_clip(c, "task-a", "seg-auth", max_duration_ms=5000,
                              stop_after_ms=150, run_dir=tmp, logger=logger,
                              poll_interval=0.05, start_timeout=3.0, stop_timeout=3.0,
                              status_timeout=1.0, link_lost_polls=2,
                              reconcile_timeout=2.0, recover_timeout=0.5,
                              use_ffprobe=False)
        assert summary["ok"] is True, _fail_brief(summary)
        assert c.login_count == 1  # 整个录制复用同一 token，没有重复登录

        # 单会话：第二个客户端登录顶掉第一个；第一个收到 SESSION_REPLACED 且不自动抢回
        c2 = MiniCamClient(m.host, m.port, timeout=2.0, password="123456")
        r3, h3 = c2.health()
        assert r3.status == 200 and h3["ok"] is True and c2.token
        r4, s4 = c.status()
        assert r4.status == 401, (r4.status, r4.text()[:200])
        body = r4.json() or {}
        assert body.get("fail_reason") == "SESSION_REPLACED", body
        assert c.login_count == 1, "SESSION_REPLACED must not auto re-login"
        assert c2.token and c2.login_count == 1

    # 密码错误：返回登录失败、不自动重试；连错 5 次变 429
    with MockMiniCam(auth_password="123456") as m:
        c = MiniCamClient(m.host, m.port, timeout=2.0, password="000000")
        r, h = c.health()
        assert r.status == 401 and h is None
        assert "WRONG_PASSWORD" in (r.error_detail or ""), r.error_detail
        assert c.token is None
        rr = r
        for _ in range(4):
            rr = c.request("GET", "/v1/health", timeout=2.0)
        assert rr.status == 429, (rr.status, rr.text()[:200])
        body = rr.json() or {}
        assert body.get("fail_reason") == "TOO_MANY_ATTEMPTS", body


# ---------------------------------------------------------------------- 运行器

TESTS = [
    ("health/status/preview/events", test_health_status_preview_events),
    ("record normal + evidence files", test_record_normal),
    ("start/stop idempotency + 409", test_idempotency_and_state_reject),
    ("invalid args (local validation)", test_invalid_args),
    ("device rejections 403/503/507/409/503", test_device_rejections),
    ("start timeout -> status reconcile", test_start_timeout_reconcile),
    ("stop response lost -> retry same id", test_stop_response_lost_retry),
    ("stop timeout -> retry/reconcile", test_stop_timeout_reconcile),
    ("link lost during recording", test_link_lost_during_recording),
    ("camera unreachable", test_unreachable),
    ("auto stop receipt path", test_auto_stop),
    ("file sha/mp4 verification failures", test_file_verification_failures),
    ("fetch missing segment", test_fetch_missing),
    ("watch heartbeat + preview seq", test_watch),
    ("iter_frames generator + seq dedupe", test_iter_frames_generator),
    ("observe saves frames + index", test_observe_saves_frames),
    ("observe link lost detection", test_observe_link_lost),
    ("live view server endpoints", test_live_view_server),
    ("esp_link ping + UDP heartbeat parse/discover", test_esp_link_ping_and_heartbeat),
    ("auth 0.7: login/token/single-session/429", test_auth_0_7_login_token_single_session),
]


def main() -> int:
    passed = 0
    failed = 0
    # 证据目录放在脚本旁边（Termux 的家目录/工作区可写），不用系统临时目录
    base = Path(__file__).resolve().parent / "_selftest_runs"
    base.mkdir(parents=True, exist_ok=True)
    for index, (name, fn) in enumerate(TESTS):
        slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")[:40]
        tmp = str(base / ("%02d_%s" % (index, slug)))
        shutil.rmtree(tmp, ignore_errors=True)
        Path(tmp).mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        try:
            fn(tmp)
        except Exception as exc:
            failed += 1
            print("FAIL  %-42s %s" % (name, exc))
            traceback.print_exc()
            print("      run dir kept for debugging: %s" % tmp)
        else:
            passed += 1
            print("PASS  %-42s %.2fs" % (name, time.monotonic() - t0))
            shutil.rmtree(tmp, ignore_errors=True)
    try:
        base.rmdir()
    except OSError:
        pass
    print("\nRESULT passed=%d failed=%d" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
