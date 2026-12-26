"""Integration checks with local HTTP and loopback UDP only."""
from pathlib import Path
import sys, socket, json, time, threading
import urllib.request as http
from urllib.error import HTTPError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"edge"))
import dual_phone as phone
from vision_contract import Observations, clip_intervals
from box_tracker import position


def main():
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as rx:
        rx.bind(("127.0.0.1",0))
        rx.settimeout(1)
        hub=phone.hub=Observations("T","A","B",rx.getsockname())
        with phone.result_server(0) as server:
            root=f"http://127.0.0.1:{server.server_port}"
            def read(path):
                return http.urlopen(root+path,timeout=2).read()
            def post(path):
                req=http.Request(root+"/vision/"+path,json.dumps(dict(task_id="T",target_id="B",
                    request_id="req",action_id="move1")).encode(),{"Content-Type":"application/json"})
                return json.load(http.urlopen(req,timeout=3))
            def emit(n,seen=True,age=0,pose=False):
                d=dict(position((40,40,20,20) if seen else None,100,100),seq=n,mono_ms=n*100,
                       width=100,height=100,state="tracked" if seen else "searching",confidence=.9,
                       identity_score=.9,lock_reason="locked",ready_to_record=seen,
                       frame_age_ms=age,clipped=False,laplacian_var=80)
                if pose:
                    d.update(position((50,30,20,20),100,100), pose_valid=True,
                             roll_deg=0.,pitch_deg=8.25,yaw_deg=-12.5)
                hub.publish(time.monotonic(),d,bytes([n]),b"overlay")
                return json.loads(rx.recv(4096))
            legacy=emit(1)
            assert legacy["valid"] and legacy["version"]==1
            assert not {"Roll","Pitch","Yaw","pose_valid"}.intersection(legacy)
            d=json.loads(read("/result.json"))
            assert d["area_ratio"]==.04 and not d["ready_to_record"]
            path="/observation/"+d["observation_id"]
            assert read("/raw.jpg")==read("/reference.jpg")==bytes([1])
            assert emit(2,False)["dx"] is None
            assert not emit(3,age=300)["valid"]
            assert read(path+"/raw.jpg")==bytes([1]) and json.loads(read(path))["seq"]==1
            def produce():
                for i in range(4,11):
                    time.sleep(.065)
                    emit(i)
            worker=threading.Thread(target=produce)
            worker.start()
            reply=post("observe")
            worker.join()
            assert reply["seq"]>=5 and reply["action_id"]=="move1"
            assert json.loads(read("/result.json"))["ready_to_record"]
            hub.feedback_version=2
            packet=emit(11,pose=True)
            live=json.loads(read("/result.json"))
            assert packet["version"]==2 and packet["valid"] and packet["pose_valid"]
            for record in (packet,live):
                assert [record[k] for k in ("dx","dy","Roll","Pitch","Yaw")]==[.1,-.1,0.,8.25,-12.5]
            assert [live[k] for k in ("roll_deg","pitch_deg","yaw_deg")]==[0.,8.25,-12.5]
            no_pose=emit(12)
            assert no_pose["valid"] and no_pose["dx"]==0 and not no_pose["pose_valid"]
            assert all(no_pose[k] is None for k in ("Roll","Pitch","Yaw"))
            for bad in (emit(13,age=300,pose=True),emit(14,False)):
                assert not bad["valid"] and not bad["pose_valid"]
                assert all(bad[k] is None for k in ("dx","dy","Roll","Pitch","Yaw"))
            assert post("reset")==post("reset")
            assert all(json.loads(read("/result.json"))[k] is None for k in ("dx","dy","Roll","Pitch","Yaw"))
            assert json.loads(read("/result.json"))["state"]=="waiting"
            try:
                read(path)
                raise AssertionError("old observation accessible")
            except HTTPError as e:
                assert e.code==404
            try:
                post("observe")
                raise AssertionError("missing timeout")
            except HTTPError as e:
                assert e.code==408
        hub.sock.close()
    rows=[dict(position((40,40,20,20),100,100),frame_idx=i,timestamp_s=i/10,
               laplacian_var=100,confidence=.9) for i in range(41)]
    rows[20]["visible"]=False
    results=clip_intervals(dict(video_meta={"fps":10,"width":100,"height":100},frames=rows),20)
    assert [(r["start_s"],r["end_s"]) for r in results]==[(0,2),(2.1,4.1)]
    print("PASS HTTP, UDP, reset, fresh capture, timeout, intervals")


if __name__=="__main__":
    main()
