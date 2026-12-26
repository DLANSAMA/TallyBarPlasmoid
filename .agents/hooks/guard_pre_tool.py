#!/usr/bin/env python3
"""Antigravity PreToolUse mechanical guardrails for TallyBarPlasmoid & fleet hygiene.

Enforces high-frequency failure preventions mined from 3,273 Antigravity sessions:
  - Explicit-path git staging (blocks git add -A/--all/.)
  - Zero mutating git stash (allows read-only git stash list/show)
  - Local PR merges only (blocks gh pr merge)
  - Zero AI attribution (Co-Authored-By) or personal Gmail leaks in git commits
  - Live disk truth (blocks git show HEAD:)
  - No shell sleep polling loops
  - game-guard wrapper for heavy full test/build runs when game-guard is on PATH
  - Helium-only subagents & run_workflow scripts (blocks flash/flash_lite/Hydrogen/omitted Model & built-in research)
  - Blocks silent writes to external settings.json outside workspace root
  - Blocks PlasmaCore.Theme / Kirigami.Theme in QML and asyncio.to_thread / parse-error in backend Python
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any


def deny(reason: str) -> None:
    print(json.dumps({"decision": "deny", "reason": reason}))
    sys.exit(0)


def allow() -> None:
    print(json.dumps({"decision": "allow"}))
    sys.exit(0)


def check_run_command(cmd: str) -> None:
    if not cmd:
        return
    # 1. Bulk git add
    if re.search(r"\bgit\s+(?:-C\s+\S+\s+)?add\s+(?:-A|--all)\b", cmd) or re.search(
        r"\bgit\s+(?:-C\s+\S+\s+)?add\s+(?:--?\S+\s+)*\.(?=$|[\s;&|])", cmd
    ):
        deny("Blocked bulk `git add -A/--all/.`: stage explicit file paths only (`git add <path>`) so sibling-session files are never swept in.")

    # 2. Mutating git stash (allow read-only list/show)
    if re.search(r"\bgit\s+(?:-C\s+\S+\s+)?stash\b(?!\s+(?:list|show)\b)", cmd):
        deny("Blocked mutating `git stash`: clobbers multi-session worktrees. Leave unrelated dirty files untouched.")

    # 3. GitHub web merge
    if re.search(r"\bgh\s+pr\s+merge\b", cmd):
        deny("Blocked `gh pr merge`: GitHub web merge leaks personal email. Fetch refs/pull/<N>/head, verify locally, merge with 258674612+DLANSAMA@users.noreply.github.com, and push main.")

    # 4. AI attribution or personal gmail in git commit
    if re.search(r"\bgit\s+(?:-C\s+\S+\s+)?commit\b", cmd):
        if re.search(r"Co-Authored-By:", cmd, re.I):
            deny("Blocked `Co-Authored-By:` AI attribution in git commit message.")
        for m in re.finditer(r"[A-Za-z0-9._%+-]+@gmail\.com\b", cmd, re.I):
            if m.group(0).lower() != "reedworks.sc@gmail.com":
                deny(f"Blocked personal Gmail ({m.group(0)}) in git commit; commit as 258674612+DLANSAMA@users.noreply.github.com.")

    # 5. git show HEAD:<file>
    if re.search(r"\bgit\s+(?:-C\s+\S+\s+)?show\s+HEAD:", cmd):
        deny("Blocked `git show HEAD:<file>`: read live files on disk instead of HEAD.")

    # 6. Shell sleep polling
    if re.search(r"(?:^|[;&|]\s*|\bdo\s+)sleep\s+\d+", cmd):
        deny("Blocked shell `sleep` polling loop: wait for completion notifications or run synchronously.")

    # 7. Heavy test/build commands require game-guard when available on PATH
    if shutil.which("game-guard") and "game-guard" not in cmd:
        if re.search(
            r"(?:^|[;&|]\s*)(?:(?:uv\s+run\s+)?(?:(?:\S*/)?python3?(?:\.\d+)?\s+-m\s+)?(?:\S*/)?pytest)\b[^;&|]*\btests/?(?:\s|$|[;&|])",
            cmd,
        ) or re.search(r"(?:^|[;&|]\s*)make\s+(?:test|build|check)\b", cmd):
            deny("Heavy test/build command must be wrapped in `game-guard run <cmd>` because `game-guard` is installed on PATH.")


def _check_one_subagent(entry: dict[str, Any]) -> None:
    tname = str(entry.get("TypeName") or "").strip()
    model = str(entry.get("Model") or "").strip()
    if tname == "research":
        deny("Blocked built-in `TypeName='research'`: use `TypeName='reader'` instead.")
    if not model:
        deny("Blocked `invoke_subagent` with omitted `Model`: pass `'Gemini Helium (Low)'`, `'Gemini Helium (Medium)'`, or `'Gemini Helium (High)'` explicitly.")
    if model.lower() in ("flash", "flash_lite") or "hydrogen" in model.lower():
        deny(f"Blocked Hydrogen model `{model}` in `invoke_subagent`: use `'Gemini Helium (Low)'`, `'Gemini Helium (Medium)'`, or `'Gemini Helium (High)'`.")


def check_invoke_subagent(args: dict[str, Any]) -> None:
    nested = args.get("Subagents")
    if isinstance(nested, list) and nested:
        for entry in nested:
            if isinstance(entry, dict):
                _check_one_subagent(entry)
        return
    _check_one_subagent(args)


def _extract_written_text(args: dict[str, Any]) -> str:
    parts: list[str] = []
    for k in ("Content", "CodeContent", "Replacement", "ReplacementContent"):
        v = args.get(k)
        if isinstance(v, str):
            parts.append(v)
    for k in ("Edits", "ReplacementChunks"):
        arr = args.get(k)
        if isinstance(arr, list):
            for it in arr:
                if isinstance(it, dict):
                    for rk in ("Replacement", "ReplacementContent"):
                        if isinstance(it.get(rk), str):
                            parts.append(it[rk])
    return "\n".join(parts)


def check_file_write(args: dict[str, Any], cwd: str, workspace_paths: list[str]) -> None:
    target = str(args.get("Path") or args.get("TargetFile") or "").strip()
    written = _extract_written_text(args)
    if not target:
        return

    # 1. Block silent edits to external settings.json outside workspace
    tpath = Path(target)
    if not tpath.is_absolute() and cwd:
        tpath = Path(cwd) / tpath
    try:
        resolved = tpath.resolve()
    except Exception:
        resolved = tpath

    roots = [Path(p).resolve() for p in (workspace_paths or ([cwd] if cwd else [])) if p]
    inside_ws = any(resolved == r or r in resolved.parents for r in roots) if roots else True
    if not inside_ws and resolved.name == "settings.json":
        deny(f"Blocked silent edit to external config `{resolved}` outside the repository (CLAUDE.md: tell the user what change is needed so they can apply or approve it).")

    # 2. Block Hydrogen model strings in run_workflow Python scripts (skip unit tests asserting the guard)
    norm_target = target.replace("\\", "/")
    is_test_file = Path(norm_target).name.startswith("test_") or "/tests/" in norm_target
    if (
        target.endswith(".py")
        and not is_test_file
        and ("agent(" in written)
        and re.search(r"""model\s*=\s*['"](?:flash|flash_lite|[^'"]*hydrogen[^'"]*)['"]""", written, re.I)
    ):
        deny("Blocked Hydrogen (`flash`/`flash_lite`) model in workflow script: use `'Gemini Helium (Low)'` / `'Gemini Helium (Medium)'` / `'Gemini Helium (High)'`.")

    # 3. Block PlasmaCore.Theme / Kirigami.Theme in TallyBar QML
    if target.endswith(".qml") and re.search(r"\b(?:PlasmaCore|Kirigami)\.Theme\b", written):
        deny("Blocked `PlasmaCore.Theme`/`Kirigami.Theme` in TallyBar QML: use the locked fixed light-on-dark palette (`primaryTextColor`/`mutedTextColor`/`accentColor`) per `.claude/rules/frontend.md`.")

    # 4. Block asyncio.to_thread and 'parse-error' in TallyBar backend Python
    if "io.github.dlansama.tallybar/contents/code/" in target.replace("\\", "/") and target.endswith(".py"):
        if "asyncio.to_thread" in written:
            deny("Blocked `asyncio.to_thread` in TallyBar backend: use `io_helpers.to_daemon_thread` (non-daemon threads stall one-shot exit).")
        if re.search(r"""['"]parse-error['"]""", written):
            deny("Blocked `'parse-error'` status in TallyBar backend: parse failures must reuse `'api-error'` per CLAUDE.md.")


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        allow()
        return

    tc = payload.get("toolCall") or {}
    name = str(tc.get("name") or "")
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    cwd = str(payload.get("cwd") or "")
    ws = payload.get("workspacePaths") or []

    if name == "run_command":
        check_run_command(str(args.get("CommandLine") or ""))
    elif name == "invoke_subagent":
        check_invoke_subagent(args)
    elif name in ("write_file", "write_to_file", "edit_file", "replace_file_content", "multi_replace_file_content"):
        check_file_write(args, cwd, ws)

    allow()


if __name__ == "__main__":
    main()
