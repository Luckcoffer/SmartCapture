# -*- coding: utf-8 -*-
"""连续帧消费示例：识别/置信度/门控同学从这里接入。

minicam_lib 只负责“连续给新帧 + 时间戳/元数据”，不做识别、置信度、构图就绪、丢目标策略。
用法（Termux, ~/minicam 下）：

    export MINICAM_HOST=10.185.248.58
    python frames_example.py

或在自己的脚本里：

    from minicam_lib import MiniCamClient, iter_frames
    client = MiniCamClient("10.185.248.58")
    for frame in iter_frames(client, duration_s=30):
        jpeg = frame["jpeg"]          # JPEG bytes
        meta = frame                  # 同时含 seq/epoch_ms/mono_ms/width/height/rotation/frame_age_ms/ts_wall_ms/fetch_ms
        # 把你的识别/置信度/门控代码接在这里
"""

from __future__ import annotations

import os
import sys

from minicam_lib import MiniCamClient, iter_frames


def handle_frame(jpeg: bytes, meta: dict) -> None:
    """接入点：收到一帧新图时调用。这里只是占位，不做任何识别。"""
    return None


def main() -> int:
    host = os.environ.get("MINICAM_HOST") or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not host:
        print("请设置 MINICAM_HOST 或传参：python frames_example.py <拍摄端IP>")
        return 2
    port = int(os.environ.get("MINICAM_PORT", "8765"))
    client = MiniCamClient(host, port)
    count = 0
    for frame in iter_frames(client, duration_s=10.0, poll_interval=0.0,
                             on_event=lambda ev: print("EVENT", ev, flush=True)):
        count += 1
        meta = {k: frame[k] for k in ("seq", "epoch_ms", "mono_ms", "width", "height",
                                      "rotation", "frame_age_ms", "ts_wall_ms", "fetch_ms")}
        handle_frame(frame["jpeg"], meta)
        print("frame", count, "seq", frame["seq"], "%sx%s" % (frame["width"], frame["height"]),
              "rot", frame["rotation"], "fetch_ms", frame["fetch_ms"], flush=True)
    print("done frames:", count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
