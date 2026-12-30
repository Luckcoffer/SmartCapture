#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""双机通信机械臂 — 全功能统一命令行工具 (零第三方依赖，直接操作工作台/ESP32/K40/MiniCam)。

常用示例（建议先在 PowerShell 定义：$py='C:\Users\liweimin\AppData\Local\Python\bin\python.exe'）：
  & $py C:\Project\双机通信机械臂\arm_cli.py status
  & $py C:\Project\双机通信机械臂\arm_cli.py track off
  & $py C:\Project\双机通信机械臂\arm_cli.py roi set 0.20 0.25 0.60 0.50 --mode object
  & $py C:\Project\双机通信机械臂\arm_cli.py axis 0 --delta 10
  & $py C:\Project\双机通信机械臂\arm_cli.py roll360 90
  & $py C:\Project\双机通信机械臂\arm_cli.py face side
  & $py C:\Project\双机通信机械臂\arm_cli.py pose goto <id>
"""
import argparse
import base64
import json
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_WB = "http://127.0.0.1:8899"
DEFAULT_ESP_IP = "10.220.165.209"
DEFAULT_ESP_UDP = 9876
DEFAULT_K40 = "http://127.0.0.1:8091"


def http_json(url: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 8.0) -> Dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"ok": False, "http_status": e.code, "error": raw}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def udp_json(host: str, port: int, payload: Dict[str, Any], wait_s: float = 0.8) -> Dict[str, Any]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(wait_s)
    try:
        s.sendto(json.dumps(payload, separators=(",", ":")).encode("utf-8"), (host, port))
        if wait_s <= 0:
            return {"ok": True, "sent": True}
        data, _ = s.recvfrom(4096)
        return json.loads(data.decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        s.close()


def pp(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def print_roi_summary(res: Dict[str, Any], save_crop: Optional[str] = None) -> None:
    roi = res.get("roi") or res.get("inspect") or {}
    print(f"[ROI] 后端={res.get('backend', '-')}  模式={roi.get('roi_follow_mode', '-')}  激活={roi.get('roi_mode')}")
    print(f"[结论] {roi.get('roi_verdict_text', '-')}")
    dets = roi.get("roi_detections") or []
    if not dets:
        print("  (框内未检出物体)")
    for i, d in enumerate(dets, 1):
        m_tag = f"  ✅ 命中已标记物「{d.get('marked_name')}」({int(float(d.get('match_score', 0))*100)}%)" if d.get("marked_match") else ""
        print(
            f"  #{i} [{d.get('source')}] {d.get('label')}  "
            f"置信度={int(float(d.get('confidence', 0))*100)}%  "
            f"颜色={d.get('color', '-')}  框={d.get('bbox')}  占比={d.get('area_pct', '-')}%{m_tag}"
        )
    if save_crop and roi.get("crop_b64"):
        out = Path(save_crop)
        out.write_bytes(base64.b64decode(roi["crop_b64"]))
        print(f"[已保存框内识别放大图] {out.resolve()}")


def main() -> int:
    ap = argparse.ArgumentParser(description="双机通信机械臂 — 统一命令行控制工具")
    ap.add_argument("--wb", default=DEFAULT_WB, help=f"本地工作台地址，默认 {DEFAULT_WB}")
    ap.add_argument("--esp", default=DEFAULT_ESP_IP, help=f"ESP32 IP（直连 UDP 用），默认 {DEFAULT_ESP_IP}")
    ap.add_argument("--esp-udp", type=int, default=DEFAULT_ESP_UDP, help=f"ESP32 UDP 端口，默认 {DEFAULT_ESP_UDP}")
    ap.add_argument("--raw", action="store_true", help="输出完整原始 JSON")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # 1. 全链路状态 / 体检 / 急停 / 归零
    sub.add_parser("status", help="查看工作台 + MiniCam + ESP32 + K40 全链路实时状态")
    sub.add_parser("stop", help="紧急停止机械臂并关闭视觉跟随")
    p_home = sub.add_parser("home", help="一键立刻平顺归零 (直发 ESP32，默认 2200ms)")
    p_home.add_argument("--ms", type=int, default=2200)

    # 2. 跟随开关
    p_tr = sub.add_parser("track", help="双端同步开启/关闭视觉跟随 (K40 + ESP32)")
    p_tr.add_argument("state", choices=["on", "off"])

    # 3. 舵机卸力/锁紧/回读真机角度
    p_tq = sub.add_parser("torque", help="舵机锁紧 (on) 或 卸力手掰 (off)")
    p_tq.add_argument("state", choices=["on", "off"])
    sub.add_parser("read", help="读取 0~5 号舵机真实物理位置 (PWM 与角度)")

    # 4. 五轴单轴精调
    p_ax = sub.add_parser("axis", help="控制单个电机 (0底座 1大臂 2小臂 3腕部 4滚转 5备用)")
    p_ax.add_argument("id", type=int, choices=[0, 1, 2, 3, 4, 5])
    grp = p_ax.add_mutually_exclusive_group(required=True)
    grp.add_argument("--delta", type=float, help="相对增减角度(°)，例如 +5 或 -2.5")
    grp.add_argument("--deg", type=float, help="绝对目标角度(°)，例如 0 或 45")
    grp.add_argument("--pwm", type=int, help="绝对目标脉宽 (500~2500us)")
    p_ax.add_argument("--ms", type=int, default=260, help="运动耗时(ms)")

    # 5. 4号末端 360° 滚转
    p_r = sub.add_parser("roll360", help="4号滚转轴 360° 操控")
    p_r.add_argument("action", help="数值角度(-180~180) 或 unlock / spin-left / spin-right / stop / position")
    p_r.add_argument("--pwm", type=int, default=1720, help="连续旋转速度脉宽（左>1500，右<1500）")

    # 6. 手动框选 + 框内模型识别
    p_roi = sub.add_parser("roi", help="手动框选区域并调用模型识别框内物体")
    rsub = p_roi.add_subparsers(dest="roi_cmd", required=True)
    p_rs = rsub.add_parser("set", help="设置归一化选框 [nx ny nw nh] (0~1) 并立即识别")
    p_rs.add_argument("nx", type=float)
    p_rs.add_argument("ny", type=float)
    p_rs.add_argument("nw", type=float)
    p_rs.add_argument("nh", type=float)
    p_rs.add_argument("--mode", choices=["front_face", "object", "space", "marked_only"], default="front_face")
    p_rs.add_argument("--no-track", action="store_true", help="只框选识别，不自动打开机械臂跟随")
    p_rs.add_argument("--save-crop", default="", help="将带模型标注框的放大图保存到指定 JPG 路径")
    p_rr = rsub.add_parser("recognize", help="对当前选框重新执行一次模型识别")
    p_rr.add_argument("--save-crop", default="")
    rsub.add_parser("state", help="查看当前框选与框内识别状态")
    rsub.add_parser("clear", help="清除手动框选，恢复全局自动识别")

    # 7. 标记目标物体库
    p_mk = sub.add_parser("mark", help="管理已标记目标物体库")
    msub = p_mk.add_subparsers(dest="mark_cmd", required=True)
    p_ma = msub.add_parser("add", help="把当前框内模型识别出的物体标记入库")
    p_ma.add_argument("name", nargs="?", default="")
    p_ma.add_argument("--box", nargs=4, type=float, metavar=("NX", "NY", "NW", "NH"), help="可选：自定义归一化框")
    msub.add_parser("list", help="列出所有已标记物体")
    p_md = msub.add_parser("delete", help="按 ID 删除已标记物体")
    p_md.add_argument("id")
    msub.add_parser("clear", help="清空已标记物体库")

    # 8. 正侧面标定、安全换面与自动连拍
    p_fc = sub.add_parser("face", help="正侧面视角标定、切换与一键连拍成片")
    fsub = p_fc.add_subparsers(dest="face_cmd", required=True)
    fsub.add_parser("state", help="查看正侧面标定与换面状态")
    fsub.add_parser("cal-front", help="将机械臂当前真实位姿设为「正面机位」")
    fsub.add_parser("cal-side", help="将机械臂当前真实位姿设为「侧面机位」")
    p_fs = fsub.add_parser("go", help="平滑换面到 front 或 side（侧面到位自动持续追踪居中；正面可自动联动录流拍侧面）")
    p_fs.add_argument("target", choices=["front", "side"])
    p_fs.add_argument("--dir", choices=["right", "left"], default=None)
    p_fs.add_argument("--auto-side", action="store_true", help="target=front 时：正面居中瞬间自动启动录流并切侧面拍摄导出")
    p_fs.add_argument("--return-front", action="store_true", help="拍完后自动退回正面")
    fsub.add_parser("stop", help="停止换面/连拍")
    p_ff = fsub.add_parser("film", help="一键正→侧自动居中连拍并导出 H.264 视频流加载到网页端")
    p_ff.add_argument("--front-sec", type=float, default=4.0)
    p_ff.add_argument("--side-sec", type=float, default=4.0)
    p_ff.add_argument("--return-front", action="store_true")
    p_ff.add_argument("--task", default="")

    # 9. 目标最终位置记录与任意位置一键直达
    p_ps = sub.add_parser("pose", help="目标最终位置记录与任意位置一键直达")
    psub = p_ps.add_subparsers(dest="pose_cmd", required=True)
    psub.add_parser("list", help="列出已保存的所有目标位置")
    p_pr = psub.add_parser("record", help="记录当前机械臂真实位姿为目标位置")
    p_pr.add_argument("name", nargs="?", default="")
    p_pg = psub.add_parser("goto", help="从任意位置平滑直达指定 ID 的目标位置")
    p_pg.add_argument("id")
    p_pg.add_argument("--speed", type=float, default=1.0)
    p_pg.add_argument("--no-lift", action="store_true")
    p_pd = psub.add_parser("delete", help="删除目标位置")
    p_pd.add_argument("id")
    psub.add_parser("stop", help="停止直达运动")

    # 10. 限位管理与自动探边
    p_lm = sub.add_parser("limit", help="机械臂限位记录、同步与自动卡住探边")
    lsub = p_lm.add_subparsers(dest="lim_cmd", required=True)
    lsub.add_parser("list", help="查看所有轴限位与极限位姿")
    p_lr = lsub.add_parser("record", help="记录当前位置为极限禁区或单轴限位")
    p_lr.add_argument("--mode", choices=["pose", "axis_min", "axis_max"], default="pose")
    p_lr.add_argument("--axis", type=int, default=None)
    p_lr.add_argument("--name", default="")
    lsub.add_parser("sync", help="将本机限位同步写入 ESP32 闪存")
    p_lp = lsub.add_parser("probe", help="自动慢速移动检测机械卡阻并记录限位")
    p_lp.add_argument("--axis", default="0", help="轴号 0~4 或 all")
    p_lp.add_argument("--dir", choices=["min", "max", "both"], default="both")
    lsub.add_parser("probe-stop", help="急停自动探边")

    # 11. 多张照片多拍估计深度
    p_dp = sub.add_parser("depth", help="多视角多拍估计目标绝对深度 (cm)")
    dsub = p_dp.add_subparsers(dest="dp_cmd", required=True)
    dsub.add_parser("state", help="查看当前深度队列与结果")
    p_dc = dsub.add_parser("capture", help="采集当前视角照片并绑定机械臂真实位姿")
    p_dc.add_argument("--label", default="")
    dsub.add_parser("compute", help="用队列中照片计算绝对深度并生成热力图")
    p_da = dsub.add_parser("auto-scan", help="自动左/中/右连拍 3 视角并自动测深")
    p_da.add_argument("--span", type=float, default=10.0)
    p_da.add_argument("--axis", type=int, default=0, choices=[0, 1, 2])
    dsub.add_parser("clear", help="清空视角队列")

    # 12. 拍摄端 MiniCam 控制
    p_cm = sub.add_parser("cam", help="拍摄手机 MiniCam 抓拍/录片/健康检查")
    csub = p_cm.add_subparsers(dest="cam_cmd", required=True)
    csub.add_parser("health")
    csub.add_parser("status")
    csub.add_parser("snap", help="抓拍单帧预览并保存")
    p_cr = csub.add_parser("record", help="一键录制并自动拉取校验原片")
    p_cr.add_argument("--task", default="cli_task")
    p_cr.add_argument("--seg", default="s001")
    p_cr.add_argument("--ms", type=int, default=8000)

    # 13. 手动推送工作台成品视频到手机相册
    p_alb = sub.add_parser("push-album", help="将工作台 runs 目录下的成品 MP4 复制到手机相册 (/sdcard/DCIM/SmartCapture/)")
    p_alb.add_argument("rel_path", help="runs 目录相对路径，例如 front_side_xxx/stream_xxx.mp4")

    # 14. 直发 ESP32 原始 UDP JSON（不经工作台）
    p_udp = sub.add_parser("esp-udp", help="直接向 ESP32 发送原始 UDP JSON 指令（无需启动工作台）")
    p_udp.add_argument("json_str", help='例如 \'{"msg_type":"read_state","sync":true}\'')

    args = ap.parse_args()
    wb = args.wb.rstrip("/")

    res: Dict[str, Any]
    if args.cmd == "status":
        diag = http_json(f"{wb}/api/diagnostics/status")
        vis = http_json(f"{wb}/api/vision/live")
        roi = http_json(f"{wb}/api/roi/state")
        res = {"diagnostics": diag, "vision": vis, "roi_summary": {k: roi.get(k) for k in ("backend", "follow_mode", "tracking_enabled")}}
        if not args.raw:
            st = diag.get("status") or {}
            mc = st.get("minicam") or {}
            es = st.get("esp") or {}
            vd = vis.get("data") or {}
            print(f"拍摄端 MiniCam : {'✅ 在线' if mc.get('ok') else '❌ 离线'} ({mc.get('host', '-')}:{mc.get('port', '-')})")
            print(f"机械臂 ESP32   : {'✅ 在线' if es.get('ok') else '❌ 离线'} ({es.get('host', '-')})  跟随开关={'开启' if roi.get('tracking_enabled') else '关闭'}")
            print(f"计算端 K40视觉 : {'✅ 在线' if vis.get('ok') else '❌ 离线'} (backend={vis.get('backend', '-')}, seq={vd.get('seq')}, visible={vd.get('visible')}, roi_mode={vd.get('roi_mode')})")
            return 0
    elif args.cmd == "stop":
        res = http_json(f"{wb}/api/esp/stop", {})
    elif args.cmd == "home":
        res = http_json(f"{wb}/api/esp/zero", {"time_ms": args.ms})
    elif args.cmd == "track":
        res = http_json(f"{wb}/api/esp/tracking", {"enable": args.state == "on"})
    elif args.cmd == "torque":
        res = http_json(f"{wb}/api/esp/torque", {"enable": args.state == "on"})
    elif args.cmd == "read":
        res = http_json(f"{wb}/api/esp/read_state", {})
    elif args.cmd == "axis":
        body: Dict[str, Any] = {"axis": args.id, "time_ms": args.ms}
        if args.delta is not None:
            body["delta_deg"] = args.delta
        elif args.deg is not None:
            if args.id == 4:
                body["target_pwm"] = int(round(1500.0 + (args.deg / 180.0) * 1000.0))
            else:
                body["target_deg"] = args.deg
        else:
            body["target_pwm"] = args.pwm
        res = http_json(f"{wb}/api/esp/axis", body)
    elif args.cmd == "roll360":
        act = args.action.lower()
        if act == "unlock":
            res = http_json(f"{wb}/api/esp/roll360", {"action": "unlock"})
        elif act == "spin-left":
            res = http_json(f"{wb}/api/esp/roll360", {"action": "spin360", "pwm": max(1550, args.pwm), "time_ms": 0})
        elif act == "spin-right":
            res = http_json(f"{wb}/api/esp/roll360", {"action": "spin360", "pwm": min(1450, 3000 - args.pwm), "time_ms": 0})
        elif act == "stop":
            res = http_json(f"{wb}/api/esp/roll360", {"action": "spin_stop"})
            http_json(f"{wb}/api/esp/roll360", {"action": "position"})
        elif act == "position":
            res = http_json(f"{wb}/api/esp/roll360", {"action": "position"})
        else:
            deg = float(args.action)
            res = http_json(f"{wb}/api/esp/roll360", {"action": "goto_deg", "deg": deg})
    elif args.cmd == "roi":
        if args.roi_cmd == "set":
            res = http_json(f"{wb}/api/roi/set", {
                "bbox_norm": [args.nx, args.ny, args.nw, args.nh],
                "follow_mode": args.mode,
                "only_follow_when_marked": args.mode == "marked_only",
                "auto_enable_tracking": not args.no_track,
            })
            if not args.raw and res.get("ok"):
                print_roi_summary(res, save_crop=args.save_crop or None)
                return 0
        elif args.roi_cmd == "recognize":
            res = http_json(f"{wb}/api/roi/recognize", {})
            if not args.raw and res.get("ok"):
                print_roi_summary(res, save_crop=args.save_crop or None)
                return 0
        elif args.roi_cmd == "state":
            res = http_json(f"{wb}/api/roi/state")
            if not args.raw and res.get("ok"):
                print_roi_summary(res)
                return 0
        else:
            res = http_json(f"{wb}/api/roi/clear", {})
    elif args.cmd == "mark":
        if args.mark_cmd == "add":
            body = {"name": args.name}
            if args.box:
                body["bbox_norm"] = args.box
            res = http_json(f"{wb}/api/marked/add", body)
        elif args.mark_cmd == "list":
            res = http_json(f"{wb}/api/roi/state")
            if not args.raw:
                items = res.get("marked_objects") or []
                print(f"已标记物体共 {len(items)} 个:")
                for it in items:
                    print(f"  - id={it.get('id')}  name={it.get('name')}  time={it.get('created_at')}")
                return 0
        elif args.mark_cmd == "delete":
            res = http_json(f"{wb}/api/marked/delete", {"id": args.id})
        else:
            res = http_json(f"{wb}/api/marked/clear", {})
    elif args.cmd == "face":
        if args.face_cmd == "state":
            res = http_json(f"{wb}/api/side_profile")
        elif args.face_cmd == "cal-front":
            res = http_json(f"{wb}/api/side_profile/calibrate", {"which": "front"})
        elif args.face_cmd == "cal-side":
            res = http_json(f"{wb}/api/side_profile/calibrate", {"which": "side"})
        elif args.face_cmd == "go":
            body = {
                "target": args.target,
                "align_until_center": True,
                "auto_side_when_centered": bool(args.auto_side and args.target == "front"),
                "return_front_after": bool(args.return_front),
            }
            if args.dir:
                body["side_dir"] = args.dir
            res = http_json(f"{wb}/api/esp/switch_face", body)
        elif args.face_cmd == "stop":
            res = http_json(f"{wb}/api/esp/switch_face/stop", {})
        else:
            res = http_json(f"{wb}/api/workflow/front_side/start", {
                "task_id": args.task,
                "front_sec": args.front_sec,
                "side_sec": args.side_sec,
                "wait_front_center": True,
                "return_front_after": bool(args.return_front),
            })
    elif args.cmd == "pose":
        if args.pose_cmd == "list":
            res = http_json(f"{wb}/api/poses")
            if not args.raw:
                for p in res.get("poses") or []:
                    print(f"  - id={p.get('id')}  name={p.get('name')}  deg={p.get('deg')}  pwm={p.get('pwm')}")
                return 0
        elif args.pose_cmd == "record":
            res = http_json(f"{wb}/api/poses/record", {"name": args.name})
        elif args.pose_cmd == "goto":
            res = http_json(f"{wb}/api/poses/goto", {"id": args.id, "speed": args.speed, "safe_lift": not args.no_lift})
        elif args.pose_cmd == "delete":
            res = http_json(f"{wb}/api/poses/delete", {"id": args.id})
        else:
            res = http_json(f"{wb}/api/poses/stop", {})
    elif args.cmd == "limit":
        if args.lim_cmd == "list":
            res = http_json(f"{wb}/api/state").get("limits", {})
        elif args.lim_cmd == "record":
            res = http_json(f"{wb}/api/limits/record", {"mode": args.mode, "axis": args.axis, "name": args.name})
        elif args.lim_cmd == "sync":
            res = http_json(f"{wb}/api/limits/sync", {})
        elif args.lim_cmd == "probe":
            res = http_json(f"{wb}/api/limits/probe/start", {"axis": args.axis, "direction": args.dir})
        else:
            res = http_json(f"{wb}/api/limits/probe/stop", {})
    elif args.cmd == "depth":
        if args.dp_cmd == "state":
            res = http_json(f"{wb}/api/depth/state")
        elif args.dp_cmd == "capture":
            res = http_json(f"{wb}/api/depth/capture", {"label": args.label})
        elif args.dp_cmd == "compute":
            res = http_json(f"{wb}/api/depth/compute", {}, timeout=25.0)
        elif args.dp_cmd == "auto-scan":
            res = http_json(f"{wb}/api/depth/auto_scan", {"span_deg": args.span, "axis": args.axis})
        else:
            res = http_json(f"{wb}/api/depth/clear", {})
    elif args.cmd == "cam":
        if args.cam_cmd == "health":
            res = http_json(f"{wb}/api/minicam/health")
        elif args.cam_cmd == "status":
            res = http_json(f"{wb}/api/minicam/status")
        elif args.cam_cmd == "snap":
            res = http_json(f"{wb}/api/minicam/preview/snap", {})
        else:
            res = http_json(f"{wb}/api/minicam/record", {"task_id": args.task, "segment_id": args.seg, "duration_ms": args.ms})
    elif args.cmd == "push-album":
        res = http_json(f"{wb}/api/runs/push_album", {"path": args.rel_path}, timeout=35.0)
    elif args.cmd == "esp-udp":
        res = udp_json(args.esp, args.esp_udp, json.loads(args.json_str))
    else:
        res = {"ok": False, "error": "unknown command"}

    pp(res)
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
