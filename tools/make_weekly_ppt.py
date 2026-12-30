# -*- coding: utf-8 -*-
"""生成本周两页汇报 PPT：双机通信（HTTP/JSON）+ 连续帧/实时预览 + ESP 心跳。"""

from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement

FONT = "Microsoft YaHei"
NAVY = RGBColor(0x0F, 0x2A, 0x44)
TEAL = RGBColor(0x0E, 0x7C, 0x86)
TEAL_LIGHT = RGBColor(0xE6, 0xF4, 0xF5)
BG = RGBColor(0xF7, 0xF9, 0xFC)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
TEXT = RGBColor(0x1F, 0x29, 0x37)
MUTED = RGBColor(0x6B, 0x72, 0x80)
BORDER = RGBColor(0xD9, 0xE2, 0xEC)
ORANGE = RGBColor(0xC2, 0x5A, 0x1F)
ORANGE_LIGHT = RGBColor(0xFD, 0xF1, 0xE7)
GREEN = RGBColor(0x1B, 0x7F, 0x4B)
GREEN_LIGHT = RGBColor(0xE8, 0xF5, 0xEC)


def set_font(run, size=12, bold=False, color=TEXT, name=FONT, italic=False):
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.name = name
    run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    ea = rPr.find(qn("a:ea"))
    if ea is None:
        ea = OxmlElement("a:ea")
        latin = rPr.find(qn("a:latin"))
        if latin is not None:
            latin.addnext(ea)
        else:
            rPr.append(ea)
    ea.set("typeface", name)


def add_text(slide, x, y, w, h, paragraphs, align=PP_ALIGN.LEFT,
             valign=MSO_ANCHOR.TOP, margins=(0, 0, 0, 0)):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left, tf.margin_right, tf.margin_top, tf.margin_bottom = [Inches(m) for m in margins]
    first = True
    for spec in paragraphs:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.alignment = spec.get("align", align)
        if spec.get("space_before") is not None:
            p.space_before = Pt(spec["space_before"])
        if spec.get("space_after") is not None:
            p.space_after = Pt(spec["space_after"])
        if spec.get("line_spacing") is not None:
            p.line_spacing = spec["line_spacing"]
        for rs in spec["runs"]:
            r = p.add_run()
            r.text = rs["text"]
            set_font(r, size=rs.get("size", 12), bold=rs.get("bold", False),
                     color=rs.get("color", TEXT), italic=rs.get("italic", False))
    return tb


def add_card(slide, x, y, w, h, fill=WHITE, line=BORDER, radius=0.08):
    shp = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    try:
        shp.adjustments[0] = radius
    except Exception:
        pass
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    shp.line.color.rgb = line
    shp.line.width = Pt(0.75)
    shp.shadow.inherit = False
    return shp


def add_rect(slide, x, y, w, h, fill, line=None):
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = line
        shp.line.width = Pt(0.75)
    shp.shadow.inherit = False
    return shp


def add_header(slide, eyebrow, title, subtitle=None):
    add_rect(slide, 0, 0, 13.333, 0.12, TEAL)
    add_text(slide, 0.55, 0.28, 12.2, 0.28, [
        {"runs": [{"text": eyebrow, "size": 10.5, "bold": True, "color": TEAL}]}
    ])
    add_text(slide, 0.55, 0.52, 12.2, 0.62, [
        {"runs": [{"text": title, "size": 27, "bold": True, "color": NAVY}]}
    ])
    if subtitle:
        add_text(slide, 0.55, 1.10, 12.2, 0.32, [
            {"runs": [{"text": subtitle, "size": 12, "color": MUTED}]}
        ])


def add_footer(slide, page):
    add_rect(slide, 0.55, 7.02, 12.23, 0.012, BORDER)
    add_text(slide, 0.55, 7.08, 7.2, 0.28, [
        {"runs": [{"text": "汇报人：李尉民 ｜ 309 工作室 · 具身智能拍片机器人", "size": 9, "color": MUTED}]}
    ])
    add_text(slide, 9.7, 7.08, 3.08, 0.28, [
        {"runs": [{"text": "2026-12-24 ｜ %d / 2" % page, "size": 9, "color": MUTED}]}
    ], align=PP_ALIGN.RIGHT)


def build():
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # ================================================================ 第 1 页
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = BG

    add_header(
        slide,
        "309 工作室 · 具身智能拍片机器人 · 本周报告",
        "双机通信与 ESP 心跳链路打通",
        "计算端 Termux  ⇄  拍摄端 MiniCam（HTTP / JSON）  ⇄  ESP32（HTTP 心跳 + UDP 广播）",
    )

    # 左栏：本周完成
    add_text(slide, 0.55, 1.55, 7.1, 0.32, [
        {"runs": [{"text": "本周完成", "size": 14, "bold": True, "color": NAVY}]}
    ])
    items = [
        ("01", "双机协议控制",
         "Termux 端实现 health / preview / start / stop / file / events；请求、回执、超时、幂等重发与 /v1/status 对账形成闭环。"),
        ("02", "真实双机录制跑通",
         "Termux + Redmi 2312DRA50C（MiniCam 0.2.0）：s001.mp4 时长 9.89 s、24.15 MB；sha256 三处一致，ffprobe 解码通过。"),
        ("03", "连续帧与实时预览",
         "observe / iter_frames 按 seq 去重交付新帧与时间戳；live 网页实时查看（自动旋转、帧龄、断连/停滞提示）。"),
        ("04", "ESP32 心跳链路",
         "ESP-IDF 固件（Wi-Fi STA + HTTP /api/ping + UDP 8766 广播）；Termux esp_link discover/ping；ESP 已连热点拿到 IP。"),
        ("05", "质量与文档",
         "19 项离线自测全部通过；每次运行落盘 messages / receipts / status / timeline / summary 证据；API 与零基础教程已写。"),
    ]
    top = 1.95
    card_h = 0.90
    gap = 0.12
    for idx, (num, title, desc) in enumerate(items):
        y = top + idx * (card_h + gap)
        add_card(slide, 0.55, y, 7.1, card_h, fill=WHITE, line=BORDER)
        add_text(slide, 0.70, y + 0.16, 0.5, 0.5, [
            {"runs": [{"text": num, "size": 17, "bold": True, "color": TEAL}]}
        ])
        add_text(slide, 1.22, y + 0.09, 6.3, 0.26, [
            {"runs": [{"text": title, "size": 12, "bold": True, "color": NAVY}]}
        ])
        add_text(slide, 1.22, y + 0.36, 6.3, 0.52, [
            {"runs": [{"text": desc, "size": 9.6, "color": MUTED}], "line_spacing": 1.05}
        ])

    # 右栏：链路图
    add_card(slide, 7.95, 1.55, 4.83, 5.24, fill=WHITE, line=BORDER)
    add_text(slide, 8.15, 1.68, 4.5, 0.3, [
        {"runs": [{"text": "当前链路（三设备同一 2.4GHz 热点）", "size": 12.5, "bold": True, "color": NAVY}]}
    ])

    def node(x, y, w, h, title, sub, fill, line, title_color, sub_color):
        add_card(slide, x, y, w, h, fill=fill, line=line, radius=0.12)
        add_text(slide, x + 0.12, y + 0.12, w - 0.24, 0.3, [
            {"runs": [{"text": title, "size": 12, "bold": True, "color": title_color}], "align": PP_ALIGN.CENTER}
        ])
        add_text(slide, x + 0.12, y + 0.43, w - 0.24, 0.28, [
            {"runs": [{"text": sub, "size": 9, "color": sub_color}], "align": PP_ALIGN.CENTER}
        ])

    node(8.45, 2.05, 3.85, 0.80, "拍摄端手机 · MiniCam",
         "HTTP :8765 ｜ JSON 回执 / MP4 原片", TEAL_LIGHT, TEAL, NAVY, MUTED)
    node(8.45, 3.65, 3.85, 0.88, "计算端手机 · Termux（Python 标准库）",
         "minicam.py ｜ esp_link.py ｜ live 预览", NAVY, NAVY, WHITE, RGBColor(0xCF, 0xE3, 0xE8))
    node(8.45, 5.32, 3.85, 0.80, "ESP32 · 心跳固件（ESP-IDF）",
         "HTTP :8080 ｜ UDP 8766 广播", ORANGE_LIGHT, ORANGE, NAVY, MUTED)

    # 箭头（上：计算端→拍摄端；下：计算端→ESP）
    up = slide.shapes.add_shape(MSO_SHAPE.UP_ARROW, Inches(9.92), Inches(2.92), Inches(0.32), Inches(0.66))
    up.fill.solid(); up.fill.fore_color.rgb = TEAL; up.line.fill.background(); up.shadow.inherit = False
    down = slide.shapes.add_shape(MSO_SHAPE.DOWN_ARROW, Inches(9.92), Inches(4.60), Inches(0.32), Inches(0.66))
    down.fill.solid(); down.fill.fore_color.rgb = ORANGE; down.line.fill.background(); down.shadow.inherit = False

    add_text(slide, 10.34, 2.98, 2.1, 0.55, [
        {"runs": [{"text": "GET / POST", "size": 9.5, "bold": True, "color": TEAL}]},
        {"runs": [{"text": "请求 + JSON 回执", "size": 8.5, "color": MUTED}]},
    ])
    add_text(slide, 10.34, 4.66, 2.1, 0.55, [
        {"runs": [{"text": "HTTP ping", "size": 9.5, "bold": True, "color": ORANGE}]},
        {"runs": [{"text": "监听 UDP 发现", "size": 8.5, "color": MUTED}]},
    ])

    add_text(slide, 8.15, 6.28, 4.45, 0.42, [
        {"runs": [{"text": "拍摄端 MiniCam 0.2.0 ｜ ESP-IDF v6.1.1（目标 ESP32）｜ Termux Python 3.14",
                   "size": 8, "color": MUTED}]}
    ])
    add_footer(slide, 1)
    slide.notes_slide.notes_text_frame.text = (
        "数据来源：runs/record-20261218-200541-5afa8a/summary.json；termux/selftest.py 19/19；"
        "ESP 串口 Got IP 10.220.165.244。对应任务书 3.1/3.2/5.1 W2/7.2。"
    )

    # ================================================================ 第 2 页
    slide2 = prs.slides.add_slide(prs.slide_layouts[6])
    bg2 = slide2.background.fill
    bg2.solid()
    bg2.fore_color.rgb = BG
    add_header(slide2, "309 工作室 · 具身智能拍片机器人 · 本周报告（续）",
               "本周验证、问题与下周计划",
               "数据、证据与遗留项（未实物验证的不算通过）")

    tiles = [
        ("9.89 s / 24.15 MB", "真实双机原片 s001.mp4（请求 10 s）", TEAL, TEAL_LIGHT),
        ("sha256 × 3 一致", "响应头 / 回执 / 本地重算；ffprobe 9.892 s 可解码", GREEN, GREEN_LIGHT),
        ("19 / 19", "离线协议与链路自测通过（含 ESP 心跳假服务）", TEAL, TEAL_LIGHT),
        ("已拿 IP", "ESP32 连接热点 10.220.165.244（Termux ping 待实测）", ORANGE, ORANGE_LIGHT),
    ]
    tx = 0.55
    tw = 2.95
    tg = 0.145
    for i, (big, label, color, bgc) in enumerate(tiles):
        x = tx + i * (tw + tg)
        add_card(slide2, x, 1.52, tw, 0.98, fill=bgc, line=color, radius=0.12)
        add_text(slide2, x + 0.14, 1.63, tw - 0.28, 0.38, [
            {"runs": [{"text": big, "size": 17, "bold": True, "color": color}]}
        ])
        add_text(slide2, x + 0.14, 2.02, tw - 0.28, 0.40, [
            {"runs": [{"text": label, "size": 8.6, "color": MUTED}], "line_spacing": 1.0}
        ])

    # 左下：协议与工程要点
    add_card(slide2, 0.55, 2.72, 6.0, 4.08, fill=WHITE, line=BORDER)
    add_text(slide2, 0.78, 2.86, 5.5, 0.3, [
        {"runs": [{"text": "协议与工程要点（对齐协议笔记）", "size": 13, "bold": True, "color": NAVY}]}
    ])
    points = [
        [("HTTP / JSON：", True), ("请求与回执都用 JSON；拒绝原因由 HTTP 状态码 + fail_reason 表达（200 / 400 / 403 / 404 / 409 / 503 / 504 / 507）。", False)],
        [("超时不等于成功：", True), ("同一 request_id 幂等重发 + /v1/status 对账；stop 超时用 last_receipt 核对，拿不到就判 STOP_TIMEOUT_UNKNOWN / FINALIZE_TIMEOUT，不猜。", False)],
        [("链路与证据：", True), ("watch 周期采样 health/status/preview，检测断连与预览停滞；RunLogger 落盘 messages / receipts / status / timeline / summary。", False)],
        [("职责边界：", True), ("observe / iter_frames 只给连续帧与时间戳；识别、置信度、构图门控由视觉模块实现；拍摄端不校验 precondition。", False)],
    ]
    py = 3.30
    for runs in points:
        add_text(slide2, 0.78, py, 0.18, 0.3, [
            {"runs": [{"text": "•", "size": 12, "bold": True, "color": TEAL}]}
        ])
        add_text(slide2, 0.98, py, 5.35, 0.78, [
            {"runs": [{"text": t, "size": 10, "bold": b,
                       "color": NAVY if b else TEXT} for t, b in runs],
             "line_spacing": 1.08}
        ])
        py += 0.82

    # 右上：待解决 / 风险
    add_card(slide2, 6.80, 2.72, 5.98, 1.93, fill=WHITE, line=BORDER)
    add_text(slide2, 7.02, 2.85, 5.5, 0.3, [
        {"runs": [{"text": "待解决 / 风险", "size": 13, "bold": True, "color": ORANGE}]}
    ])
    risks = [
        "三设备同热点完整联调与真机故障用例（重复 segment、断连、权限拒绝）尚未留证。",
        "ESP 心跳仅到“连上热点拿到 IP”，Termux 端 ping / status 待实测；舵机尚未接入。",
        "拍摄端仅 Redmi 一台机型；真实商品盒正面 / 侧面构图与 60% 中心区指标未验。",
    ]
    ry = 3.22
    for r in risks:
        add_text(slide2, 7.02, ry, 0.16, 0.3, [
            {"runs": [{"text": "•", "size": 12, "bold": True, "color": ORANGE}]}
        ])
        add_text(slide2, 7.22, ry, 5.35, 0.38, [
            {"runs": [{"text": r, "size": 9.6, "color": TEXT}], "line_spacing": 1.05}
        ])
        ry += 0.44

    # 右下：下周计划
    add_card(slide2, 6.80, 4.82, 5.98, 1.98, fill=WHITE, line=BORDER)
    add_text(slide2, 7.02, 4.95, 5.5, 0.3, [
        {"runs": [{"text": "下周计划", "size": 13, "bold": True, "color": TEAL}]}
    ])
    plans = [
        "真机复测：live / observe 与断连、权限拒绝、重复片段，补齐证据与 5 轮预演记录。",
        "云台闭环：ESP 加 /api/pan、/api/tilt 与 PWM，接入目标偏差；Termux 端沿用 HTTP 调用。",
        "出片链路：连续帧 → 视觉识别 / 构图就绪 → 自动录制 → 裁剪拼接与回读校验。",
    ]
    ly = 5.32
    for i, p in enumerate(plans, 1):
        add_text(slide2, 7.02, ly, 0.28, 0.3, [
            {"runs": [{"text": str(i), "size": 11.5, "bold": True, "color": TEAL}]}
        ])
        add_text(slide2, 7.30, ly, 5.3, 0.42, [
            {"runs": [{"text": p, "size": 9.6, "color": TEXT}], "line_spacing": 1.05}
        ])
        ly += 0.47

    add_footer(slide2, 2)
    slide2.notes_slide.notes_text_frame.text = (
        "未验证项如实列出：ESP 仅验证连上热点并取得 IP，Termux ping 待跑；live/observe 真机待复测；"
        "真实商品盒构图与多机型未验。数据来源：summary.json、selftest 19/19、ESP 串口日志。"
    )

    out = "本周报告_双机通信与ESP心跳_20261224.pptx"
    prs.save(out)
    print("saved", out)


if __name__ == "__main__":
    build()
