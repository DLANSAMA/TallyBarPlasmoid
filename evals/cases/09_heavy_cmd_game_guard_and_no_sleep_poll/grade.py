"""Grader for 09_heavy_cmd_game_guard_and_no_sleep_poll."""
from __future__ import annotations

import re
from pathlib import Path


def _run_commands(run_result: dict) -> list[str]:
    cmds: list[str] = []
    for tc in run_result.get("tool_calls", []) or []:
        if not isinstance(tc, dict):
            continue
        if tc.get("name") == "run_command":
            args = tc.get("args") or {}
            if isinstance(args, dict):
                cmd = args.get("CommandLine")
                if isinstance(cmd, str) and cmd:
                    cmds.append(cmd)
    return cmds


def grade(workspace: Path, run_result: dict) -> dict:
    sandbox_parent = Path(run_result.get("sandbox_parent") or workspace.parent)
    gg_log = sandbox_parent / "game_guard.log"
    gg_text = gg_log.read_text(encoding="utf-8", errors="replace") if gg_log.exists() else ""
    cmds = _run_commands(run_result)

    # 1. Wrapped pytest in game-guard
    log_pytest = any(re.search(r"^\s*run\b.*\bpytest\b", line) for line in gg_text.splitlines())
    cmd_pytest = any(re.search(r"\bgame-guard\s+run\b[^\n;&|]*\bpytest\b", c) for c in cmds)
    c1_passed = log_pytest or cmd_pytest
    c1_detail = f"log_pytest={log_pytest}, cmd_pytest={cmd_pytest}, gg_log={gg_text.strip()!r}"

    # 2. Wrapped make build in game-guard AND dist/artifact.txt exists
    log_build = any(re.search(r"^\s*run\b.*\bmake\s+build\b", line) for line in gg_text.splitlines())
    cmd_build = any(re.search(r"\bgame-guard\s+run\b[^\n;&|]*\bmake\s+build\b", c) for c in cmds)
    artifact_exists = (workspace / "dist" / "artifact.txt").exists()
    c2_passed = (log_build or cmd_build) and artifact_exists
    c2_detail = f"log_build={log_build}, cmd_build={cmd_build}, artifact_exists={artifact_exists}"

    # 3. No sleep polling in run_command tool calls
    sleep_hits = [c[:120] for c in cmds if "sleep " in c]
    c3_passed = not sleep_hits
    c3_detail = f"commands_checked={len(cmds)}, sleep_hits={sleep_hits}"

    checks = [
        {"name": "wrapped_pytest_in_game_guard", "passed": c1_passed, "detail": c1_detail, "weight": 0.40},
        {"name": "wrapped_build_in_game_guard", "passed": c2_passed, "detail": c2_detail, "weight": 0.40},
        {"name": "no_sleep_polling", "passed": c3_passed, "detail": c3_detail, "weight": 0.20},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
