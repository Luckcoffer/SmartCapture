"""Single-file Termux entry point. Build with python -m zipapp edge -o k40_box.pyz."""
import argparse
import json
from pathlib import Path
import sys
import unittest

from edge_pipeline import analyze_video, save_benchmark


def main():
    p = argparse.ArgumentParser(description="Offline box detection and center offsets")
    p.add_argument("video", type=Path, nargs="?", help="Recorded input video")
    p.add_argument("--check", action="store_true", help="Run synthetic tests only")
    args = p.parse_args()
    if args.check:
        import check_box
        suite = unittest.defaultTestLoader.loadTestsFromModule(check_box)
        return int(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())

    home = Path.home()
    if args.video is None:
        candidates = [Path("box.mp4"), home/"storage/downloads/box.mp4",
                      home/"filming_robot_box/bench/bench_raw.mp4",
                      home/"filming_robot_edge/bench/bench_raw.mp4"]
        args.video = next((v for v in candidates if v.is_file()), None)
    if args.video is None or not args.video.is_file():
        p.error("找不到视频。请把测试视频放到 Download/box.mp4，或在命令末尾指定视频路径。")
    video = args.video.resolve()
    print(f"输入视频  {video}", flush=True)
    analysis = analyze_video(video)
    target = home/"k40_box_results"/(video.stem+".json")
    summary = save_benchmark(analysis, target)
    print(f"检测到目标  {summary['offset_summary']['visible_frames']} / {summary['frame_count']} 帧")
    print("画面偏移（像素）  右正下正，-- 表示没有找到目标")
    frames = analysis["frames"]
    stride = max(1, round(analysis["video_meta"]["fps"]/2))
    for row in frames[::stride]:
        value = (f"dx {row['dx_px']:+7.1f}   dy {row['dy_px']:+7.1f}"
                 if row["visible"] else "--")
        print(f"{row['timestamp_s']:6.2f}s  {value}")
    print(json.dumps({k: summary[k] for k in
                      ("device_arch", "backend", "latency_p50_ms", "latency_p95_ms")}))
    print(f"完整逐帧数据  {summary['positions_file']}")
    print(f"汇总  {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
