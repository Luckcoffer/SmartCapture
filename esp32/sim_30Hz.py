import json , socket , time

IP = "esp32的IP"

sock = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
sock.settimeout(0.02)

seq = int(time.time() *100) %10000000
for i in range(60):
    dx = 0.10
    state = "TRACKING"
    #state = "OCCLUDED_HOLD" if(25 <= i < 40) else "TRACKING"
    #dx = 0.052 if(i % 2 == 0) else 0.048
    msg = {
        "msg_type":"servo_delta",
        "seq" : seq,
        "dx_norm":dx,
        "dy_norm":0.0,
        "yaw_delta_deg":0.5,
        "pitch_delta_deg":0.0,
        "time_ms":50,
        "state":state}

    sock.sendto(json.dumps(msg).encode("utf-8"),(IP,9876))
    seq +=1
    time.sleep(0.033)
    try:
        if i in (0,25,59):
            recp,_ = sock.recvfrom(2048)
            print(f"[RECV] {recp.decode('utf-8',errors='replace')}" )
    except socket.timeout:
        if i in range (0,25,59)
            print(f"[RECV {i}] timeout")