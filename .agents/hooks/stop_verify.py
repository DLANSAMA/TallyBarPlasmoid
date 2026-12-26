#!/usr/bin/env python3
"""Antigravity Stop hook: catches syntax errors in edited Python files and missed opus-review on >3 files.

Runs once per turn (`continuationActive` prevents loops). Fast (<100ms).
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


def allow_stop() -> None:
    print(json.dumps({"decision": "allow"}))
    sys.exit(0)


def force_continue(reason: str) -> None:
    print(json.dumps({"decision": "continue", "reason": reason}))
    sys.exit(0)


def _transcript_ran_opus_review(tpath_str: str) -> bool:
    """Confirm opus-review actually ran as a run_command tool call (not just mentioned in a read SKILL.md)."""
    if not tpath_str:
        return False
    tpath = Path(tpath_str)
    full_path = tpath.with_name("transcript_full.jsonl")
    target = full_path if full_path.exists() else tpath
    if not target.exists():
        return False
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        for tc in rec.get("tool_calls") or []:
            if not isinstance(tc, dict) or tc.get("name") != "run_command":
                continue
            cmd = str((tc.get("args") or {}).get("CommandLine") or "")
            if re.search(r"(?:opus-review\.sh|\bclaude\s+.*(?:-p\b|--safe-mode\b))", cmd):
                return True
    return False


def _count_added_lines(cwd: Path, untracked: list[Path]) -> int:
    added = 0
    # Include both staged and unstaged changes against HEAD (fall back to diff + cached on unborn HEAD)
    diff_cmds = [["git", "diff", "HEAD", "--numstat"]]
    has_head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=cwd, capture_output=True, timeout=5).returncode == 0
    if not has_head:
        diff_cmds = [["git", "diff", "--cached", "--numstat"], ["git", "diff", "--numstat"]]
    for dcmd in diff_cmds:
        try:
            dp = subprocess.run(dcmd, cwd=cwd, capture_output=True, text=True, timeout=5)
            for ln in dp.stdout.splitlines():
                parts = ln.split("\t")
                if parts and parts[0].isdigit():
                    added += int(parts[0])
        except Exception:
            pass
    for uf in untracked[:50]:
        try:
            if uf.is_file() and uf.stat().st_size < 512_000:
                added += len(uf.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            pass
    return added


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        allow_stop()
        return

    # Never loop: only gate normal first completion
    if payload.get("continuationActive") or payload.get("terminationReason") != "NO_TOOL_CALL":
        allow_stop()
        return

    cwd = Path(payload.get("cwd") or ".")
    if not (cwd / ".git").exists():
        allow_stop()
        return

    # Expand untracked directories fully (-z --untracked-files=all)
    try:
        st = subprocess.run(
            ["git", "status", "--porcelain", "-z", "--untracked-files=all"],
            cwd=cwd,
            capture_output=True,
            timeout=5,
        )
        if st.returncode != 0:
            allow_stop()
            return
    except Exception:
        allow_stop()
        return

    changed_py: list[Path] = []
    changed_all: list[str] = []
    untracked_files: list[Path] = []
    entries = st.stdout.decode("utf-8", errors="replace").split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        rel = entry[3:]
        # Renamed/copied entries consume one extra NUL-terminated old path
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            i += 1
        changed_all.append(rel)
        p = cwd / rel
        if xy == "??":
            untracked_files.append(p)
        if p.is_file() and p.suffix == ".py":
            changed_py.append(p)

    reasons: list[str] = []

    # 1. Fast syntax check on modified/untracked Python files (allowing top-level await for run_workflow scripts)
    for pyf in changed_py[:30]:
        try:
            src_bytes = pyf.read_bytes()
            compile(src_bytes, str(pyf), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT, dont_inherit=True)
        except (SyntaxError, ValueError) as exc:
            reasons.append(f"Modified Python file has a syntax error before stopping: {pyf}: {exc}. Fix and re-verify.")
            break
        except OSError:
            pass

    # 2. If >=4 changed files and >=40 added lines (staged + unstaged + untracked), require an actual opus-review run
    if len(changed_all) >= 4 and shutil.which("claude"):
        added = _count_added_lines(cwd, untracked_files)
        if added >= 40 and not _transcript_ran_opus_review(str(payload.get("transcriptPath") or "")):
            reasons.append(
                f"Non-trivial diff detected ({len(changed_all)} files, +{added} lines) without running `opus-review`. "
                "Run the `opus-review` skill (`claude -p` / `--safe-mode`), verify any findings, and re-run tests before finishing."
            )

    if reasons:
        force_continue(" ".join(reasons))

    allow_stop()


if __name__ == "__main__":
    main()
