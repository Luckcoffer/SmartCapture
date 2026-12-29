#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniCam 0.2.0 拍摄端的本地模拟服务（仅标准库，用于 selftest 和离线联调）。

接口形状、状态机、幂等/409/403/503/507/504 语义按
SmartCapture-liuzhiyanzx-/app/src/main/java/com/recorder/minicam/MainActivity.kt 复刻，
但文件内容用假 MP4（ftyp + mdat）代替真实录像，仅用于验证“双机通信协议”，
不能作为验收原片。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from minicam_lib import (
    IFACE_VERSION, RECEIPT_SCHEMA, STORAGE_LOW_BYTES, sha256_bytes,
)

_RE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_RE_TASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_RE_SEG_ID = re.compile(r"^[A-Za-z0-9_-]{1,16}$")


class MockState:
    def __init__(self, mode="normal", storage_free_bytes=None, auto_stop_factor=None,
                 slow_start_s=0.0, stop_delay_s=0.0, port=8765, auth_password=None):
        self.mode = mode
        self.port = port
        # auth_password=None -> 模拟 0.2.0（无鉴权）；设置密码 -> 模拟 0.7.0+（单会话令牌）
        self.auth_password = auth_password
        self.session_token = None
        self.session_client = None
        self.pin_fail_count = 0
        self.pin_locked_until = 0.0
        self.lock = threading.RLock()
        self.cmd_lock = threading.Lock()
        self.state = "IDLE"
        self.current_task = None
        self.current_seg = None
        self.current_req = None
        self.max_duration_ms = 20000
        self.start_mono = 0.0
        self.start_epoch = 0
        self.stop_mono = 0.0
        self.recv_mono = 0.0
        self.recv_epoch = 0
        self.auto_stopped = False
        self.processed = {}
        self.last_receipt = None
        self.files = {}
        self.events = []
        self.event_seq = 0
        self.preview_seq = 0
        self.permission = mode != "no_permission"
        self.camera_bound = mode != "camera_not_bound"
        if storage_free_bytes is not None:
            self.storage_free_bytes = storage_free_bytes
        elif mode == "storage_low":
            self.storage_free_bytes = 100 * 1024 * 1024
        else:
            self.storage_free_bytes = 2 * 1024 ** 3
        self.auto_stop_factor = auto_stop_factor
        self.slow_start_s = slow_start_s if mode == "slow_start" else 0.0
        self.stop_delay_s = stop_delay_s if mode == "stop_delay" else 0.0
        self.stop_drop_first = mode == "stop_drop_first"
        self.link_lost_after_start = mode == "link_lost_after_start"
        self.file_bad_sha = mode == "file_bad_sha"
        self.file_not_mp4 = mode == "file_not_mp4"
        self.link_dead = False
        self._dropped = set()
        if mode == "busy":
            self.state = "RECORDING"
            self.current_task = "other-task"
            self.current_seg = "seg-other"
            self.current_req = "req-other"
            self.start_mono = self._mono()
            self.start_epoch = self._epoch()

    # ---------------------------------------------------------------- 时钟/事件

    @staticmethod
    def _mono() -> int:
        return int(time.monotonic() * 1000)

    @staticmethod
    def _epoch() -> int:
        return int(time.time() * 1000)

    def log_event(self, etype, **fields):
        with self.lock:
            self.event_seq += 1
            ev = {"seq": self.event_seq, "mono_ms": self._mono(),
                  "epoch_ms": self._epoch(), "type": etype}
            ev.update(fields)
            self.events.append(ev)
            return ev

    # ---------------------------------------------------------------- 回执/文件

    def _file_bytes(self, task, seg):
        head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        body = ("MOCKMINCAM|%s|%s|" % (task, seg)).encode("utf-8") * 20
        data = head + b"\x00\x00\x00\x08mdat" + body
        if self.file_not_mp4:
            data = b"NOTMP4!!" + data[8:]
        return data

    def _reject(self, request_id, task_id, segment_id, reason):
        with self.lock:
            out = {"receipt_schema": RECEIPT_SCHEMA, "accepted": False, "state": self.state,
                   "fail_reason": reason, "now_epoch_ms": self._epoch()}
        if request_id:
            out["request_id"] = request_id
        if task_id:
            out["task_id"] = task_id
        if segment_id:
            out["segment_id"] = segment_id
        return out

    def _start_receipt(self, rid, task, seg, maxdur, precondition, recv_e, recv_m,
                       st_e, st_m):
        return {
            "receipt_schema": RECEIPT_SCHEMA, "receipt_type": "start", "request_id": rid,
            "task_id": task, "segment_id": seg, "accepted": True, "state": "RECORDING",
            "fail_reason": None, "recv_epoch_ms": recv_e, "recv_mono_ms": recv_m,
            "recording_started_epoch_ms": st_e, "recording_started_mono_ms": st_m,
            "start_to_recording_ms": max(0, st_m - recv_m), "max_duration_ms": maxdur,
            "auto_stopped": False, "precondition": precondition,
            "file": {"name": seg + ".mp4", "dir": "clips/" + task},
            "app": {"version": "0.2.0", "interface_version": IFACE_VERSION},
        }

    def _finalize_locked(self, auto: bool, request_id):
        task, seg = self.current_task, self.current_seg
        now_e, now_m = self._epoch(), self._mono()
        if not auto:
            self.stop_mono = self.stop_mono or now_m
        else:
            self.stop_mono = now_m
        data = self._file_bytes(task, seg)
        self.files[(task, seg)] = data
        duration_ms = self.max_duration_ms if auto else max(50, int(now_m - self.start_mono))
        receipt = {
            "receipt_schema": RECEIPT_SCHEMA, "receipt_type": "stop",
            "request_id": request_id, "task_id": task, "segment_id": seg,
            "accepted": True, "state": "DONE", "fail_reason": None,
            "recv_mono_ms": self.stop_mono,
            "recording_started_mono_ms": self.start_mono,
            "recording_started_epoch_ms": self.start_epoch,
            "finalized_mono_ms": now_m, "finalized_epoch_ms": now_e,
            "stop_to_done_ms": max(0, now_m - self.stop_mono),
            "auto_stopped": bool(auto),
            "recorder": {"duration_ms": duration_ms, "bytes": len(data), "finalize_error_code": 0},
            "file": {"name": seg + ".mp4", "dir": "clips/" + task,
                     "path": "/mock/clips/%s/%s.mp4" % (task, seg),
                     "size_bytes": len(data), "sha256": sha256_bytes(data),
                     "duration_ms": duration_ms, "decodable": True,
                     "mtime_epoch_ms": now_e},
            "app": {"version": "0.2.0", "interface_version": IFACE_VERSION},
        }
        self.last_receipt = receipt
        self.state = "DONE"
        self.auto_stopped = bool(auto)
        self.log_event("REC_FINALIZE", request_id=request_id, task_id=task, segment_id=seg,
                       detail={"auto_stopped": bool(auto), "duration_ms": duration_ms})
        self.log_event("FILE_VERIFY", request_id=request_id, task_id=task, segment_id=seg,
                       detail={"ok": True})
        return receipt

    def maybe_auto_stop(self):
        with self.lock:
            if self.state != "RECORDING" or not self.auto_stop_factor or not self.start_mono:
                return
            elapsed = (self._mono() - self.start_mono) * self.auto_stop_factor
            if elapsed >= self.max_duration_ms:
                self.state = "FINALIZING"
                self.log_event("AUTO_STOP", request_id=self.current_req, task_id=self.current_task,
                               segment_id=self.current_seg)
                self._finalize_locked(True, self.current_req)

    # ---------------------------------------------------------------- 0.7.0+ 鉴权（可选）

    def auth_error(self, token):
        """返回 None 表示通过；否则返回 401 回执。auth_password=None 时永远通过。"""
        if self.auth_password is None:
            return None
        with self.lock:
            if not self.session_token:
                return {"accepted": False, "fail_reason": "AUTH_REQUIRED",
                        "received_token": bool(token),
                        "error_text": "需要先输入拍摄端的管理员密码验证"}
            if (token or "") != self.session_token:
                replaced = bool(token)
                return {"accepted": False,
                        "fail_reason": "SESSION_REPLACED" if replaced else "AUTH_REQUIRED",
                        "error_text": "已被新设备接管，本机已下线" if replaced else "需要先输入拍摄端的管理员密码验证"}
            return None

    def handle_login(self, body: bytes):
        try:
            req = json.loads(body.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("not object")
        except Exception:
            return 400, {"accepted": False, "fail_reason": "BAD_JSON"}
        pwd = str(req.get("password", ""))
        dev = req.get("device") if isinstance(req.get("device"), dict) else {}
        name = str(dev.get("name") or "未知设备")[:40]
        dtype = str(dev.get("type") or "control")[:20]
        did = str(dev.get("id") or "")[:64]
        now = time.time()
        with self.lock:
            if now < self.pin_locked_until:
                left = max(1, int((self.pin_locked_until - now) * 1000))
                return 429, {"accepted": False, "fail_reason": "TOO_MANY_ATTEMPTS",
                             "error_text": "密码错误次数过多", "retry_after_ms": left}
            if pwd != self.auth_password:
                self.pin_fail_count += 1
                if self.pin_fail_count >= 5:
                    self.pin_fail_count = 0
                    self.pin_locked_until = now + 30.0
                    return 429, {"accepted": False, "fail_reason": "TOO_MANY_ATTEMPTS",
                                 "error_text": "密码错误次数过多，请 30 秒后再试",
                                 "retry_after_ms": 30000}
                return 401, {"accepted": False, "fail_reason": "WRONG_PASSWORD",
                             "error_text": "管理员密码不对",
                             "attempts_left": 5 - self.pin_fail_count}
            self.pin_fail_count = 0
            replaced = None
            if self.session_token and isinstance(self.session_client, dict):
                replaced = {"name": self.session_client.get("name", "")}
            token = uuid.uuid4().hex + uuid.uuid4().hex
            self.session_token = token
            self.session_client = {"id": did, "name": name, "type": dtype,
                                   "type_cn": "控制端", "ip": "127.0.0.1",
                                   "connected_epoch_ms": self._epoch()}
            self.log_event("AUTH_APPROVED", detail={"name": name, "replaced": bool(replaced)})
            return 200, {"accepted": True, "token": token,
                         "client": dict(self.session_client), "replaced": replaced,
                         "device": {"brand": "Mock", "model": "MockPhone"},
                         "single_session": True}

    def handle_logout(self, token):
        with self.lock:
            if self.auth_password is None:
                return 200, {"accepted": True}
            if not self.session_token:
                return 401, {"accepted": False, "fail_reason": "AUTH_REQUIRED"}
            if (token or "") != self.session_token:
                return 401, {"accepted": False,
                             "fail_reason": "SESSION_REPLACED" if token else "AUTH_REQUIRED"}
            self.session_token = None
            self.session_client = None
            return 200, {"accepted": True}

    # ---------------------------------------------------------------- 控制接口

    def handle_start(self, body: bytes):
        try:
            req = json.loads(body.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("not object")
        except Exception:
            return 400, self._reject(None, None, None, "BAD_JSON"), False
        rid = str(req.get("request_id", ""))
        task = str(req.get("task_id", ""))
        seg = str(req.get("segment_id", ""))
        try:
            maxdur = int(req.get("max_duration_ms", 20000))
        except Exception:
            maxdur = 20000
        maxdur = max(5000, min(60000, maxdur))
        precondition = req.get("precondition")
        if not (_RE_REQUEST_ID.match(rid) and _RE_TASK_ID.match(task) and _RE_SEG_ID.match(seg)):
            return 400, self._reject(rid or None, task or None, seg or None, "INVALID_ARG"), False

        with self.cmd_lock:
            self.maybe_auto_stop()
            with self.lock:
                if rid in self.processed:
                    self.log_event("START_IDEMPOTENT", request_id=rid, task_id=task, segment_id=seg)
                    return 200, self.processed[rid], False
                if self.state in ("STARTING", "RECORDING", "FINALIZING"):
                    self.log_event("START_REJECTED", request_id=rid, task_id=task, segment_id=seg,
                                   detail={"fail_reason": "ALREADY_RECORDING"})
                    return 409, self._reject(rid, task, seg, "ALREADY_RECORDING"), False
                if not self.permission:
                    self.log_event("START_REJECTED", request_id=rid, task_id=task, segment_id=seg,
                                   detail={"fail_reason": "PERMISSION_DENIED"})
                    return 403, self._reject(rid, task, seg, "PERMISSION_DENIED"), False
                if not self.camera_bound:
                    return 503, self._reject(rid, task, seg, "CAMERA_NOT_BOUND"), False
                if 0 <= self.storage_free_bytes < STORAGE_LOW_BYTES:
                    resp = self._reject(rid, task, seg, "STORAGE_LOW")
                    resp["storage_free_bytes"] = self.storage_free_bytes
                    return 507, resp, False
                if (task, seg) in self.files:
                    return 409, self._reject(rid, task, seg, "SEGMENT_EXISTS"), False
                if self.mode == "start_timeout":
                    resp = self._reject(rid, task, seg, "START_TIMEOUT")
                    self.processed[rid] = resp
                    return 503, resp, False

                now_e, now_m = self._epoch(), self._mono()
                self.state = "RECORDING"
                self.current_task, self.current_seg, self.current_req = task, seg, rid
                self.max_duration_ms = maxdur
                self.recv_epoch, self.recv_mono = now_e, now_m
                self.start_epoch, self.start_mono = now_e, now_m
                self.stop_mono = 0.0
                self.auto_stopped = False
                self.log_event("START_ACCEPTED", request_id=rid, task_id=task, segment_id=seg)
                self.log_event("REC_START", request_id=rid, task_id=task, segment_id=seg)
                receipt = self._start_receipt(rid, task, seg, maxdur, precondition,
                                              now_e, now_m, now_e, now_m)
                self.processed[rid] = receipt
                self.log_event("RESP_SENT", request_id=rid, task_id=task, segment_id=seg,
                               detail={"type": "start", "state": "RECORDING"})
            if self.slow_start_s > 0:
                time.sleep(self.slow_start_s)
            if self.link_lost_after_start:
                self.link_dead = True
            return 200, receipt, False

    def handle_stop(self, body: bytes):
        try:
            req = json.loads(body.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("not object")
        except Exception:
            return 400, self._reject(None, None, None, "BAD_JSON"), False
        rid = str(req.get("request_id", ""))
        task = str(req.get("task_id", ""))
        seg = str(req.get("segment_id", ""))
        if not _RE_REQUEST_ID.match(rid):
            return 400, self._reject(rid or None, task or None, seg or None, "INVALID_ARG"), False
        with self.cmd_lock:
            self.maybe_auto_stop()
            with self.lock:
                if rid in self.processed:
                    self.log_event("STOP_IDEMPOTENT", request_id=rid, task_id=task, segment_id=seg)
                    return 200, self.processed[rid], False
                if self.state != "RECORDING":
                    self.log_event("STOP_REJECTED", request_id=rid, task_id=task, segment_id=seg,
                                   detail={"fail_reason": "NOT_RECORDING"})
                    return 409, self._reject(rid, task, seg, "NOT_RECORDING"), False
                self.state = "FINALIZING"
                self.stop_mono = self._mono()
                self.log_event("STOP_ACCEPTED", request_id=rid, task_id=task, segment_id=seg)
            if self.stop_delay_s > 0:
                time.sleep(self.stop_delay_s)
            with self.lock:
                receipt = self._finalize_locked(False, rid)
                self.processed[rid] = receipt
                self.log_event("RESP_SENT", request_id=rid, task_id=task, segment_id=seg,
                               detail={"type": "stop", "state": "DONE"})
            drop = False
            if self.stop_drop_first and rid not in self._dropped:
                self._dropped.add(rid)
                drop = True
            return 200, receipt, drop

    # ---------------------------------------------------------------- 查询接口

    def build_health(self):
        with self.lock:
            return {
                "ok": True,
                "device": {"brand": "Mock", "model": "MockPhone", "android": "14", "sdk": 34, "rom": "MOCK"},
                "app": {"version": "0.2.0", "interface_version": IFACE_VERSION,
                        "receipt_schema": RECEIPT_SCHEMA},
                "camera": {"id": "0", "facing": "back", "bound": self.camera_bound,
                           "preview": "640x360", "preview_rotation": 0},
                "permission": {"camera": self.permission, "audio": "not_requested"},
                "state": self.state, "ip": "127.0.0.1", "port": self.port,
                "storage_free_bytes": self.storage_free_bytes,
                "clock": {"epoch_ms": self._epoch(), "mono_ms": self._mono()},
                "auth": {"required": self.auth_password is not None, "single_session": True,
                         "connected": bool(self.session_token)},
            }

    def build_status(self):
        with self.lock:
            cur = None
            if self.state in ("STARTING", "RECORDING", "FINALIZING"):
                cur = {"task_id": self.current_task, "segment_id": self.current_seg,
                       "max_duration_ms": self.max_duration_ms,
                       "elapsed_ms": max(0, self._mono() - self.start_mono) if self.start_mono else 0}
            return {"state": self.state, "current": cur, "last_receipt": self.last_receipt,
                    "permission": {"camera": self.permission},
                    "storage_free_bytes": self.storage_free_bytes,
                    "now_epoch_ms": self._epoch(), "now_mono_ms": self._mono()}


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    @property
    def st(self) -> MockState:
        return self.server.mock_state  # type: ignore[attr-defined]

    def _link_dead(self) -> bool:
        if self.st.link_dead:
            self.close_connection = True
            try:
                self.connection.close()
            except Exception:
                pass
            return True
        return False

    def _send_json(self, code, obj, extra=None):
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except Exception:
            pass

    def _send_bytes(self, code, data, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except Exception:
            pass

    def _drop(self):
        self.close_connection = True
        try:
            self.connection.close()
        except Exception:
            pass

    def do_GET(self):  # noqa: N802
        if self._link_dead():
            return
        st = self.st
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        st.log_event("HTTP_RECV", detail={"method": "GET", "path": path})
        err = st.auth_error(self.headers.get("X-Session-Token", ""))
        if err is not None:
            st.log_event("AUTH_FAILED", detail={"path": path, "fail_reason": err.get("fail_reason")})
            self._send_json(401, err)
            return
        st.maybe_auto_stop()
        if path == "/v1/health":
            self._send_json(200, st.build_health())
            return
        if path == "/v1/status":
            self._send_json(200, st.build_status())
            return
        if path == "/v1/preview.jpg":
            with st.lock:
                st.preview_seq += 1
                seq = st.preview_seq
                jpeg = b"\xff\xd8\xff\xfe\x00\x0eMiniCam mock preview\xff\xd9"
                now_e, now_m = st._epoch(), st._mono()
            self._send_bytes(200, jpeg, "image/jpeg", {
                "X-Frame-Mono-Ms": str(now_m), "X-Frame-Epoch-Ms": str(now_e),
                "X-Frame-Width": "640", "X-Frame-Height": "360",
                "X-Frame-Seq": str(seq), "X-Frame-Rotation": "0"})
            return
        if path == "/v1/file":
            task = (query.get("task_id") or [""])[0]
            seg = (query.get("segment_id") or [""])[0]
            if not (_RE_TASK_ID.match(task) and _RE_SEG_ID.match(seg)):
                self._send_json(400, {"fail_reason": "INVALID_ARG"})
                return
            with st.lock:
                data = st.files.get((task, seg))
                lr = st.last_receipt
            if data is None:
                self._send_json(404, {"fail_reason": "SEGMENT_NOT_FOUND",
                                      "state": st.state if hasattr(st, "state") else "IDLE"})
                return
            clip_state = "UNVERIFIED"
            dur = -1
            if isinstance(lr, dict) and lr.get("task_id") == task and lr.get("segment_id") == seg:
                clip_state = lr.get("state") or "UNVERIFIED"
                fm = lr.get("file")
                if isinstance(fm, dict):
                    dur = fm.get("duration_ms", -1)
            sha = ("0" * 64) if st.file_bad_sha else sha256_bytes(data)
            self._send_bytes(200, data, "video/mp4", {
                "X-Clip-Sha256": sha, "X-Clip-Duration-Ms": str(dur),
                "X-Clip-State": clip_state})
            return
        if path == "/v1/events":
            try:
                tail = int((query.get("tail") or ["200"])[0])
            except Exception:
                tail = 200
            tail = max(1, min(2000, tail))
            with st.lock:
                lines = [json.dumps(ev, ensure_ascii=False) for ev in st.events[-tail:]]
            self._send_bytes(200, "\n".join(lines).encode("utf-8"), "text/plain; charset=utf-8")
            return
        self._send_json(404, {"accepted": False, "fail_reason": "NOT_FOUND"})

    def do_POST(self):  # noqa: N802
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        if self._link_dead():
            return
        st = self.st
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        st.log_event("HTTP_RECV", detail={"method": "POST", "path": path})
        if path == "/v1/auth/login":
            code, resp = st.handle_login(body)
            self._send_json(code, resp)
            return
        if path == "/v1/auth/logout":
            code, resp = st.handle_logout(self.headers.get("X-Session-Token", ""))
            self._send_json(code, resp)
            return
        err = st.auth_error(self.headers.get("X-Session-Token", ""))
        if err is not None:
            st.log_event("AUTH_FAILED", detail={"path": path, "fail_reason": err.get("fail_reason")})
            self._send_json(401, err)
            return
        if path == "/v1/record/start":
            code, resp, drop = st.handle_start(body)
        elif path == "/v1/record/stop":
            code, resp, drop = st.handle_stop(body)
        else:
            code, resp, drop = 404, {"accepted": False, "fail_reason": "NOT_FOUND"}, False
        if drop:
            self._drop()
            return
        self._send_json(code, resp)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass


class MockMiniCam:
    """进程内启动的模拟拍摄端。用法: with MockMiniCam("normal") as m: ..."""

    def __init__(self, mode="normal", host="127.0.0.1", port=0, **kwargs):
        self.state = MockState(mode, **kwargs)
        self.httpd = _Server((host, port), MockHandler)
        self.httpd.mock_state = self.state  # type: ignore[attr-defined]
        self.host = host
        self.port = self.httpd.server_address[1]
        self.state.port = self.port
        self._thread = threading.Thread(target=self.httpd.serve_forever,
                                        kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def stop(self):
        self.state.link_dead = False
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()
            self._thread.join(timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False


MODES = ("normal", "no_permission", "camera_not_bound", "storage_low", "busy",
         "start_timeout", "slow_start", "stop_delay", "stop_drop_first",
         "link_lost_after_start", "file_bad_sha", "file_not_mp4")


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="本地模拟 MiniCam 拍摄端（假录像，仅测通信协议）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--mode", default="normal", choices=MODES)
    parser.add_argument("--slow-start-s", type=float, default=0.0)
    parser.add_argument("--stop-delay-s", type=float, default=0.0)
    parser.add_argument("--auto-stop-factor", type=float, default=None)
    parser.add_argument("--auth-password", default=None,
                        help="模拟 0.7.0+ 鉴权：设置后所有 /v1/* 需要先 login 拿 X-Session-Token")
    args = parser.parse_args(argv)
    server = MockMiniCam(args.mode, host=args.host, port=args.port,
                         slow_start_s=args.slow_start_s, stop_delay_s=args.stop_delay_s,
                         auto_stop_factor=args.auto_stop_factor,
                         auth_password=args.auth_password)
    print("MockMiniCam listening on http://%s:%d mode=%s" % (args.host, server.port, args.mode),
          flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
