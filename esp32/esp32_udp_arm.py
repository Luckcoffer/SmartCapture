# -*- coding: utf-8 -*-
import gc, json, math, network, socket, time
from machine import UART

WIFI_SSID = "termux-hotspot"
WIFI_PASS = "12345678"
UDP_PORT = 9876
DISCOVER_PORT = 8766
HTTP_PORT = 8080
DEVICE_NAME = "esp32-arm"
WATCHDOG_MS = 550
SEQ_RESET_MS = 3000

YAW_ID, SHOULDER_ID, ELBOW_ID, PITCH_ID, CAM_YAW_ID = 0, 1, 2, 3, 4
TRANSLATION_MODE = False
MULTI_JOINT_PITCH = True
YAW_DIR, CAM_YAW_COMP_DIR = -1, -1
PITCH_DIR, SHOULDER_PITCH_DIR, ELBOW_PITCH_DIR = 1, 1, -1
VISION_YAW_SIGN, VISION_PITCH_SIGN = 1, -1
PITCH_W_SH, PITCH_W_EL, PITCH_W_WR = 0.45, 0.33, 0.22
MAX_WRIST_STEP = 0.9
CAM_YAW_ASSIST_RATIO = 0.0
MAX_CAM_STEP = 1.0
ENABLE_POSE_YAW = False
ENABLE_POSE_PITCH = False
POSE_YAW_DIR, POSE_PITCH_DIR = 1, 1
KP_POSE_YAW, KP_POSE_PITCH = 0.15, 0.12

# 小米 9 (173g) + 手机夹具 (~67g) ≈ 240g 末端大惯量标定参数：
# 转动惯量 J≈0.0215 kg·m²、结构微摆周期 ~0.48s，采用低加速度斜率限幅 + 微分速度阻尼 + 480ms 反转惯性刹车抑制来回摆动
MI9_PAYLOAD_G = 240
US_PER_DEG = 2000.0 / 270.0
DEADBAND_XY, DEADBAND_ENTER, DEADBAND_EXIT, DEADBAND_POSE = 0.042, 0.076, 0.048, 2.5
EMA_ALPHA, EMA_ALPHA_FAST = 0.22, 0.36
KP_YAW, KP_PITCH, KD_YAW, KD_PITCH = 7.8, 7.2, 2.6, 2.2
TRACK_MIN_MS, TRACK_MOVE_MS = 165, 340
MAX_STEP_DEG, MAX_VISION_STEP = 15.0, 1.8
SLEW_YAW_MAX, SLEW_PITCH_MAX = 0.55, 0.50
REV_COOLDOWN_MS = 480
REV_OVERRIDE_ERR = 0.16
READ_REAL_N = 20

DEFAULT_LIMITS = {0: (620, 2380), 1: (820, 2240), 2: (780, 2220), 3: (720, 1850), 4: (500, 2500), 5: (500, 2500)}
SERVO_LIMITS = dict(DEFAULT_LIMITS)
LIMITS_FILE = "arm_limits.json"
VIEWPOINTS = {
    "home": [0.0, 81.0, -0.7, -81.0, 0.0, 0.0],
    "front": [0.0, 0.0, 9.6, -60.9, 0.0, 0.0],
    "side": [-25.0, -56.3, -80.7, -81.0, 0.0, 0.0],
}
L0, L1, L2, L3 = 120.0, 130.0, 130.0, 200.0


class CleanUART:
    def __init__(self, baud=115200):
        self.u = UART(2, baud)
        self.u.init(baud, bits=8, parity=None, stop=1)

    def send(self, s):
        self.u.write(s)

    def read_pwm(self, sid, timeout_ms=15):
        try:
            if self.u.any():
                self.u.read()
            self.u.write("#%03dPRAD!" % sid)
            buf = b""
            t0 = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), t0) < timeout_ms:
                if self.u.any():
                    c = self.u.read()
                    if c:
                        buf += c
                        if b"!" in buf:
                            break
                time.sleep_ms(2)
            if not buf:
                return None
            txt = buf.decode("utf-8", "ignore")
            tag = "#%03dP" % sid
            p = txt.find(tag)
            e = txt.find("!", p) if p >= 0 else -1
            if p < 0 or e < 0:
                return None
            v = int(txt[p + len(tag):e])
            return v if 400 <= v <= 2600 else None
        except Exception:
            return None


def clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def soft_db(v, th):
    if v is None:
        return 0.0
    return v - th if v > th else (v + th if v < -th else 0.0)


def deg2pwm(d):
    return int(round(1500 + d * US_PER_DEG))


def pwm2deg(p):
    return None if p is None else round((p - 1500) / US_PER_DEG, 1)


def lim_dict():
    return {str(k): [v[0], v[1]] for k, v in SERVO_LIMITS.items()}


def get_st(pl):
    ps = [int(p) if p is not None else None for p in pl]
    return ps, [pwm2deg(p) for p in ps]


def load_limits():
    try:
        with open(LIMITS_FILE, "r") as f:
            d = json.load(f)
        if isinstance(d, dict):
            for k, p in d.items():
                s = int(k)
                if 0 <= s <= 5 and isinstance(p, (list, tuple)) and len(p) == 2:
                    lo, hi = clamp(int(p[0]), 500, 2500), clamp(int(p[1]), 500, 2500)
                    if lo < hi:
                        SERVO_LIMITS[s] = (lo, hi)
            print("[LIM]", SERVO_LIMITS)
    except Exception:
        pass


def save_limits():
    try:
        with open(LIMITS_FILE, "w") as f:
            json.dump(lim_dict(), f)
        return True
    except Exception:
        return False


def solve_ik(x, y, z, a_deg=0.0):
    if y <= 0:
        return None
    t0 = math.atan(x / y) * 180.0 / math.pi
    r = math.sqrt(x * x + y * y)
    ar = a_deg * math.pi / 180.0
    ye = r - L3 * math.cos(ar)
    ze = z - L0 - L3 * math.sin(ar)
    d = math.sqrt(ye * ye + ze * ze)
    if d < 1e-3 or d > L1 + L2 or ze < -L0:
        return None
    cb = (ye * ye + ze * ze + L1 * L1 - L2 * L2) / (2.0 * L1 * d)
    ca = -(ye * ye + ze * ze - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    if abs(cb) > 1.0 or abs(ca) > 1.0 or abs(ye / d) > 1.0:
        return None
    t5 = (math.acos(ye / d) * (-1.0 if ze < 0 else 1.0) + math.acos(cb)) * 180.0 / math.pi
    t4 = 180.0 - math.acos(ca) * 180.0 / math.pi
    t3 = a_deg - t5 + t4
    if not (0.0 <= t5 <= 180.0 and -135.0 <= t4 <= 135.0 and -90.0 <= t3 <= 90.0):
        return None
    return [
        int(round(1500 + YAW_DIR * t0 * US_PER_DEG)),
        int(round(1500 + (t5 - 90.0) * US_PER_DEG)),
        int(round(1500 + t4 * US_PER_DEG)),
        int(round(1500 + t3 * US_PER_DEG)),
        int(round(1500 + CAM_YAW_COMP_DIR * t0 * US_PER_DEG)),
    ]


def connect_wifi(ssid, pw, timeout_s=20):
    w = network.WLAN(network.STA_IF)
    try:
        w.active(False)
        time.sleep_ms(250)
    except Exception:
        pass
    w.active(True)
    time.sleep_ms(250)
    if w.isconnected():
        w.disconnect()
        time.sleep_ms(200)
    print("[WIFI]", ssid)
    for i in range(3):
        try:
            w.connect(ssid, pw)
            break
        except OSError:
            w.active(False)
            time.sleep_ms(400)
            w.active(True)
            time.sleep_ms(400)
    else:
        raise RuntimeError("WiFi connect failed")
    t0 = time.time()
    while not w.isconnected():
        if time.time() - t0 > timeout_s:
            raise RuntimeError("WiFi timeout")
        time.sleep(0.3)
    ip = w.ifconfig()[0]
    print("[WIFI] IP=", ip)
    return w, ip


def move_pwm(u, sid, tgt, ms=120, cp=None, err=None, raw=False, q=None):
    lo, hi = (500, 2500) if raw else SERVO_LIMITS.get(sid, (500, 2500))
    cur = cp[sid] if (cp is not None and 0 <= sid < len(cp)) else 1500
    if err is not None and abs(err) < DEADBAND_XY:
        return cur, False
    sp = clamp(int(round(tgt)), lo, hi)
    if err is not None and sp == cur:
        return cur, False
    cmd = "#%03dP%04dT%04d!" % (sid, sp, clamp(int(ms), 20, 9999))
    if cp is not None and 0 <= sid < len(cp):
        cp[sid] = sp
    if q is not None:
        q.append(cmd)
        return sp, True
    try:
        u.send(cmd)
        return sp, True
    except Exception:
        return sp, False


def send_batch(u, q):
    if q:
        try:
            u.send("".join(q))
        except Exception:
            pass


def stop_all(u):
    try:
        for s in (0, 1, 2, 3, 4):
            u.send("#%03dPDST!" % s)
        u.send("#255PDST!")
    except Exception:
        pass


def read_all(u, ids=(0, 1, 2, 3, 4)):
    r = [None, None, None, None, None, None]
    for s in ids:
        r[s] = u.read_pwm(s)
    return r


def resync_hw(u, cp, rp, ids=(0, 1, 2, 3, 4)):
    lat = read_all(u, ids)
    ok = True
    for s in ids:
        if lat[s] is not None:
            rp[s] = cp[s] = lat[s]
        else:
            ok = False
    return ok


def init_p3_min(u, cp, rp):
    p3 = rp[PITCH_ID]
    if p3 is None:
        for _ in range(5):
            p3 = u.read_pwm(PITCH_ID, 40)
            if p3 is not None:
                rp[PITCH_ID] = cp[PITCH_ID] = p3
                break
            time.sleep_ms(20)
    if p3 is not None:
        lo = clamp(int(p3), 500, 2500)
        _, hi = SERVO_LIMITS.get(PITCH_ID, DEFAULT_LIMITS[PITCH_ID])
        if lo < hi:
            SERVO_LIMITS[PITCH_ID] = (lo, hi)


def rssi(w):
    try:
        return w.status("rssi")
    except Exception:
        return 0


def mk_http(port):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.listen(2)
        s.settimeout(0)
        return s
    except Exception:
        return None


def poll_http(hs, w, ip, t0, ctx):
    if hs is None:
        return
    try:
        c, _ = hs.accept()
    except OSError:
        return
    try:
        c.settimeout(0.2)
        req = c.recv(512).decode("utf-8", "ignore")
        pts = req.split("\r\n", 1)[0].split(" ")
        path = pts[1] if len(pts) >= 2 else "/"
        up = time.ticks_diff(time.ticks_ms(), t0)
        st, cp, rp = ctx["st"], ctx["cp"], ctx["rp"]
        if path.startswith("/api/ping"):
            sq = 0
            i = path.find("seq=")
            if i >= 0:
                try:
                    sq = int(path[i + 4:].split("&")[0])
                except Exception:
                    pass
            obj = {"ok": True, "type": "pong", "seq": sq, "name": DEVICE_NAME, "ip": ip, "uptime_ms": up, "rssi": rssi(w), "free_heap": gc.mem_free()}
        elif path.startswith("/api/servo"):
            lat = read_all(ctx["u"])
            for i in range(6):
                if lat[i] is not None:
                    rp[i] = lat[i]
            cp_v, ca_v = get_st(cp)
            rp_v, ra_v = get_st(rp)
            obj = {
                "ok": True, "mode": "uart2_bus_servo_active", "translation_mode": TRANSLATION_MODE,
                "tracking_enabled": ctx["tr"], "holding": st["h"], "last_state": st["ls"],
                "rx_packets": st["rx"], "valid_packets": st["vp"], "invalid_packets": st["iv"],
                "duplicate_packets": st["dp"], "holds": st["hc"],
                "target_deg": {"pan": ca_v[0], "tilt": ca_v[3], "cam_comp": ca_v[4]},
                "cmd_pwm": cp_v, "cmd_deg": ca_v, "real_pwm": rp_v, "real_deg": ra_v,
                "servo_limits": lim_dict(),
            }
        else:
            _, ca_v = get_st(cp)
            _, ra_v = get_st(rp)
            obj = {"ok": True, "name": DEVICE_NAME, "ip": ip, "port": HTTP_PORT, "udp_port": UDP_PORT, "uptime_ms": up, "rssi": rssi(w), "free_heap": gc.mem_free(), "tracking_enabled": ctx["tr"], "cmd_deg": ca_v, "real_deg": ra_v}
        b = json.dumps(obj)
        c.sendall(("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(b), b)).encode("utf-8"))
    except Exception:
        pass
    finally:
        try:
            c.close()
        except Exception:
            pass


def send_hb(bs, w, ip, t0):
    if bs is None:
        return
    try:
        b = json.dumps({"type": "esp_heartbeat", "name": DEVICE_NAME, "ip": ip, "port": HTTP_PORT, "udp_port": UDP_PORT, "uptime_ms": time.ticks_diff(time.ticks_ms(), t0), "rssi": rssi(w), "free_heap": gc.mem_free()})
        bs.sendto(b.encode("utf-8"), ("255.255.255.255", DISCOVER_PORT))
    except Exception:
        pass


def track_step(u, cp, yd, pd, ms, dxn=None, dyn=None, py=None, pp=None):
    q = []
    oy = cp[0]
    pyw, my = oy, False
    if abs(yd) > 0.01:
        pyw, my = move_pwm(u, 0, oy + YAW_DIR * yd * US_PER_DEG, ms, cp, dxn, q=q)
    cd = 0.0
    if TRANSLATION_MODE and my:
        cd += (pyw - oy) / (YAW_DIR * US_PER_DEG)
    elif (not TRANSLATION_MODE) and CAM_YAW_ASSIST_RATIO > 0.0 and abs(yd) > 0.35:
        cd += clamp(-yd * (CAM_YAW_ASSIST_RATIO if my else min(0.45, CAM_YAW_ASSIST_RATIO * 2.0)), -MAX_CAM_STEP, MAX_CAM_STEP)
    if ENABLE_POSE_YAW and py is not None:
        ye = soft_db(float(py), DEADBAND_POSE)
        if ye:
            cd += POSE_YAW_DIR * clamp(ye * KP_POSE_YAW, -1.5, 1.5)
    pc, mc = cp[4], False
    if abs(cd) > 0.01:
        pc, mc = move_pwm(u, 4, cp[4] + CAM_YAW_COMP_DIR * cd * US_PER_DEG, ms, cp, q=q)
    tp = pd
    p_on = False
    if ENABLE_POSE_PITCH and pp is not None:
        pe = soft_db(float(pp), DEADBAND_POSE)
        if pe:
            tp += POSE_PITCH_DIR * clamp(pe * KP_POSE_PITCH, -1.5, 1.5)
            p_on = True
    psh, pel, ppi = cp[1], cp[2], cp[3]
    msh = mel = mpi = False
    if abs(tp) > 0.01:
        g = None if p_on else dyn
        if MULTI_JOINT_PITCH:
            osh = cp[1]
            shd = clamp(tp * PITCH_W_SH, -MAX_VISION_STEP, MAX_VISION_STEP)
            ash = 0.0
            if abs(shd) > 0.01:
                psh, msh = move_pwm(u, 1, osh + SHOULDER_PITCH_DIR * shd * US_PER_DEG, ms, cp, g, q=q)
                ash = (psh - osh) / (SHOULDER_PITCH_DIR * US_PER_DEG)
            sr = shd - ash
            oel = cp[2]
            eld = clamp(tp * PITCH_W_EL + sr * 0.55, -MAX_VISION_STEP, MAX_VISION_STEP)
            ael = 0.0
            if abs(eld) > 0.01:
                pel, mel = move_pwm(u, 2, oel + ELBOW_PITCH_DIR * eld * US_PER_DEG, ms, cp, g, q=q)
                ael = (pel - oel) / (ELBOW_PITCH_DIR * US_PER_DEG)
            wrd = clamp(tp * PITCH_W_WR + (sr + eld - ael) * 0.25, -MAX_WRIST_STEP, MAX_WRIST_STEP)
            if abs(wrd) > 0.01:
                ppi, mpi = move_pwm(u, 3, cp[3] + PITCH_DIR * wrd * US_PER_DEG, ms, cp, g, q=q)
        else:
            ppi, mpi = move_pwm(u, 3, cp[3] + PITCH_DIR * tp * US_PER_DEG, ms, cp, g, q=q)
    send_batch(u, q)
    return pyw, psh, pel, ppi, pc, (my or msh or mel or mpi or mc), my, msh, mel, mpi, mc


def rst_flt(f):
    f[0] = f[1] = None
    f[2] = f[3] = 0.0
    f[4] = f[5] = False
    f[6] = f[7] = 0.0
    if len(f) >= 12:
        f[8] = f[9] = f[10] = f[11] = 0


def reply(s, a, o):
    s.sendto(json.dumps(o).encode("utf-8"), a)


def maybe_real(ctx):
    ctx["tc"] += 1
    if READ_REAL_N > 0 and ctx["tc"] % READ_REAL_N == 0:
        lat = read_all(ctx["u"])
        for i in range(6):
            if lat[i] is not None:
                ctx["rp"][i] = lat[i]


def on_vision(ctx, m, seq, now, addr):
    s, u, cp, rp, st, f = ctx["s"], ctx["u"], ctx["cp"], ctx["rp"], ctx["st"], ctx["f"]
    if ctx["vpb"] is not None or not ctx["tr"]:
        reply(s, addr, {"ok": True, "action": "busy_viewpoint" if ctx["vpb"] is not None else "tracking_paused", "seq": seq})
        return
    val = bool(m.get("valid", False))
    vis = bool(m.get("visible", val))
    dx, dy = m.get("dx"), m.get("dy")
    if (not val) or (not vis) or dx is None or dy is None:
        if not ctx["stp"]:
            stop_all(u)
            ctx["stp"] = ctx["rs"] = True
            st["hc"] += 1
        rst_flt(f)
        st["h"], st["ls"] = True, "VISION_INVALID_HOLD"
        cp_v, ca_v = get_st(cp)
        reply(s, addr, {"ok": True, "action": "stopped", "state": "VISION_INVALID_HOLD", "seq": seq, "cmd_pwm": cp_v, "cmd_deg": ca_v})
        return
    if ctx["rs"] and ctx["stp"]:
        if resync_hw(u, cp, rp, (0, 1, 2, 3)):
            ctx["rs"] = False
    st["vp"] += 1
    dx, dy = float(dx), float(dy)
    if f[0] is None:
        f[0] = f[2] = dx
        f[1] = f[3] = dy
    else:
        f[2], f[3] = f[0], f[1]
        f[0] += (EMA_ALPHA_FAST if abs(dx) >= 0.12 else EMA_ALPHA) * (dx - f[0])
        f[1] += (EMA_ALPHA_FAST if abs(dy) >= 0.12 else EMA_ALPHA) * (dy - f[1])
    fdx, fdy = f[0], f[1]
    f[4] = (abs(fdx) >= DEADBAND_EXIT) if f[4] else (abs(fdx) > DEADBAND_ENTER)
    f[5] = (abs(fdy) >= DEADBAND_EXIT) if f[5] else (abs(fdy) > DEADBAND_ENTER)
    dxe = soft_db(fdx, DEADBAND_EXIT) if f[4] else 0.0
    dye = soft_db(fdy, DEADBAND_EXIT) if f[5] else 0.0
    ry = VISION_YAW_SIGN * (dxe * KP_YAW + (fdx - f[2]) * KD_YAW) if f[4] else 0.0
    rp_d = VISION_PITCH_SIGN * (dye * KP_PITCH + (fdy - f[3]) * KD_PITCH) if f[5] else 0.0
    if f[4] and ry * (VISION_YAW_SIGN * dxe) < 0:
        ry = 0.0
    if f[5] and rp_d * (VISION_PITCH_SIGN * dye) < 0:
        rp_d = 0.0
    # 小米 9 (240g 负载) 反转惯性刹车：在机械微摆周期 (480ms) 内禁止小误差反向抽动，彻底消除左右/上下反复来回振荡
    if len(f) < 12:
        f.extend([0, 0, 0, 0])
    yd_sgn = 1 if ry > 0.05 else (-1 if ry < -0.05 else 0)
    pd_sgn = 1 if rp_d > 0.05 else (-1 if rp_d < -0.05 else 0)
    if yd_sgn != 0 and f[8] != 0 and yd_sgn == -f[8] and time.ticks_diff(now, f[9]) < REV_COOLDOWN_MS and abs(fdx) < REV_OVERRIDE_ERR:
        ry = 0.0
        f[6] = 0.0
    if pd_sgn != 0 and f[10] != 0 and pd_sgn == -f[10] and time.ticks_diff(now, f[11]) < REV_COOLDOWN_MS and abs(fdy) < REV_OVERRIDE_ERR:
        rp_d = 0.0
        f[7] = 0.0
    yd = clamp(ry, -MAX_VISION_STEP, MAX_VISION_STEP)
    pd = clamp(rp_d, -MAX_VISION_STEP, MAX_VISION_STEP)
    yd = f[6] + clamp(yd - f[6], -SLEW_YAW_MAX, SLEW_YAW_MAX)
    pd = f[7] + clamp(pd - f[7], -SLEW_PITCH_MAX, SLEW_PITCH_MAX)
    pok = bool(m.get("pose_valid", False))
    py, pp = (m.get("Yaw") if pok else None), (m.get("Pitch") if pok else None)
    if ctx["lm"] != 0 and time.ticks_diff(now, ctx["lm"]) < TRACK_MIN_MS:
        pyw, psh, pel, ppi, pc = cp[0], cp[1], cp[2], cp[3], cp[4]
        mv = my = msh = mel = mpi = mc = False
    else:
        f[6], f[7] = yd, pd
        pyw, psh, pel, ppi, pc, mv, my, msh, mel, mpi, mc = track_step(u, cp, yd, pd, TRACK_MOVE_MS, fdx if f[4] else 0.0, fdy if f[5] else 0.0, py, pp)
        if mv:
            ctx["lm"] = now
            if my and abs(yd) > 0.05:
                f[8], f[9] = (1 if yd > 0 else -1), now
            if (msh or mel or mpi) and abs(pd) > 0.05:
                f[10], f[11] = (1 if pd > 0 else -1), now
    maybe_real(ctx)
    ctx["lv"], ctx["stp"] = now, False
    st["h"], st["ls"] = False, "TRACKING"
    rp_v, ra_v = get_st(rp)
    reply(s, addr, {
        "ok": True, "action": "moved" if mv else "hold_deadband", "source": "vision_feedback",
        "seq": seq, "dx": dx, "dy": dy, "yaw_delta_deg": round(yd, 2), "pitch_delta_deg": round(pd, 2),
        "yaw_pwm": pyw, "shoulder_pwm": psh, "elbow_pwm": pel, "pitch_pwm": ppi, "cam_pwm": pc,
        "yaw_deg": pwm2deg(pyw), "pitch_deg": pwm2deg(ppi), "cam_deg": pwm2deg(pc),
        "movedyaw": my, "movedshoulder": msh, "movedelbow": mel, "movedpitch": mpi, "movedcam": mc,
        "real_pwm": rp_v, "real_deg": ra_v,
    })


def on_delta(ctx, m, seq, now, addr):
    s, u, cp, rp, st = ctx["s"], ctx["u"], ctx["cp"], ctx["rp"], ctx["st"]
    if ctx["vpb"] is not None or not ctx["tr"]:
        reply(s, addr, {"ok": True, "action": "busy_viewpoint" if ctx["vpb"] is not None else "tracking_paused", "seq": seq})
        return
    sta = str(m.get("state", "STOP")).upper()
    if sta != "TRACKING":
        if not ctx["stp"]:
            stop_all(u)
            ctx["stp"] = ctx["rs"] = True
            st["hc"] += 1
        st["h"], st["ls"] = True, sta
        cp_v, ca_v = get_st(cp)
        rp_v, ra_v = get_st(rp)
        reply(s, addr, {"ok": True, "action": "stopped", "state": sta, "pwm": cp_v, "angle_deg": ca_v, "real_pwm": rp_v, "real_deg": ra_v})
        return
    if ctx["rs"] and ctx["stp"]:
        if resync_hw(u, cp, rp, (0, 1, 2, 3)):
            ctx["rs"] = False
    st["vp"] += 1
    dxn, dyn = m.get("dx_norm"), m.get("dy_norm")
    yd = clamp(float(m["yaw_delta_deg"]), -MAX_STEP_DEG, MAX_STEP_DEG) if "yaw_delta_deg" in m else clamp(VISION_YAW_SIGN * soft_db(dxn, DEADBAND_XY) * KP_YAW, -MAX_VISION_STEP, MAX_VISION_STEP)
    pd = clamp(float(m["pitch_delta_deg"]), -MAX_STEP_DEG, MAX_STEP_DEG) if "pitch_delta_deg" in m else clamp(VISION_PITCH_SIGN * soft_db(dyn, DEADBAND_XY) * KP_PITCH, -MAX_VISION_STEP, MAX_VISION_STEP)
    pyw, psh, pel, ppi, pc, mv, my, _, _, mpi, mc = track_step(u, cp, yd, pd, int(m.get("time_ms", 120)), dxn, dyn)
    maybe_real(ctx)
    ctx["lv"], ctx["stp"] = now, False
    st["h"], st["ls"] = False, "TRACKING"
    rp_v, ra_v = get_st(rp)
    reply(s, addr, {"ok": True, "action": "moved" if mv else "hold_deadband", "seq": seq, "yaw_pwm": pyw, "shoulder_pwm": psh, "elbow_pwm": pel, "pitch_pwm": ppi, "cam_pwm": pc, "yaw_deg": pwm2deg(pyw), "pitch_deg": pwm2deg(ppi), "cam_deg": pwm2deg(pc), "movedyaw": my, "movedpitch": mpi, "movedcam": mc, "real_pwm": rp_v, "real_deg": ra_v})


def on_viewpoint(ctx, m, now, addr):
    s, u, cp, rp, st = ctx["s"], ctx["u"], ctx["cp"], ctx["rp"], ctx["st"]
    vp = str(m.get("viewpoint", "home")).lower()
    if vp not in VIEWPOINTS:
        reply(s, addr, {"ok": False, "reason": "unknown_viewpoint"})
        return
    # 立刻响应回零（默认 2200ms 较旧版 1200ms 更平缓，同时不卡顿不设多余限制）
    def_ms = 2200 if vp == "home" else 1600
    ms = clamp(int(m.get("time_ms", def_ms)), 600, 7000)
    resync_hw(u, cp, rp)
    ctx["ps2"] = None
    tp = [deg2pwm(d) for d in VIEWPOINTS[vp]]
    stg, tot = False, ms
    if vp == "home":
        d0, d1, d2 = pwm2deg(cp[0]) or 0.0, pwm2deg(cp[1]) or 0.0, pwm2deg(cp[2]) or 0.0
        if d1 < 35.0 or d2 < -20.0 or abs(d0) > 15.0:
            stg = True
            s1, s2 = max(1100, (ms * 60) // 100), max(900, (ms * 48) // 100)
            tot = s1 + s2 + 120
            q1 = []
            move_pwm(u, 1, tp[1], s1, cp, q=q1)
            move_pwm(u, 3, tp[3], s1, cp, q=q1)
            mv2 = [(0, tp[0]), (4, tp[4]), (5, tp[5])]
            if d2 >= -15.0:
                move_pwm(u, 2, tp[2], s1, cp, q=q1)
            else:
                mv2.insert(0, (2, tp[2]))
            send_batch(u, q1)
            ctx["ps2"] = (time.ticks_add(now, s1 + 120), mv2, s2)
    if not stg:
        q = []
        for i in range(6):
            move_pwm(u, i, tp[i], ms, cp, q=q)
        send_batch(u, q)
    ctx["stp"], st["h"], st["ls"] = True, True, "VIEWPOINT_" + vp.upper()
    ctx["vpb"] = time.ticks_add(now, tot + 250)
    cp_v, ca_v = get_st(cp)
    reply(s, addr, {"ok": True, "action": "moving_to_viewpoint", "viewpoint": vp, "staged": stg, "total_ms": tot, "pwm": cp_v, "angle_deg": ca_v})


def on_axis(ctx, m, seq, addr):
    s, u, cp, rp = ctx["s"], ctx["u"], ctx["cp"], ctx["rp"]
    if str(m.get("state", "TRACKING")).upper() != "TRACKING":
        ctx["ps2"] = ctx["vpb"] = None
        stop_all(u)
        ctx["stp"] = ctx["rs"] = True
        cp_v, ca_v = get_st(cp)
        reply(s, addr, {"ok": True, "action": "stopped", "pwm": cp_v, "angle_deg": ca_v})
        return
    ax = int(m.get("axis", 0))
    if not (0 <= ax < 6):
        reply(s, addr, {"ok": False, "reason": "invalid_axis"})
        return
    if ctx["rs"] and resync_hw(u, cp, rp):
        ctx["rs"] = False
    rb = bool(m.get("raw_bounds", False))
    d = clamp(float(m.get("delta_deg", 0.0)), -(6.0 if rb else MAX_STEP_DEG), 6.0 if rb else MAX_STEP_DEG)
    npw = cp[ax] + d * US_PER_DEG
    pax, _ = move_pwm(u, ax, npw, int(m.get("time_ms", 400)), cp, raw=rb)
    lo, hi = SERVO_LIMITS.get(ax, (500, 2500))
    ctx["ps2"] = ctx["vpb"] = None
    ctx["stp"] = True
    cp_v, ca_v = get_st(cp)
    reply(s, addr, {"ok": True, "action": "axis_moved", "seq": seq, "axis": ax, "delta_deg": d, "axis_pwm": pax, "axis_deg": pwm2deg(pax), "hit_limit": (not rb) and (npw < lo - 0.5 or npw > hi + 0.5), "pwm": cp_v, "angle_deg": ca_v})


def on_cmd(ctx, mt, m, seq, now, addr):
    s, u, cp, rp, st, f = ctx["s"], ctx["u"], ctx["cp"], ctx["rp"], ctx["st"], ctx["f"]
    if mt == "servo_axis":
        on_axis(ctx, m, seq, addr)
    elif mt == "move_pose":
        pw = m.get("pwm")
        if not isinstance(pw, list):
            reply(s, addr, {"ok": False, "reason": "bad_pwm"})
            return
        if ctx["rs"] and resync_hw(u, cp, rp):
            ctx["rs"] = False
        ms = clamp(int(m.get("time_ms", 1000)), 120, 6000)
        rb = bool(m.get("raw_bounds", False))
        q = []
        for i in range(min(6, len(pw))):
            if pw[i] is not None:
                move_pwm(u, i, int(pw[i]), ms, cp, raw=rb, q=q)
        send_batch(u, q)
        ctx["ps2"] = None
        ctx["vpb"] = time.ticks_add(now, ms + 80) if bool(m.get("lock_busy", False)) else None
        ctx["stp"] = True
        cp_v, ca_v = get_st(cp)
        reply(s, addr, {"ok": True, "action": "pose_moved", "time_ms": ms, "pwm": cp_v, "angle_deg": ca_v})
    elif mt == "move_to_viewpoint":
        on_viewpoint(ctx, m, now, addr)
    elif mt == "read_state":
        lat = read_all(u)
        for i in range(6):
            if lat[i] is not None:
                rp[i] = lat[i]
        if m.get("sync", False):
            for i in range(6):
                if rp[i] is not None:
                    cp[i] = rp[i]
            ctx["rs"] = False
        cp_v, ca_v = get_st(cp)
        rp_v, ra_v = get_st(rp)
        reply(s, addr, {"ok": True, "action": "state", "ts_esp_ms": now, "cmd_pwm": cp_v, "cmd_deg": ca_v, "real_pwm": rp_v, "real_deg": ra_v, "servo_limits": lim_dict()})
    elif mt == "tracking":
        ctx["tr"] = bool(m.get("enable", True))
        rst_flt(f)
        if not ctx["tr"] and not ctx["stp"]:
            stop_all(u)
            ctx["stp"] = ctx["rs"] = True
        reply(s, addr, {"ok": True, "action": "tracking", "enable": ctx["tr"]})
    elif mt == "stop":
        ctx["ps2"] = ctx["vpb"] = None
        stop_all(u)
        ctx["stp"] = ctx["rs"] = True
        rst_flt(f)
        st["h"], st["ls"], st["hc"] = True, "STOP", st["hc"] + 1
        reply(s, addr, {"ok": True, "action": "stopped"})
    elif mt == "torque":
        en = bool(m.get("enable", True))
        ctx["ps2"] = ctx["vpb"] = None
        u.send("#255PULR!" if en else "#255PULK!")
        ctx["stp"] = ctx["rs"] = True
        if en:
            ctx["rs"] = not resync_hw(u, cp, rp)
        reply(s, addr, {"ok": True, "action": "torque", "enable": en})
    elif mt == "set_limits":
        li = m.get("limits")
        if isinstance(li, dict):
            for k, p in li.items():
                try:
                    sid = int(k)
                    if 0 <= sid <= 5 and isinstance(p, (list, tuple)) and len(p) == 2:
                        lo, hi = clamp(int(p[0]), 500, 2500), clamp(int(p[1]), 500, 2500)
                        if lo < hi:
                            SERVO_LIMITS[sid] = (lo, hi)
                except Exception:
                    pass
        sv = save_limits() if bool(m.get("persist", True)) else False
        reply(s, addr, {"ok": True, "action": "limits_updated", "saved_flash": sv, "limits": lim_dict()})
    elif mt == "get_limits":
        reply(s, addr, {"ok": True, "action": "limits", "limits": lim_dict()})
    elif mt == "servo_mode":
        ax = clamp(int(m.get("axis", 4)), 0, 5)
        md = str(m.get("mode", "position")).lower()
        if md == "spin360":
            u.send("#%03dPMOD5!" % ax)
            sp = clamp(int(m.get("pwm", 1500)), 500, 2500)
            u.send("#%03dP%04dT%04d!" % (ax, sp, clamp(int(m.get("time_ms", 0)), 0, 9999)))
            reply(s, addr, {"ok": True, "action": "servo_mode", "axis": ax, "mode": "spin360", "pwm": sp})
        elif md == "spin_stop":
            u.send("#%03dP1500T0000!" % ax)
            u.send("#%03dPDST!" % ax)
            reply(s, addr, {"ok": True, "action": "servo_mode", "axis": ax, "mode": "spin_stop"})
        else:
            u.send("#%03dPMOD1!" % ax)
            ctx["rs"] = True
            reply(s, addr, {"ok": True, "action": "servo_mode", "axis": ax, "mode": "position"})
    elif mt == "move_xyz":
        ik = solve_ik(float(m.get("x", 0.0)), float(m.get("y", 320.0)), float(m.get("z", 180.0)), float(m.get("alpha_deg", 0.0)))
        if ik is None:
            reply(s, addr, {"ok": False, "reason": "ik_unreachable"})
            return
        ms = clamp(int(m.get("time_ms", 800)), 200, 5000)
        ctx["ps2"] = None
        for i in range(5):
            move_pwm(u, i, ik[i], ms, cp)
        ctx["stp"] = True
        ctx["vpb"] = time.ticks_add(now, ms + 250)
        cp_v, ca_v = get_st(cp)
        reply(s, addr, {"ok": True, "action": "moved_xyz", "pwm": cp_v, "angle_deg": ca_v})
    else:
        st["iv"] += 1
        reply(s, addr, {"ok": False, "reason": "unknown_msg_type", "got": mt})


def main():
    gc.collect()
    t0 = time.ticks_ms()
    load_limits()
    u = CleanUART(115200)
    cp = [deg2pwm(d) for d in VIEWPOINTS["home"]]
    rp = [None, None, None, None, None, None]
    resync_hw(u, cp, rp)
    init_p3_min(u, cp, rp)
    print("[INIT] real=", rp, "heap=", gc.mem_free())
    gc.collect()
    w, ip = connect_wifi(WIFI_SSID, WIFI_PASS)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", UDP_PORT))
    s.settimeout(0.03)
    bs = None
    try:
        bs = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SO_BROADCAST"):
            bs.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    except Exception:
        pass
    hs = mk_http(HTTP_PORT)
    print("[READY] UDP:%d HTTP:%d heap=%d" % (UDP_PORT, HTTP_PORT, gc.mem_free()))
    ctx = {
        "s": s, "u": u, "cp": cp, "rp": rp, "rs": (None in rp[:5]), "stp": True, "tr": True,
        "vpb": None, "ps2": None, "lv": t0, "lm": 0, "tc": 0,
        "f": [None, None, 0.0, 0.0, False, False, 0.0, 0.0, 0, 0, 0, 0],
        "st": {"rx": 0, "vp": 0, "iv": 0, "dp": 0, "hc": 0, "h": True, "ls": "INIT"},
    }
    l_tr, l_hb, l_seq, l_ses, l_gc = t0, 0, -1, None, t0
    while True:
        now = time.ticks_ms()
        ps2 = ctx["ps2"]
        if ps2 is not None and time.ticks_diff(now, ps2[0]) >= 0:
            ctx["ps2"] = None
            for sid, tp in ps2[1]:
                move_pwm(u, sid, tp, ps2[2], cp)
        if ctx["vpb"] is not None and time.ticks_diff(now, ctx["vpb"]) >= 0:
            ctx["vpb"] = None
            ctx["rs"] = not resync_hw(u, cp, rp)
        if time.ticks_diff(now, l_hb) >= 2000:
            send_hb(bs, w, ip, t0)
            l_hb = now
        if time.ticks_diff(now, l_gc) >= 15000:
            gc.collect()
            l_gc = now
        poll_http(hs, w, ip, t0, ctx)
        if (not ctx["stp"]) and time.ticks_diff(now, ctx["lv"]) > WATCHDOG_MS:
            stop_all(u)
            ctx["stp"] = ctx["rs"] = True
            rst_flt(ctx["f"])
            ctx["st"]["h"], ctx["st"]["ls"], ctx["st"]["hc"] = True, "TIMEOUT_HOLD", ctx["st"]["hc"] + 1
        try:
            data, addr = s.recvfrom(1024)
        except OSError:
            continue
        ctx["st"]["rx"] += 1
        try:
            m = json.loads(data.decode("utf-8"))
        except Exception:
            ctx["st"]["iv"] += 1
            continue
        mt = m.get("msg_type", "") or m.get("type", "")
        seq = m.get("seq", None)
        if mt in ("vision_feedback", "servo_delta"):
            ses = m.get("session_id", None)
            if ses is not None and ses != l_ses:
                l_seq, l_ses = -1, ses
            if time.ticks_diff(now, l_tr) > SEQ_RESET_MS:
                l_seq = -1
            if isinstance(seq, int):
                if seq <= l_seq:
                    ctx["st"]["dp"] += 1
                    reply(s, addr, {"ok": False, "reason": "stale_seq", "seq": seq})
                    continue
                l_seq = seq
            l_tr = now
            if mt == "vision_feedback":
                on_vision(ctx, m, seq, now, addr)
            else:
                on_delta(ctx, m, seq, now, addr)
        else:
            on_cmd(ctx, mt, m, seq, now, addr)


if __name__ == "__main__":
    main()
