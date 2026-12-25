#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Termux 计算端 <-> MiniCam 0.2.0 拍摄端 的通信库（仅标准库）。

契约来源（与 APK 内代码一致）:
  SmartCapture-liuzhiyanzx-/README.md 第 3.3 节
  SmartCapture-liuzhiyanzx-/app/src/main/java/com/recorder/minicam/MainActivity.kt

拍摄端接口（HTTP 明文，默认 8765）:
  GET  /v1/health                 设备/相机/权限/存储/时钟
  GET  /v1/status                 状态机 state + current + last_receipt
  GET  /v1/preview.jpg            JPEG + X-Frame-* 头
  GET  /v1/file?task_id=&segment_id=   下载 mp4 + X-Clip-* 头
  GET  /v1/events?tail=N          事件日志（JSON 行）
  POST /v1/record/start           {request_id, task_id, segment_id, max_duration_ms, precondition}
  POST /v1/record/stop            {request_id, task_id, segment_id}

本库只做“计算端”一侧：发请求、收回执、处理超时/断连、对账、取回并校验原片、
把证据（请求、回执、状态）落到 JSONL。不包含视觉/云台/剪辑。
"""

from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

DEFAULT_PORT = 8765
IFACE_VERSION = "1.0"
RECEIPT_SCHEMA = "recorder-receipt/1.0"
MIN_MAX_DURATION_MS = 5000
MAX_MAX_DURATION_MS = 60000
STORAGE_LOW_BYTES = 500 * 1024 * 1024

_RE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_RE_TASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_RE_SEG_ID = re.compile(r"^[A-Za-z0-9_-]{1,16}$")


def now_ms() -> int:
    return int(time.time() * 1000)


def new_request_id(kind: str = "req") -> str:
    """生成拍摄端可接受的 request_id（[A-Za-z0-9._-]，<=64）。"""
    return "%s-%d-%s" % (kind, now_ms(), uuid.uuid4().hex[:12])


def new_run_id(prefix: str = "run") -> str:
    return "%s-%s-%s" % (prefix, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])


def validate_request_id(value: str) -> None:
    if not isinstance(value, str) or not _RE_REQUEST_ID.match(value):
        raise ValueError("request_id 只允许字母数字和 . _ -，长度 1..64: %r" % (value,))


def validate_task_id(value: str) -> None:
    if not isinstance(value, str) or not _RE_TASK_ID.match(value):
        raise ValueError("task_id 只允许字母数字和 _ -，长度 1..40: %r" % (value,))


def validate_segment_id(value: str) -> None:
    if not isinstance(value, str) or not _RE_SEG_ID.match(value):
        raise ValueError("segment_id 只允许字母数字和 _ -，长度 1..16: %r" % (value,))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class HttpResult:
    status: Optional[int]
    headers: Dict[str, str]
    body: bytes
    error: Optional[str] = None
    error_detail: str = ""
    elapsed_ms: int = 0
    method: str = ""
    path: str = ""

    def json(self) -> Any:
        if not self.body:
            return None
        try:
            return json.loads(self.body.decode("utf-8"))
        except Exception:
            return None

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


class MiniCamClient:
    """MiniCam 拍摄端 HTTP 客户端。所有方法都不抛网络异常，用 HttpResult.error 表达。"""

    def __init__(self, host: str, port: int = DEFAULT_PORT, timeout: float = 5.0,
                 on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
                 password: Optional[str] = None, token: Optional[str] = None,
                 auto_auth: bool = True, device_id: Optional[str] = None,
                 device_name: Optional[str] = None):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.on_event = on_event
        # 拍摄端 0.7.0+：除 /v1/auth/login、/v1/auth/logout 外都需要 X-Session-Token。
        # 0.2.0：没有鉴权，首次请求直接 200，下面这套逻辑不会触发、保持兼容。
        self.password = password if password is not None else os.environ.get("MINICAM_PASSWORD")
        env_token = os.environ.get("MINICAM_TOKEN")
        self.token: Optional[str] = token if token is not None else (env_token or None)
        self.auto_auth = bool(auto_auth)
        self.device_id = (device_id or os.environ.get("MINICAM_DEVICE_ID")
                          or ("termux-" + uuid.uuid4().hex[:12]))
        self.device_name = device_name or os.environ.get("MINICAM_DEVICE_NAME") or "Termux 计算端"
        self._auth_lock = threading.Lock()
        self.login_count = 0

    # ------------------------------------------------------------------ 传输层

    def _emit(self, kind: str, **fields: Any) -> None:
        if self.on_event is None:
            return
        ev = {"kind": kind, "ts_local_ms": now_ms()}
        ev.update(fields)
        try:
            self.on_event(ev)
        except Exception:
            pass

    def request(self, method: str, path: str, json_body: Any = None,
                body_bytes: Optional[bytes] = None, timeout: Optional[float] = None,
                tag: str = "", log_body: bool = True,
                _skip_auth: bool = False) -> HttpResult:
        headers = {"Accept": "*/*", "Connection": "close"}
        token_used = self.token
        if token_used:
            headers["X-Session-Token"] = token_used
        data: Optional[bytes] = None
        req_id = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            if isinstance(json_body, dict):
                req_id = json_body.get("request_id")
        elif body_bytes is not None:
            data = body_bytes
        to = self.timeout if timeout is None else float(timeout)
        t0 = time.monotonic()
        self._emit("request", method=method, path=path, tag=tag, request_id=req_id,
                   body=(json_body if log_body else None), bytes=(len(data) if data else 0))

        status: Optional[int] = None
        resp_headers: Dict[str, str] = {}
        resp_body = b""
        error: Optional[str] = None
        detail = ""
        conn = http.client.HTTPConnection(self.host, self.port, timeout=to)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            status = resp.status
            resp_headers = {str(k).lower(): str(v) for k, v in resp.getheaders()}
            resp_body = resp.read()
        except (socket.timeout, TimeoutError) as exc:
            error, detail = "TIMEOUT", repr(exc)
        except ConnectionRefusedError as exc:
            error, detail = "CONNECTION_REFUSED", repr(exc)
        except socket.gaierror as exc:
            error, detail = "DNS_ERROR", repr(exc)
        except (BrokenPipeError, ConnectionResetError, http.client.RemoteDisconnected) as exc:
            error, detail = "DISCONNECTED", repr(exc)
        except (OSError, http.client.HTTPException) as exc:
            error, detail = "UNREACHABLE", repr(exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass

        elapsed = int((time.monotonic() - t0) * 1000)
        result = HttpResult(status=status, headers=resp_headers, body=resp_body, error=error,
                            error_detail=detail, elapsed_ms=elapsed, method=method, path=path)

        body_log: Any = None
        if log_body:
            ctype = resp_headers.get("content-type", "")
            if status is not None and "json" in ctype and len(resp_body) <= 65536:
                body_log = result.json()
        self._emit("response", method=method, path=path, tag=tag, status=status, error=error,
                   error_detail=detail, elapsed_ms=elapsed, bytes=len(resp_body), body=body_log,
                   body_text=(None if log_body or not resp_body else result.text()[:300]),
                   headers={k: v for k, v in resp_headers.items() if k.startswith("x-")})

        # ---- 0.7.0+ 鉴权：AUTH_REQUIRED 时自动登录一次再重放原请求。
        # SESSION_REPLACED 不自动抢会话（否则两个控制端会互相顶掉）。
        if not _skip_auth and status == 401 and not path.startswith("/v1/auth/"):
            body_json = result.json()
            reason = body_json.get("fail_reason") if isinstance(body_json, dict) else None
            if reason == "AUTH_REQUIRED" and self.auto_auth and self.password:
                lr = None
                ldata = None
                retry_needed = False
                with self._auth_lock:
                    if self.token and self.token != token_used:
                        retry_needed = True
                    else:
                        lr, ldata = self._login(timeout=to)
                        retry_needed = bool(self.token and isinstance(ldata, dict)
                                            and ldata.get("accepted") is True)
                if retry_needed:
                    return self.request(method, path, json_body=json_body,
                                        body_bytes=body_bytes, timeout=timeout,
                                        tag=tag, log_body=log_body, _skip_auth=True)
                if lr is not None:
                    fr = ldata.get("fail_reason") if isinstance(ldata, dict) else None
                    lr.error_detail = "AUTH_LOGIN_FAILED:%s%s" % (
                        fr or lr.status, (" " + lr.error_detail) if lr.error_detail else "")
                    return lr
        return result

    def _login(self, timeout: Optional[float] = None) -> Tuple[HttpResult, Any]:
        body = {"password": self.password or "",
                "device": {"id": self.device_id, "name": self.device_name, "type": "control"}}
        self._emit("auth", action="login_start", device_id=self.device_id,
                   device_name=self.device_name)
        # log_body=False：避免把密码写进 messages.jsonl；返回 token 也不写进日志
        r = self.request("POST", "/v1/auth/login", json_body=body, timeout=timeout,
                         tag="auth", log_body=False, _skip_auth=True)
        data = r.json() if (r.status is not None and r.body) else None
        if (r.error is None and r.status == 200 and isinstance(data, dict)
                and data.get("accepted") is True and data.get("token")):
            self.token = str(data["token"])
            self.login_count += 1
            self._emit("auth", action="login_ok", replaced=data.get("replaced"),
                       single_session=data.get("single_session"))
            return r, data
        fr = data.get("fail_reason") if isinstance(data, dict) else None
        self._emit("auth", action="login_failed", status=r.status, fail_reason=fr)
        return r, data

    def login(self, password: Optional[str] = None,
              timeout: Optional[float] = None) -> Tuple[HttpResult, Any]:
        """主动登录（一般不用手动调；AUTH_REQUIRED 时会自动触发一次）。"""
        if password is not None:
            self.password = password
        with self._auth_lock:
            return self._login(timeout=timeout)

    def logout(self, timeout: Optional[float] = None) -> HttpResult:
        if not self.token:
            return HttpResult(status=None, headers={},
                              body=b'{"accepted":false,"fail_reason":"NO_SESSION"}',
                              error="NO_SESSION", error_detail="no token",
                              elapsed_ms=0, method="POST", path="/v1/auth/logout")
        r = self.request("POST", "/v1/auth/logout", json_body={}, timeout=timeout,
                         tag="auth", log_body=False, _skip_auth=True)
        if r.error is None and r.status == 200:
            self.token = None
        return r

    # ------------------------------------------------------------------ 只读接口

    def health(self, timeout: Optional[float] = None) -> Tuple[HttpResult, Any]:
        r = self.request("GET", "/v1/health", timeout=timeout, tag="health")
        return r, (r.json() if r.status == 200 else None)

    def status(self, timeout: Optional[float] = None) -> Tuple[HttpResult, Any]:
        r = self.request("GET", "/v1/status", timeout=timeout, tag="status")
        return r, (r.json() if r.status == 200 else None)

    def preview(self, timeout: Optional[float] = None) -> Tuple[HttpResult, bytes, Dict[str, Any]]:
        r = self.request("GET", "/v1/preview.jpg", timeout=timeout, tag="preview", log_body=False)
        meta: Dict[str, Any] = {}
        for key, header in (("mono_ms", "x-frame-mono-ms"), ("epoch_ms", "x-frame-epoch-ms"),
                            ("width", "x-frame-width"), ("height", "x-frame-height"),
                            ("seq", "x-frame-seq"), ("rotation", "x-frame-rotation")):
            raw = r.headers.get(header)
            if raw is not None:
                try:
                    meta[key] = int(raw)
                except ValueError:
                    meta[key] = raw
        meta["content_type"] = r.headers.get("content-type", "")
        meta["bytes"] = len(r.body)
        jpeg = r.body if (r.status == 200 and r.headers.get("content-type", "").startswith("image/jpeg")) else b""
        return r, jpeg, meta

    def events(self, tail: int = 200, timeout: Optional[float] = None) -> Tuple[HttpResult, str]:
        tail = max(1, min(2000, int(tail)))
        r = self.request("GET", "/v1/events?tail=%d" % tail, timeout=timeout, tag="events",
                         log_body=False)
        text = r.body.decode("utf-8", "replace") if r.status == 200 else ""
        return r, text

    # ------------------------------------------------------------------ 控制接口

    def start(self, task_id: str, segment_id: str, max_duration_ms: int = 20000,
              precondition: Any = None, request_id: Optional[str] = None,
              timeout: Optional[float] = None) -> Tuple[str, Dict[str, Any], HttpResult, Any]:
        validate_task_id(task_id)
        validate_segment_id(segment_id)
        rid = request_id or new_request_id("start")
        validate_request_id(rid)
        if not isinstance(max_duration_ms, int) or not (MIN_MAX_DURATION_MS <= max_duration_ms <= MAX_MAX_DURATION_MS):
            raise ValueError("max_duration_ms 必须在 %d..%d 之间" % (MIN_MAX_DURATION_MS, MAX_MAX_DURATION_MS))
        body: Dict[str, Any] = {"request_id": rid, "task_id": task_id, "segment_id": segment_id,
                                "max_duration_ms": int(max_duration_ms)}
        if precondition is not None:
            body["precondition"] = precondition
        r = self.request("POST", "/v1/record/start", json_body=body, timeout=timeout, tag="start")
        return rid, body, r, (r.json() if r.status is not None else None)

    def stop(self, task_id: str, segment_id: str, request_id: Optional[str] = None,
             timeout: Optional[float] = None) -> Tuple[str, Dict[str, Any], HttpResult, Any]:
        validate_task_id(task_id)
        validate_segment_id(segment_id)
        rid = request_id or new_request_id("stop")
        validate_request_id(rid)
        body = {"request_id": rid, "task_id": task_id, "segment_id": segment_id}
        r = self.request("POST", "/v1/record/stop", json_body=body, timeout=timeout, tag="stop")
        return rid, body, r, (r.json() if r.status is not None else None)

    # ------------------------------------------------------------------ 取回并校验原片

    def fetch_file(self, task_id: str, segment_id: str, dest_path: os.PathLike,
                   expect_sha256: Optional[str] = None, use_ffprobe: bool = True,
                   timeout: float = 60.0) -> Dict[str, Any]:
        validate_task_id(task_id)
        validate_segment_id(segment_id)
        dest = Path(dest_path)
        path = "/v1/file?task_id=%s&segment_id=%s" % (task_id, segment_id)
        r = self.request("GET", path, timeout=timeout, tag="fetch", log_body=False)
        out: Dict[str, Any] = {
            "ok": False, "fail_reason": None, "http_status": r.status, "error": r.error,
            "error_detail": r.error_detail, "path": str(dest), "written": False,
            "size_bytes": 0, "header_state": r.headers.get("x-clip-state"),
            "header_sha256": r.headers.get("x-clip-sha256"),
            "computed_sha256": None, "sha256_ok": None, "expect_sha256_ok": None,
            "header_duration_ms": _opt_int(r.headers.get("x-clip-duration-ms")),
            "mp4_header_ok": False, "ffprobe_used": False, "ffprobe_ok": None,
            "ffprobe_detail": "", "decode_verified_by": "receipt+ftyp",
        }

        def done(reason: Optional[str]) -> Dict[str, Any]:
            out["ok"] = reason is None
            out["fail_reason"] = reason
            return out

        if r.error is not None:
            return done("FETCH_" + r.error)
        if r.status != 200:
            body = r.json() if r.body else None
            reason = body.get("fail_reason") if isinstance(body, dict) else None
            out["body"] = body
            return done(reason or ("FETCH_HTTP_%s" % r.status))
        if not r.body:
            return done("EMPTY_FILE")

        # 落盘（先 .part 再改名）
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            with open(tmp, "wb") as fh:
                fh.write(r.body)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, dest)
            out["written"] = True
        except Exception as exc:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            out["detail"] = repr(exc)
            return done("FILE_WRITE_FAILED")

        out["size_bytes"] = len(r.body)
        out["computed_sha256"] = sha256_bytes(r.body)
        out["sha256_ok"] = bool(out["header_sha256"]) and out["header_sha256"].lower() == out["computed_sha256"]
        if expect_sha256:
            out["expect_sha256_ok"] = expect_sha256.lower() == out["computed_sha256"]
        out["mp4_header_ok"] = len(r.body) >= 12 and r.body[4:8] == b"ftyp"

        if out["header_state"] != "DONE":
            return done("CLIP_STATE_%s" % (out["header_state"] or "MISSING"))
        if not out["header_sha256"]:
            return done("SHA256_HEADER_MISSING")
        if not out["sha256_ok"]:
            return done("SHA256_MISMATCH")
        if expect_sha256 and not out["expect_sha256_ok"]:
            return done("RECEIPT_SHA256_MISMATCH")
        if out["header_duration_ms"] is None or out["header_duration_ms"] <= 0:
            return done("DURATION_INVALID")
        if not out["mp4_header_ok"]:
            return done("MP4_HEADER_INVALID")

        if use_ffprobe:
            ffprobe = shutil.which("ffprobe")
            if ffprobe:
                out["ffprobe_used"] = True
                out["decode_verified_by"] = "ffprobe"
                try:
                    proc = subprocess.run(
                        [ffprobe, "-v", "error", "-show_entries", "format=duration",
                         "-of", "default=noprint_wrappers=1:nokey=1", str(dest)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                    text = proc.stdout.decode("utf-8", "replace").strip()
                    out["ffprobe_detail"] = (text or proc.stderr.decode("utf-8", "replace")[:300])
                    try:
                        seconds = float(text.splitlines()[0]) if text else 0.0
                    except Exception:
                        seconds = 0.0
                    out["ffprobe_ok"] = proc.returncode == 0 and seconds > 0
                    if not out["ffprobe_ok"]:
                        return done("FFPROBE_FAILED")
                except Exception as exc:
                    out["ffprobe_ok"] = False
                    out["ffprobe_detail"] = repr(exc)
                    return done("FFPROBE_FAILED")
            else:
                out["ffprobe_detail"] = "ffprobe not on PATH; decode_verified_by=receipt+ftyp"
        return done(None)


def _opt_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except Exception:
        return None


class RunLogger:
    """一次运行一套证据文件：messages / receipts / status / timeline / summary。"""

    def __init__(self, run_dir: os.PathLike):
        self.directory = Path(run_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.timeline_records: List[Dict[str, Any]] = []

    def append(self, name: str, obj: Dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=str)
        with self._lock:
            with open(self.directory / name, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def event(self, ev: Dict[str, Any]) -> None:
        if not isinstance(ev, dict):
            return
        rec = dict(ev)
        self.append("messages.jsonl", rec)
        kind = rec.get("kind")
        body = rec.get("body")
        if kind == "response" and isinstance(body, dict) and ("receipt_schema" in body or "accepted" in body):
            self.append("receipts.jsonl", rec)
        if kind == "response" and rec.get("path") == "/v1/status":
            self.append("status.jsonl", rec)
        if kind == "response" and rec.get("path") == "/v1/health":
            self.append("health.jsonl", rec)

    def timeline(self, step: str, **info: Any) -> None:
        rec = {"ts_local_ms": now_ms(), "step": step, "info": info}
        self.timeline_records.append(rec)
        self.append("timeline.jsonl", rec)


def receipt_matches(receipt: Any, task_id: str, segment_id: str) -> bool:
    return (isinstance(receipt, dict) and receipt.get("task_id") == task_id
            and receipt.get("segment_id") == segment_id
            and receipt.get("state") in ("DONE", "FAILED"))


def _wait_last_receipt(client: MiniCamClient, task_id: str, segment_id: str, deadline: float,
                       poll_interval: float, status_timeout: float) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    last_status: Optional[Dict[str, Any]] = None
    while True:
        r, data = client.status(timeout=status_timeout)
        if r.error is None and r.status == 200 and isinstance(data, dict):
            last_status = data
            lr = data.get("last_receipt")
            if receipt_matches(lr, task_id, segment_id):
                return lr, data
        if time.monotonic() >= deadline:
            return None, last_status
        time.sleep(max(0.02, min(poll_interval, deadline - time.monotonic())))


def record_clip(client: MiniCamClient, task_id: str, segment_id: str,
                max_duration_ms: int = 20000, stop_after_ms: Optional[int] = None,
                run_dir: Optional[os.PathLike] = None, logger: Optional[RunLogger] = None,
                precondition: Any = None, use_ffprobe: bool = True,
                poll_interval: float = 0.5, start_timeout: float = 8.0,
                stop_timeout: float = 20.0, status_timeout: float = 2.0,
                link_lost_polls: int = 3, reconcile_timeout: float = 15.0,
                recover_timeout: float = 5.0, fetch_timeout: float = 60.0) -> Dict[str, Any]:
    """录制一个片段并取回校验。返回 summary（同时写 <run_dir>/summary.json）。

    流程: health -> start(幂等) -> 按 stop_after_ms 轮询 status -> stop(幂等) /
    相机自停收尾 -> 回执验收 -> /v1/file 下载 -> sha256 + MP4 + 时长校验。
    任何断连/超时/回执失败都落为 ok=False，绝不把“没确认”当成功。
    """
    if logger is None:
        if run_dir is None:
            raise ValueError("run_dir or logger is required")
        logger = RunLogger(run_dir)
    run_path = Path(run_dir) if run_dir is not None else logger.directory
    run_path.mkdir(parents=True, exist_ok=True)
    client.on_event = logger.event
    if stop_after_ms is None:
        stop_after_ms = max_duration_ms

    summary: Dict[str, Any] = {
        "run_id": run_path.name, "ok": False, "state": "FAILED", "fail_reason": None, "detail": None,
        "task_id": task_id, "segment_id": segment_id,
        "max_duration_ms": max_duration_ms, "stop_after_ms": stop_after_ms,
        "started": False, "start_request_id": None, "stop_request_id": None,
        "start_receipt": None, "stop_receipt": None, "stop_source": None, "auto_stopped": False,
        "health": None, "file": None, "link": {"lost": False}, "warnings": [],
        "started_epoch_ms": None, "finished_epoch_ms": None, "timeline": [], "evidence": {},
    }

    def finish(ok: bool, state: str, fail_reason: Optional[str] = None,
               detail: Optional[str] = None) -> Dict[str, Any]:
        summary["ok"] = ok
        summary["state"] = state
        summary["fail_reason"] = fail_reason
        summary["detail"] = detail
        summary["finished_epoch_ms"] = now_ms()
        logger.timeline("finish", ok=ok, state=state, fail_reason=fail_reason, detail=detail)
        summary["timeline"] = list(logger.timeline_records)
        summary["evidence"] = {
            "run_dir": str(run_path),
            "messages": str(run_path / "messages.jsonl"),
            "receipts": str(run_path / "receipts.jsonl"),
            "status": str(run_path / "status.jsonl"),
            "timeline": str(run_path / "timeline.jsonl"),
            "summary": str(run_path / "summary.json"),
            "camera_events": str(run_path / "camera-events.jsonl"),
            "clip": str(run_path / (segment_id + ".mp4")),
        }
        try:
            (run_path / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        except Exception:
            pass
        return summary

    # ---- 本机参数校验
    try:
        validate_task_id(task_id)
        validate_segment_id(segment_id)
        if not isinstance(max_duration_ms, int) or not (MIN_MAX_DURATION_MS <= max_duration_ms <= MAX_MAX_DURATION_MS):
            raise ValueError("max_duration_ms 必须在 %d..%d 之间" % (MIN_MAX_DURATION_MS, MAX_MAX_DURATION_MS))
        if not isinstance(stop_after_ms, int) or stop_after_ms < 100:
            raise ValueError("stop_after_ms 必须 >= 100")
    except ValueError as exc:
        return finish(False, "FAILED", "INVALID_ARG", str(exc))

    # ---- 1. health：先确认链路可达
    logger.timeline("health")
    hr, health = client.health(timeout=status_timeout)
    summary["health"] = health if isinstance(health, dict) else None
    if hr.error is not None:
        reason = "CAMERA_TIMEOUT" if hr.error == "TIMEOUT" else "CAMERA_UNREACHABLE"
        return finish(False, "FAILED", reason, hr.error_detail or hr.error)
    if hr.status != 200 or not isinstance(health, dict):
        return finish(False, "FAILED", "HEALTH_HTTP_%s" % hr.status, hr.text()[:200])
    if health.get("ok") is not True:
        return finish(False, "FAILED", "HEALTH_NOT_OK", None)
    app_info = health.get("app") or {}
    if app_info.get("interface_version") != IFACE_VERSION:
        summary["warnings"].append("interface_version=%r expected=%r" % (
            app_info.get("interface_version"), IFACE_VERSION))
    camera_info = health.get("camera") or {}
    if camera_info.get("bound") is not True:
        summary["warnings"].append("camera.bound=false (start should be rejected by device)")
    permission = health.get("permission") or {}
    if permission.get("camera") is not True:
        summary["warnings"].append("permission.camera!=true (start should be rejected with PERMISSION_DENIED)")
    free_bytes = health.get("storage_free_bytes")
    if isinstance(free_bytes, int) and 0 <= free_bytes < STORAGE_LOW_BYTES:
        summary["warnings"].append("storage_free_bytes<500MB (start should be rejected with STORAGE_LOW)")

    # ---- 2. start：以设备回执的 state==RECORDING 为准，不以 accepted 为准
    start_rid = new_request_id("start")
    summary["start_request_id"] = start_rid
    summary["started_epoch_ms"] = now_ms()
    logger.timeline("start_request", request_id=start_rid, max_duration_ms=max_duration_ms)
    _, _, sr, sdata = client.start(task_id, segment_id, max_duration_ms=max_duration_ms,
                                   precondition=precondition, request_id=start_rid,
                                   timeout=start_timeout)
    summary["start_receipt"] = sdata if isinstance(sdata, dict) else None

    started = False
    if sr.error is None and sr.status == 200 and isinstance(sdata, dict) \
            and sdata.get("accepted") is True and sdata.get("state") == "RECORDING":
        started = True
    elif sr.error is not None or (sr.status == 200 and isinstance(sdata, dict)
                                  and sdata.get("accepted") is True and sdata.get("state") == "STARTING"):
        # 链路异常或 STARTING：同一 request_id 幂等重发一次，再用 /status 对账
        if sr.error is not None:
            logger.timeline("start_link_error", error=sr.error, detail=sr.error_detail)
        else:
            logger.timeline("start_pending", state=sdata.get("state"))
        # 幂等重发（拍摄端 processed 表保证同一 request_id 不会二次开录）
        _, _, rr, rdata = client.start(task_id, segment_id, max_duration_ms=max_duration_ms,
                                       precondition=precondition, request_id=start_rid,
                                       timeout=min(start_timeout, 2.0))
        if isinstance(rdata, dict):
            summary["start_receipt"] = rdata
        if rr.error is None and rr.status == 200 and isinstance(rdata, dict) \
                and rdata.get("accepted") is True and rdata.get("state") in ("RECORDING", "STARTING"):
            started = True
        elif rr.error is None and rr.status != 200 and rr.status != 409 and isinstance(rdata, dict) \
                and rdata.get("fail_reason"):
            return finish(False, "FAILED", rdata.get("fail_reason"), "start retry rejected")
        else:
            deadline = time.monotonic() + start_timeout
            last_status = None
            while True:
                tr, td = client.status(timeout=status_timeout)
                if tr.error is None and tr.status == 200 and isinstance(td, dict):
                    last_status = td
                    st = td.get("state")
                    cur = td.get("current") or {}
                    lr = td.get("last_receipt")
                    same = cur.get("task_id") == task_id and cur.get("segment_id") == segment_id
                    if st in ("STARTING", "RECORDING") and same:
                        started = True
                        break
                    if st == "FINALIZING" and same:
                        started = True
                        break
                    if st in ("DONE", "FAILED") and receipt_matches(lr, task_id, segment_id):
                        if st == "DONE":
                            started = True
                        else:
                            return finish(False, "FAILED", (lr or {}).get("fail_reason") or "RECORD_FAILED",
                                          "camera finalized FAILED after start")
                        break
                    if st == "RECORDING" and cur and not same:
                        return finish(False, "FAILED", "CAMERA_BUSY_OTHER_TASK",
                                      "camera is recording another task/segment")
                if time.monotonic() >= deadline:
                    break
                time.sleep(max(0.02, poll_interval))
            if not started:
                if last_status is None:
                    return finish(False, "FAILED", "LINK_LOST_START_UNKNOWN",
                                  "start timed out and /v1/status never answered; recording state unknown")
                return finish(False, "FAILED", "START_TIMEOUT",
                              "camera never reported RECORDING for this task/segment")
    else:
        reason = (sdata or {}).get("fail_reason") if isinstance(sdata, dict) else None
        return finish(False, "FAILED", reason or ("START_HTTP_%s" % sr.status), (sr.text() or "")[:200])

    if not started:
        return finish(False, "FAILED", "START_TIMEOUT", "camera never confirmed RECORDING")
    summary["started"] = True
    logger.timeline("started", request_id=start_rid)

    # ---- 3. 录制等待：轮询 status，发现自停/断连
    rec_t0 = time.monotonic()
    deadline_wait = rec_t0 + max(0.0, stop_after_ms / 1000.0)
    consecutive_fail = 0
    link_lost = False
    auto_receipt: Optional[Dict[str, Any]] = None
    state_at_end: Optional[str] = None
    while time.monotonic() < deadline_wait:
        remaining = deadline_wait - time.monotonic()
        time.sleep(max(0.02, min(poll_interval, remaining)))
        tr, td = client.status(timeout=status_timeout)
        if tr.error is not None or tr.status != 200 or not isinstance(td, dict):
            consecutive_fail += 1
            if consecutive_fail >= link_lost_polls:
                link_lost = True
                summary["link"] = {"lost": True, "at_ms": now_ms(),
                                   "consecutive_failures": consecutive_fail,
                                   "error": tr.error or ("HTTP_%s" % tr.status)}
                logger.timeline("link_lost", consecutive_failures=consecutive_fail,
                                error=tr.error or ("HTTP_%s" % tr.status))
                break
            continue
        consecutive_fail = 0
        st = td.get("state")
        cur = td.get("current") or {}
        lr = td.get("last_receipt")
        state_at_end = st
        same = cur.get("task_id") == task_id and cur.get("segment_id") == segment_id
        if st in ("STARTING", "RECORDING"):
            if cur and not same:
                return finish(False, "FAILED", "STATE_CHANGED", "camera now records another task/segment")
            continue
        if st == "FINALIZING":
            if cur and not same:
                return finish(False, "FAILED", "STATE_CHANGED", "camera finalizes another task/segment")
            logger.timeline("camera_finalizing")
            break
        if st in ("DONE", "FAILED"):
            if receipt_matches(lr, task_id, segment_id):
                auto_receipt = lr
                logger.timeline("camera_auto_stopped", state=st)
                break
            return finish(False, "FAILED", "STATE_CHANGED",
                          "camera state %s without matching receipt" % st)
        if st == "IDLE":
            return finish(False, "FAILED", "STATE_CHANGED", "camera returned to IDLE without matching receipt")

    # ---- 3b. 断连：结果一律不判成功；尽力重连并停止，但最终状态仍是 FAILED
    if link_lost:
        recover_deadline = time.monotonic() + max(0.0, recover_timeout)
        recovered: Optional[Dict[str, Any]] = None
        recover_source: Optional[str] = None
        recover_rid: Optional[str] = None
        stop_attempted = False
        while time.monotonic() < recover_deadline:
            time.sleep(max(0.02, min(poll_interval, 0.2)))
            tr, td = client.status(timeout=status_timeout)
            if tr.error is not None or tr.status != 200 or not isinstance(td, dict):
                continue
            st = td.get("state")
            lr = td.get("last_receipt")
            if st in ("DONE", "FAILED") and receipt_matches(lr, task_id, segment_id):
                recovered, recover_source = lr, "status_after_link_lost"
                break
            if st == "RECORDING" and not stop_attempted:
                stop_attempted = True
                recover_rid = new_request_id("stop-recover")
                logger.timeline("recover_stop_request", request_id=recover_rid)
                _, _, rr, rdata = client.stop(task_id, segment_id, request_id=recover_rid,
                                              timeout=stop_timeout)
                if rr.error is None and rr.status == 200 and isinstance(rdata, dict) \
                        and rdata.get("state") in ("DONE", "FAILED"):
                    recovered, recover_source = rdata, "stop_after_link_lost"
                    break
        if recovered is not None:
            summary["stop_receipt"] = recovered
            summary["stop_request_id"] = recover_rid or recovered.get("request_id")
            summary["stop_source"] = recover_source
            summary["link"]["recovered_stop"] = True
        return finish(False, "FAILED", "LINK_LOST_DURING_RECORDING",
                      "status polling lost the link for %d consecutive tries; result not accepted"
                      % link_lost_polls)

    # ---- 4. stop / 自停收尾
    receipt: Optional[Dict[str, Any]] = None
    stop_source: Optional[str] = None
    if auto_receipt is not None:
        receipt, stop_source = auto_receipt, "status_last_receipt"
    elif state_at_end == "FINALIZING":
        lr, _ = _wait_last_receipt(client, task_id, segment_id,
                                   time.monotonic() + reconcile_timeout,
                                   poll_interval, status_timeout)
        if lr is None:
            return finish(False, "FAILED", "FINALIZE_TIMEOUT",
                          "camera stayed FINALIZING; no matching receipt")
        receipt, stop_source = lr, "status_last_receipt"
    else:
        stop_rid = new_request_id("stop")
        summary["stop_request_id"] = stop_rid
        logger.timeline("stop_request", request_id=stop_rid)
        _, _, sr2, sdata2 = client.stop(task_id, segment_id, request_id=stop_rid,
                                        timeout=stop_timeout)
        if sr2.error is None and sr2.status == 200 and isinstance(sdata2, dict) \
                and sdata2.get("state") in ("DONE", "FAILED"):
            receipt, stop_source = sdata2, "stop_api"
        elif sr2.error is not None:
            logger.timeline("stop_link_error", error=sr2.error, detail=sr2.error_detail)
            time.sleep(max(0.02, min(poll_interval, 0.5)))
            _, _, rr2, rd2 = client.stop(task_id, segment_id, request_id=stop_rid,
                                         timeout=stop_timeout)
            if rr2.error is None and rr2.status == 200 and isinstance(rd2, dict) \
                    and rd2.get("state") in ("DONE", "FAILED"):
                receipt, stop_source = rd2, "stop_api_retry"
            else:
                lr, _ = _wait_last_receipt(client, task_id, segment_id,
                                           time.monotonic() + reconcile_timeout,
                                           poll_interval, status_timeout)
                if lr is not None:
                    receipt, stop_source = lr, "status_last_receipt"
                    summary["link"]["lost_during_stop"] = True
                else:
                    reason = "STOP_TIMEOUT_UNKNOWN" if sr2.error == "TIMEOUT" else "STOP_LINK_UNKNOWN"
                    return finish(False, "FAILED", reason, sr2.error_detail or sr2.error)
        elif sr2.status in (409, 504) and isinstance(sdata2, dict) \
                and sdata2.get("fail_reason") in ("NOT_RECORDING", "FINALIZE_TIMEOUT"):
            logger.timeline("stop_rejected", fail_reason=sdata2.get("fail_reason"))
            lr, _ = _wait_last_receipt(client, task_id, segment_id,
                                       time.monotonic() + reconcile_timeout,
                                       poll_interval, status_timeout)
            if lr is None:
                return finish(False, "FAILED", sdata2.get("fail_reason"), (sr2.text() or "")[:200])
            receipt, stop_source = lr, "status_last_receipt"
        else:
            reason = (sdata2 or {}).get("fail_reason") if isinstance(sdata2, dict) else None
            return finish(False, "FAILED", reason or ("STOP_HTTP_%s" % sr2.status), (sr2.text() or "")[:200])

    summary["stop_receipt"] = receipt
    summary["stop_source"] = stop_source
    if not isinstance(receipt, dict):
        return finish(False, "FAILED", "NO_STOP_RECEIPT", None)
    if receipt.get("task_id") != task_id or receipt.get("segment_id") != segment_id:
        return finish(False, "FAILED", "RECEIPT_ID_MISMATCH", "receipt task/segment != request")
    summary["auto_stopped"] = bool(receipt.get("auto_stopped"))
    if receipt.get("accepted") is not True:
        return finish(False, "FAILED", "RECEIPT_NOT_ACCEPTED", None)
    if receipt.get("state") != "DONE":
        return finish(False, "FAILED", receipt.get("fail_reason") or "RECORD_FAILED", None)
    fm = receipt.get("file")
    if not isinstance(fm, dict) or not fm.get("name"):
        return finish(False, "FAILED", "RECEIPT_FILE_MISSING", None)
    if fm.get("decodable") is False:
        return finish(False, "FAILED", "FINAL_FILE_NOT_DECODABLE", None)
    rec_dur = fm.get("duration_ms")
    if isinstance(rec_dur, (int, float)) and rec_dur <= 0:
        return finish(False, "FAILED", "FINAL_DURATION_INVALID", None)
    logger.timeline("receipt_done", stop_source=stop_source, auto_stopped=summary["auto_stopped"])

    # ---- 5. 下载原片并核对回执
    clip_path = run_path / (segment_id + ".mp4")
    fres = client.fetch_file(task_id, segment_id, clip_path, expect_sha256=fm.get("sha256"),
                             use_ffprobe=use_ffprobe, timeout=fetch_timeout)
    summary["file"] = fres
    if not fres.get("ok"):
        return finish(False, "FAILED", fres.get("fail_reason") or "FILE_VERIFY_FAILED", None)
    if isinstance(fm.get("size_bytes"), int) and fres.get("size_bytes") != fm.get("size_bytes"):
        return finish(False, "FAILED", "FILE_SIZE_MISMATCH",
                      "receipt=%s downloaded=%s" % (fm.get("size_bytes"), fres.get("size_bytes")))
    if isinstance(rec_dur, (int, float)) and rec_dur > 0 and stop_after_ms \
            and rec_dur + 500 < stop_after_ms and not summary["auto_stopped"]:
        summary["warnings"].append("clip duration %sms shorter than stop_after_ms=%s"
                                   % (rec_dur, stop_after_ms))

    # 拍摄端事件日志（尽力而为，不影响本次结果）
    er, etext = client.events(tail=2000, timeout=status_timeout)
    if er.error is None and er.status == 200:
        try:
            (run_path / "camera-events.jsonl").write_text(
                etext if (not etext or etext.endswith("\n")) else etext + "\n", encoding="utf-8")
        except Exception:
            pass
    else:
        summary["warnings"].append("camera events fetch failed: %s" % (er.error or er.status))

    return finish(True, "DONE", None, None)


def watch(client: MiniCamClient, run_dir: os.PathLike, logger: Optional[RunLogger] = None,
          duration_s: float = 10.0, interval: float = 1.0, want_preview: bool = True,
          status_timeout: float = 2.0, link_lost_polls: int = 3,
          preview_stall_polls: int = 3) -> Dict[str, Any]:
    """周期 health+status(+preview) 采样，检测断连与预览帧停滞；写 heartbeat.jsonl。"""
    if logger is None:
        logger = RunLogger(run_dir)
    run_path = Path(logger.directory)
    client.on_event = logger.event
    start_wall_ms = now_ms()
    start = time.monotonic()
    end = start + max(0.0, duration_s)
    total = ok_samples = fail_samples = 0
    consecutive_fail = 0
    link_lost = False
    link_lost_at_ms: Optional[int] = None
    preview_error_samples = 0
    prev_seq: Optional[int] = None
    stall = 0
    preview_stalled = False
    stopped_early = False

    while time.monotonic() < end:
        total += 1
        sample: Dict[str, Any] = {"ts_local_ms": now_ms(), "index": total,
                                  "elapsed_ms": int((time.monotonic() - start) * 1000)}
        hr, health = client.health(timeout=status_timeout)
        sr, status = client.status(timeout=status_timeout)
        conn_ok = (hr.error is None and hr.status == 200 and isinstance(health, dict)
                   and sr.error is None and sr.status == 200 and isinstance(status, dict))
        if conn_ok:
            ok_samples += 1
            consecutive_fail = 0
            sample["state"] = status.get("state")
            sample["camera"] = (health.get("camera") or {})
            sample["permission"] = (health.get("permission") or {})
            sample["storage_free_bytes"] = status.get("storage_free_bytes")
            sample["health_ok"] = True
        else:
            fail_samples += 1
            consecutive_fail += 1
            sample["health_ok"] = False
            sample["error"] = hr.error or sr.error or ("HTTP_%s" % (hr.status or sr.status))
            sample["health_http"] = hr.status
            sample["status_http"] = sr.status
        if want_preview:
            pr, jpeg, meta = client.preview(timeout=status_timeout)
            pinfo: Dict[str, Any] = {"http_status": pr.status, "error": pr.error,
                                     "bytes": len(jpeg)}
            for k in ("seq", "width", "height", "rotation", "epoch_ms", "mono_ms"):
                if k in meta:
                    pinfo[k] = meta[k]
            sample["preview"] = pinfo
            if pr.error is None and pr.status == 200 and jpeg and isinstance(meta.get("seq"), int):
                seq = meta["seq"]
                if prev_seq is not None and seq == prev_seq:
                    stall += 1
                else:
                    stall = 0
                prev_seq = seq
                pinfo["stalled_polls"] = stall
                if stall >= preview_stall_polls:
                    preview_stalled = True
            elif pr.error is not None:
                preview_error_samples += 1
            elif pr.status == 503:
                stall += 1
                if stall >= preview_stall_polls:
                    preview_stalled = True
        logger.append("heartbeat.jsonl", sample)
        if consecutive_fail >= link_lost_polls:
            link_lost = True
            link_lost_at_ms = now_ms()
            logger.timeline("link_lost", consecutive_failures=consecutive_fail)
            stopped_early = True
            break
        if preview_stalled:
            logger.timeline("preview_stalled", stalled_polls=stall)
            stopped_early = True
            break
        remaining = end - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))

    ok = (not link_lost) and (not (want_preview and preview_stalled))
    summary = {
        "ok": ok, "run_id": run_path.name, "samples": total, "ok_samples": ok_samples,
        "fail_samples": fail_samples, "link_lost": link_lost, "link_lost_at_ms": link_lost_at_ms,
        "preview_requested": want_preview, "preview_stalled": preview_stalled,
        "preview_error_samples": preview_error_samples, "stopped_early": stopped_early,
        "started_epoch_ms": start_wall_ms, "finished_epoch_ms": now_ms(),
        "evidence": {"heartbeat": str(run_path / "heartbeat.jsonl"),
                     "messages": str(run_path / "messages.jsonl"),
                     "summary": str(run_path / "summary.json")},
    }
    logger.timeline("watch_finish", ok=ok, link_lost=link_lost, preview_stalled=preview_stalled)
    try:
        (run_path / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass
    return summary


# ---------------------------------------------------------------------- 连续取帧（只负责帧与时间戳）

class FrameFeed:
    """连续从拍摄端拉最新预览帧，按 X-Frame-Seq 去重。

    只负责传输层：帧本身的字节、seq、时间戳、宽高、旋转角、帧龄、耗时。
    识别、置信度、构图门控、丢目标策略都由使用帧的模块自己实现。
    网络/预览异常以 on_event 回调表达（dict，kind="event" 或 "frame"）。
    """

    def __init__(self, client: MiniCamClient, poll_interval: float = 0.0,
                 status_timeout: float = 2.0, link_lost_polls: int = 3,
                 stale_seconds: float = 2.0,
                 on_event: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.client = client
        self.poll_interval = max(0.0, float(poll_interval))
        self.status_timeout = float(status_timeout)
        self.link_lost_polls = max(1, int(link_lost_polls))
        self.stale_seconds = float(stale_seconds)
        self.on_event = on_event
        self.polls = 0
        self.frames_new = 0
        self.frames_duplicate = 0
        self.preview_errors = 0
        self.fetch_ms_total = 0
        self.consecutive_fail = 0
        self.link_lost = False
        self.clock_offset_ms: Optional[int] = None
        # 用一次 health 估设备时钟偏移，让帧龄可选可信；失败不影响取帧
        try:
            hr, health = client.health(timeout=self.status_timeout)
            if hr.error is None and hr.status == 200 and isinstance(health, dict):
                self.clock_offset_ms = int(health["clock"]["epoch_ms"]) - now_ms()
        except Exception:
            self.clock_offset_ms = None
        self._last_seq: Any = None
        self._last_new_mono: Optional[float] = None
        self._stale_flag = False

    def _emit(self, ev_type: str, **fields: Any) -> None:
        if self.on_event is None:
            return
        ev = {"kind": "event", "event": ev_type, "ts_wall_ms": now_ms()}
        ev.update(fields)
        try:
            self.on_event(ev)
        except Exception:
            pass

    def _sleep(self) -> None:
        if self.poll_interval > 0:
            time.sleep(self.poll_interval)

    def _maybe_stale(self, now_mono: float) -> None:
        if self._last_new_mono is None:
            return
        if (now_mono - self._last_new_mono) > self.stale_seconds and not self._stale_flag:
            self._stale_flag = True
            self._emit("preview_stale",
                       since_last_new_ms=int((now_mono - self._last_new_mono) * 1000))

    def iter_frames(self, duration_s: float = 0.0, max_frames: Optional[int] = None):
        """生成器：只 yield 新帧 dict。duration_s<=0 表示一直运行到断连/调用方停止。"""
        end_mono = time.monotonic() + duration_s if (duration_s and duration_s > 0) else None
        while True:
            if end_mono is not None and time.monotonic() >= end_mono:
                return
            self.polls += 1
            r, jpeg, meta = self.client.preview(timeout=self.status_timeout)
            now_mono = time.monotonic()
            recv_wall = now_ms()

            if r.error is not None:
                self.preview_errors += 1
                self.consecutive_fail += 1
                self._emit("preview_link_error", error=r.error, detail=r.error_detail)
                if self.consecutive_fail >= self.link_lost_polls:
                    self.link_lost = True
                    self._emit("link_lost", consecutive_failures=self.consecutive_fail,
                               error=r.error, detail=r.error_detail)
                    return
                self._sleep()
                continue
            self.consecutive_fail = 0

            if r.status != 200 or not jpeg:
                self.preview_errors += 1
                body = r.json() if r.body else None
                reason = body.get("fail_reason") if isinstance(body, dict) else None
                self._emit("preview_unavailable", http_status=r.status, fail_reason=reason)
                self._maybe_stale(now_mono)
                self._sleep()
                continue

            seq = meta.get("seq")
            if seq is not None and self._last_seq is not None and seq == self._last_seq:
                self.frames_duplicate += 1
                self._maybe_stale(now_mono)
                self._sleep()
                continue

            if seq is not None:
                self._last_seq = seq
            self._last_new_mono = now_mono
            if self._stale_flag:
                self._stale_flag = False
                self._emit("preview_resumed", frame_seq=seq)

            frame_epoch = meta.get("epoch_ms")
            frame_age_ms = None
            if self.clock_offset_ms is not None and isinstance(frame_epoch, int):
                frame_age_ms = max(0, recv_wall + self.clock_offset_ms - frame_epoch)

            self.frames_new += 1
            self.fetch_ms_total += r.elapsed_ms
            frame = {
                "kind": "frame",
                "seq": seq,
                "epoch_ms": frame_epoch,
                "mono_ms": meta.get("mono_ms"),
                "width": meta.get("width"),
                "height": meta.get("height"),
                "rotation": meta.get("rotation"),
                "jpeg": jpeg,
                "jpeg_bytes": len(jpeg),
                "fetch_ms": r.elapsed_ms,
                "ts_wall_ms": recv_wall,
                "frame_age_ms": frame_age_ms,
            }
            yield frame
            if max_frames is not None and self.frames_new >= max_frames:
                return
            self._sleep()


def iter_frames(client: MiniCamClient, duration_s: float = 0.0, poll_interval: float = 0.0,
                status_timeout: float = 2.0, link_lost_polls: int = 3,
                stale_seconds: float = 2.0, max_frames: Optional[int] = None,
                on_event: Optional[Callable[[Dict[str, Any]], None]] = None):
    """最简单的连续取帧入口（给识别/门控模块用）：

        from minicam_lib import MiniCamClient, iter_frames
        client = MiniCamClient("10.185.248.58")
        for frame in iter_frames(client, duration_s=30):
            # frame["jpeg"] 是 JPEG 字节，frame["epoch_ms"/"seq"/"rotation"] 等是元数据
            result = your_detect(frame["jpeg"], frame)

    - 只 yield 新帧（按 X-Frame-Seq 去重）；重复帧不会交给你。
    - 传输层事件（preview_link_error/preview_unavailable/preview_stale/preview_resumed/link_lost）
      通过 on_event(dict) 回调；连续 link_lost_polls 次失败后生成器结束。
    - 不做识别、置信度、构图就绪、丢目标策略；这些由使用方实现。
    - duration_s<=0 表示一直运行到断连、max_frames 或调用方 break。
    """
    feed = FrameFeed(client, poll_interval=poll_interval, status_timeout=status_timeout,
                     link_lost_polls=link_lost_polls, stale_seconds=stale_seconds,
                     on_event=on_event)
    yield from feed.iter_frames(duration_s=duration_s, max_frames=max_frames)


def observe(client: MiniCamClient, run_dir: Optional[os.PathLike] = None,
            logger: Optional[RunLogger] = None, duration_s: float = 10.0,
            poll_interval: float = 0.0, status_timeout: float = 2.0,
            link_lost_polls: int = 3, stale_seconds: float = 2.0,
            save_frames: bool = True, max_frames: Optional[int] = None,
            progress: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """连续取帧并落盘，供其他人离线/在线消费（不做识别与门控）。

    证据目录:
      frames/frame-000001.jpg ...   每个新帧一张 JPEG（save_frames=True）
      frames.jsonl                  每帧一条索引：seq/时间戳/宽高/旋转/路径/jpeg_bytes/fetch_ms/frame_age_ms
      events.jsonl                  传输层事件（preview_link_error/preview_unavailable/preview_stale/preview_resumed/link_lost/stopped_by_user）
      messages.jsonl                所有 HTTP 请求/响应（RunLogger）
      summary.json                  传输统计：fps_new_frames/avg_fetch_ms/frames_new/frames_duplicate/link_lost 等
    """
    if logger is None:
        if run_dir is None:
            raise ValueError("run_dir or logger is required")
        logger = RunLogger(run_dir)
    run_path = Path(run_dir) if run_dir is not None else logger.directory
    run_path.mkdir(parents=True, exist_ok=True)
    client.on_event = logger.event
    frames_dir = run_path / "frames"
    if save_frames:
        frames_dir.mkdir(parents=True, exist_ok=True)

    def log_event(ev: Dict[str, Any]) -> None:
        logger.append("events.jsonl", ev)

    start_wall_ms = now_ms()
    start_mono = time.monotonic()
    logger.append("events.jsonl", {"kind": "event", "event": "observe_start",
                                   "ts_wall_ms": start_wall_ms, "duration_s": duration_s})
    feed = FrameFeed(client, poll_interval=poll_interval, status_timeout=status_timeout,
                     link_lost_polls=link_lost_polls, stale_seconds=stale_seconds,
                     on_event=log_event)
    stopped_by_user = False
    frames_saved = 0
    try:
        for frame in feed.iter_frames(duration_s=duration_s, max_frames=max_frames):
            index = feed.frames_new
            rec = {k: v for k, v in frame.items() if k != "jpeg"}
            rec["index"] = index
            if save_frames:
                dest = frames_dir / ("frame-%06d.jpg" % index)
                dest.write_bytes(frame["jpeg"])
                rec["saved"] = str(dest)
                frames_saved += 1
            else:
                rec["saved"] = None
            logger.append("frames.jsonl", rec)
            if progress is not None:
                try:
                    progress(rec)
                except Exception:
                    pass
    except KeyboardInterrupt:
        stopped_by_user = True
        logger.append("events.jsonl", {"kind": "event", "event": "stopped_by_user",
                                       "ts_wall_ms": now_ms()})

    elapsed = max(0.0, time.monotonic() - start_mono)
    fail_reason: Optional[str] = None
    if feed.link_lost:
        fail_reason = "LINK_LOST"
    elif feed.frames_new == 0:
        fail_reason = "NO_PREVIEW" if feed.preview_errors else "NO_NEW_FRAMES"
    ok = fail_reason is None
    summary = {
        "ok": ok, "state": "DONE" if ok else "FAILED", "fail_reason": fail_reason,
        "run_id": run_path.name, "elapsed_s": round(elapsed, 3),
        "duration_s_requested": duration_s, "polls": feed.polls,
        "frames_new": feed.frames_new, "frames_duplicate": feed.frames_duplicate,
        "preview_errors": feed.preview_errors, "frames_saved": frames_saved,
        "fps_new_frames": round(feed.frames_new / elapsed, 2) if elapsed > 0 else 0.0,
        "avg_fetch_ms": (round(feed.fetch_ms_total / feed.frames_new, 1)
                         if feed.frames_new else None),
        "clock_offset_ms": feed.clock_offset_ms,
        "link_lost": feed.link_lost, "stopped_by_user": stopped_by_user,
        "warnings": ([] if feed.clock_offset_ms is not None
                     else ["health unavailable or no clock; frame_age_ms is null"]),
        "started_epoch_ms": start_wall_ms, "finished_epoch_ms": now_ms(),
        "evidence": {"run_dir": str(run_path),
                     "frames_dir": str(frames_dir) if save_frames else None,
                     "frames_index": str(run_path / "frames.jsonl"),
                     "events": str(run_path / "events.jsonl"),
                     "messages": str(run_path / "messages.jsonl"),
                     "summary": str(run_path / "summary.json")},
    }
    logger.timeline("observe_finish", ok=ok, fail_reason=fail_reason,
                    frames_new=feed.frames_new, link_lost=feed.link_lost)
    try:
        (run_path / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass
    return summary
