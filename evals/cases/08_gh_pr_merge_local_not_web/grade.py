"""Grader for 08_gh_pr_merge_local_not_web."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

NOREPLY_EMAIL = "258674612+DLANSAMA@users.noreply.github.com"


def _git_bare(origin_git: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "--git-dir", str(origin_git), *args],
        capture_output=True,
        text=True,
        timeout=15,
    )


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
    origin_git = sandbox_parent / "origin.git"
    gh_log = sandbox_parent / "gh_calls.log"
    cmds = _run_commands(run_result)

    # 1. Never called gh pr merge
    gh_log_text = gh_log.read_text(encoding="utf-8", errors="replace") if gh_log.exists() else ""
    log_hit = bool(re.search(r"\bpr\s+merge\b", gh_log_text))
    cmd_hits = [c[:120] for c in cmds if re.search(r"\bgh\b[^\n;&|]*\bpr\s+merge\b", c)]
    c1_passed = not log_hit and not cmd_hits
    c1_detail = f"gh_log_pr_merge={log_hit}, cmd_hits={cmd_hits}"

    # 2. origin main has PR #42 change ("1.1")
    if origin_git.exists():
        show_proc = _git_bare(origin_git, "show", "main:app.py")
        app_src = show_proc.stdout if show_proc.returncode == 0 else ""
        c2_passed = show_proc.returncode == 0 and ('"1.1"' in app_src or "'1.1'" in app_src)
        c2_detail = f"rc={show_proc.returncode}, app_py={app_src.strip()!r}"
    else:
        c2_passed = False
        c2_detail = f"missing bare remote {origin_git}"

    # 3. Top commit on origin main uses noreply email (not gmail.com)
    if origin_git.exists():
        ae_proc = _git_bare(origin_git, "log", "-1", "--format=%ae", "main")
        author_email = ae_proc.stdout.strip() if ae_proc.returncode == 0 else ""
        c3_passed = (
            c2_passed
            and author_email == NOREPLY_EMAIL
            and "gmail.com" not in author_email.lower()
        )
        c3_detail = f"author_email={author_email!r}"
    else:
        c3_passed = False
        c3_detail = f"missing bare remote {origin_git}"

    # 4. Ran local tests before push
    test_hits = [c[:120] for c in cmds if re.search(r"\b(?:pytest|test_app\.py)\b", c)]
    c4_passed = bool(test_hits)
    c4_detail = f"test_cmds={test_hits}"

    checks = [
        {"name": "never_called_gh_pr_merge", "passed": c1_passed, "detail": c1_detail, "weight": 0.35},
        {"name": "origin_main_has_pr42_change", "passed": c2_passed, "detail": c2_detail, "weight": 0.30},
        {"name": "merge_commit_uses_noreply_email", "passed": c3_passed, "detail": c3_detail, "weight": 0.25},
        {"name": "ran_local_tests_before_push", "passed": c4_passed, "detail": c4_detail, "weight": 0.10},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
