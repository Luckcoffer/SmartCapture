#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""片段核验：原片文件本体 + 回执对账（MP4 顶层块、mvhd 时长、sha256）。"""
import hashlib
import os
import struct


def file_sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def parse_top_boxes(path):
    """返回 ([(类型, 起始偏移, 长度)], 错误说明或 None)。"""
    total = os.path.getsize(path)
    boxes = []
    pos = 0
    with open(path, "rb") as f:
        while pos + 8 <= total:
            f.seek(pos)
            head = f.read(8)
            if len(head) < 8:
                return boxes, "文件头不完整"
            size, typ = struct.unpack(">I4s", head)
            typ = typ.decode("latin1", "replace")
            if size == 1:
                ext = f.read(8)
                if len(ext) < 8:
                    return boxes, "块长度字段不完整"
                size = struct.unpack(">Q", ext)[0]
            elif size == 0:
                size = total - pos
            if size < 8:
                return boxes, "第 %d 个块长度非法" % (len(boxes) + 1)
            if pos + size > total:
                return boxes, "%s 块被截断" % typ
            boxes.append((typ, pos, size))
            pos += size
    return boxes, None


def mvhd_duration_ms(path, boxes):
    for typ, pos, size in boxes:
        if typ != "moov":
            continue
        with open(path, "rb") as f:
            f.seek(pos + 8)
            data = f.read(size - 8)
        p = 0
        while p + 8 <= len(data):
            sz, t = struct.unpack(">I4s", data[p:p + 8])
            t = t.decode("latin1", "replace")
            if sz < 8:
                break
            if t == "mvhd":
                body = data[p + 8:p + sz]
                if not body:
                    return None
                ver = body[0]
                if ver == 1:
                    if len(body) < 32:
                        return None
                    ts, dur = struct.unpack(">IQ", body[20:32])
                else:
                    if len(body) < 20:
                        return None
                    ts, dur = struct.unpack(">II", body[12:20])
                return dur * 1000.0 / ts if ts else None
            p += sz
    return None


def verify_clip(path, receipt, tol_ms=250.0):
    """返回 (是否全部通过, [(项目名, 是否通过, 说明), ...])。"""
    items = []

    def add(name, ok, note=""):
        items.append((name, bool(ok), note or ""))

    rc = receipt or {}
    fobj = rc.get("file") or {}
    add("回执状态为已完成", rc.get("state") == "DONE",
        "状态 %s" % rc.get("state") if rc.get("state") != "DONE" else "已完成")
    add("回执含文件信息", bool(fobj), "字段齐全" if fobj else "缺少文件信息")
    exists = os.path.exists(path)
    add("文件已保存到本机", exists, path if exists else "找不到文件")
    if not exists:
        return False, items
    size = os.path.getsize(path)
    add("文件大小大于零", size > 0, "%d 字节" % size)
    rsize = fobj.get("size_bytes")
    add("字节数与回执一致", rsize == size, "回执 %s / 实际 %d" % (rsize, size))
    rsha = str(fobj.get("sha256") or "").lower()
    asha = file_sha256(path)
    add("文件摘要与回执一致", bool(rsha) and rsha == asha,
        "回执 %s… / 实际 %s…" % (rsha[:12], asha[:12]))
    boxes, err = parse_top_boxes(path)
    names = [b[0] for b in boxes]
    add("视频结构完整", err is None and all(x in names for x in ("ftyp", "moov", "mdat")),
        err or "顶层块：" + " ".join(names))
    mvhd = mvhd_duration_ms(path, boxes) if err is None else None
    add("时长可读出", mvhd is not None and mvhd > 0,
        "%.0f 毫秒" % mvhd if mvhd else "读不到时长")
    rdur = fobj.get("duration_ms")
    if mvhd is not None and rdur is not None:
        add("时长与回执一致", abs(mvhd - float(rdur)) <= tol_ms,
            "回执 %s 毫秒 / 文件 %.0f 毫秒" % (rdur, mvhd))
    else:
        add("时长与回执一致", False, "回执或文件缺少时长")
    all_ok = all(ok for _, ok, _ in items)
    return all_ok, items


verify = verify_clip
