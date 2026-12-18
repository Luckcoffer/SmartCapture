"""Zero-dependency HTTP REST API & static SPA server for Filming Robot QA Studio."""

from __future__ import annotations

import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlparse

from .comparison import compare_strategies
from .config import DEFAULT_THRESHOLDS
from .demo_generator import generate_demo_suite
from .evaluator import (
    evaluate_blind_test_suite,
    evaluate_run_directory,
    evaluate_run_payload,
)
from .external_bridge import ExternalCommandBridge
from .minicam_client import MiniCamClient
from .mp4_decode_verifier import verify_mp4_clip
from .schemas import FAULT_INJECTION_CATALOG, TEAM_DATA_CONTRACT
from .state_machine_audit import audit_agent_events


def _discover_run_dirs(base_dir: str) -> List[str]:
    found: List[str] = []
    if not os.path.isdir(base_dir):
        return found
    for dp, _dn, fn in os.walk(base_dir):
        if "run_meta.json" in fn or "tracking_frames.csv" in fn:
            found.append(dp)
    found.sort()
    return found


def _rel_dir(path: str, root: str) -> str:
    try:
        return os.path.relpath(path, root).replace("\\", "/")
    except ValueError:
        return path.replace("\\", "/")


def _sanitize_report(rep: Dict[str, Any], root: str) -> Dict[str, Any]:
    if rep.get("run_dir"):
        rep["run_dir"] = _rel_dir(str(rep["run_dir"]), root)
    return rep


def make_handler(project_root: str, sample_root: str, static_dir: str):
    bridge = ExternalCommandBridge()

    class QAHandler(BaseHTTPRequestHandler):
        def _send_cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(code)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._send_cors()
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "filming-robot-qa-studio-backend",
                        "version": "1.2.0",
                        "qa_studio_default_port": 8788,
                        "minicam_reserved_port": 8765,
                        "sample_root": _rel_dir(sample_root, project_root),
                    },
                )
                return

            if path == "/api/minicam/probe":
                qs = parse_qs(parsed.query)
                mc_url = qs.get("url", [os.environ.get("MINICAM_URL", "http://127.0.0.1:8765")])[0]
                mc = MiniCamClient(base_url=mc_url, timeout_sec=2.5)
                self._send_json(
                    200,
                    {
                        "minicam_url": mc_url,
                        "health": mc.get_health(),
                        "status": mc.get_status(),
                        "preview": mc.get_preview(),
                    },
                )
                return

            if path == "/api/w2/fault-summary":
                w2_path = os.path.join(project_root, "runs", "W2_fault_audit_summary.json")
                if os.path.isfile(w2_path):
                    with open(w2_path, encoding="utf-8") as f:
                        self._send_json(200, json.load(f))
                else:
                    self._send_json(404, {"error": "runs/W2_fault_audit_summary.json not generated yet"})
                return

            if path == "/api/specs":
                self._send_json(
                    200,
                    {
                        "thresholds": DEFAULT_THRESHOLDS.to_dict(),
                        "contract": TEAM_DATA_CONTRACT,
                        "fault_catalog": FAULT_INJECTION_CATALOG,
                    },
                )
                return

            if path == "/api/runs":
                blind_dirs = _discover_run_dirs(os.path.join(sample_root, "blind_test_rounds"))
                comp_dirs = _discover_run_dirs(os.path.join(sample_root, "strategy_comparison"))
                blind_reports = [_sanitize_report(evaluate_run_directory(d), project_root) for d in blind_dirs]
                comp_reports = [_sanitize_report(evaluate_run_directory(d), project_root) for d in comp_dirs]
                self._send_json(
                    200,
                    {
                        "blind_suite": evaluate_blind_test_suite(blind_reports),
                        "comparison": compare_strategies(comp_reports),
                        "comparison_runs": comp_reports,
                    },
                )
                return

            if path == "/api/forks":
                bundle_path = os.path.join(project_root, "frontend", "public", "microsoft-forks-bundle.json")
                if os.path.isfile(bundle_path):
                    with open(bundle_path, encoding="utf-8") as f:
                        self._send_json(200, json.load(f))
                else:
                    self._send_json(404, {"error": "microsoft-forks-bundle.json not found"})
                return

            if path == "/api/edge-benchmark":
                bench_path = os.path.join(sample_root, "edge_benchmark_evidence.json")
                if os.path.isfile(bench_path):
                    with open(bench_path, encoding="utf-8") as f:
                        self._send_json(200, json.load(f))
                else:
                    self._send_json(404, {"error": "edge_benchmark_evidence.json not found"})
                return

            if path == "/api/external/telemetry":
                qs = parse_qs(parsed.query)
                inc_adb = qs.get("adb", ["0"])[0] in ("1", "true", "yes")
                self._send_json(200, bridge.get_telemetry(include_adb=inc_adb))
                return

            if path == "/api/external/commands":
                qs = parse_qs(parsed.query)
                since = int(qs.get("since_seq", ["0"])[0])
                unacked = qs.get("unacked_only", ["0"])[0] in ("1", "true", "yes")
                self._send_json(200, {"ok": True, "commands": bridge.list_commands(since, unacked)})
                return

            if path == "/api/external/export":
                qs = parse_qs(parsed.query)
                fmt = qs.get("format", ["step_json"])[0]
                self._send_json(200, bridge.export_dataset(fmt=fmt))
                return

            # Static frontend fallback when frontend/dist exists
            if os.path.isdir(static_dir):
                rel = path.lstrip("/") or "index.html"
                candidate = os.path.normpath(os.path.join(static_dir, rel))
                if not candidate.startswith(os.path.normpath(static_dir)):
                    self.send_error(403)
                    return
                if not os.path.isfile(candidate):
                    candidate = os.path.join(static_dir, "index.html")
                if os.path.isfile(candidate):
                    ctype, _ = mimetypes.guess_type(candidate)
                    with open(candidate, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype or "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
                return

            try:
                if path == "/api/evaluate/run":
                    if "run_dir" in body and body["run_dir"]:
                        target = str(body["run_dir"])
                        if not os.path.isabs(target):
                            target = os.path.join(project_root, target)
                        rep = _sanitize_report(evaluate_run_directory(target), project_root)
                    else:
                        rep = evaluate_run_payload(
                            meta=body.get("meta") or {},
                            tracking_frames=body.get("tracking_frames") or [],
                            agent_events=body.get("agent_events") or [],
                            edit_manifest=body.get("edit_manifest") or {},
                            video_probe=body.get("video_probe"),
                            video_visual=body.get("video_visual"),
                        )
                    self._send_json(200, rep)
                    return

                if path == "/api/evaluate/faults":
                    route = str(body.get("route", "desktop_B"))
                    events = body.get("agent_events") or []
                    self._send_json(200, audit_agent_events(events, route=route))
                    return

                if path == "/api/evaluate/blind":
                    if "run_dirs" in body:
                        reports = [
                            evaluate_run_directory(
                                d if os.path.isabs(d) else os.path.join(project_root, d)
                            )
                            for d in body["run_dirs"]
                        ]
                    else:
                        reports = body.get("rounds") or []
                    self._send_json(200, evaluate_blind_test_suite(reports))
                    return

                if path == "/api/compare":
                    runs = body.get("runs") or []
                    self._send_json(200, compare_strategies(runs))
                    return

                if path == "/api/demo/generate":
                    out = generate_demo_suite(sample_root)
                    self._send_json(200, {"ok": True, "created": out})
                    return

                if path == "/api/external/command":
                    self._send_json(200, bridge.receive_command(body))
                    return

                if path == "/api/external/ack":
                    seq = int(body.get("seq", 0))
                    st = str(body.get("device_status", "executed"))
                    self._send_json(200, bridge.ack_command(seq=seq, device_status=st))
                    return

                if path == "/api/external/dispatch":
                    self._send_json(200, bridge.dispatch_outbound(body))
                    return

                if path == "/api/minicam/verify-clip":
                    clip_path = str(body.get("clip_path", "")).strip()
                    if not os.path.isabs(clip_path):
                        clip_path = os.path.join(project_root, clip_path)
                    expected_sha = str(body.get("expected_sha256", "")).strip()
                    self._send_json(200, verify_mp4_clip(clip_path, expected_sha256=expected_sha))
                    return

                self._send_json(404, {"error": f"Unknown endpoint: {path}"})
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[QA-API] {self.address_string()} - {fmt % args}")

    return QAHandler


def run_server(project_root: str, host: str = "127.0.0.1", port: int = 8788) -> None:
    sample_root = os.path.join(project_root, "sample_runs")
    static_dir = os.path.join(project_root, "frontend", "dist")
    handler = make_handler(project_root, sample_root, static_dir)
    httpd = ThreadingHTTPServer((host, port), handler)
    print(f"Filming Robot QA Studio Backend listening on http://{host}:{port}")
    print(f"  API health : http://{host}:{port}/api/health")
    print(f"  Sample root: {sample_root}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down QA server...")
    finally:
        httpd.server_close()
