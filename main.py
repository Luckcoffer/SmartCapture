#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拍摄端控制台 —— 方案 C「工程终端」界面，全中文。

连接手机拍摄端（MiniCam，接口 1.0）：探活、状态机、预览、开始/停止录制、
拉片并校验摘要与时长、记台账、连跑多轮统计时延。
没有真机时可点【演示模式】使用内置模拟设备试用。
"""
import argparse
import csv
import html
import http.client
import json
import math
import os
import re
import socket
import sys
import threading
import time
import uuid
from datetime import datetime
from urllib.parse import quote

from PySide6.QtCore import Qt, QThread, QTimer, Signal, QRectF, QPointF, QSize, QUrl, QObject
from PySide6.QtGui import (QColor, QPainter, QPen, QPixmap, QFont, QDesktopServices,
                           QBrush, QImage, QTransform, QIcon)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QFrame, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout, QHBoxLayout, QGridLayout, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QProgressBar, QSpinBox,
                               QCheckBox, QSizePolicy, QAbstractItemView, QMessageBox)

import clipcheck
from sim_device import 模拟设备

# ---------------------------------------------------------------- 常量与文案

BG = "#121418"
PANEL = "#171a1f"
PANEL2 = "#1d2128"
BORDER = "#282e37"
TEXT = "#d5dbe3"
MUTED = "#7b8794"

STATE_CN = {"IDLE": "空闲", "STARTING": "启动中", "RECORDING": "录制中",
            "FINALIZING": "收尾中", "DONE": "已完成", "FAILED": "失败"}
STATE_KIND = {"IDLE": "gray", "STARTING": "amber", "RECORDING": "red",
              "FINALIZING": "amber", "DONE": "green", "FAILED": "red"}
STATE_COLOR = {"IDLE": "#9aa6b4", "STARTING": "#e0ad4a", "RECORDING": "#f28383",
               "FINALIZING": "#e0ad4a", "DONE": "#56c77e", "FAILED": "#f28383"}
PILL = {"gray": ("#232832", "#9aa6b4"), "red": ("#3a1f22", "#f28383"),
        "green": ("#1a3325", "#56c77e"), "amber": ("#372e1c", "#e0ad4a"),
        "blue": ("#1c2a41", "#6aa9f5")}
BRAND_CN = {"Xiaomi": "小米", "Redmi": "红米", "HUAWEI": "华为", "HONOR": "荣耀",
            "OPPO": "OPPO", "vivo": "vivo", "OnePlus": "一加", "samsung": "三星",
            "realme": "真我", "MEIZU": "魅族", "Xiaomi": "小米"}
FAIL_CN = {
    "BAD_JSON": "请求格式不对", "INVALID_ARG": "参数不合法",
    "PERMISSION_DENIED": "手机未授权相机", "CAMERA_NOT_BOUND": "相机未绑定",
    "ALREADY_RECORDING": "手机已在录制中", "NOT_RECORDING": "手机当前没有在录制",
    "SEGMENT_EXISTS": "同名片段已存在，请换任务编号或片段编号",
    "STORAGE_LOW": "手机存储不足", "START_TIMEOUT": "启动超时",
    "FINALIZE_TIMEOUT": "收尾超时", "FINALIZE_ERROR": "收尾出错",
    "NO_VALID_DATA": "片段太短，没有有效画面", "STORAGE_FULL": "录制中存储写满",
    "CAMERA_IN_USE": "相机被其他程序占用", "SOURCE_INACTIVE": "视频源失效",
    "FILE_MISSING": "文件不存在", "FILE_EMPTY": "文件为空", "NOT_DECODABLE": "文件无法解码",
    "RECOVERED_NO_RECEIPT": "上次录制未正常收尾，残留文件不可用",
    "SEGMENT_NOT_FOUND": "找不到该片段", "NO_PREVIEW": "暂无预览", "UNKNOWN": "未知错误",
}
CSV_FIELDS = ["任务编号", "片段编号", "结束时间", "状态", "时长毫秒", "字节数",
              "文件摘要", "校验结论", "文件路径", "可送剪辑"]


def fail_cn(fr):
    if not fr:
        return "未知错误"
    return FAIL_CN.get(fr, "未知错误（%s）" % fr)


def fmt_bytes(n):
    try:
        n = float(n)
    except Exception:
        return "—"
    if n >= 1024 ** 3:
        return "%.1f 吉字节" % (n / 1024 ** 3)
    if n >= 1024 ** 2:
        return "%.1f 兆字节" % (n / 1024 ** 2)
    if n >= 1024:
        return "%.1f 千字节" % (n / 1024)
    return "%d 字节" % n


def clock_text(ms):
    try:
        s = max(0.0, float(ms) / 1000.0)
    except Exception:
        s = 0.0
    return "%02d:%04.1f" % (int(s // 60), s % 60)


def set_pill(lbl, text, kind="gray"):
    key = (text, kind)
    if getattr(lbl, "_pill_key", None) == key:
        return
    lbl._pill_key = key
    bg, fg = PILL.get(kind, PILL["gray"])
    lbl.setText("● " + text)
    lbl.setStyleSheet("QLabel{background:%s;color:%s;border-radius:11px;padding:2px 10px;"
                      "font-size:12px;font-weight:600;}" % (bg, fg))


def percentile(vals, p):
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return None
    idx = max(0, int(math.ceil(p / 100.0 * n)) - 1)
    return s[min(idx, n - 1)]


QSS = """
* { font-family: "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; font-size: 13px; color: #d5dbe3; }
QMainWindow, QWidget#root { background: #121418; }
QFrame#topbar { background: #171a1f; border-bottom: 1px solid #282e37; }
QFrame#strip { background: #14171c; border-bottom: 1px solid #282e37; }
QFrame#panel { background: #171a1f; border: 1px solid #282e37; border-radius: 8px; }
QFrame#card { background: #1d2128; border: 1px solid #282e37; border-radius: 8px; }
QFrame#console { background: #15181d; border-top: 1px solid #282e37; }
QLabel { background: transparent; }
QLabel#title { font-size: 16px; font-weight: 700; color: #e8edf3; }
QLabel#sub { font-size: 12px; color: #7b8794; }
QLabel#sec { font-size: 12px; color: #8a95a3; }
QLabel#muted { font-size: 12px; color: #7b8794; }
QLabel#kvk { font-size: 12px; color: #7b8794; }
QLabel#kvv { font-size: 13px; color: #d5dbe3; font-family: "Consolas", "Microsoft YaHei UI"; }
QLabel#metricTitle { font-size: 12px; color: #7b8794; }
QLabel#metricVal { font-size: 17px; font-weight: 700; color: #e8edf3; font-family: "Consolas", "Microsoft YaHei UI"; }
QLabel#metricSub { font-size: 11px; color: #7b8794; }
QLineEdit, QSpinBox { background: #0f1216; border: 1px solid #2a313b; border-radius: 6px; padding: 4px 7px; color: #e2e8ef; selection-background-color: #2f5c9a; min-height: 20px; }
QLineEdit:focus, QSpinBox:focus { border: 1px solid #4f9cf7; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; height: 0px; border: none; }
QPushButton { background: #222831; border: 1px solid #2f3742; border-radius: 6px; padding: 6px 12px; color: #dbe2ea; font-size: 13px; }
QPushButton:hover { background: #2a323d; border-color: #3d4856; }
QPushButton:pressed { background: #1c222a; }
QPushButton:disabled { background: #1a1e24; color: #505b68; border-color: #232932; }
QPushButton#primary { background: #1c3a63; border-color: #2f5c9a; color: #9cc7ff; font-weight: 600; }
QPushButton#primary:hover { background: #22477a; }
QPushButton#primary:disabled { background: #182330; color: #4a5c72; border-color: #223040; }
QPushButton#danger { background: #3a1f22; border-color: #7a3338; color: #f28b8b; font-weight: 600; }
QPushButton#danger:hover { background: #48252a; }
QPushButton#danger:disabled { background: #24191b; color: #5e4548; border-color: #332226; }
QPushButton#demo:checked { background: #3a3220; border-color: #7a6328; color: #e5b95a; }
QListWidget { background: transparent; border: none; outline: none; }
QListWidget::item { padding: 0px; border-radius: 5px; }
QListWidget::item:selected { background: #232a34; }
QPlainTextEdit#log { background: #0c0e12; border: 1px solid #232932; border-radius: 6px; color: #c9d2dc; font-family: "Consolas", "Microsoft YaHei UI"; font-size: 12px; padding: 4px 6px; }
QProgressBar { background: #222932; border: none; border-radius: 3px; min-height: 6px; max-height: 6px; }
QProgressBar::chunk { background: #4f9cf7; border-radius: 3px; }
QCheckBox { color: #aeb9c5; font-size: 12px; spacing: 5px; }
QCheckBox::indicator { width: 13px; height: 13px; border: 1px solid #3a4450; border-radius: 3px; background: #0f1216; }
QCheckBox::indicator:checked { background: #4f9cf7; border-color: #4f9cf7; }
"""


# ---------------------------------------------------------------- 网络

class NetError(Exception):
    pass


def net_err_text(e):
    s = str(e).lower()
    if isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in s or "timeout" in s:
        return "连接或读取超时"
    if isinstance(e, ConnectionRefusedError) or "refused" in s:
        return "连接被拒绝（拍摄端未启动或不在同一网络）"
    if isinstance(e, socket.gaierror) or "name or service" in s:
        return "地址无法解析"
    if isinstance(e, (ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected,
                      http.client.BadStatusLine, http.client.CannotSendRequest)) or "closed" in s:
        return "连接被对方断开"
    if "unreachable" in s or "no route" in s:
        return "网络不可达（检查手机热点或同一无线网络）"
    return "网络错误：%s" % e




def auth_reason(body):
    """401 响应体里取 fail_reason：SESSION_REPLACED（被新设备接管）/ AUTH_REQUIRED（需要重新验证）"""
    try:
        o = json.loads(body.decode("utf-8", "replace")) if body else {}
        return o.get("fail_reason") or "AUTH_REQUIRED"
    except Exception:
        return "AUTH_REQUIRED"


class ApiClient:
    """带长连接复用的接口客户端：每个线程一条连接，服务端要求断开时自动重连。"""

    def __init__(self, host, port):
        self.host = host
        self.port = int(port)
        self.addr = "%s : %d" % (host, self.port)
        self.token = ""
        self._local = threading.local()

    def _drop(self):
        c = getattr(self._local, "conn", None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
        self._local.conn = None

    def _get(self, timeout):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
            self._local.conn = c
        else:
            c.timeout = timeout
        return c

    def request(self, method, path, payload=None, timeout=6.0):
        body = None
        headers = {"Connection": "keep-alive"}
        if self.token:
            headers["X-Session-Token"] = self.token
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        last = None
        for attempt in (0, 1):
            c = self._get(timeout)
            try:
                c.request(method, path, body=body, headers=headers)
                r = c.getresponse()
                data = r.read()
                status = r.status
                hdrs = r.headers
                if r.will_close:
                    self._drop()
                return status, hdrs, data
            except (http.client.HTTPException, OSError, TimeoutError, ValueError) as e:
                self._drop()
                last = e
                if attempt == 0:
                    continue
        raise NetError(net_err_text(last))

    def login(self, password, device):
        """POST /v1/auth/login：授权确认已经在电脑端本机点过【允许】；密码正确拍摄端立刻签发令牌并替换旧会话。
        返回 (HTTP 码, JSON)；网络错误抛 NetError。"""
        payload = {"password": password, "device": device}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Connection": "close", "Content-Type": "application/json; charset=utf-8"}
        last = None
        for attempt in (0, 1):
            c = None
            try:
                c = http.client.HTTPConnection(self.host, self.port, timeout=3.0)
                try:
                    c.connect()
                except (socket.timeout, TimeoutError):
                    raise NetError("连接超时（拍摄端没开、不在同一网络，或被系统拦截）")
                c.sock.settimeout(8.0)
                c.request("POST", "/v1/auth/login", body=body, headers=headers)
                r = c.getresponse()
                data = r.read()
                status = r.status
                try:
                    obj = json.loads(data.decode("utf-8", "replace"))
                except Exception:
                    obj = None
                if status == 200 and isinstance(obj, dict) and obj.get("accepted"):
                    self.token = obj.get("token") or ""
                return status, obj
            except NetError:
                raise
            except (http.client.HTTPException, OSError, TimeoutError) as e:
                last = e
                if attempt == 0:
                    continue
            finally:
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass
        raise NetError(net_err_text(last))

    def logout(self):
        tok = self.token
        self.token = ""
        if not tok:
            return
        try:
            c = http.client.HTTPConnection(self.host, self.port, timeout=2.0)
            c.request("POST", "/v1/auth/logout", body=b"",
                      headers={"X-Session-Token": tok, "Connection": "close"})
            c.getresponse().read()
            c.close()
        except Exception:
            pass

    def download(self, path_q, dest, progress=None, timeout=120.0):
        c = self._get(timeout)
        try:
            hh = {"Connection": "keep-alive"}
            if self.token:
                hh["X-Session-Token"] = self.token
            c.request("GET", path_q, headers=hh)
            r = c.getresponse()
        except (http.client.HTTPException, OSError, TimeoutError) as e:
            self._drop()
            raise NetError(net_err_text(e))
        if r.status != 200:
            body = b""
            try:
                body = r.read()
            except Exception:
                pass
            self._drop()
            fr = ""
            try:
                fr = json.loads(body.decode("utf-8", "replace")).get("fail_reason") or ""
            except Exception:
                pass
            raise NetError("下载被拒绝：%s" % (fail_cn(fr) if fr else "返回码 %d" % r.status))
        hdr = r.headers
        clip_state = (hdr.get("X-Clip-State") or "").strip()
        total = int(hdr.get("Content-Length") or 0)
        got = 0
        try:
            with open(dest, "wb") as f:
                while True:
                    chunk = r.read(1 << 18)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if progress:
                        progress(got, total or got)
        finally:
            if r.will_close:
                self._drop()
        return {"state": clip_state, "size": got, "total": total}


# ---------------------------------------------------------------- 自定义控件

class PreviewWidget(QWidget):
    """预览画面：按手机原始分辨率显示（最多放大 2 倍），并提示手机端是否还在出新帧。"""

    MAX_ZOOM = 2.0

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.img = None
        self.seq = 0
        self.fw = 320
        self.fh = 240
        self.msg = "尚未连接拍摄端"
        self.stale = False
        self.stale_secs = 0.0
        self.orient = "横拍"

    def set_empty(self, msg):
        if self.img is None and self.msg == msg:
            return
        self.img = None
        self.stale = False
        self.stale_secs = 0.0
        self.msg = msg
        self.update()

    def set_image(self, img, seq, fw, fh):
        if img is None or img.isNull():
            self.set_empty("预览画面无法解码")
            return
        self.img = img
        self.seq = seq
        self.fw = fw or img.width()
        self.fh = fh or img.height()
        self.orient = "竖拍" if int(self.fh) > int(self.fw) else "横拍"
        self.stale = False
        self.stale_secs = 0.0
        self.update()

    def set_stale(self, stale, secs=0.0):
        secs = float(secs)
        if stale == self.stale and abs(secs - self.stale_secs) < 0.4:
            return
        self.stale = stale
        self.stale_secs = secs
        if self.img is not None:
            self.update()

    def _chip(self, p, x, y, text, anchor="lt", fg=QColor("#a9b4c0"), bg=QColor(17, 20, 25, 218)):
        f = QFont("Microsoft YaHei UI", 9)
        p.setFont(f)
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(text) + 16
        th = fm.height() + 8
        rx = x - tw if anchor[0] == "r" else x
        ry = y - th if anchor[1] == "b" else y
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(rx, ry, tw, th), 5, 5)
        p.setPen(fg)
        p.drawText(QRectF(rx, ry, tw, th), Qt.AlignmentFlag.AlignCenter, text)

    @staticmethod
    def _dur_cn(secs):
        secs = int(max(0, secs))
        if secs < 60:
            return "%d 秒" % secs
        if secs < 3600:
            return "%d 分 %d 秒" % (secs // 60, secs % 60)
        return "%d 小时 %d 分" % (secs // 3600, (secs % 3600) // 60)

    def paintEvent(self, ev):
        p = QPainter(self)
        r = self.rect()
        p.fillRect(r, QColor("#0b0d11"))
        p.setPen(QPen(QColor("#232932"), 1))
        p.drawRoundedRect(QRectF(r).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        if self.img is not None:
            area = QRectF(r).adjusted(6, 6, -6, -6)
            iw, ih = self.img.width(), self.img.height()
            fit = min(area.width() / iw, area.height() / ih)
            scale = min(fit, self.MAX_ZOOM)
            dw, dh = iw * scale, ih * scale
            dx = area.x() + (area.width() - dw) / 2
            dy = area.y() + (area.height() - dh) / 2
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawImage(QRectF(dx, dy, dw, dh), self.img, QRectF(0, 0, iw, ih))
            self._chip(p, dx + 8, dy + 8, "预览 %d×%d · %s · 第 %d 帧" % (int(self.fw), int(self.fh), self.orient, self.seq))
            if self.stale:
                self._chip(p, dx + dw - 8, dy + 8, "画面停滞", anchor="rt",
                           fg=QColor("#f0c368"), bg=QColor(62, 46, 18, 230))
                self._chip(p, dx + 8, dy + dh - 8, "画面已停滞 %s" % self._dur_cn(self.stale_secs), anchor="lb",
                           fg=QColor("#f0c368"), bg=QColor(62, 46, 18, 230))
                tip = "手机端未输出新帧：请点亮手机屏幕，让 MiniCam 保持在前台"
                f = QFont("Microsoft YaHei UI", 9)
                p.setFont(f)
                fm = p.fontMetrics()
                tw = fm.horizontalAdvance(tip) + 24
                th = fm.height() + 12
                tx = dx + (dw - tw) / 2
                ty = dy + dh - th - 34
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(52, 39, 16, 236))
                p.drawRoundedRect(QRectF(tx, ty, tw, th), 6, 6)
                p.setPen(QColor("#f0c368"))
                p.drawText(QRectF(tx, ty, tw, th), Qt.AlignmentFlag.AlignCenter, tip)
            else:
                self._chip(p, dx + dw - 8, dy + 8, "实时", anchor="rt",
                           fg=QColor("#f7a3a3"), bg=QColor(64, 27, 30, 225))
                self._chip(p, dx + 8, dy + dh - 8, "与手机画面同步中", anchor="lb")
        else:
            p.setPen(QColor("#93a0ad"))
            f = QFont("Microsoft YaHei UI", 13)
            f.setBold(True)
            p.setFont(f)
            p.drawText(r.adjusted(0, 0, 0, -18), Qt.AlignmentFlag.AlignCenter, "无预览画面")
            p.setPen(QColor("#6b7683"))
            p.setFont(QFont("Microsoft YaHei UI", 10))
            p.drawText(r.adjusted(0, 18, 0, 0), Qt.AlignmentFlag.AlignCenter, self.msg)
        p.end()


class StateChain(QWidget):
    NODES = [("IDLE", "空闲"), ("STARTING", "启动中"), ("RECORDING", "录制中"),
             ("FINALIZING", "收尾中"), ("DONE", "已完成"), ("FAILED", "失败")]
    ACTIVE = {"IDLE": ("#232832", "#9aa6b4"), "STARTING": ("#372e1c", "#e0ad4a"),
              "RECORDING": ("#3a1f22", "#f28383"), "FINALIZING": ("#372e1c", "#e0ad4a"),
              "DONE": ("#1a3325", "#56c77e"), "FAILED": ("#3a1f22", "#f28383")}

    def __init__(self):
        super().__init__()
        self.setFixedHeight(36)
        self.state = "IDLE"

    def set_state(self, s):
        if s != self.state:
            self.state = s
            self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        f = QFont("Microsoft YaHei UI", 10)
        p.setFont(f)
        fm = p.fontMetrics()
        x = 2.0
        cy = self.height() / 2.0
        for i, (key, label) in enumerate(self.NODES):
            tw = fm.horizontalAdvance(label) + 20
            th = 24
            r = QRectF(x, cy - th / 2.0, tw, th)
            if key == self.state:
                bg, fg = self.ACTIVE[key]
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(bg))
                p.drawRoundedRect(r, 7, 7)
                p.setPen(QColor(fg))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, label)
            else:
                p.setPen(QPen(QColor("#2a323d"), 1))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
                p.setPen(QColor("#6b7683"))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, label)
            x += tw
            if i < len(self.NODES) - 1:
                p.setPen(QColor("#4a5563"))
                p.drawText(QRectF(x, cy - 10, 16, 20), Qt.AlignmentFlag.AlignCenter, "›")
                x += 16
        p.end()


class MetricCard(QFrame):
    def __init__(self, title):
        super().__init__()
        self.setObjectName("card")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 8, 12, 8)
        v.setSpacing(2)
        self.t = QLabel(title)
        self.t.setObjectName("metricTitle")
        self.v = QLabel("—")
        self.v.setObjectName("metricVal")
        self.s = QLabel("中位 / 95 分位 · 样本 0 轮")
        self.s.setObjectName("metricSub")
        v.addWidget(self.t)
        v.addWidget(self.v)
        v.addWidget(self.s)

    def set(self, val, sub):
        self.v.setText(val)
        self.s.setText(sub)


# ---------------------------------------------------------------- 线程

class _NetWorker(QThread):
    """单个网络通道的基类：睡眠期间可被立即叫停。"""

    def __init__(self, link):
        super().__init__()
        self.link = link
        self.running = True

    def stop(self):
        self.running = False

    def _sleep(self, secs):
        end = time.time() + secs
        while self.running and time.time() < end:
            time.sleep(min(0.05, max(0.0, end - time.time())))


class _HealthWorker(_NetWorker):
    def run(self):
        while self.running:
            t0 = time.time()
            try:
                code, h, b = self.link.client.request("GET", "/v1/health", timeout=1.5)
            except NetError as e:
                if self.running:
                    self.link.fail(e)
                return
            if not self.running:
                return
            if code == 401:
                self.link.emit_kicked(auth_reason(b))
                return
            if code == 200:
                try:
                    self.link.health.emit(json.loads(b.decode("utf-8", "replace")),
                                          int((time.time() - t0) * 1000))
                except Exception:
                    pass
            self._sleep(max(0.1, 3.0 - (time.time() - t0)))


class _StatusWorker(_NetWorker):
    def run(self):
        while self.running:
            t0 = time.time()
            try:
                code, h, b = self.link.client.request("GET", "/v1/status", timeout=1.5)
            except NetError as e:
                if self.running:
                    self.link.fail(e)
                return
            if not self.running:
                return
            if code == 401:
                self.link.emit_kicked(auth_reason(b))
                return
            if code == 200:
                try:
                    self.link.status.emit(json.loads(b.decode("utf-8", "replace")))
                except Exception:
                    pass
            self._sleep(max(0.05, 0.7 - (time.time() - t0)))


class _PreviewWorker(_NetWorker):
    """预览专用通道：不等状态/探活，按固定节拍连续取最新帧，上限约每秒 14 次请求。"""

    INTERVAL = 0.07

    def run(self):
        nxt = time.time()
        while self.running:
            now = time.time()
            if now < nxt:
                self._sleep(min(0.02, nxt - now))
                continue
            t0 = time.time()
            try:
                code, h, b = self.link.client.request("GET", "/v1/preview.jpg", timeout=1.2)
            except NetError as e:
                if self.running:
                    self.link.fail(e)
                return
            if not self.running:
                return
            if code == 401:
                self.link.emit_kicked(auth_reason(b))
                return
            if code == 200 and b:
                img = QImage.fromData(bytes(b))
                if not img.isNull():
                    # 手机端用 X-Frame-Rotation 告诉电脑端这帧要顺时针转多少度（竖拍 90/270、倒拿 180）
                    try:
                        rot = int(h.get("X-Frame-Rotation") or 0) % 360
                    except Exception:
                        rot = 0
                    if rot in (90, 180, 270):
                        img = img.transformed(QTransform().rotate(rot))
                    self.link.preview.emit(img, h)
                nxt = t0 + self.INTERVAL
            elif code == 503:
                self.link.preview.emit(None, None)
                self._sleep(0.3)
                nxt = time.time() + 0.3
            else:
                nxt = t0 + 0.1


class Link(QObject):
    """一次连接：预览 / 状态 / 探活三条独立通道。"""

    health = Signal(object, int)
    status = Signal(object)
    preview = Signal(object, object)
    lost = Signal(str)
    kicked = Signal(str)

    def __init__(self, client):
        super().__init__()
        self.client = client
        self.running = True
        self.workers = [_HealthWorker(self), _StatusWorker(self), _PreviewWorker(self)]

    def start(self):
        for w in self.workers:
            w.start()

    def fail(self, e):
        if not self.running:
            return
        self.running = False
        for w in self.workers:
            w.stop()
        self.lost.emit(str(e))

    def emit_kicked(self, code):
        """任一通道收到 401（被新设备接管 / 需要重新验证）→ 整条连接下线"""
        if not self.running:
            return
        self.running = False
        for w in self.workers:
            w.stop()
        self.kicked.emit(code)

    def stop(self):
        self.running = False
        for w in self.workers:
            w.stop()


class Job(QThread):
    done = Signal(object)
    fail = Signal(str)
    prog = Signal(object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn(lambda o: self.prog.emit(o)))
        except Exception as e:
            self.fail.emit(str(e))


# ---------------------------------------------------------------- 同步动作（供按钮与连跑共用）

def do_start(client, task, seg, max_ms, precond):
    payload = {"request_id": uuid.uuid4().hex[:16], "task_id": task, "segment_id": seg,
               "max_duration_ms": max_ms, "precondition": precond,
               "issued_epoch_ms": int(time.time() * 1000)}
    last_err = ""
    for delay in (0.0, 1.0, 2.0):
        if delay:
            time.sleep(delay)
        try:
            code, h, b = client.request("POST", "/v1/record/start", payload, timeout=6.0)
        except NetError as e:
            last_err = str(e)
            try:
                c2, h2, b2 = client.request("GET", "/v1/status", timeout=2.0)
                if c2 == 200:
                    st = json.loads(b2.decode("utf-8", "replace"))
                    if st.get("state") in ("RECORDING", "STARTING") and st.get("last_receipt"):
                        return True, st["last_receipt"], ""
            except NetError:
                pass
            continue
        try:
            data = json.loads(b.decode("utf-8", "replace")) if b else {}
        except Exception:
            data = {}
        if code == 200 and data.get("accepted") and data.get("state") in ("RECORDING", "STARTING"):
            return True, data, ""
        fr = data.get("fail_reason") or ("返回码 %d" % code)
        return False, data, fr
    return False, {}, "三次尝试均失败：" + last_err


def do_stop(client, task, seg):
    payload = {"request_id": uuid.uuid4().hex[:16], "task_id": task, "segment_id": seg,
               "issued_epoch_ms": int(time.time() * 1000)}
    try:
        code, h, b = client.request("POST", "/v1/record/stop", payload, timeout=15.0)
    except NetError as e:
        for _ in range(3):
            try:
                c2, h2, b2 = client.request("GET", "/v1/status", timeout=2.0)
            except NetError as e2:
                return False, {}, "停止后无法获取状态：%s" % e2
            if c2 == 200:
                st = json.loads(b2.decode("utf-8", "replace"))
                if st.get("state") == "DONE" and st.get("last_receipt"):
                    return True, st["last_receipt"], ""
                if st.get("state") == "FAILED" and st.get("last_receipt"):
                    return False, st["last_receipt"], st["last_receipt"].get("fail_reason") or "FAILED"
                if st.get("state") == "FINALIZING":
                    time.sleep(1.5)
                    continue
                return False, {}, "停止未确认，当前状态 %s" % STATE_CN.get(st.get("state"), st.get("state"))
        return False, {}, "停止等待超时，文件收尾未确认"
    try:
        data = json.loads(b.decode("utf-8", "replace")) if b else {}
    except Exception:
        data = {}
    if code == 200 and data.get("state") == "DONE":
        return True, data, ""
    if code == 200 and data.get("state") == "FAILED":
        return False, data, data.get("fail_reason") or "FAILED"
    return False, data, data.get("fail_reason") or ("返回码 %d" % code)


# ---------------------------------------------------------------- 主窗口

class MainWindow(QMainWindow):
    def __init__(self, data_dir):
        super().__init__()
        self.data_dir = data_dir
        os.makedirs(os.path.join(self.data_dir, "片段"), exist_ok=True)
        self.cfg = self._load_cfg()
        self.setWindowTitle("拍摄端控制台")
        self.resize(1280, 820)
        self.setMinimumSize(1120, 720)

        self.client = None
        self.link = None
        self._retired = []
        self.connected = False
        self.state = "IDLE"
        self.cur = None
        self.last_receipt = None
        self.health = None
        self.probe_ms = 0
        self.verify_map = {}
        self.last_local = None
        self.ledger = []
        self.lats_start = []
        self.lats_stop = []
        self.task_seq = 0
        self.busy = False
        self.pulling = False
        self.jobs = []
        self.sim = None
        self.sim_on = False
        self.cur_task = None
        self.cur_seg = None
        self._last_frame_id = None
        self._last_new_frame_t = 0.0
        self._stall_logged = False
        self._last_orient = ""
        self._kv_cache = {}
        self._save_timer = None
        self._conn_fail_logged = False
        self._login_blocked = False
        self._confirming = False
        self._closing = False
        self._selftest = None

        self._build_ui()
        self._refresh_all()
        self._stall_timer = QTimer(self)
        self._stall_timer.timeout.connect(self._check_stall)
        self._stall_timer.start(500)
        for e in (self.host_edit, self.port_edit, self.prefix_edit, self.pwd_edit):
            e.textChanged.connect(self._schedule_save)
        for s in (self.max_spin, self.each_spin, self.rounds_spin):
            s.valueChanged.connect(self._schedule_save)
        self.log("系统", "控制台已启动。未连接拍摄端时，可点右上角【演示模式】用内置模拟设备试用。", "muted")

    # ---------- 配置 ----------
    def _load_cfg(self):
        d = {"host": "192.168.100.3", "port": 8765, "prefix": datetime.now().strftime("%m%d"),
             "max_sec": 20, "each_sec": 12, "rounds": 10, "password": "123456"}
        try:
            with open(os.path.join(self.data_dir, "设置.json"), "r", encoding="utf-8") as f:
                got = json.load(f)
            if isinstance(got, dict):
                d.update({k: v for k, v in got.items() if k in d})
        except Exception:
            pass
        return d

    def _schedule_save(self, *a):
        if self._save_timer is None:
            self._save_timer = QTimer(self)
            self._save_timer.setSingleShot(True)
            self._save_timer.timeout.connect(self._save_cfg)
        self._save_timer.start(400)

    def _save_cfg(self):
        try:
            cfg = {"host": self.host_edit.text().strip(), "port": self.port_edit.text().strip(),
                   "prefix": self.prefix_edit.text().strip(), "max_sec": self.max_spin.value(),
                   "each_sec": self.each_spin.value(), "rounds": self.rounds_spin.value(),
                   "password": self.pwd_edit.text().strip()}
            if self.sim_on:
                # 演示模式的 127.0.0.1 不覆盖真实手机地址
                cfg["host"] = str(self.cfg.get("host", cfg["host"]))
                cfg["port"] = str(self.cfg.get("port", cfg["port"]))
            self.cfg.update(cfg)
            tmp = os.path.join(self.data_dir, "设置.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, os.path.join(self.data_dir, "设置.json"))
        except Exception:
            pass

    def startup_connect(self):
        """启动时用上次记住的地址自动连接一次。"""
        host = self.host_edit.text().strip()
        port = self.port_edit.text().strip()
        if not host or not port.isdigit():
            return
        self.log("连接", "使用上次记住的地址 %s : %s 自动连接" % (host, port), "info")
        self.connect_device(silent=True)

    # ---------- 界面 ----------
    @staticmethod
    def _sec(text):
        l = QLabel(text)
        l.setObjectName("sec")
        return l

    @staticmethod
    def _muted(text):
        l = QLabel(text)
        l.setObjectName("muted")
        return l

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- 顶栏
        top = QFrame()
        top.setObjectName("topbar")
        top.setFixedHeight(54)
        th = QHBoxLayout(top)
        th.setContentsMargins(16, 0, 16, 0)
        th.setSpacing(8)
        title = QLabel("拍摄端控制台")
        title.setObjectName("title")
        sub = QLabel("录制回执 · 接口 1.0 · 管理员验证")
        sub.setObjectName("sub")
        sub.setStyleSheet("padding-left:6px;")
        self.host_edit = QLineEdit(str(self.cfg["host"]))
        self.host_edit.setFixedWidth(132)
        self.host_edit.setPlaceholderText("拍摄端地址")
        self.port_edit = QLineEdit(str(self.cfg["port"]))
        self.port_edit.setFixedWidth(58)
        self.port_edit.setPlaceholderText("端口")
        self.pwd_edit = QLineEdit(str(self.cfg.get("password", "123456")))
        self.pwd_edit.setFixedWidth(96)
        self.pwd_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pwd_edit.setPlaceholderText("管理员密码")
        self.pwd_edit.setToolTip("拍摄端「参数 → 管理员密码」里设置的密码，出厂默认 123456")
        self.pwd_edit.returnPressed.connect(lambda: self.connect_device())
        self.btn_conn = QPushButton("连接")
        self.btn_conn.setFixedWidth(62)
        self.btn_conn.clicked.connect(lambda: self.connect_device())
        self.btn_demo = QPushButton("演示模式")
        self.btn_demo.setObjectName("demo")
        self.btn_demo.setCheckable(True)
        self.btn_demo.setFixedWidth(88)
        self.btn_demo.toggled.connect(self.toggle_demo)
        self.pill_conn = QLabel()
        self.pill_conn.setFixedHeight(24)
        set_pill(self.pill_conn, "未连接", "gray")
        self.pill_state = QLabel()
        self.pill_state.setFixedHeight(24)
        set_pill(self.pill_state, "空闲", "gray")
        self.summary = QLabel("尚未录制")
        self.summary.setObjectName("muted")
        th.addWidget(title)
        th.addWidget(sub)
        th.addSpacing(16)
        th.addWidget(self.host_edit)
        th.addWidget(QLabel("："))
        th.addWidget(self.port_edit)
        th.addWidget(self.pwd_edit)
        th.addWidget(self.btn_conn)
        th.addWidget(self.btn_demo)
        th.addSpacing(4)
        th.addWidget(self.pill_conn)
        th.addStretch(1)
        th.addWidget(self.pill_state)
        th.addWidget(self.summary)
        outer.addWidget(top)

        # ---- 设备摘要条
        strip = QFrame()
        strip.setObjectName("strip")
        strip.setFixedHeight(32)
        sh = QHBoxLayout(strip)
        sh.setContentsMargins(16, 0, 16, 0)
        self.strip_lbl = QLabel("设备：未连接")
        self.strip_lbl.setObjectName("muted")
        sh.addWidget(self.strip_lbl)
        sh.addStretch(1)
        outer.addWidget(strip)

        # ---- 三栏主体
        body = QWidget()
        bh = QHBoxLayout(body)
        bh.setContentsMargins(12, 10, 12, 10)
        bh.setSpacing(10)
        outer.addWidget(body, 1)

        # 左栏：任务与片段
        left = QFrame()
        left.setObjectName("panel")
        left.setFixedWidth(254)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(10, 10, 10, 10)
        lv.setSpacing(8)
        lh = QHBoxLayout()
        lh.addWidget(self._sec("任务与片段"))
        lh.addStretch(1)
        lh.addWidget(self._muted("最近在前"))
        lv.addLayout(lh)
        self.task_list = QListWidget()
        self.task_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.task_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.task_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lv.addWidget(self.task_list, 1)
        self.lbl_last_ok = QLabel("最近成功：—")
        self.lbl_last_ok.setObjectName("muted")
        self.lbl_verify_sum = QLabel("校验结论：—")
        self.lbl_verify_sum.setObjectName("muted")
        self.lbl_dir = QLabel("保存目录：片段/")
        self.lbl_dir.setObjectName("muted")
        lv.addWidget(self.lbl_last_ok)
        lv.addWidget(self.lbl_verify_sum)
        lv.addWidget(self.lbl_dir)
        lv.addSpacing(2)
        lb = QHBoxLayout()
        lb.setSpacing(6)
        self.btn_export = QPushButton("导出记录表")
        self.btn_export.clicked.connect(self.act_export)
        self.btn_open = QPushButton("打开目录")
        self.btn_open.clicked.connect(self.act_open_dir)
        lb.addWidget(self.btn_export)
        lb.addWidget(self.btn_open)
        lv.addLayout(lb)
        bh.addWidget(left)

        # 中栏：预览 + 状态链 + 指标
        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(8)
        self.preview = PreviewWidget()
        cv.addWidget(self.preview, 1)
        self.chain = StateChain()
        cv.addWidget(self.chain)
        mrow = QHBoxLayout()
        mrow.setSpacing(10)
        self.card_start = MetricCard("开始 → 录制")
        self.card_stop = MetricCard("停止 → 完成")
        mrow.addWidget(self.card_start)
        mrow.addWidget(self.card_stop)
        cv.addLayout(mrow)
        bh.addWidget(center, 1)

        # 右栏：最近一次回执
        right = QFrame()
        right.setObjectName("panel")
        right.setFixedWidth(302)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(12, 10, 12, 10)
        rv.setSpacing(6)
        rh = QHBoxLayout()
        rh.addWidget(self._sec("最近一次回执"))
        rh.addStretch(1)
        self.pill_receipt = QLabel()
        self.pill_receipt.setFixedHeight(22)
        set_pill(self.pill_receipt, "暂无", "gray")
        rh.addWidget(self.pill_receipt)
        rv.addLayout(rh)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(1, 1)
        self.kv = {}
        for i, (k, key) in enumerate([("状态", "state"), ("失败原因", "reason"), ("录制时长", "dur"),
                                      ("文件大小", "size"), ("自动停止", "auto"), ("文件摘要", "sha"),
                                      ("校验结论", "verify"), ("保存位置", "path")]):
            kl = QLabel(k)
            kl.setObjectName("kvk")
            kl.setFixedWidth(56)
            vl = QLabel("—")
            vl.setObjectName("kvv")
            vl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            vl.setWordWrap(False)
            grid.addWidget(kl, i, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            grid.addWidget(vl, i, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self.kv[key] = vl
        rv.addLayout(grid)
        rv.addSpacing(4)
        self.pull_box = QFrame()
        self.pull_box.setObjectName("card")
        pv = QVBoxLayout(self.pull_box)
        pv.setContentsMargins(10, 8, 10, 8)
        pv.setSpacing(5)
        self.pull_lbl = QLabel("尚未拉取原片")
        self.pull_lbl.setObjectName("muted")
        self.pull_lbl.setWordWrap(True)
        self.pull_bar = QProgressBar()
        self.pull_bar.setRange(0, 1000)
        self.pull_bar.setValue(0)
        self.pull_bar.setTextVisible(False)
        self.pull_sub = QLabel("")
        self.pull_sub.setObjectName("muted")
        self.pull_sub.setWordWrap(True)
        pv.addWidget(self.pull_lbl)
        pv.addWidget(self.pull_bar)
        pv.addWidget(self.pull_sub)
        rv.addWidget(self.pull_box)
        rv.addStretch(1)
        bh.addWidget(right)

        # ---- 底部控制台
        con = QFrame()
        con.setObjectName("console")
        cv2 = QVBoxLayout(con)
        cv2.setContentsMargins(12, 8, 12, 10)
        cv2.setSpacing(6)
        ch = QHBoxLayout()
        ch.setSpacing(6)
        self.btn_start = QPushButton("开始录制")
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self.act_start)
        self.btn_stop = QPushButton("停止录制")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.clicked.connect(self.act_stop)
        self.btn_pull = QPushButton("拉片")
        self.btn_pull.clicked.connect(self.act_pull)
        self.btn_verify = QPushButton("校验")
        self.btn_verify.clicked.connect(self.act_verify)
        self.btn_rounds = QPushButton("连跑多轮")
        self.btn_rounds.clicked.connect(self.act_rounds)
        for b in (self.btn_start, self.btn_stop, self.btn_pull, self.btn_verify, self.btn_rounds):
            ch.addWidget(b)
        ch.addSpacing(10)

        def spin(val, lo, hi, w=52):
            s = QSpinBox()
            s.setRange(lo, hi)
            s.setValue(int(val))
            s.setFixedWidth(w)
            s.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            return s

        self.max_spin = spin(self.cfg["max_sec"], 5, 60)
        self.each_spin = spin(self.cfg["each_sec"], 1, 60)
        self.rounds_spin = spin(self.cfg["rounds"], 1, 50)
        self.prefix_edit = QLineEdit(str(self.cfg["prefix"]))
        self.prefix_edit.setFixedWidth(64)
        ch.addWidget(self._muted("上限"))
        ch.addWidget(self.max_spin)
        ch.addWidget(self._muted("秒"))
        ch.addSpacing(4)
        ch.addWidget(self._muted("每轮"))
        ch.addWidget(self.each_spin)
        ch.addWidget(self._muted("秒"))
        ch.addSpacing(4)
        ch.addWidget(self._muted("轮数"))
        ch.addWidget(self.rounds_spin)
        ch.addWidget(self._muted("轮"))
        ch.addSpacing(4)
        ch.addWidget(self._muted("前缀"))
        ch.addWidget(self.prefix_edit)
        ch.addSpacing(6)
        self.pre_box = QCheckBox("目标在框")
        self.pre_box.setChecked(True)
        self.auto_pull = QCheckBox("完成后自动拉片")
        self.auto_pull.setChecked(True)
        ch.addWidget(self.pre_box)
        ch.addWidget(self.auto_pull)
        ch.addStretch(1)
        cv2.addLayout(ch)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(500)
        self.log_view.setFixedHeight(116)
        self.log_view.setFont(QFont("Consolas", 9))
        cv2.addWidget(self.log_view)
        outer.addWidget(con)

    # ---------- 日志 ----------
    def log(self, tag, text, level="info"):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        col = {"info": "#6aa9f5", "ok": "#56c77e", "warn": "#e0ad4a", "err": "#f28383",
               "muted": "#7b8794"}.get(level, "#6aa9f5")
        line = ('<span style="color:#5f6b78;">%s</span>&nbsp;&nbsp;'
                '<span style="color:%s;">%s</span>&nbsp;&nbsp;'
                '<span style="color:#cdd6e0;">%s</span>') % (ts, col, html.escape(tag), html.escape(text))
        self.log_view.appendHtml(line)

    # ---------- 连接 ----------
    def _confirm_local(self, host, port, pwd):
        """本机授权确认框：只有本机上的【允许】/【取消】，不点就一直等，不自动关闭、不自动断开。
        等待期间原有连接照常工作；点【允许】返回 True，调用方才向拍摄端提交密码。"""
        self._confirming = True
        was_connected = self.connected and self.link is not None
        set_pill(self.pill_conn, "等待授权…", "amber")
        if not was_connected:
            self.preview.set_empty("等待本机确认授权…\n请在授权确认框里点【允许】后才会连接拍摄端")
        dev = "电脑端 · " + (socket.gethostname() or "Windows 电脑")
        self.log("连接", "等待本机授权确认：是否允许「%s」连接拍摄端 %s : %s" % (dev, host, port), "muted")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("授权确认")
        box.setText("有设备正在连接这台设备，是否允许本机连接？")
        box.setInformativeText(
            "本机：%s\n拍摄端：%s : %s\n\n点【允许】后才会向拍摄端验证管理员密码。同一时间只允许一台设备控制，"
            "验证通过后原来正在连接的设备会自动下线。" % (dev, host, port))
        allow_btn = box.addButton("允许", QMessageBox.AcceptRole)
        cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(allow_btn)
        box.setEscapeButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        self._confirming = False
        if clicked is not allow_btn:
            if was_connected:
                set_pill(self.pill_conn, "已连接", "green")
            else:
                set_pill(self.pill_conn, "未连接", "gray")
                self.preview.set_empty("尚未连接拍摄端")
            self.log("连接", "已在本机取消连接，没有向拍摄端提交密码", "muted")
            self.refresh_buttons()
            return False
        self.log("连接", "已在本机点【允许】", "muted")
        return True

    def connect_device(self, silent=False, confirmed=False):
        host = self.host_edit.text().strip()
        port = self.port_edit.text().strip()
        if not host:
            self.log("连接", "请填写拍摄端地址", "warn")
            return
        if not port.isdigit():
            self.log("连接", "端口应为数字", "warn")
            return
        pwd = self.pwd_edit.text().strip()
        if not pwd and not self.sim_on:
            self.log("连接", "请先填写拍摄端的管理员密码（出厂默认 123456）", "warn")
            self.pwd_edit.setFocus()
            return
        if not self.sim_on and not confirmed:
            # 授权确认只在本机（电脑端）做：用户点了【允许】才去连拍摄端
            if self._confirming:
                return
            if not self._confirm_local(host, port, pwd):
                return
        self._stop_link()
        self.connected = False
        self._conn_fail_logged = False
        self._login_blocked = False
        self._last_frame_id = None
        self._last_new_frame_t = 0.0
        self._stall_logged = False
        self._last_orient = ""
        self.client = ApiClient(host, int(port))
        self._save_cfg()
        set_pill(self.pill_conn, "验证中…", "amber")
        if not silent:
            self.log("连接", "正在验证拍摄端 %s : %s" % (host, port), "info")
        if self.sim_on:
            # 演示模式：内置模拟设备，固定用出厂密码 123456，不受输入框里拍摄端密码影响
            self.client.token = "sim-demo-token"
            self.log("连接", "演示模式：模拟设备已通过验证（演示密码固定 123456）", "ok")
            self._start_link()
            return
        self.log("连接", "已在本机点【允许】，正在向拍摄端提交管理员密码…", "muted")
        client = self.client
        dev = {"id": socket.gethostname(), "name": "电脑端 · " + (socket.gethostname() or "Windows 电脑"),
               "type": "desktop", "model": socket.gethostname()}
        j = Job(lambda emit: client.login(pwd, dev))
        self.jobs.append(j)

        def _cleanup():
            if j in self.jobs:
                self.jobs.remove(j)

        def _done(res):
            _cleanup()
            if self.client is not client:
                return
            self._on_login_result(client, res)

        def _fail(msg):
            _cleanup()
            if self.client is not client:
                return
            self._login_net_fail(msg, silent)

        j.finished.connect(j.deleteLater)
        j.done.connect(_done)
        j.fail.connect(_fail)
        j.start()

    def _start_link(self):
        if self.client is None:
            return
        link = Link(self.client)
        link.health.connect(self.on_health)
        link.status.connect(self.on_status)
        link.preview.connect(self.on_preview)
        link.lost.connect(self.on_lost)
        link.kicked.connect(self.on_kicked)
        self.link = link
        link.start()

    def _on_login_result(self, client, res):
        if self.client is not client:
            return
        code, obj = res
        obj = obj if isinstance(obj, dict) else {}
        if code == 200 and obj.get("accepted"):
            client.token = obj.get("token") or ""
            rep = (obj.get("replaced") or {}).get("name") if isinstance(obj.get("replaced"), dict) else ""
            self.log("连接", "密码验证通过" + ("；原设备「%s」已自动下线" % rep if rep else ""), "ok")
            self._start_link()
            return
        fr = obj.get("fail_reason") or ""
        if code == 404:
            self._login_failed("OLD_CAPTURE", "拍摄端版本较旧：需要 0.3.0 及以上版本才支持管理员密码验证，请先升级拍摄端手机版")
        elif code == 429 or fr == "TOO_MANY_ATTEMPTS":
            self._login_failed(fr, obj.get("error_text") or "密码错误次数过多，请稍后再试")
        elif code == 401 and fr == "WRONG_PASSWORD":
            left = obj.get("attempts_left")
            msg = "管理员密码不对，请核对拍摄端「参数 → 管理员密码」里的密码（出厂默认 123456）"
            if isinstance(left, int) and 1 <= left <= 5:
                msg += "；再错 %d 次会暂时锁定 30 秒" % left
            self._login_failed(fr, msg)
        else:
            self._login_failed(fr, obj.get("error_text") or ("验证失败，返回码 %d" % code))

    def _login_failed(self, code, msg):
        """密码不对 / 尝试过多 / 版本旧：不自动重试，等用户改好后再点【连接】"""
        self._login_blocked = True
        set_pill(self.pill_conn, "未连接", "red")
        self.preview.set_empty("连接未通过：%s" % msg)
        self.log("连接", "连接未通过：%s" % msg, "err")
        self.refresh_buttons()

    def _login_net_fail(self, msg, silent):
        if self._closing or self.connected or self.link is not None:
            return
        set_pill(self.pill_conn, "未连接", "gray")
        self.preview.set_empty("连不上拍摄端：%s" % msg)
        if not self._conn_fail_logged:
            self._conn_fail_logged = True
            self.log("连接", "连接失败：%s" % msg, "warn")
        self.refresh_buttons()

    def on_kicked(self, code):
        """被新设备接管（SESSION_REPLACED）或拍摄端要求重新验证（AUTH_REQUIRED）：自动下线，不再自动重连"""
        if self.sender() is not self.link:
            return
        self.connected = False
        if self.client is not None:
            self.client.token = ""
        self._stop_link()
        self._login_blocked = True
        if code == "SESSION_REPLACED":
            set_pill(self.pill_conn, "已下线", "red")
            msg = "已被新设备接管，已自动下线：有一台新设备验证通过并接管了拍摄端。要重新控制，请点【连接】重新输入密码。"
            self.preview.set_empty("已被新设备接管，已自动下线\n要重新控制请点【连接】重新输入密码")
        else:
            set_pill(self.pill_conn, "未连接", "red")
            msg = "需要重新验证：拍摄端修改了管理员密码、手动断开了连接或重启了服务，请点【连接】重新输入密码。"
            self.preview.set_empty("需要重新验证\n拍摄端改了密码、断开连接或重启了服务，请重新点【连接】")
        self.log("连接", msg, "err")
        self._last_frame_id = None
        self._last_new_frame_t = 0.0
        self._stall_logged = False
        self.refresh_buttons()

    def _stop_link(self):
        old = self.link
        self.link = None
        if old is not None:
            old.stop()
            self._retired.append(old)
            if len(self._retired) > 4:
                self._retired = self._retired[-4:]

    def on_lost(self, msg):
        if self.sender() is not self.link:
            return
        was = self.connected
        self.connected = False
        self._stop_link()
        set_pill(self.pill_conn, "已断开", "red")
        if was:
            self.log("连接", "与拍摄端断开：%s" % msg, "err")
        elif not self._conn_fail_logged:
            self._conn_fail_logged = True
            self.log("连接", "连接失败：%s（稍后自动重试）" % msg, "warn")
        self.preview.set_empty("未连接到拍摄端：%s" % msg)
        self._last_frame_id = None
        self._last_new_frame_t = 0.0
        self._stall_logged = False
        self.refresh_buttons()
        if not self._closing:
            QTimer.singleShot(3000, self._auto_reconnect)

    def _auto_reconnect(self):
        if self._closing or self.connected or self.link is not None or self.client is None:
            return
        if self._login_blocked or self.sim_on or self._confirming:
            return
        if getattr(self.client, "token", ""):
            # 已经通过验证的会话还在：网络抖动后直接重连，不用重新确认；若已被新设备接管会立刻收到 401
            self._start_link()

    def toggle_demo(self, on):
        if on:
            sim = None
            for port in range(8799, 8810):
                try:
                    s = 模拟设备("127.0.0.1", port)
                    s.start()
                    sim = s
                    break
                except OSError:
                    sim = None
                    continue
            if sim is None:
                self.log("演示", "无法启动内置模拟设备（端口被占用）", "err")
                self.btn_demo.setChecked(False)
                return
            self.sim = sim
            self._save_cfg()          # 先把真实手机地址存好
            self.sim_on = True
            self.host_edit.blockSignals(True)
            self.host_edit.setText("127.0.0.1")
            self.host_edit.blockSignals(False)
            self.port_edit.blockSignals(True)
            self.port_edit.setText(str(sim.port))
            self.port_edit.blockSignals(False)
            self.log("演示", "已启动内置模拟设备（数据为模拟，只用于界面演示与联调）", "warn")
            self.connect_device()
        else:
            self._stop_link()
            self.connected = False
            self._login_blocked = False
            if self.client is not None:
                self.client.token = ""
            self.client = None
            if self.sim is not None:
                self.sim.stop()
                self.sim = None
            self.sim_on = False
            # 还原真实手机地址
            self.host_edit.blockSignals(True)
            self.host_edit.setText(str(self.cfg.get("host", "")))
            self.host_edit.blockSignals(False)
            self.port_edit.blockSignals(True)
            self.port_edit.setText(str(self.cfg.get("port", "8765")))
            self.port_edit.blockSignals(False)
            set_pill(self.pill_conn, "未连接", "gray")
            self.preview.set_empty("尚未连接拍摄端")
            self.log("演示", "已关闭内置模拟设备，地址已还原为上次记住的手机地址", "muted")
            self.refresh_buttons()

    # ---------- 轮询回调 ----------
    def on_health(self, data, rtt):
        if self.sender() is not self.link:
            return
        self.health = data
        self.probe_ms = rtt
        if not self.connected:
            self.connected = True
            self._conn_fail_logged = False
            set_pill(self.pill_conn, "已连接", "green")
            addr = self.client.addr if self.client else ""
            self.log("连接", "已连接拍摄端 %s" % addr, "ok")
        self.refresh_strip()
        self.refresh_buttons()

    def on_status(self, data):
        if self.sender() is not self.link:
            return
        new = data.get("state", "IDLE")
        old = self.state
        prev_task = (self.cur or {}).get("task_id")
        self.state = new
        self.cur = data.get("current")
        lr = data.get("last_receipt")
        if lr:
            self.last_receipt = lr
        if new == "RECORDING" and self.cur:
            self.cur_task = self.cur.get("task_id")
            self.cur_seg = self.cur.get("segment_id")
        if new != old:
            self.log("状态", "状态变化：%s → %s" % (STATE_CN.get(old, old), STATE_CN.get(new, new)),
                     "ok" if new == "DONE" else ("err" if new == "FAILED" else "info"))
            if new == "RECORDING" or old == "RECORDING":
                self.refresh_ledger()
        elif new == "RECORDING" and self.cur and self.cur.get("task_id") != prev_task:
            self.refresh_ledger()
        self.refresh_state_ui()
        self.refresh_receipt()
        self.refresh_buttons()

    def on_preview(self, img, hdr):
        if self.sender() is not self.link:
            return
        if img is None or hdr is None:
            self.preview.set_empty("手机返回暂无画面（相机未绑定或未授权）")
            return
        now = time.time()
        try:
            seq = int(hdr.get("X-Frame-Seq") or 0)
        except Exception:
            seq = 0
        fid = hdr.get("X-Frame-Mono-Ms") or ("第%d帧" % seq if seq else "")
        if fid and fid == self._last_frame_id:
            # 手机返回的还是同一帧：不重画，交给停滞检测提示
            return
        self._last_frame_id = fid
        self._last_new_frame_t = now
        if self._stall_logged:
            self._stall_logged = False
            self.log("预览", "画面已恢复：手机端开始输出新帧", "ok")
        fw = hdr.get("X-Frame-Width") or ""
        fh = hdr.get("X-Frame-Height") or ""
        try:
            rot = int(hdr.get("X-Frame-Rotation") or 0) % 360
        except Exception:
            rot = 0
        if rot in (90, 270) and fw and fh:
            fw, fh = fh, fw          # 竖拍时显示宽高对调（图像已在工作线程转正）
        try:
            wi, hi = int(fw), int(fh)
        except Exception:
            wi, hi = img.width(), img.height()
        orient = "竖拍" if hi > wi else "横拍"
        if orient != self._last_orient:
            self._last_orient = orient
            self.log("预览", "预览方向：%s（画面 %d×%d，手机端顺时针旋转 %d°）" % (orient, wi, hi, rot), "info")
        self.preview.set_image(img, seq, fw, fh)

    def _check_stall(self):
        """每 0.5 秒检查一次：手机超过 2.5 秒没出新帧就提示画面停滞。"""
        if not self.connected or self.client is None:
            return
        if self._last_new_frame_t <= 0:
            return
        secs = time.time() - self._last_new_frame_t
        if secs > 2.5:
            self.preview.set_stale(True, secs)
            if not self._stall_logged:
                self._stall_logged = True
                self.log("预览", "手机端画面已超过 2.5 秒没有出新帧，画面停在旧帧；"
                                 "请点亮手机屏幕、让 MiniCam 保持在前台", "warn")
        else:
            self.preview.set_stale(False, secs)

    # ---------- 刷新 ----------
    def refresh_all(self):
        self._refresh_all()

    def _refresh_all(self):
        self.refresh_state_ui()
        self.refresh_strip()
        self.refresh_receipt()
        self.refresh_metrics()
        self.refresh_ledger()
        self.refresh_buttons()

    @staticmethod
    def _set_label(lbl, text):
        if lbl.text() != text:
            lbl.setText(text)

    def _set_kv(self, key, text, style=None):
        old = self._kv_cache.get(key)
        lbl = self.kv[key]
        if old is not None and old[0] == text:
            if old[1] != style:
                lbl.setStyleSheet(style or "")
                self._kv_cache[key] = (text, style)
            return
        self._kv_cache[key] = (text, style)
        lbl.setText(text)
        if old is None or old[1] != style:
            lbl.setStyleSheet(style or "")

    def refresh_state_ui(self):
        s = STATE_CN.get(self.state, self.state)
        set_pill(self.pill_state, s, STATE_KIND.get(self.state, "gray"))
        self.chain.set_state(self.state)
        if self.state == "RECORDING" and self.cur:
            c = self.cur
            self._set_label(self.summary, "任务 %s · 片段 %s · %s / %.1f 秒" % (
                c.get("task_id", "—"), c.get("segment_id", "—"),
                clock_text(c.get("elapsed_ms", 0)), (c.get("max_duration_ms", 0) or 0) / 1000.0))
        elif self.state == "STARTING":
            self._set_label(self.summary, "等待手机开始录制…")
        elif self.state == "FINALIZING":
            self._set_label(self.summary, "等待文件收尾…")
        elif self.last_receipt:
            self._set_label(self.summary, "最近回执：%s · 任务 %s / %s" % (
                STATE_CN.get(self.last_receipt.get("state"), "—"),
                self.last_receipt.get("task_id", "—"), self.last_receipt.get("segment_id", "—")))
        else:
            self._set_label(self.summary, "尚未录制")

    def refresh_strip(self):
        h = self.health
        if not h:
            self.strip_lbl.setText("设备：未连接　·　系统：—　·　应用：—　·　相机：—　·　权限：—　·　存储：—")
            return
        dev = h.get("device") or {}
        app = h.get("app") or {}
        cam = h.get("camera") or {}
        perm = h.get("permission") or {}
        brand = BRAND_CN.get(str(dev.get("brand", "")), dev.get("brand") or "未知")
        model = str(dev.get("model") or "")
        for pre in ("MI ", "Redmi ", "HUAWEI ", "HONOR ", "OPPO ", "vivo ", "Xiaomi "):
            if model.startswith(pre):
                model = model[len(pre):]
                break
        name = (brand + (" " + model if model else "")).strip()
        txt = "设备：%s　·　系统：安卓 %s　·　应用：%s（接口 %s）　·　相机：%s　·　权限：%s　·　存储：%s 可用　·　探测耗时：%d 毫秒" % (
            name, dev.get("android", "—"), app.get("version", "—"), app.get("interface_version", "—"),
            "已绑定" if cam.get("bound") else "未绑定", "已授权" if perm.get("camera") else "未授权",
            fmt_bytes(h.get("storage_free_bytes")), self.probe_ms)
        self.strip_lbl.setText(txt)

    def refresh_receipt(self):
        r = self.last_receipt or {}
        st = r.get("state")
        if not st:
            set_pill(self.pill_receipt, "暂无", "gray")
            for k in self.kv:
                self._set_kv(k, "—", None)
            return
        set_pill(self.pill_receipt, STATE_CN.get(st, st), STATE_KIND.get(st, "gray"))
        self._set_kv("state", STATE_CN.get(st, st), "color:%s;" % STATE_COLOR.get(st, "#d5dbe3"))
        fr = r.get("fail_reason")
        self._set_kv("reason", "无" if not fr else fail_cn(fr))
        f = r.get("file") or {}
        rec = r.get("recorder") or {}
        dur = f.get("duration_ms") if f.get("duration_ms") is not None else rec.get("duration_ms")
        self._set_kv("dur", "—" if dur is None else "%d 毫秒（%.1f 秒）" % (dur, dur / 1000.0))
        size = f.get("size_bytes")
        self._set_kv("size", "—" if size is None else "%s（%d 字节）" % (fmt_bytes(size), size))
        self._set_kv("auto", "是" if r.get("auto_stopped") else "否")
        sha = str(f.get("sha256") or "")
        self._set_kv("sha", (sha[:4] + "…" + sha[-4:]) if len(sha) >= 8 else (sha or "—"))
        v = self.verify_map.get((r.get("task_id"), r.get("segment_id")))
        if v is None:
            self._set_kv("verify", "未校验", "color:#7b8794;")
        elif v["ok"]:
            self._set_kv("verify", "%d 项全部通过" % len(v["items"]), "color:#56c77e;")
        else:
            bad = sum(1 for _, o, _ in v["items"] if not o)
            self._set_kv("verify", "%d 项未通过，详见日志" % bad, "color:#f28383;")
        if v:
            self._set_kv("path", "片段/%s/%s.mp4" % (r.get("task_id"), r.get("segment_id")))
            self.kv["path"].setToolTip("录制数据/片段/%s/%s.mp4" % (r.get("task_id"), r.get("segment_id")))
        else:
            self._set_kv("path", "—")

    def refresh_metrics(self):
        def stat(vals):
            if not vals:
                return "—", "中位 / 95 分位 · 样本 0 轮"
            p50 = percentile(vals, 50)
            p95 = percentile(vals, 95)
            return "%d / %d 毫秒" % (round(p50), round(p95)), "中位 / 95 分位 · 样本 %d 轮" % len(vals)

        v, s = stat(self.lats_start)
        self.card_start.set(v, s)
        v, s = stat(self.lats_stop)
        self.card_stop.set(v, s)

    def _row_widget(self, left_text, right_text, right_color):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(8, 4, 8, 4)
        h.setSpacing(4)
        a = QLabel(left_text)
        a.setStyleSheet('font-family:"Consolas","Microsoft YaHei UI";font-size:13px;color:#cfd8e3;')
        b = QLabel(right_text)
        b.setStyleSheet("font-size:12px;color:%s;font-weight:600;" % right_color)
        h.addWidget(a)
        h.addStretch(1)
        h.addWidget(b)
        return w

    def refresh_ledger(self):
        self.task_list.clear()
        rows = []
        if self.state == "RECORDING" and self.cur:
            rows.append((self.cur.get("task_id", "—"), self.cur.get("segment_id", "—"), "录制中", "#f28383"))
        for r in reversed(self.ledger[-60:]):
            ok = r.get("可送剪辑") == "是"
            if ok:
                rows.append((r["任务编号"], r["片段编号"], "通过", "#56c77e"))
            elif r.get("状态") == "校验未通过":
                rows.append((r["任务编号"], r["片段编号"], "校验未通过", "#e0ad4a"))
            else:
                rows.append((r["任务编号"], r["片段编号"], "失败", "#f28383"))
        for task, seg, label, color in rows:
            w = self._row_widget("%s / %s" % (task, seg), label, color)
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 28))
            self.task_list.addItem(it)
            self.task_list.setItemWidget(it, w)
        ok_rows = [r for r in self.ledger if r.get("可送剪辑") == "是"]
        if ok_rows:
            r = ok_rows[-1]
            dur = r.get("时长毫秒")
            dur_txt = ("%.1f 秒" % (float(dur) / 1000.0)) if isinstance(dur, (int, float)) else "—"
            self.lbl_last_ok.setText("最近成功：%s · %s / %s" % (dur_txt, r["任务编号"], r["片段编号"]))
            self.lbl_verify_sum.setText("校验结论：%s · 可送剪辑" % r.get("校验结论", "—"))
            self.lbl_dir.setText("保存目录：片段/%s/" % r["任务编号"])
        else:
            self.lbl_last_ok.setText("最近成功：—")
            self.lbl_verify_sum.setText("校验结论：—")
            self.lbl_dir.setText("保存目录：片段/")

    def refresh_buttons(self):
        connected = self.connected
        busy = self.busy
        idle = self.state in ("IDLE", "DONE", "FAILED")
        self.btn_start.setEnabled(connected and not busy and idle)
        self.btn_stop.setEnabled(connected and not busy and self.state == "RECORDING")
        self.btn_pull.setEnabled(connected and not busy and self.state != "RECORDING"
                                 and bool(self.last_receipt) and self.last_receipt.get("state") == "DONE")
        self.btn_verify.setEnabled((not busy) and self.last_local is not None)
        self.btn_rounds.setEnabled(connected and not busy and idle)
        self.btn_export.setEnabled(bool(self.ledger))

    def set_state(self, state, cur):
        self.state = state
        if cur is not None:
            self.cur = cur
        elif state != "RECORDING":
            self.cur = None
        if state == "RECORDING" and self.cur:
            self.cur_task = self.cur.get("task_id")
            self.cur_seg = self.cur.get("segment_id")
        self.refresh_state_ui()
        self.refresh_buttons()

    # ---------- 任务执行 ----------
    def run_job(self, fn, on_done):
        self.busy = True
        self.refresh_buttons()
        j = Job(fn)
        self.jobs.append(j)
        j.prog.connect(self.on_job_prog)

        def _cleanup():
            if j in self.jobs:
                self.jobs.remove(j)

        def _done(res):
            _cleanup()
            self.busy = False
            try:
                on_done(res)
            except Exception as e:
                self.log("错误", "界面处理异常：%s" % e, "err")
            self.refresh_buttons()

        def _fail(msg):
            _cleanup()
            self.busy = False
            self.log("错误", "操作异常：%s" % msg, "err")
            self.refresh_buttons()

        j.finished.connect(j.deleteLater)
        j.done.connect(_done)
        j.fail.connect(_fail)
        j.start()

    def on_job_prog(self, o):
        if not isinstance(o, dict):
            return
        k = o.get("k")
        if k == "p":
            tot = o.get("tot") or 1
            self.pull_bar.setValue(int(1000 * min(1.0, float(o.get("got", 0)) / tot)))
            self.pull_sub.setText("%s / %s" % (fmt_bytes(o.get("got", 0)), fmt_bytes(tot)))
        elif k == "log":
            self.log(o.get("tag", "连跑"), o.get("text", ""), o.get("lvl", "info"))
        elif k == "rec":
            self.last_receipt = o["rec"]
            self.cur_task = o.get("task")
            self.cur_seg = o.get("seg")
            self.refresh_receipt()
        elif k == "state":
            self.set_state(o.get("state", "IDLE"), o.get("cur"))
            self.refresh_ledger()
        elif k == "ledger":
            self.verify_map[(o["task"], o["seg"])] = o["verify"]
            self.last_local = {"path": o["verify"]["path"], "task": o["task"], "seg": o["seg"], "rec": o.get("rec")}
            self._ledger_add(o["row"])
            self._save_csv()
            self.refresh_ledger()
            self.refresh_receipt()
            f = (o.get("rec") or {}).get("file") or {}
            self.log("文件校验", "任务 %s 校验%s：%s · 时长 %s 毫秒" % (
                o["task"], "通过" if o["verify"]["ok"] else "未通过", o["row"]["校验结论"],
                f.get("duration_ms", "—")), "ok" if o["verify"]["ok"] else "err")

    def _ledger_add(self, row):
        for i, r in enumerate(self.ledger):
            if r.get("任务编号") == row.get("任务编号") and r.get("片段编号") == row.get("片段编号"):
                self.ledger[i] = row
                return
        self.ledger.append(row)

    def _make_row(self, task, seg, rec, items, ok, path):
        f = rec.get("file") or {}
        try:
            rel = os.path.relpath(path, self.data_dir).replace("\\", "/")
        except Exception:
            rel = path
        pas = sum(1 for _, o, _ in items if o)
        return {"任务编号": task, "片段编号": seg,
                "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "状态": "已完成" if ok else "校验未通过",
                "时长毫秒": f.get("duration_ms", ""), "字节数": f.get("size_bytes", ""),
                "文件摘要": f.get("sha256", ""),
                "校验结论": ("%d/%d 项通过" % (pas, len(items))) if ok else ("%d 项未通过" % (len(items) - pas)),
                "文件路径": rel, "可送剪辑": "是" if ok else "否"}

    def _write_csv(self, path):
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
            w.writeheader()
            for r in self.ledger:
                w.writerow(r)

    def _save_csv(self):
        try:
            self._write_csv(os.path.join(self.data_dir, "记录表.csv"))
        except Exception as e:
            self.log("错误", "写入记录表失败：%s" % e, "err")

    def _next_task(self):
        prefix = self.prefix_edit.text().strip()
        if not prefix:
            prefix = datetime.now().strftime("%m%d")
        if not re.match(r"^[A-Za-z0-9_-]{1,30}$", prefix):
            self.log("提示", "任务前缀只能用字母、数字、横线、下划线（手机端接口要求）", "warn")
            return None
        self.task_seq += 1
        return "%s-%02d" % (prefix, self.task_seq), "S01"

    # ---------- 按钮动作 ----------
    def act_start(self):
        if self.busy or not self.connected or self.client is None:
            return
        nt = self._next_task()
        if not nt:
            return
        task, seg = nt
        max_s = self.max_spin.value()
        max_ms = max_s * 1000
        pre = {"framing_ready": bool(self.pre_box.isChecked()), "target_in_frame": bool(self.pre_box.isChecked()),
               "issued_by": "桌面控制台"}
        self.log("开始录制", "提交开始请求：任务 %s · 片段 %s · 上限 %d 秒 · %s" % (
            task, seg, max_s, "目标在框" if pre["target_in_frame"] else "目标未在框"), "info")
        client = self.client

        def job(emit):
            return do_start(client, task, seg, max_ms, pre)

        def done(res):
            ok, data, fr = res
            if ok:
                self.last_receipt = data
                self.cur_task = task
                self.cur_seg = seg
                lat = data.get("start_to_recording_ms")
                if isinstance(lat, (int, float)):
                    self.lats_start.append(lat)
                self.cur = {"task_id": task, "segment_id": seg, "elapsed_ms": 0, "max_duration_ms": max_ms}
                self.state = "RECORDING"
                self.log("开始录制", "录制已开始 · 启动耗时 %s 毫秒 · 请求号 %s" % (
                    lat, str(data.get("request_id", ""))[:8]), "ok")
                self.refresh_all()
            else:
                self._reject("开始录制", data, fr, task, seg)

        self.run_job(job, done)

    def _reject(self, what, data, fr, task, seg):
        self.log("错误", "%s被拒绝：%s" % (what, fail_cn(fr)), "err")
        st = data.get("state") if isinstance(data, dict) else None
        if st in STATE_CN:
            self.state = st
        if fr == "SEGMENT_EXISTS":
            self.log("提示", "同名片段已存在，再次点【开始录制】会自动换新任务编号", "muted")
        elif fr in ("PERMISSION_DENIED", "CAMERA_NOT_BOUND", "CAMERA_IN_USE"):
            self.log("提示", "请检查手机相机权限，或相机是否被其他程序占用", "muted")
        elif fr == "ALREADY_RECORDING":
            self.log("提示", "手机正在录制，请先点【停止录制】或等状态刷新", "muted")
        row = {"任务编号": task, "片段编号": seg, "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "状态": "失败", "时长毫秒": "", "字节数": "", "文件摘要": "",
               "校验结论": "失败原因：" + fail_cn(fr), "文件路径": "", "可送剪辑": "否"}
        self._ledger_add(row)
        self._save_csv()
        self.refresh_all()

    def act_stop(self):
        if self.busy or not self.connected or self.client is None:
            return
        r = self.last_receipt or {}
        task = self.cur_task or r.get("task_id")
        seg = self.cur_seg or r.get("segment_id") or "S01"
        if not task:
            self.log("提示", "还没有正在录制的任务", "warn")
            return
        self.log("停止录制", "提交停止请求：任务 %s · 片段 %s" % (task, seg), "info")
        client = self.client

        def job(emit):
            return do_stop(client, task, seg)

        def done(res):
            ok, data, fr = res
            if ok:
                self.last_receipt = data
                self.cur = None
                self.state = "DONE"
                lat = data.get("stop_to_done_ms")
                if isinstance(lat, (int, float)):
                    self.lats_stop.append(lat)
                f = data.get("file") or {}
                self.log("收尾完成", "录制结束 · 收尾耗时 %s 毫秒 · 时长 %s 毫秒 · 大小 %s" % (
                    lat, f.get("duration_ms", "—"), fmt_bytes(f.get("size_bytes"))), "ok")
                self.log("状态", "状态变化：录制中 → 已完成", "ok")
                self.refresh_all()
                if self.auto_pull.isChecked():
                    self.start_pull(task, seg, data)
            else:
                if isinstance(data, dict) and data:
                    self.last_receipt = data
                self.log("错误", "停止未成功：%s" % fail_cn(fr), "err")
                st = data.get("state") if isinstance(data, dict) else None
                self.state = st if st in STATE_CN else "FAILED"
                self.cur = None
                self.refresh_all()

        self.run_job(job, done)

    def start_pull(self, task, seg, rec):
        if self.pulling or not self.connected or self.client is None:
            return
        self.pulling = True
        dest_dir = os.path.join(self.data_dir, "片段", task)
        os.makedirs(dest_dir, exist_ok=True)
        path = os.path.join(dest_dir, seg + ".mp4")
        self.pull_lbl.setText("正在拉取原片：任务 %s · 片段 %s.mp4" % (task, seg))
        self.pull_bar.setValue(0)
        self.pull_sub.setText("")
        self.log("拉片", "开始拉取原片：任务 %s / %s.mp4" % (task, seg), "info")
        client = self.client
        q1, q2 = quote(task), quote(seg)

        def job(emit):
            try:
                info = client.download("/v1/file?task_id=%s&segment_id=%s" % (q1, q2), path,
                                       progress=lambda got, tot: emit({"k": "p", "got": got, "tot": tot}))
                if info["state"] and info["state"] != "DONE":
                    return {"fail": "手机标记该片段状态为 %s，不能送剪辑" % info["state"]}
                ok, items = clipcheck.verify(path, rec)
                return {"ok": ok, "items": items, "task": task, "seg": seg, "rec": rec,
                        "path": path, "size": info["size"]}
            except Exception as e:
                return {"fail": str(e) or type(e).__name__}

        def done(res):
            self.pulling = False
            if "fail" in res:
                self.pull_lbl.setText("拉取失败")
                self.pull_bar.setValue(0)
                self.pull_sub.setText(res["fail"])
                self.log("错误", "拉取原片失败：%s" % res["fail"], "err")
                self.refresh_buttons()
                return
            ok = res["ok"]
            items = res["items"]
            task, seg, path, rec = res["task"], res["seg"], res["path"], res["rec"]
            self.verify_map[(task, seg)] = {"ok": ok, "items": items, "path": path}
            self.last_local = {"path": path, "task": task, "seg": seg, "rec": rec}
            self.pull_lbl.setText("拉取完成：任务 %s · 片段 %s.mp4" % (task, seg))
            self.pull_bar.setValue(1000)
            self.pull_sub.setText("已保存 %s · %s" % (fmt_bytes(res.get("size")), "校验通过" if ok else "校验未通过"))
            if ok:
                f = rec.get("file") or {}
                self.log("文件校验", "校验通过（%d 项）：摘要一致 · 时长 %s 毫秒" % (
                    len(items), f.get("duration_ms", "—")), "ok")
            else:
                bad = [it for it in items if not it[1]]
                self.log("文件校验", "校验未通过（%d 项）：%s" % (
                    len(bad), "；".join("%s（%s）" % (n, d) for n, _, d in bad)), "err")
            row = self._make_row(task, seg, rec, items, ok, path)
            self._ledger_add(row)
            self._save_csv()
            self.refresh_all()

        self.run_job(job, done)

    def act_pull(self):
        r = self.last_receipt or {}
        if not r or r.get("state") != "DONE" or self.state == "RECORDING":
            self.log("提示", "还没有已完成的回执，暂时不能拉片", "warn")
            return
        self.start_pull(r.get("task_id"), r.get("segment_id"), r)

    def act_verify(self):
        if self.busy:
            return
        if not self.last_local:
            self.log("提示", "本机还没有已拉取的文件，先点【拉片】", "warn")
            return
        d = self.last_local

        def job(emit):
            ok, items = clipcheck.verify(d["path"], d["rec"])
            return {"ok": ok, "items": items}

        def done(res):
            ok, items = res["ok"], res["items"]
            self.verify_map[(d["task"], d["seg"])] = {"ok": ok, "items": items, "path": d["path"]}
            if ok:
                self.log("文件校验", "复检通过（%d 项）" % len(items), "ok")
            else:
                bad = [it for it in items if not it[1]]
                self.log("文件校验", "复检未通过（%d 项）：%s" % (
                    len(bad), "；".join("%s（%s）" % (n, dd) for n, _, dd in bad)), "err")
            self.refresh_all()

        self.run_job(job, done)

    def act_rounds(self):
        if self.busy or not self.connected or self.client is None:
            return
        n = self.rounds_spin.value()
        each = self.each_spin.value()
        max_ms = self.max_spin.value() * 1000
        prefix = self.prefix_edit.text().strip() or datetime.now().strftime("%m%d")
        if not re.match(r"^[A-Za-z0-9_-]{1,30}$", prefix):
            self.log("提示", "任务前缀只能用字母、数字、横线、下划线（手机端接口要求）", "warn")
            return
        base = self.task_seq
        client = self.client
        pre = {"framing_ready": True, "target_in_frame": bool(self.pre_box.isChecked()), "issued_by": "桌面控制台"}
        self.log("连跑", "开始连跑 %d 轮 · 每轮约 %d 秒 · 任务前缀 %s" % (n, each, prefix), "info")

        def job(emit):
            ls, lt = [], []
            done = 0
            used = 0
            fail = ""
            for i in range(n):
                task = "%s-%02d" % (prefix, base + i + 1)
                seg = "S01"
                used += 1
                emit({"k": "log", "tag": "连跑", "lvl": "info",
                      "text": "第 %d/%d 轮：任务 %s · 提交开始" % (i + 1, n, task)})
                ok, data, fr = do_start(client, task, seg, max_ms, pre)
                if not ok:
                    fail = "第 %d 轮开始失败：%s" % (i + 1, fail_cn(fr))
                    break
                if isinstance(data.get("start_to_recording_ms"), (int, float)):
                    ls.append(data["start_to_recording_ms"])
                emit({"k": "rec", "rec": data, "task": task, "seg": seg})
                emit({"k": "state", "state": "RECORDING", "cur": {
                    "task_id": task, "segment_id": seg, "elapsed_ms": 0, "max_duration_ms": max_ms}})
                t0 = time.time()
                aborted = False
                while time.time() - t0 < each:
                    time.sleep(0.1)
                    if self._closing:
                        aborted = True
                        break
                if aborted:
                    fail = "连跑被中断"
                    break
                ok, data, fr = do_stop(client, task, seg)
                if not ok:
                    fail = "第 %d 轮停止失败：%s" % (i + 1, fail_cn(fr))
                    break
                if isinstance(data.get("stop_to_done_ms"), (int, float)):
                    lt.append(data["stop_to_done_ms"])
                emit({"k": "rec", "rec": data, "task": task, "seg": seg})
                dest_dir = os.path.join(self.data_dir, "片段", task)
                os.makedirs(dest_dir, exist_ok=True)
                path = os.path.join(dest_dir, seg + ".mp4")
                try:
                    info = client.download("/v1/file?task_id=%s&segment_id=%s" % (quote(task), quote(seg)), path)
                except NetError as e:
                    fail = "第 %d 轮拉片失败：%s" % (i + 1, e)
                    break
                if info["state"] and info["state"] != "DONE":
                    fail = "第 %d 轮：手机标记片段状态为 %s" % (i + 1, info["state"])
                    break
                vok, items = clipcheck.verify(path, data)
                row = self._make_row(task, seg, data, items, vok, path)
                emit({"k": "ledger", "row": row,
                      "verify": {"ok": vok, "items": items, "path": path},
                      "task": task, "seg": seg, "rec": data})
                if not vok:
                    fail = "第 %d 轮文件校验未通过" % (i + 1)
                    break
                emit({"k": "state", "state": "DONE", "cur": None})
                done += 1
            return {"ls": ls, "lt": lt, "done": done, "used": used, "fail": fail, "n": n, "prefix": prefix}

        def done(res):
            self.task_seq = base + res["used"]
            self.lats_start.extend(res["ls"])
            self.lats_stop.extend(res["lt"])
            if res["done"]:
                self.log("连跑", "连跑结束：成功 %d / %d 轮" % (res["done"], res["n"]),
                         "ok" if not res["fail"] else "warn")
            if res["fail"]:
                self.log("错误", "连跑中止：%s" % res["fail"], "err")
            if res["ls"]:
                self.log("连跑", "开始→录制 中位 %d 毫秒 · 停止→完成 中位 %d 毫秒" % (
                    round(percentile(res["ls"], 50)), round(percentile(res["lt"], 50)) if res["lt"] else 0), "info")
            self._write_summary(res)
            self.refresh_all()

        self.run_job(job, done)

    def _write_summary(self, res):
        try:
            ls, lt = res["ls"], res["lt"]

            def line(name, vals):
                if not vals:
                    return "| %s | 0 | — | — |" % name
                return "| %s | %d | %d | %d |" % (name, len(vals), round(percentile(vals, 50)), round(percentile(vals, 95)))

            txt = "\n".join([
                "# 连跑汇总（任务前缀 %s）" % res["prefix"],
                "",
                "- 结果：成功 %d / %d 轮%s" % (res["done"], res["n"], ("；中止原因：" + res["fail"]) if res["fail"] else ""),
                "- 时间：%s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "- 说明：本汇总由电脑端控制台生成，数据来自手机回执里的毫秒字段。",
                "",
                "| 时延项（毫秒） | 样本 | 中位 | 95 分位 |",
                "|---|---|---|---|",
                line("开始→录制", ls),
                line("停止→完成", lt),
                "",
            ])
            with open(os.path.join(self.data_dir, "连跑汇总_%s.md" % res["prefix"]), "w",
                      encoding="utf-8-sig" if False else "utf-8") as f:
                f.write(txt)
        except Exception as e:
            self.log("错误", "写入连跑汇总失败：%s" % e, "err")

    def act_export(self):
        if not self.ledger:
            self.log("提示", "还没有记录可导出", "warn")
            return
        d = os.path.join(self.data_dir, "导出")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "记录表_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M%S"))
        try:
            self._write_csv(p)
            self.log("导出", "已导出记录表：导出/%s" % os.path.basename(p), "ok")
        except Exception as e:
            self.log("错误", "导出失败：%s" % e, "err")

    def act_open_dir(self):
        os.makedirs(self.data_dir, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.data_dir))

    def closeEvent(self, ev):
        self._closing = True
        self._save_cfg()
        self._stop_link()
        if self.sim is not None:
            self.sim.stop()
            self.sim = None
        for j in list(self.jobs):
            try:
                j.wait(600)
            except Exception:
                pass
        ev.accept()


# ---------------------------------------------------------------- 自检

class SelfTest:
    def __init__(self, win, outdir):
        super().__init__()
        self.win = win
        self.outdir = outdir
        os.makedirs(outdir, exist_ok=True)
        self.step = 0
        self.t = 0.0
        self.t2 = 0.0
        self.t0 = time.time()
        self.timer = QTimer()
        self.timer.timeout.connect(self.tick)

    def start(self):
        self.timer.start(200)
        QTimer.singleShot(500, self.boot)

    def boot(self):
        self.win.btn_demo.setChecked(True)

    def shot(self, name):
        self.win.grab().save(os.path.join(self.outdir, name))

    def tick(self):
        w = self.win
        now = time.time()
        if now - self.t0 > 90:
            self.finish()
            return
        if self.step == 0:
            if w.connected and w.health and w.state == "IDLE":
                if not self.t:
                    self.t = now
                elif now - self.t > 1.8:
                    self.shot("01_已连接.png")
                    w.act_start()
                    self.step = 1
                    self.t = 0.0
                    self.t2 = 0.0
        elif self.step == 1:
            if w.state == "RECORDING" and w.cur:
                if not self.t2:
                    self.t2 = now
                elif now - self.t2 > 1.8:
                    self.shot("02_录制中.png")
                    self.step = 2
                    self.t = now
        elif self.step == 2:
            if now - self.t > 2.2:
                w.act_stop()
                self.step = 3
                self.t = now
        elif self.step == 3:
            if len(w.ledger) >= 1 and not w.pulling and not w.busy and now - self.t > 1.0:
                self.shot("03_已完成校验.png")
                w.rounds_spin.setValue(3)
                w.each_spin.setValue(2)
                w.act_rounds()
                self.step = 4
                self.t = now
        elif self.step == 4:
            if not w.busy and len(w.ledger) >= 4 and now - self.t > 1.0:
                self.shot("04_连跑结束.png")
                self.step = 5
                self.t = now
        elif self.step == 5:
            if now - self.t > 0.5:
                self.finish()

    def finish(self):
        self.timer.stop()
        w = self.win
        w.close()
        QApplication.quit()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", default="")
    ap.add_argument("--datadir", default="")
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()

    app = QApplication(sys.argv)
    app.setStyleSheet(QSS)
    app.setFont(QFont("Microsoft YaHei UI", 9))

    # 窗口/任务栏图标：源码运行时取程序目录下的 图标.ico，打包后取 exe 内附带的
    icon_dirs = [os.path.dirname(os.path.abspath(__file__))]
    if getattr(sys, "frozen", False):
        icon_dirs = [getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.executable)] + icon_dirs
    for d in icon_dirs:
        p = os.path.join(d, "图标.ico") if d else ""
        if p and os.path.exists(p):
            app.setWindowIcon(QIcon(p))
            break

    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    data_dir = args.datadir or os.path.join(base, "录制数据")
    win = MainWindow(data_dir)
    win.show()
    if args.selftest:
        win._selftest = SelfTest(win, args.selftest)
        win._selftest.start()
    elif args.demo:
        QTimer.singleShot(400, lambda: win.btn_demo.setChecked(True))
    else:
        QTimer.singleShot(350, win.startup_connect)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
