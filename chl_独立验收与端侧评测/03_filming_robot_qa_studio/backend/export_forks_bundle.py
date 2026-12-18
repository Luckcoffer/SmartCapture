"""Export adapted Microsoft fork repositories (metadata, commits, diffs, full file contents,
and compiled agent_events scenarios) into frontend/public/microsoft-forks-bundle.json.

Run whenever updating the bundled snapshot for GitHub Pages. Note that the frontend also
supports live GitHub API + raw.githubusercontent.com fetching so future commits pushed to
charlie1552818's forks appear live without rebuilding the site.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from typing import Any, Dict, List
from urllib.parse import quote


STUDIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARENT_ROOT = os.path.dirname(STUDIO_ROOT)
OUT_PATH = os.path.join(STUDIO_ROOT, "frontend", "public", "microsoft-forks-bundle.json")

FORK_CONFIGS = [
    {
        "id": "vision_25models",
        "owner": "charlie1552818",
        "repo": "comparison_vision_model",
        "upstream": "charlie1552818/comparison_vision_model (25-Model Dual Leaderboard + C++17 & Android ARM64)",
        "upstream_base_sha": "",
        "branch": "main",
        "local_dir": os.path.join(PARENT_ROOT, "comparison_vision_model"),
        "title": "comparison_vision_model · 25 组视觉模型骁龙真机实测总榜 + C++17 / Android ARM64 引擎",
        "tagline": "骁龙 7s Gen 3 真机全量实测（Stage-0 免人工初框 11 方案 + Stage-1 连续 30Hz 跟拍 14 方案）+ 手机芯片端独立原生 aarch64 跟踪程序 + 实时镜头实测。",
    },
    {
        "id": "redmi_exp",
        "owner": "ws643",
        "repo": "demo1_using_redmi_k40_pro",
        "upstream": "ws643/demo1_using_redmi_k40_pro (baseline bc4aac6)",
        "upstream_base_sha": "bc4aac6",
        "branch": "main",
        "local_dir": os.path.join(PARENT_ROOT, "demo1_using_redmi_k40_pro"),
        "title": "demo1_using_redmi_k40_pro / REDMI EXP + comparison_vision_model · 团队共享仓真机实测",
        "tagline": "陈汉理 (charlie1552818) 在 Redmi Note 14 Pro+ (骁龙 7s Gen 3) 与 K40 Pro 基线上完成的 25 方案双榜横评、手机端 aarch64 原生部署、126s 压测与双向 API。",
    },
    {
        "id": "gpt4v",
        "owner": "charlie1552818",
        "repo": "GPT4Vision-Robot-Manipulation-Prompts",
        "upstream": "microsoft/GPT4Vision-Robot-Manipulation-Prompts",
        "upstream_base_sha": "145259e",
        "branch": "main",
        "local_dir": os.path.join(PARENT_ROOT, "GPT4Vision-Robot-Manipulation-Prompts"),
        "title": "GPT4Vision-Robot-Manipulation-Prompts · 拍片机器人视觉分层规划版",
        "tagline": "改造自微软 Wake et al. (IEEE RA-L 2024)：Prompt 全部对齐 Schema v1.1.0，分离规划/验证/终态判定，自动编译 agent_events.json 并拦截误报完成。",
    },
    {
        "id": "chatgpt",
        "owner": "charlie1552818",
        "repo": "ChatGPT-Robot-Manipulation-Prompts",
        "upstream": "microsoft/ChatGPT-Robot-Manipulation-Prompts",
        "upstream_base_sha": "30535cd",
        "branch": "main",
        "local_dir": os.path.join(PARENT_ROOT, "ChatGPT-Robot-Manipulation-Prompts"),
        "title": "ChatGPT-Robot-Manipulation-Prompts · 长程多步自动核验闭环版",
        "tagline": "改造自微软 Wake et al. (IEEE Access 2023)：用 AutomatedQAVerifier 取代人工 input 反馈环，支持 W4 零人工干预自动重拍恢复。",
    },
]


def _run_git(cwd: str, args: List[str]) -> str:
    res = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return res.stdout


def _categorize_path(path: str) -> str:
    low = path.lower()
    if "/prompt/" in low or "/query/" in low or "/system/" in low:
        return "prompt"
    if low.endswith(".py") and "test" not in low:
        return "python"
    if "test" in low or low.startswith("output/") or "/out/" in low or low.endswith(".json"):
        return "output_test"
    return "docs"


def _inspect_fork(cfg: Dict[str, Any]) -> Dict[str, Any]:
    cwd = cfg["local_dir"]
    head_sha = _run_git(cwd, ["rev-parse", "HEAD"]).strip()
    try:
        base_sha = _run_git(cwd, ["rev-parse", cfg.get("upstream_base_sha") or "HEAD~1"]).strip()
    except Exception:
        roots = _run_git(cwd, ["rev-list", "--max-parents=0", "HEAD"]).strip().splitlines()
        base_sha = roots[0].strip() if roots else _run_git(cwd, ["rev-parse", "HEAD~1"]).strip()

    log_raw = _run_git(
        cwd,
        ["log", "-n", "6", "--pretty=format:%H%x1f%h%x1f%s%x1f%aI%x1f%an"],
    ).strip()
    commits: List[Dict[str, str]] = []
    for line in log_raw.splitlines():
        if not line.strip():
            continue
        sha, short_sha, msg, date_iso, author = line.split("\x1f")
        commits.append(
            {
                "sha": sha,
                "short_sha": short_sha,
                "message": msg,
                "date": date_iso,
                "author": author,
                "html_url": f"https://github.com/{cfg['owner']}/{cfg['repo']}/commit/{sha}",
            }
        )

    numstat_raw = _run_git(cwd, ["diff", "--numstat", base_sha, head_sha]).strip()
    status_raw = _run_git(cwd, ["diff", "--name-status", base_sha, head_sha]).strip()

    status_map: Dict[str, str] = {}
    for line in status_raw.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            code = parts[0][0]
            status_map[parts[-1]] = {"A": "added", "M": "modified", "D": "removed", "R": "renamed"}.get(
                code, "modified"
            )

    files: List[Dict[str, Any]] = []
    total_add = 0
    total_del = 0
    for line in numstat_raw.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_s, del_s, rel_path = parts[0], parts[1], parts[2]
        additions = int(add_s) if add_s.isdigit() else 0
        deletions = int(del_s) if del_s.isdigit() else 0
        total_add += additions
        total_del += deletions
        full_path = os.path.join(cwd, rel_path.replace("/", os.sep))
        is_bin = (not add_s.isdigit()) or rel_path.lower().endswith(
            (".onnx", ".jpg", ".jpeg", ".png", ".avi", ".mp4", ".exe", ".ppm", ".npz")
        )
        content = ""
        if os.path.isfile(full_path):
            if is_bin:
                sz_kb = os.path.getsize(full_path) / 1024.0
                content = f"[Binary file: {rel_path} ({sz_kb:.1f} KB) — click GitHub Blob link above to view/download]"
            else:
                with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
        patch = "[Binary asset diff omitted]" if is_bin else _run_git(cwd, ["diff", base_sha, head_sha, "--", rel_path])
        enc_path = quote(rel_path, safe="/")
        files.append(
            {
                "path": rel_path,
                "status": status_map.get(rel_path, "modified"),
                "category": _categorize_path(rel_path),
                "additions": additions,
                "deletions": deletions,
                "size_bytes": len(content.encode("utf-8")),
                "content": content,
                "patch": patch,
                "blob_url": f"https://github.com/{cfg['owner']}/{cfg['repo']}/blob/{head_sha}/{enc_path}",
                "raw_url": f"https://raw.githubusercontent.com/{cfg['owner']}/{cfg['repo']}/{head_sha}/{enc_path}",
            }
        )

    # Sort nicely: README -> prompts -> python -> tests/outputs
    cat_rank = {"docs": 0, "prompt": 1, "python": 2, "output_test": 3}
    files.sort(key=lambda x: (0 if x["path"] == "README.md" else 1, cat_rank.get(x["category"], 9), x["path"]))

    return {
        "id": cfg["id"],
        "owner": cfg["owner"],
        "repo": cfg["repo"],
        "upstream": cfg["upstream"],
        "branch": cfg["branch"],
        "title": cfg["title"],
        "tagline": cfg["tagline"],
        "repo_url": f"https://github.com/{cfg['owner']}/{cfg['repo']}",
        "upstream_url": f"https://github.com/{cfg['owner']}/{cfg['repo']}" if " " in cfg["upstream"] else f"https://github.com/{cfg['upstream']}",
        "compare_url": f"https://github.com/{cfg['owner']}/{cfg['repo']}/compare/{base_sha[:7]}...{head_sha[:7]}",
        "base_sha": base_sha,
        "head_sha": head_sha,
        "head_short_sha": head_sha[:7],
        "total_files_changed": len(files),
        "total_additions": total_add,
        "total_deletions": total_del,
        "commits": commits,
        "files": files,
    }


def _load_compiled_scenarios() -> List[Dict[str, Any]]:
    gpt4v_out = os.path.join(PARENT_ROOT, "GPT4Vision-Robot-Manipulation-Prompts", "output")
    specs = [
        (
            "desktop_b_standard",
            "路线 B 桌面标准双视角（严禁伪造 arrived）",
            "desktop_B",
            "sample",
        ),
        (
            "mobile_a_relocate",
            "路线 A 移动自主换位（accepted → arrived → record）",
            "mobile_A",
            "mobile_demo",
        ),
        (
            "flt10_serial_timeout",
            "FLT-10 串口/UDP 超时阻断盲录",
            "desktop_B",
            "fault_timeout",
        ),
        (
            "flt09_verify_recover",
            "FLT-09 独立核验失败后自动重拍恢复",
            "desktop_B",
            "fault_verify_recover",
        ),
    ]
    scenarios: List[Dict[str, Any]] = []
    for sid, label, route, prefix in specs:
        plan_path = os.path.join(gpt4v_out, f"{prefix}_high-level_tasks.json")
        events_path = os.path.join(gpt4v_out, f"{prefix}_agent_events.json")
        manifest_path = os.path.join(gpt4v_out, f"{prefix}_edit_manifest.json")
        scene_path = os.path.join(gpt4v_out, f"{prefix}_scene.json")
        if not (os.path.isfile(plan_path) and os.path.isfile(events_path)):
            continue
        with open(plan_path, encoding="utf-8") as f:
            plan = json.load(f)
        with open(events_path, encoding="utf-8") as f:
            agent_events = json.load(f)
        with open(manifest_path, encoding="utf-8") as f:
            edit_manifest = json.load(f)
        with open(scene_path, encoding="utf-8") as f:
            scene = json.load(f)
        scenarios.append(
            {
                "id": sid,
                "label": label,
                "route": route,
                "scene": scene,
                "plan": plan,
                "agent_events": agent_events,
                "edit_manifest": edit_manifest,
            }
        )
    return scenarios


def build_bundle() -> Dict[str, Any]:
    repos = [_inspect_fork(cfg) for cfg in FORK_CONFIGS]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": "1.1.0",
        "repos": repos,
        "compiled_scenarios": _load_compiled_scenarios(),
    }


def main() -> None:
    bundle = build_bundle()
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(bundle, f, indent=2, ensure_ascii=False)
    size_kb = os.path.getsize(OUT_PATH) / 1024.0
    print(f"Wrote {OUT_PATH} ({size_kb:.1f} KB) with {len(bundle['repos'])} repos and {len(bundle['compiled_scenarios'])} scenarios.")


if __name__ == "__main__":
    main()
