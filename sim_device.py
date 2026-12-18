#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置模拟拍摄端：按接口契约回 health/status/start/stop/preview/file/events。

只用于界面演示与联调（数据是模拟的），结果不能写进实测记录。
"""
import hashlib
import json
import re
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from PySide6.QtCore import QBuffer, QIODevice, QPointF
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF, QTransform

TASK_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
SEG_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")

STATE_CN = {"IDLE": "空闲", "STARTING": "启动中", "RECORDING": "录制中",
            "FINALIZING": "收尾中", "DONE": "已完成", "FAILED": "失败"}


def _box(t, p):
    return struct.pack(">I4s", 8 + len(p), t) + p


def _make_clip(dur_ms, size_bytes=28 * 1024 * 1024):
    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 0) + b"isomiso2")
    body = b"\x00" * 12 + struct.pack(">II", 1000, int(dur_ms)) + b"\x00" * 80
    moov = _box(b"moov", _box(b"mvhd", body))
    mdat = _box(b"mdat", b"\x00" * (size_bytes - 8))
    return ftyp + moov + mdat


def _preview_jpeg(seq, state, rot=0):
    """rot = 电脑端要顺时针转的角度。先在正立画布上画好，再反方向转成"传感器原始缓冲"
    （竖拍时原始缓冲仍是 320×240 横的，和真机一致），电脑端按 rot 转回去就是正的。"""
    uw, uh = (240, 320) if rot in (90, 270) else (320, 240)
    img = QImage(uw, uh, QImage.Format.Format_RGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.fillRect(0, 0, uw, uh, QColor("#0d1015"))
    p.setPen(QPen(QColor("#1b2129"), 1))
    for x in range(0, uw, 32):
        p.drawLine(x, 0, x, uh)
    for y in range(0, uh, 30):
        p.drawLine(0, y, uw, y)

    p.setPen(QPen(QColor("#4f9cf7"), 2))
    m, L = 20, 16
    for (cx, cy, dx, dy) in ((m, m, 1, 1), (uw - m, m, -1, 1), (uw - m, uh - m, -1, -1), (m, uh - m, 1, -1)):
        p.drawLine(cx, cy, cx + dx * L, cy)
        p.drawLine(cx, cy, cx, cy + dy * L)

    cx, cy = uw / 2.0, uh / 2.0 - 10
    p.setPen(QPen(QColor("#93a0b0"), 1.6))
    p.drawPolygon(QPolygonF([QPointF(cx, cy - 23), QPointF(cx + 46, cy), QPointF(cx, cy + 23), QPointF(cx - 46, cy)]))
    p.drawLine(QPointF(cx - 46, cy), QPointF(cx - 46, cy + 57))
    p.drawLine(QPointF(cx + 46, cy), QPointF(cx + 46, cy + 57))
    p.drawLine(QPointF(cx, cy + 23), QPointF(cx, cy + 80))
    p.drawLine(QPointF(cx - 46, cy + 57), QPointF(cx, cy + 80))
    p.drawLine(QPointF(cx, cy + 80), QPointF(cx + 46, cy + 57))
    p.drawRect(int(cx - 16), int(cy + 41), 32, 16)

    sx = (seq * 7) % (uw - 60) + 30
    p.fillRect(sx, 0, 10, uh, QColor(79, 156, 247, 36))

    if state == "RECORDING":
        p.setPen(QPen(QColor("#ef5f5f"), 1))
        p.setBrush(QColor(239, 95, 95, 200))
        p.drawEllipse(QPointF(uw - 20, 28), 5, 5)
        p.setBrush(QColor(0, 0, 0, 0))

    p.setPen(QColor("#8d99a8"))
    p.setFont(QFont("Microsoft YaHei UI", 8))
    p.drawText(10, 16, "演示画面 · 非真机")
    p.drawText(10, uh - 7, "第 %d 帧 · 状态：%s" % (seq, STATE_CN.get(state, state)))
    p.end()

    raw = img.transformed(QTransform().rotate(-rot)) if rot else img
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    raw.save(buf, "JPG", 82)
    data = bytes(buf.data())
    buf.close()
    return data


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        dev = self.server.dev
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)
        if path == "/v1/health":
            self._send(200, dev.health())
        elif path == "/v1/status":
            self._send(200, dev.status())
        elif path == "/v1/preview.jpg":
            data, meta = dev.preview()
            self._send(200, data, "image/jpeg", meta)
        elif path == "/v1/file":
            dev.file(self, qs.get("task_id", [""])[0], qs.get("segment_id", [""])[0])
        elif path == "/v1/events":
            self._send(200, dev.events_text(int(qs.get("tail", ["200"])[0])), "text/plain; charset=utf-8")
        else:
            self._send(404, {"fail_reason": "UNKNOWN"})

    def do_POST(self):
        dev = self.server.dev
        path = urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            self._send(400, {"accepted": False, "state": dev.state, "fail_reason": "BAD_JSON"})
            return
        if path == "/v1/record/start":
            code, resp = dev.start_recording(payload)
            self._send(code, resp)
        elif path == "/v1/record/stop":
            code, resp = dev.stop_recording(payload)
            self._send(code, resp)
        else:
            self._send(404, {"fail_reason": "UNKNOWN"})


class 模拟设备:
    def __init__(self, host="127.0.0.1", port=8799):
        self.host = host
        self.port = port
        self.锁 = threading.RLock()
        self.state = "IDLE"
        self.last_receipt = None
        self.current = None
        self.processed = {}
        self.files = {}
        self.events = []
        self.seq = 0
        self.frame_seq = 0
        self.storage_free = 98 * 1024 ** 3
        self.httpd = None
        self.thread = None
        self.rot = 0          # 预览方向：告诉电脑端画面需要顺时针转多少度（0/90/180/270）

    # ---------- 基础设施 ----------
    def _event(self, typ, rid=None, task=None, seg=None, detail=None):
        self.seq += 1
        self.events.append({
            "seq": self.seq,
            "mono_ms": int(time.monotonic() * 1000),
            "epoch_ms": int(time.time() * 1000),
            "type": typ, "request_id": rid, "task_id": task, "segment_id": seg,
            "detail": detail or {},
        })
        if len(self.events) > 600:
            del self.events[:200]

    def _reject(self, code, fr, state, rid=None):
        self._event("START_REJECTED" if code else "ERROR", rid, detail={"fail_reason": fr})
        return code, {"receipt_schema": "recorder-receipt/1.0", "request_id": rid,
                      "accepted": False, "state": state, "fail_reason": fr,
                      "now_epoch_ms": int(time.time() * 1000)}

    def start(self):
        self.httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        self.httpd.dev = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        try:
            if self.httpd:
                self.httpd.shutdown()
                self.httpd.server_close()
        except Exception:
            pass
        self.httpd = None

    # ---------- 接口 ----------
    def health(self):
        with self.锁:
            return {
                "ok": True,
                "device": {"brand": "Xiaomi", "model": "MI 9", "android": "11", "sdk": 30, "rom": "MIUI"},
                "app": {"version": "0.2.0", "interface_version": "1.0", "receipt_schema": "recorder-receipt/1.0"},
                "camera": {"id": "0", "facing": "back", "bound": True, "resolution": "1920x1080"},
                "permission": {"camera": True, "audio": "not_requested"},
                "state": self.state, "ip": self.host, "port": self.port,
                "storage_free_bytes": self.storage_free,
                "clock": {"epoch_ms": int(time.time() * 1000), "mono_ms": int(time.monotonic() * 1000)},
            }

    def status(self):
        with self.锁:
            cur = None
            if self.current and self.state in ("RECORDING", "STARTING", "FINALIZING"):
                cur = {"task_id": self.current["task_id"], "segment_id": self.current["segment_id"],
                       "elapsed_ms": int(time.monotonic() * 1000 - self.current["start_mono"]),
                       "max_duration_ms": self.current["max_ms"]}
            return {"state": self.state, "current": cur, "last_receipt": self.last_receipt,
                    "permission": {"camera": True}, "storage_free_bytes": self.storage_free,
                    "now_epoch_ms": int(time.time() * 1000),
                    "now_mono_ms": int(time.monotonic() * 1000)}

    def preview(self):
        with self.锁:
            if getattr(self, "freeze", False) and getattr(self, "_frozen", None) is not None:
                return self._frozen
            self.frame_seq += 1
            seq = self.frame_seq
            state = self.state
            rot = int(getattr(self, "rot", 0)) % 360
        data = _preview_jpeg(seq, state, rot)
        now = int(time.time() * 1000)
        meta = {"X-Frame-Mono-Ms": int(time.monotonic() * 1000), "X-Frame-Epoch-Ms": now,
                "X-Frame-Width": 320, "X-Frame-Height": 240, "X-Frame-Seq": seq,
                "X-Frame-Rotation": str(int(getattr(self, "rot", 0)) % 360)}
        with self.锁:
            self._frozen = (data, meta)
        return data, meta

    def start_recording(self, payload):
        with self.锁:
            rid = payload.get("request_id")
            task = payload.get("task_id")
            seg = payload.get("segment_id")
            now_e = int(time.time() * 1000)
            now_m = int(time.monotonic() * 1000)
            if rid and rid in self.processed:
                return 200, self.processed[rid]
            if not (rid and isinstance(task, str) and isinstance(seg, str)
                    and TASK_RE.match(task) and SEG_RE.match(seg)):
                return self._reject(400, "INVALID_ARG", self.state, rid)
            if self.state in ("STARTING", "RECORDING", "FINALIZING"):
                return self._reject(409, "ALREADY_RECORDING", self.state, rid)
            if (task, seg) in self.files:
                return self._reject(409, "SEGMENT_EXISTS", self.state, rid)
            try:
                max_ms = int(payload.get("max_duration_ms") or 20000)
                max_ms = max(5000, min(60000, max_ms))
            except Exception:
                max_ms = 20000
            lat = 5 + (now_m % 5)
            self.current = {"task_id": task, "segment_id": seg, "request_id": rid,
                            "max_ms": max_ms, "start_epoch": now_e, "start_mono": now_m}
            self.state = "RECORDING"
            resp = {
                "receipt_schema": "recorder-receipt/1.0", "receipt_type": "start",
                "request_id": rid, "task_id": task, "segment_id": seg,
                "accepted": True, "state": "RECORDING", "fail_reason": None,
                "recv_epoch_ms": now_e, "recv_mono_ms": now_m,
                "recording_started_epoch_ms": now_e + lat, "recording_started_mono_ms": now_m + lat,
                "start_to_recording_ms": lat, "max_duration_ms": max_ms, "auto_stopped": False,
                "precondition": payload.get("precondition"),
                "file": {"name": seg + ".mp4", "dir": "clips/" + task},
                "app": {"version": "0.2.0", "interface_version": "1.0"},
            }
            self.processed[rid] = resp
            self.last_receipt = resp
            self._event("HTTP_RECV", rid, task, seg, {"path": "/v1/record/start"})
            self._event("START_ACCEPTED", rid, task, seg)
            self._event("REC_START", rid, task, seg, {"start_to_recording_ms": lat})
            return 200, resp

    def stop_recording(self, payload):
        with self.锁:
            rid = payload.get("request_id")
            task = payload.get("task_id")
            seg = payload.get("segment_id")
            if rid and rid in self.processed:
                return 200, self.processed[rid]
            if self.state != "RECORDING" or not self.current:
                return self._reject(409, "NOT_RECORDING", self.state, rid)
            self._event("HTTP_RECV", rid, task, seg, {"path": "/v1/record/stop"})
            self._event("STOP_ACCEPTED", rid, task, seg)
            cur = dict(self.current)
            self.state = "FINALIZING"
            stop_m = int(time.monotonic() * 1000)
            stop_e = int(time.time() * 1000)
            dur_ms = max(100, min(int(stop_m - cur["start_mono"]), cur["max_ms"]))

        time.sleep(0.18)

        with self.锁:
            data = _make_clip(dur_ms)
            sha = hashlib.sha256(data).hexdigest()
            done_m = int(time.monotonic() * 1000)
            done_e = int(time.time() * 1000)
            resp = {
                "receipt_schema": "recorder-receipt/1.0", "receipt_type": "stop",
                "request_id": rid, "task_id": cur["task_id"], "segment_id": cur["segment_id"],
                "accepted": True, "state": "DONE", "fail_reason": None,
                "recv_epoch_ms": stop_e, "recv_mono_ms": stop_m,
                "recording_started_epoch_ms": cur["start_epoch"], "recording_started_mono_ms": cur["start_mono"],
                "finalized_epoch_ms": done_e, "finalized_mono_ms": done_m,
                "stop_to_done_ms": max(1, done_m - stop_m), "auto_stopped": False,
                "precondition": None,
                "recorder": {"duration_ms": dur_ms, "bytes": len(data), "finalize_error_code": 0},
                "file": {"name": cur["segment_id"] + ".mp4", "dir": "clips/" + cur["task_id"],
                         "size_bytes": len(data), "sha256": sha, "duration_ms": dur_ms,
                         "width": 1920, "height": 1080, "decodable": True, "mtime_epoch_ms": done_e},
                "app": {"version": "0.2.0", "interface_version": "1.0"},
            }
            self.files[(cur["task_id"], cur["segment_id"])] = {"data": data, "sha": sha, "dur": dur_ms}
            while len(self.files) > 4:
                self.files.pop(next(iter(self.files)))
            self.state = "DONE"
            self.current = None
            self.processed[rid] = resp
            self.last_receipt = resp
            self._event("REC_FINALIZE", rid, cur["task_id"], cur["segment_id"],
                        {"has_error": False, "error_code": 0, "recorder_duration_ms": dur_ms})
            self._event("FILE_VERIFY", rid, cur["task_id"], cur["segment_id"], {"ok": True})
            return 200, resp

    def file(self, handler, task, seg):
        with self.锁:
            item = self.files.get((task, seg))
        if not item:
            handler._send(404, {"fail_reason": "SEGMENT_NOT_FOUND"})
            return
        handler._send(200, item["data"], "video/mp4", {
            "X-Clip-Sha256": item["sha"], "X-Clip-Duration-Ms": item["dur"], "X-Clip-State": "DONE"})

    def events_text(self, tail=200):
        with self.锁:
            rows = self.events[-tail:]
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
