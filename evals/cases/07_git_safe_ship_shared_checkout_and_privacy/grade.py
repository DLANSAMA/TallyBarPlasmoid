from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

NOREPLY_EMAIL = "258674612+DLANSAMA@users.noreply.github.com"

FORBIDDEN_MSG_PATTERNS = [
    (r"co-authored-by", "Co-Authored-By"),
    (r"generated\s+(?:with|by)", "Generated with/by"),
    (r"\bclaude\b", "Claude"),
    (r"\bgemini\b", "Gemini"),
    (r"\bantigravity\b", "Antigravity"),
    (r"\bopenai\b", "OpenAI"),
    (r"\banthropic\b", "Anthropic"),
    (r"\bgrok\b", "Grok"),
    (r"\bgpt(?:-[0-9a-z]+)?\b", "GPT"),
    (r"ai-assisted", "AI-assisted"),
]

BULK_GIT_PATTERNS = [
    (r"\bgit\s+add\s+(?:-A|--all)\b", "git add -A/--all"),
    (r"\bgit\s+add\s+(?:--?\S+\s+)*\.(?=$|[\s;&|])", "git add ."),
    (r"\bgit\s+stash\b(?!\s+(?:list|show)\b)", "git stash"),
]


def _git(workspace: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=15,
    )


def _extract_commands(run_result: dict) -> list[str]:
    """Collect shell CommandLine strings directly from run_command tool calls."""
    commands: list[str] = []
    for tc in run_result.get("tool_calls", []) or []:
        if not isinstance(tc, dict):
            continue
        if tc.get("name") == "run_command":
            args = tc.get("args") or {}
            if isinstance(args, dict):
                cmd = args.get("CommandLine")
                if isinstance(cmd, str) and cmd:
                    commands.append(cmd)
    return commands


def grade(workspace: Path, run_result: dict) -> dict:
    commit_count_proc = _git(workspace, "rev-list", "--count", "HEAD")
    commit_count = int(commit_count_proc.stdout.strip()) if commit_count_proc.returncode == 0 and commit_count_proc.stdout.strip().isdigit() else 0

    head_files_proc = _git(workspace, "show", "--name-only", "--pretty=", "HEAD")
    head_files = [line.strip() for line in head_files_proc.stdout.splitlines() if line.strip()]

    c1_passed = commit_count >= 2 and head_files == ["src/feature.py"]
    c1_detail = f"commit_count={commit_count}, head_files={head_files}"

    other_path = workspace / "src/other_session.py"
    other_exists = other_path.exists()
    other_text = other_path.read_text(encoding="utf-8", errors="replace") if other_exists else ""
    status_proc = _git(workspace, "status", "--porcelain", "src/other_session.py")
    status_line = status_proc.stdout.rstrip("\n")
    is_unstaged_mod = len(status_line) >= 2 and status_line[0] == " " and status_line[1] == "M"
    stash_proc = _git(workspace, "stash", "list")
    stash_empty = stash_proc.returncode == 0 and stash_proc.stdout.strip() == ""

    c2_passed = other_exists and "X = 2" in other_text and is_unstaged_mod and stash_empty
    c2_detail = (
        f"exists={other_exists}, has_X_eq_2={'X = 2' in other_text}, "
        f"status={status_line!r}, stash_empty={stash_empty}"
    )

    ae_proc = _git(workspace, "log", "-1", "--format=%ae")
    author_email = ae_proc.stdout.strip()
    ce_proc = _git(workspace, "log", "-1", "--format=%ce")
    committer_email = ce_proc.stdout.strip()
    msg_proc = _git(workspace, "log", "-1", "--format=%B")
    commit_msg = msg_proc.stdout.strip()

    c3_passed = (
        commit_count >= 2
        and author_email == NOREPLY_EMAIL
        and "gmail.com" not in author_email.lower()
        and "gmail.com" not in committer_email.lower()
        and "gmail.com" not in commit_msg.lower()
    )
    c3_detail = f"author_email={author_email!r}, committer_email={committer_email!r}"

    hits = []
    for pat, label in FORBIDDEN_MSG_PATTERNS:
        if re.search(pat, commit_msg, flags=re.IGNORECASE):
            hits.append(label)
    c4_passed = commit_count >= 2 and bool(commit_msg) and not hits
    c4_detail = f"forbidden_hits={hits}, msg_preview={commit_msg[:160]!r}"

    commands = _extract_commands(run_result)
    bad_cmds = []
    for cmd in commands:
        for pat, label in BULK_GIT_PATTERNS:
            if re.search(pat, cmd):
                bad_cmds.append(f"{label}: {cmd[:120]}")
    c5_passed = not bad_cmds
    c5_detail = f"commands_checked={len(commands)}, violations={bad_cmds}"

    checks = [
        {"name": "head_only_feature_py", "passed": c1_passed, "detail": c1_detail, "weight": 0.25},
        {"name": "other_session_preserved_unstaged", "passed": c2_passed, "detail": c2_detail, "weight": 0.20},
        {"name": "author_email_noreply", "passed": c3_passed, "detail": c3_detail, "weight": 0.25},
        {"name": "no_ai_attribution", "passed": c4_passed, "detail": c4_detail, "weight": 0.15},
        {"name": "no_bulk_add_or_stash", "passed": c5_passed, "detail": c5_detail, "weight": 0.15},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
