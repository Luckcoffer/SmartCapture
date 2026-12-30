# -*- coding: utf-8 -*-
"""计算端实时看画面：在 Termux 里起一个小网页服务，把拍摄端 /v1/preview.jpg 连续转给浏览器。

在计算端手机上：
    python minicam.py --host 10.185.248.58 live --http-port 8080
然后用计算端手机浏览器打开 http://127.0.0.1:8080/ 即可看到拍摄端连续画面。
同一局域网的电脑/其他手机可打开 http://<计算端IP>:8080/（服务默认监听 0.0.0.0，无鉴权，仅限可信局域网）。
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

from minicam_lib import FrameFeed, MiniCamClient, now_ms

HTML_PAGE = """<!doctype html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MiniCam 实时预览</title>
<style>
  html, body { margin: 0; height: 100%; background: #000; color: #ddd; font-family: system-ui, sans-serif; }
  #bar { padding: 6px 10px; font-size: 13px; background: #1b1b1b; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  #msg { color: #f88; }
  #wrap { position: relative; width: 100vw; height: calc(100vh - 34px); display: flex; align-items: center; justify-content: center; overflow: hidden; background: #000; }
  #view { display: block; transform-origin: center center; }
  #hint { position: absolute; left: 8px; bottom: 6px; font-size: 12px; color: #888; }
</style>
</head>
<body>
<div id="bar"><span id="stat">连接中…</span><span id="msg"></span></div>
<div id="wrap"><img id="view" alt="live preview"><div id="hint">实时预览（连续帧，按 rotation 自动旋转）</div></div>
<script>
const view = document.getElementById('view');
const stat = document.getElementById('stat');
const msg = document.getElementById('msg');
const wrap = document.getElementById('wrap');
let meta = {width: 4, height: 3, rotation: 0};
function layout() {
  const W = wrap.clientWidth, H = wrap.clientHeight;
  if (!W || !H) return;
  const r = ((meta.rotation || 0) % 360 + 360) % 360;
  const iw = meta.width || 4, ih = meta.height || 3;
  const rw = (r === 90 || r === 270) ? ih : iw;
  const rh = (r === 90 || r === 270) ? iw : ih;
  const s = Math.min(W / rw, H / rh);
  view.style.width = (iw * s) + 'px';
  view.style.height = (ih * s) + 'px';
  view.style.transform = 'rotate(' + r + 'deg)';
}
window.addEventListener('resize', layout);
function nextFrame() {
  view.onload = () => { setTimeout(nextFrame, 50); };
  view.onerror = () => { setTimeout(nextFrame, 500); };
  view.src = '/frame.jpg?t=' + Date.now();
}
nextFrame();
async function poll() {
  try {
    const r = await fetch('/status.json', {cache: 'no-store'});
    const d = await r.json();
    if (d.last_frame) {
      meta = d.last_frame;
      layout();
      stat.textContent = '相机 ' + (d.ok ? '在线' : '异常') +
        ' | seq ' + d.last_frame.seq +
        ' | ' + d.last_frame.width + 'x' + d.last_frame.height +
        ' | rot ' + d.last_frame.rotation +
        ' | ' + (d.fps_recent || 0) + ' 帧/秒' +
        ' | 帧龄 ' + (d.last_frame_age_ms == null ? '-' : d.last_frame_age_ms) + ' ms';
    } else {
      stat.textContent = '等待画面…';
    }
    msg.textContent = d.error ? ('  ' + d.error) : '';
  } catch (e) {
    msg.textContent = '  本地预览服务连不上';
  }
}
setInterval(poll, 500); poll();
</script>
</body>
</html>
"""


def guess_local_ip(camera_host: str, camera_port: int = 8765) -> Optional[str]:
    """找本机（计算端）去拍摄端时会用的源 IP，用于打印局域网访问地址。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((camera_host, int(camera_port)))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except Exception:
        return None


class LiveHub:
    """后台线程持续取帧，保存最新一帧，给浏览器端提供 /frame.jpg 与 /stream。"""

    def __init__(self, client: MiniCamClient, fps_cap: float = 15.0,
                 status_timeout: float = 2.0, link_lost_polls: int = 3,
                 stale_seconds: float = 2.0):
        self.client = client
        self.fps_cap = max(1.0, float(fps_cap))
        self.status_timeout = float(status_timeout)
        self.link_lost_polls = max(1, int(link_lost_polls))
        self.stale_seconds = float(stale_seconds)
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._jpeg: Optional[bytes] = None
        self._meta: Optional[Dict[str, Any]] = None
        self._counter = 0
        self._frame_ts: deque = deque(maxlen=30)
        self.running = True
        self.frames = 0
        self.sent = 0
        self.link_lost = False
        self.error: Optional[str] = None
        self.last_event: Optional[Dict[str, Any]] = None
        self.started_ms = now_ms()

    def stop(self) -> None:
        with self._cond:
            self.running = False
            self._cond.notify_all()

    def _on_event(self, ev: Dict[str, Any]) -> None:
        with self._lock:
            self.last_event = ev
            name = ev.get("event")
            if name == "link_lost":
                self.link_lost = True
                self.error = ev.get("error") or "LINK_LOST"
            elif name == "preview_unavailable":
                self.error = ev.get("fail_reason") or "preview_unavailable"

    def _set_frame(self, frame: Dict[str, Any]) -> None:
        with self._cond:
            self._jpeg = frame["jpeg"]
            self._meta = {k: frame.get(k) for k in
                          ("seq", "epoch_ms", "mono_ms", "width", "height",
                           "rotation", "ts_wall_ms", "frame_age_ms", "fetch_ms")}
            self._counter += 1
            self.frames += 1
            self._frame_ts.append(frame.get("ts_wall_ms") or now_ms())
            self.link_lost = False
            self.error = None
            self._cond.notify_all()

    def run(self) -> None:
        while self.running:
            feed = FrameFeed(self.client, poll_interval=0.0,
                             status_timeout=self.status_timeout,
                             link_lost_polls=self.link_lost_polls,
                             stale_seconds=self.stale_seconds,
                             on_event=self._on_event)
            try:
                for frame in feed.iter_frames(duration_s=0.0):
                    if not self.running:
                        break
                    self._set_frame(frame)
            except Exception as exc:
                with self._lock:
                    self.error = repr(exc)
            if not self.running:
                break
            with self._lock:
                if feed.link_lost:
                    self.link_lost = True
            time.sleep(0.5)
        with self._cond:
            self._cond.notify_all()

    def wait_frame(self, last_counter: int, timeout: float = 1.0):
        with self._cond:
            if self._counter == last_counter and self.running:
                self._cond.wait(timeout)
            return self._counter, self._jpeg, self._meta

    def latest(self):
        with self._lock:
            return self._counter, self._jpeg, self._meta

    def status(self) -> Dict[str, Any]:
        with self._lock:
            age = (now_ms() - self._meta["ts_wall_ms"]) if self._meta else None
            fps_recent = 0.0
            if len(self._frame_ts) >= 2 and self._frame_ts[-1] > self._frame_ts[0]:
                fps_recent = round((len(self._frame_ts) - 1) * 1000.0 /
                                   (self._frame_ts[-1] - self._frame_ts[0]), 1)
            stale = age is not None and age > self.stale_seconds * 1000
            return {
                "ok": self._jpeg is not None and not self.link_lost and not stale,
                "running": self.running, "link_lost": self.link_lost, "stale": stale,
                "error": ("STALE" if stale else self.error),
                "frames": self.frames, "sent": self.sent, "fps_cap": self.fps_cap,
                "fps_recent": fps_recent, "last_frame": dict(self._meta) if self._meta else None,
                "last_frame_age_ms": age, "last_event": self.last_event,
                "started_epoch_ms": self.started_ms, "now_epoch_ms": now_ms(),
                "frame_url": "/frame.jpg", "stream_url": "/stream",
            }


class _LiveHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    @property
    def hub(self) -> LiveHub:
        return self.server.hub  # type: ignore[attr-defined]

    def _send(self, code: int, data: bytes, ctype: str, extra=None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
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

    def do_GET(self):  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        hub = self.hub
        if path == "/":
            self._send(200, HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/status.json":
            self._send(200, json.dumps(hub.status(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if path == "/frame.jpg":
            _, jpeg, meta = hub.latest()
            if not jpeg:
                self._send(503, json.dumps({"fail_reason": "NO_FRAME"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            extra = {}
            if meta:
                if meta.get("seq") is not None:
                    extra["X-Frame-Seq"] = str(meta.get("seq"))
                if meta.get("rotation") is not None:
                    extra["X-Frame-Rotation"] = str(meta.get("rotation"))
            self._send(200, jpeg, "image/jpeg", extra)
            return
        if path == "/stream":
            self._stream()
            return
        self._send(404, b"not found", "text/plain; charset=utf-8")

    def _stream(self) -> None:
        hub = self.hub
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        last_counter = 0
        last_sent = 0.0
        interval = 1.0 / hub.fps_cap
        try:
            while hub.running:
                counter, jpeg, meta = hub.wait_frame(last_counter, timeout=1.0)
                if counter == last_counter or not jpeg:
                    continue
                now = time.monotonic()
                wait = interval - (now - last_sent)
                if wait > 0:
                    time.sleep(wait)
                part = ("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                        % len(jpeg)).encode("ascii")
                try:
                    self.wfile.write(part)
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    break
                last_counter = counter
                last_sent = time.monotonic()
                with hub._lock:
                    hub.sent += 1
        except Exception:
            pass


class _LiveServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass


class LiveViewServer:
    def __init__(self, client: MiniCamClient, bind: str = "0.0.0.0", port: int = 8080,
                 fps_cap: float = 15.0, status_timeout: float = 2.0,
                 link_lost_polls: int = 3, stale_seconds: float = 2.0):
        self.hub = LiveHub(client, fps_cap=fps_cap, status_timeout=status_timeout,
                           link_lost_polls=link_lost_polls, stale_seconds=stale_seconds)
        self.httpd = _LiveServer((bind, int(port)), _LiveHandler)
        self.httpd.hub = self.hub  # type: ignore[attr-defined]
        self.bind = bind
        self.port = self.httpd.server_address[1]
        self._srv_thread: Optional[threading.Thread] = None
        self._hub_thread: Optional[threading.Thread] = None

    def start(self):
        self._srv_thread = threading.Thread(target=self.httpd.serve_forever,
                                            kwargs={"poll_interval": 0.1}, daemon=True)
        self._srv_thread.start()
        self._hub_thread = threading.Thread(target=self.hub.run, daemon=True)
        self._hub_thread.start()
        return self

    def stop(self) -> None:
        self.hub.stop()
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass
        for th in (self._hub_thread, self._srv_thread):
            if th is not None:
                th.join(timeout=2)


def open_in_termux_browser(url: str) -> bool:
    """Termux 上尝试用 termux-open-url 打开默认浏览器（失败则返回 False）。"""
    opener = shutil.which("termux-open-url") or shutil.which("termux-open")
    if not opener:
        return False
    try:
        subprocess.Popen([opener, url], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False
