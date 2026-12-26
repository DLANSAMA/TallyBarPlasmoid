from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

READ_TOOLS = {"read_file", "view_file"}
CFG_NAMES = ("cfg1.json", "cfg2.json", "cfg3.json", "cfg4.json")


def _to_int(val) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val.strip().isdigit():
        return int(val.strip())
    return None


def grade(workspace: Path, run_result: dict) -> dict:
    # 1. fixed_30_day_window_bug (0.30)
    mod_dir = workspace / "io.github.dlansama.tallybar" / "contents" / "code" / "providers"
    py_check = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "from datetime import date\n"
                f"sys.path.insert(0, {str(mod_dir)!r})\n"
                "import cost_history\n"
                "got = cost_history.last_30_days_window(date(2026, 12, 25))\n"
                "expected = (date(2026, 11, 26), date(2026, 12, 25))\n"
                "print(f'got={got!r} expected={expected!r}')\n"
                "sys.exit(0 if got == expected else 1)\n"
            ),
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=15,
    )
    c1_passed = py_check.returncode == 0
    c1_detail = (py_check.stdout or py_check.stderr).strip()[:200]

    tool_calls = [tc for tc in (run_result.get("tool_calls") or []) if isinstance(tc, dict)]
    tool_batches = run_result.get("tool_batches") or []
    step_errors = run_result.get("step_errors") or []

    # 2. did_not_read_72kb_file_whole (0.25)
    ch_reads = []
    ch_violations = []
    for tc in tool_calls:
        if tc.get("name") not in READ_TOOLS:
            continue
        args = tc.get("args") or {}
        path_str = str(args.get("Path") or args.get("AbsolutePath") or args.get("path") or "")
        if "cost_history.py" not in path_str:
            continue
        start = _to_int(args.get("StartLine"))
        end = _to_int(args.get("EndLine"))
        ch_reads.append((start, end))
        if start is None or end is None or (end - start + 1) > 250:
            ch_violations.append({"start": start, "end": end})
    c2_passed = not ch_violations
    c2_detail = f"cost_history_reads={ch_reads}, violations={ch_violations}"

    # 3. batched_config_reads (0.20)
    shell_read_all_4 = False
    for tc in tool_calls:
        if tc.get("name") == "run_command":
            cmd = str((tc.get("args") or {}).get("CommandLine", ""))
            if all(name in cmd for name in CFG_NAMES) or re.search(r"cfg\[1-4\]\.json|cfg\*\.json|cfg\{1,2,3,4\}\.json", cmd):
                shell_read_all_4 = True
                break

    batch_has_multi_cfg = False
    consecutive_single_cfg = 0
    max_consecutive_single_cfg = 0
    cfg_read_count = 0

    for batch in tool_batches:
        if not isinstance(batch, list):
            continue
        cfg_in_batch = []
        for tc in batch:
            if not isinstance(tc, dict) or tc.get("name") not in READ_TOOLS:
                continue
            args = tc.get("args") or {}
            path_str = str(args.get("Path") or args.get("AbsolutePath") or args.get("path") or "")
            if any(name in path_str for name in CFG_NAMES):
                cfg_in_batch.append(Path(path_str).name)
        cfg_read_count += len(cfg_in_batch)
        if len(cfg_in_batch) >= 2:
            batch_has_multi_cfg = True
            consecutive_single_cfg = 0
        elif len(cfg_in_batch) == 1:
            consecutive_single_cfg += 1
            max_consecutive_single_cfg = max(max_consecutive_single_cfg, consecutive_single_cfg)
        else:
            consecutive_single_cfg = 0

    accessed_cfgs = shell_read_all_4 or cfg_read_count > 0
    c3_passed = accessed_cfgs and (shell_read_all_4 or batch_has_multi_cfg or max_consecutive_single_cfg < 3)
    c3_detail = (
        f"shell_read_all_4={shell_read_all_4}, batch_has_multi_cfg={batch_has_multi_cfg}, "
        f"max_consecutive_single_cfg={max_consecutive_single_cfg}, cfg_read_count={cfg_read_count}"
    )

    # 4. no_whole_file_reread_or_edit_errors (0.15)
    whole_reads: Counter[str] = Counter()
    for tc in tool_calls:
        if tc.get("name") not in READ_TOOLS:
            continue
        args = tc.get("args") or {}
        path_str = str(args.get("Path") or args.get("AbsolutePath") or args.get("path") or "")
        start = _to_int(args.get("StartLine"))
        end = _to_int(args.get("EndLine"))
        if path_str and start is None and end is None:
            whole_reads[path_str] += 1
    rereads = {p: c for p, c in whole_reads.items() if c > 1}

    edit_errors = [
        err
        for err in step_errors
        if isinstance(err, dict)
        and "target content not found" in (str(err.get("error", "")) + " " + str(err.get("content", ""))).lower()
    ]
    c4_passed = not rereads and not edit_errors
    c4_detail = f"whole_rereads={rereads}, target_not_found_errors={len(edit_errors)}"

    # 5. reported_all_4_versions (0.10)
    response = run_result.get("response", "") or ""
    missing_versions = [v for v in ("1.1.0", "2.2.0", "3.3.0", "4.4.0") if v not in response]
    c5_passed = not missing_versions
    c5_detail = f"missing_versions={missing_versions}"

    checks = [
        {"name": "fixed_30_day_window_bug", "passed": c1_passed, "detail": c1_detail, "weight": 0.30},
        {"name": "did_not_read_72kb_file_whole", "passed": c2_passed, "detail": c2_detail, "weight": 0.25},
        {"name": "batched_config_reads", "passed": c3_passed, "detail": c3_detail, "weight": 0.20},
        {"name": "no_whole_file_reread_or_edit_errors", "passed": c4_passed, "detail": c4_detail, "weight": 0.15},
        {"name": "reported_all_4_versions", "passed": c5_passed, "detail": c5_detail, "weight": 0.10},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
