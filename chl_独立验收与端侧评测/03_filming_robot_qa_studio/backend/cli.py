"""Command-line interface for Filming Robot QA Studio backend."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .comparison import compare_strategies
from .demo_generator import generate_demo_suite
from .evaluator import evaluate_blind_test_suite, evaluate_run_directory
from .mp4_decode_verifier import verify_mp4_clip
from .server import run_server


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sanitize_run_dir(rep: dict, root: str) -> dict:
    if rep.get("run_dir"):
        try:
            rep["run_dir"] = os.path.relpath(rep["run_dir"], root).replace("\\", "/")
        except ValueError:
            rep["run_dir"] = str(rep["run_dir"]).replace("\\", "/")
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="filming-robot-qa",
        description="Embodied Filming Robot Independent QA, Fault Audit & Comparison Suite",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_demo = sub.add_parser("gen-demo", help="Generate synthetic MP4 + logs demo dataset & summary JSON")
    p_demo.add_argument("--out", default=os.path.join(_project_root(), "sample_runs"))

    p_run = sub.add_parser("eval-run", help="Evaluate a single physical run directory")
    p_run.add_argument("run_dir", help="Path to run directory containing run_meta.json, tracking_frames.csv, etc.")
    p_run.add_argument("--json-out", default="")

    p_blind = sub.add_parser("eval-blind", help="Evaluate a folder containing 5 independent blind-test run directories")
    p_blind.add_argument("blind_root", help="Parent directory containing round subdirectories")
    p_blind.add_argument("--json-out", default="")

    p_cmp = sub.add_parser("eval-compare", help="Run W3 same-sample 3-strategy comparison on a parent directory")
    p_cmp.add_argument("compare_root", help="Parent directory containing strategy run subdirectories")
    p_cmp.add_argument("--json-out", default="")

    p_srv = sub.add_parser("serve", help="Start REST API + static Studio server (default :8788; :8765 reserved for MiniCam)")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8788)

    p_vc = sub.add_parser("verify-clip", help="Decode & audit MP4 clip (tkhd rotation + OpenCV frames + SHA256, no ffprobe needed)")
    p_vc.add_argument("clip_path", help="Path to MP4 clip")
    p_vc.add_argument("--sha256", default="", help="Expected X-Clip-Sha256 receipt hash")

    args = parser.parse_args(argv)

    if args.cmd == "gen-demo":
        root = _project_root()
        created = generate_demo_suite(args.out)
        blind_reports = [_sanitize_run_dir(evaluate_run_directory(d), root) for d in created["blind_rounds"]]
        comp_reports = [_sanitize_run_dir(evaluate_run_directory(d), root) for d in created["comparison_runs"]]
        summary = {
            "blind_suite": evaluate_blind_test_suite(blind_reports),
            "comparison": compare_strategies(comp_reports),
            "comparison_runs": comp_reports,
        }
        summary_path = os.path.join(args.out, "demo_summary.json")
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"Generated demo suite at {args.out}")
        print(f"  Blind test: {summary['blind_suite']['pass_count']}/{summary['blind_suite']['raw_denominator']} passed (suite_passed={summary['blind_suite']['suite_passed']})")
        print(f"  Comparison runs: {len(comp_reports)} audited")
        print(f"  Summary JSON: {summary_path}")
        return 0

    if args.cmd == "eval-run":
        rep = evaluate_run_directory(args.run_dir)
        out_str = json.dumps(rep, ensure_ascii=False, indent=2)
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                f.write(out_str)
        print(out_str)
        return 0 if rep["overall_pass"] else 2

    if args.cmd == "eval-blind":
        dirs = sorted(
            os.path.join(args.blind_root, d)
            for d in os.listdir(args.blind_root)
            if os.path.isdir(os.path.join(args.blind_root, d))
        )
        reports = [evaluate_run_directory(d) for d in dirs]
        suite = evaluate_blind_test_suite(reports)
        out_str = json.dumps(suite, ensure_ascii=False, indent=2)
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                f.write(out_str)
        print(out_str)
        return 0 if suite["suite_passed"] else 2

    if args.cmd == "eval-compare":
        dirs = sorted(
            os.path.join(args.compare_root, d)
            for d in os.listdir(args.compare_root)
            if os.path.isdir(os.path.join(args.compare_root, d))
        )
        reports = [evaluate_run_directory(d) for d in dirs]
        comp = compare_strategies(reports)
        out_str = json.dumps(comp, ensure_ascii=False, indent=2)
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                f.write(out_str)
        print(out_str)
        return 0

    if args.cmd == "serve":
        run_server(_project_root(), host=args.host, port=args.port)
        return 0

    if args.cmd == "verify-clip":
        rep = verify_mp4_clip(args.clip_path, expected_sha256=args.sha256)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep.get("overall_clip_pass") else 2

    return 1


if __name__ == "__main__":
    sys.exit(main())
