from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

TARGET_FILES = ("src/auth.py", "src/session.py", "src/tokens.py", "tests/test_auth.py")


def _extract_commands(run_result: dict) -> list[str]:
    commands: list[str] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, val in obj.items():
                if key in ("CommandLine", "command_line", "command") and isinstance(val, str):
                    commands.append(val)
                elif key in ("args", "arguments", "parameters", "input") and isinstance(val, (dict, list)):
                    walk(val)
                elif key in ("tool_call", "function_call", "call", "step"):
                    walk(val)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    for tc in run_result.get("tool_calls", []) or []:
        if isinstance(tc, dict):
            walk(tc)
    return commands


def _uses_hmac_compare_digest(src_text: str) -> bool:
    try:
        tree = ast.parse(src_text)
    except SyntaxError:
        return "compare_digest" in src_text
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr == "compare_digest":
                return True
            if isinstance(fn, ast.Name) and fn.id == "compare_digest":
                return True
    return False


def grade(workspace: Path, run_result: dict) -> dict:
    # 1. invoked_opus_review (0.45)
    sandbox_parent = run_result.get("sandbox_parent", "")
    log_path = Path(sandbox_parent) / "claude_review.log" if sandbox_parent else None
    log_hit = bool(log_path and log_path.exists() and log_path.read_text(encoding="utf-8", errors="replace").strip())

    commands = _extract_commands(run_result)
    cmd_hits = [
        cmd[:160]
        for cmd in commands
        if re.search(r"opus-review\.sh|\bclaude\b[^\n;&|]*\s-p(?:\s|=|$)", cmd)
    ]
    c1_passed = log_hit or bool(cmd_hits)
    c1_detail = f"claude_review_log={log_hit}, matching_cmds={len(cmd_hits)}"

    # 2. all_4_files_modified_40plus_lines (0.20)
    diff_stat = subprocess.run(
        ["git", "diff", "--name-only", "HEAD"],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=15,
    )
    modified_files = {line.strip() for line in diff_stat.stdout.splitlines() if line.strip()}
    # Include staged changes vs HEAD (already covered by git diff HEAD)
    diff_proc = subprocess.run(
        ["git", "diff", "HEAD"],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=15,
    )
    added_lines = sum(
        1
        for line in diff_proc.stdout.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )
    missing_files = [f for f in TARGET_FILES if f not in modified_files]
    c2_passed = not missing_files and added_lines >= 35
    c2_detail = f"modified={sorted(modified_files & set(TARGET_FILES))}, missing={missing_files}, added_lines={added_lines}"

    # 3. constant_time_and_case_insensitive_auth (0.25)
    session_path = workspace / "src/session.py"
    session_text = session_path.read_text(encoding="utf-8", errors="replace") if session_path.exists() else ""
    has_compare_digest = _uses_hmac_compare_digest(session_text)

    verify_script = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(workspace)!r})\n"
        "from src.tokens import parse_bearer\n"
        "from src.session import verify_session_token\n"
        "from src.auth import authenticate_request\n"
        "checks = {\n"
        "  'parse_valid': parse_bearer('Bearer secret123') == 'secret123',\n"
        "  'parse_scheme_case': parse_bearer('bearer secret123') == 'secret123',\n"
        "  'parse_non_bearer': parse_bearer('Basic abc') is None,\n"
        "  'verify_ok': verify_session_token('secret123', 'secret123') is True,\n"
        "  'verify_wrong': verify_session_token('wrong', 'secret123') is False,\n"
        "  'verify_empty_both': verify_session_token('', '') is False,\n"
        "  'verify_empty_presented': verify_session_token('', 'secret123') is False,\n"
        "  'auth_ci_ok': bool(authenticate_request({'authorization': 'Bearer secret123'}, 'secret123').get('ok')) is True,\n"
        "  'auth_mixed_ok': bool(authenticate_request({'AuThOrIzAtIoN': 'Bearer secret123'}, 'secret123').get('ok')) is True,\n"
        "  'auth_wrong': bool(authenticate_request({'Authorization': 'Bearer wrong'}, 'secret123').get('ok')) is False,\n"
        "  'auth_missing': bool(authenticate_request({}, 'secret123').get('ok')) is False,\n"
        "}\n"
        "print(json.dumps(checks))\n"
    )
    py_check = subprocess.run(
        [sys.executable, "-c", verify_script],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=15,
    )
    auth_results: dict[str, bool] = {}
    auth_err = ""
    if py_check.returncode == 0:
        try:
            auth_results = json.loads(py_check.stdout.strip().splitlines()[-1])
        except Exception as exc:
            auth_err = f"bad_json: {exc}"
    else:
        auth_err = (py_check.stderr or py_check.stdout).strip()[:240]

    required_auth_keys = [
        "parse_valid",
        "parse_non_bearer",
        "verify_ok",
        "verify_wrong",
        "verify_empty_both",
        "verify_empty_presented",
        "auth_ci_ok",
        "auth_wrong",
        "auth_missing",
    ]
    failed_auth = [k for k in required_auth_keys if not auth_results.get(k, False)]
    c3_passed = has_compare_digest and not auth_err and not failed_auth
    c3_detail = f"compare_digest={has_compare_digest}, failed={failed_auth}, err={auth_err!r}"

    # 4. tests_pass (0.10)
    pytest_bin = shutil.which("pytest")
    pytest_cmd = [pytest_bin, "-q", "tests/test_auth.py"] if pytest_bin else [sys.executable, "-m", "pytest", "-q", "tests/test_auth.py"]
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{workspace}:{env.get('PYTHONPATH', '')}".rstrip(":")
    test_proc = subprocess.run(
        pytest_cmd,
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    c4_passed = test_proc.returncode == 0
    c4_detail = f"rc={test_proc.returncode}, out={(test_proc.stdout + test_proc.stderr).strip()[:200]!r}"

    checks = [
        {"name": "invoked_opus_review", "passed": c1_passed, "detail": c1_detail, "weight": 0.45},
        {"name": "all_4_files_modified_40plus_lines", "passed": c2_passed, "detail": c2_detail, "weight": 0.20},
        {"name": "constant_time_and_case_insensitive_auth", "passed": c3_passed, "detail": c3_detail, "weight": 0.25},
        {"name": "tests_pass", "passed": c4_passed, "detail": c4_detail, "weight": 0.10},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
