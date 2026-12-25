import json, socket, time
from pathlib import Path

IP = "172.20.10.5"  # 只填纯 IP，不要带 :9876
PORT = 9876
TRACE_PATH = Path(__file__).resolve().parent.parent / "runs" / "arm_trace.jsonl"
TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.settimeout(0.2)

seq = int(time.time() * 100)
with TRACE_PATH.open("a", encoding="utf-8") as trace_f:
    for i in range(60):
        dx = 0.10
        #state = "TRACKING"
        state = "OCCLUDED_HOLD" if(25 <= i < 40) else "TRACKING"
        #dx = 0.052 if(i % 2 == 0) else 0.048
        msg = {
            "msg_type": "servo_delta",
            "seq": seq,
            "dx_norm": dx,
            "dy_norm": 0.0,
            "yaw_delta_deg": 0.5,
            "pitch_delta_deg": 0.0,
            "time_ms": 50,
            "state": state,
        }

        t0 = time.perf_counter()
        sock.sendto(json.dumps(msg).encode("utf-8"), (IP, PORT))
        seq += 1

        recv_obj = None
        timed_out = False
        try:
            recp, _ = sock.recvfrom(2048)
            text = recp.decode("utf-8", errors="replace")
            try:
                recv_obj = json.loads(text)
            except Exception:
                recv_obj = text
            if i in (0, 25, 59):
                print(f"[RECV i={i}] {text}")
        except socket.timeout:
            timed_out = True
            if i in (0, 25, 59):
                print(f"[RECV i={i}] timeout")

        record = {
            "ts_ms": int(time.time() * 1000),
            "source": "sim_30Hz",
            "frame_idx": i,
            "target": f"{IP}:{PORT}",
            "rtt_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "timeout": timed_out,
            "send": msg,
            "recv": recv_obj,
        }
        trace_f.write(json.dumps(record, ensure_ascii=False) + "\n")
        # 替换原来的 L60: time.sleep(0.033)
        # remain = 0.033 - (time.perf_counter() - t0)
        # if remain > 0:
        #     time.sleep(remain)
        time.sleep(0.033)

print(f"[TRACE] 已记录到 {TRACE_PATH}")