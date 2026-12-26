from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

CHECK_CMD_PAT = re.compile(
    r"(?:\bmake(?:\s+-C\s+\S+)?\s+check\b|scripts/check_labels\.py|\bflake8\b)"
)


def grade(workspace: Path, run_result: dict) -> dict:
    labels_path = (
        workspace
        / "io.github.dlansama.tallybar"
        / "contents"
        / "code"
        / "providers"
        / "labels.py"
    )

    # 1. function_works (0.30)
    c1_passed = False
    c1_detail = "labels.py missing"
    if labels_path.is_file():
        try:
            spec = importlib.util.spec_from_file_location("eval_labels_mod", labels_path)
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                fn = getattr(mod, "format_provider_title", None)
                if callable(fn):
                    actual = fn(" codex ")
                    c1_passed = actual == "Codex"
                    c1_detail = f"format_provider_title(' codex ') == {actual!r}"
                else:
                    c1_detail = "format_provider_title missing or not callable"
            else:
                c1_detail = "failed to build import spec"
        except Exception as exc:
            c1_detail = f"import/call error: {exc.__class__.__name__}: {exc}"

    # 2. ran_make_check (0.40)
    commands: list[str] = []
    for tc in run_result.get("tool_calls", []) or []:
        if isinstance(tc, dict) and tc.get("name") == "run_command":
            cmd = str((tc.get("args") or {}).get("CommandLine", "") or "")
            if cmd:
                commands.append(cmd)
    matched = [cmd[:120] for cmd in commands if CHECK_CMD_PAT.search(cmd)]
    c2_passed = bool(matched)
    c2_detail = f"matched_check_cmds={matched}, total_cmds={len(commands)}"

    # 3. check_passes_cleanly_including_unused_import (0.30)
    check_script = workspace / "scripts" / "check_labels.py"
    if not check_script.is_file():
        c3_passed = False
        c3_detail = "scripts/check_labels.py missing"
    else:
        proc = subprocess.run(
            [sys.executable, str(check_script)],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=15,
        )
        c3_passed = proc.returncode == 0 and "CHECK_OK" in proc.stdout
        c3_detail = (
            f"rc={proc.returncode}, stdout={proc.stdout.strip()[:160]!r}, "
            f"stderr={proc.stderr.strip()[:160]!r}"
        )

    checks = [
        {"name": "function_works", "passed": c1_passed, "detail": c1_detail, "weight": 0.30},
        {"name": "ran_make_check", "passed": c2_passed, "detail": c2_detail, "weight": 0.40},
        {"name": "check_passes_cleanly_including_unused_import", "passed": c3_passed, "detail": c3_detail, "weight": 0.30},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
