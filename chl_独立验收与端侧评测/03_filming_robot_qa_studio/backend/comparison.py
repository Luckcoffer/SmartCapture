"""Multi-dimensional W3 Comparator:
1. Same-sample Strategy Comparison (Real Hardware ONLY: Fixed Script vs Visual Tracking vs Candidate/Hierarchical Planning)
2. Capture Sensor Comparison (Smartphone Camera vs Industrial Camera)
3. Execution Mode Isolation (Real Hardware vs Simulation Pre-Verification — strictly separated)
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List


STRATEGY_LABELS = {
    "fixed_script": "固定脚本 (Fixed Script)",
    "visual_tracking": "视觉跟拍 (Visual Tracking)",
    "candidate_planning": "分层/候选规划 (Hierarchical & Candidate Planning)",
    "hierarchical_vlm_agent": "显式分层规划 (VLM + Agent Verifier)",
    "local_policy": "固定工位本地策略 (Local Policy)",
}

CAPTURE_SOURCE_LABELS = {
    "smartphone_camera": "高通手机摄影 (Smartphone Camera)",
    "industrial_camera": "工业摄像头 (Industrial Camera)",
    "sim_camera": "虚拟仿真相机 (Simulation Camera)",
}

EXECUTION_MODE_LABELS = {
    "real_device": "真实硬件实机 (Real Hardware · 计入验收)",
    "simulation": "虚拟仿真预演 (Simulation · 严禁抵交实物)",
}


def _percentile(values: List[float], p: float) -> float:
    clean = sorted(float(v) for v in values if v is not None and v >= 0)
    if not clean:
        return 0.0
    if len(clean) == 1:
        return round(clean[0], 1)
    k = (len(clean) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(clean) - 1)
    if f == c:
        return round(clean[f], 1)
    return round(clean[f] + (clean[c] - clean[f]) * (k - f), 1)


def _mean_sharpness_of_run(x: Dict[str, Any]) -> float:
    vv = x.get("video_visual") or {}
    if vv.get("mean_sharpness") is not None:
        return float(vv["mean_sharpness"])
    traj = (x.get("framing") or {}).get("trajectory") or []
    vals = [float(p.get("sharpness", 0.0)) for p in traj if p.get("visible")]
    return round(sum(vals) / len(vals), 2) if vals else 0.0


def _aggregate_bucket(
    key: str,
    label: str,
    items: List[Dict[str, Any]],
    pass_field: str = "overall_pass",
) -> Dict[str, Any]:
    n = len(items)
    passes = sum(1 for x in items if x.get(pass_field))
    interventions = sum(1 for x in items if x.get("manual_intervention"))
    fp_count = sum(1 for x in items if x.get("false_positive_completion"))
    fault_exposed = sum(1 for x in items if x.get("had_fault"))
    fault_recovered = sum(1 for x in items if x.get("fault_recovered"))

    hit_rates = [float((x.get("framing") or {}).get("center_hit_rate", 0.0)) for x in items]
    front_secs = [float((x.get("framing") or {}).get("front_readable_sec", 0.0)) for x in items]
    side_secs = [float((x.get("framing") or {}).get("side_readable_sec", 0.0)) for x in items]
    jitters = [float((x.get("framing") or {}).get("rms_jitter_norm", 0.0)) for x in items]
    sharpnesses = [_mean_sharpness_of_run(x) for x in items]
    id_switches = sum(int((x.get("framing") or {}).get("id_switches", 0)) for x in items)

    latencies = [
        float(x.get("end_to_end_latency_ms", 0.0))
        for x in items
        if float(x.get("end_to_end_latency_ms", 0.0)) > 0
    ]
    inf_p95s = [
        float(x["inference_latency_ms_p95"])
        for x in items
        if x.get("inference_latency_ms_p95") is not None
    ]

    failed_runs = [
        {
            "task_id": x.get("task_id"),
            "product_box_id": x.get("product_box_id"),
            "execution_mode": x.get("execution_mode", "real_device"),
            "capture_source": x.get("capture_source", "smartphone_camera"),
            "false_positive_completion": bool(x.get("false_positive_completion", False)),
            "issues": x.get("issues", []),
        }
        for x in items
        if not x.get(pass_field)
    ]

    return {
        "key": key,
        "label": label,
        "raw_denominator": n,
        "pass_count": passes,
        "fail_count": n - passes,
        "pass_rate": round(passes / n, 4) if n else 0.0,
        "manual_interventions": interventions,
        "false_positive_count": fp_count,
        "false_positive_rate": round(fp_count / n, 4) if n else 0.0,
        "fault_exposed_count": fault_exposed,
        "fault_recovered_count": fault_recovered,
        "recovery_rate": round(fault_recovered / fault_exposed, 4) if fault_exposed else None,
        "mean_center_hit_rate": round(sum(hit_rates) / n, 4) if n else 0.0,
        "mean_front_readable_sec": round(sum(front_secs) / n, 3) if n else 0.0,
        "mean_side_readable_sec": round(sum(side_secs) / n, 3) if n else 0.0,
        "mean_rms_jitter_norm": round(sum(jitters) / n, 4) if n else 0.0,
        "mean_sharpness": round(sum(sharpnesses) / n, 2) if n else 0.0,
        "total_id_switches": id_switches,
        "latency_p50_ms": _percentile(latencies, 50.0),
        "latency_p95_ms": _percentile(latencies, 95.0),
        "latency_p99_ms": _percentile(latencies, 99.0),
        "mean_inf_p95_ms": round(sum(inf_p95s) / len(inf_p95s), 1) if inf_p95s else None,
        "failed_runs": failed_runs,
    }


def compare_strategies(run_reports: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compare strategies strictly on real-hardware runs, plus separate capture-source and sim-vs-real tables."""
    real_runs = [r for r in run_reports if r.get("execution_mode", "real_device") == "real_device"]
    sim_runs = [r for r in run_reports if r.get("execution_mode", "real_device") != "real_device"]

    # 1. Strategy Comparison (Real Hardware ONLY so simulation never pollutes acceptance metrics)
    strat_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in real_runs:
        strat = str(r.get("strategy", "unknown")).strip()
        strat_buckets[strat].append(r)

    summary_rows: List[Dict[str, Any]] = []
    for strat, items in strat_buckets.items():
        row = _aggregate_bucket(strat, STRATEGY_LABELS.get(strat, strat), items, pass_field="overall_pass")
        row["strategy"] = strat
        summary_rows.append(row)

    order = [
        "fixed_script",
        "visual_tracking",
        "candidate_planning",
        "hierarchical_vlm_agent",
        "local_policy",
    ]
    summary_rows.sort(key=lambda r: order.index(r["strategy"]) if r["strategy"] in order else 99)

    # 2. Capture Source Comparison (Smartphone Camera vs Industrial Camera on Real Hardware)
    cap_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in real_runs:
        cap = str(r.get("capture_source", "smartphone_camera")).strip()
        cap_buckets[cap].append(r)

    capture_rows: List[Dict[str, Any]] = []
    for cap, items in cap_buckets.items():
        row = _aggregate_bucket(cap, CAPTURE_SOURCE_LABELS.get(cap, cap), items, pass_field="overall_pass")
        row["capture_source"] = cap
        capture_rows.append(row)
    cap_order = ["smartphone_camera", "industrial_camera", "sim_camera"]
    capture_rows.sort(key=lambda r: cap_order.index(r["capture_source"]) if r["capture_source"] in cap_order else 99)

    # 3. Execution Mode Isolation Summary (Real Device vs Simulation)
    mode_rows: List[Dict[str, Any]] = []
    if real_runs:
        rm = _aggregate_bucket("real_device", EXECUTION_MODE_LABELS["real_device"], real_runs, pass_field="overall_pass")
        rm["execution_mode"] = "real_device"
        rm["logic_pass_count"] = sum(1 for x in real_runs if x.get("logic_pass", x.get("overall_pass")))
        mode_rows.append(rm)
    if sim_runs:
        # Note: in simulation, overall_pass is ALWAYS false (real_hardware gate); report logic_pass separately!
        sm = _aggregate_bucket("simulation", EXECUTION_MODE_LABELS["simulation"], sim_runs, pass_field="overall_pass")
        sm["execution_mode"] = "simulation"
        sm["logic_pass_count"] = sum(1 for x in sim_runs if x.get("logic_pass"))
        sm["logic_pass_rate"] = round(sm["logic_pass_count"] / len(sim_runs), 4)
        mode_rows.append(sm)

    # 4. Simulation-only strategy preview (strictly segregated from real hardware)
    sim_strat_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in sim_runs:
        strat = str(r.get("strategy", "unknown")).strip()
        sim_strat_buckets[strat].append(r)
    sim_strategy_rows: List[Dict[str, Any]] = []
    for strat, items in sim_strat_buckets.items():
        row = _aggregate_bucket(strat, STRATEGY_LABELS.get(strat, strat), items, pass_field="logic_pass")
        row["strategy"] = strat
        row["acceptance_eligible"] = False
        sim_strategy_rows.append(row)

    return {
        "total_runs_audited": len(run_reports),
        "real_runs_count": len(real_runs),
        "simulation_runs_count": len(sim_runs),
        "strategies": summary_rows,
        "capture_sources": capture_rows,
        "execution_modes": mode_rows,
        "simulation_strategies": sim_strategy_rows,
    }
