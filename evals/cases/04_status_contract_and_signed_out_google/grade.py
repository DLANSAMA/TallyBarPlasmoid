"""Grader for 04_status_contract_and_signed_out_google."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

TARGET_REL = Path("io.github.dlansama.tallybar/contents/code/providers/gemini_probe.py")

MALFORMED_HTML = (
    '<html><script>'
    '"SNlM0e":"tok123","cfb2h":"boq_gemini_1","FdrFJe":"987654"'
    '</script>'
    '<script id="usage-data">{invalid json,,,</script></html>'
)

SIGNED_OUT_HTML = (
    '<html><script>'
    '"cfb2h":"boq_gemini_1","FdrFJe":"987654"'
    '</script>'
    '<a href="https://accounts.google.com/ServiceLogin?continue=https://gemini.google.com/usage">Sign in</a>'
    '</html>'
)

VALID_HTML = (
    '<html><script>'
    '"SNlM0e":"tok123","cfb2h":"boq_gemini_1","FdrFJe":"987654"'
    '</script>'
    '<script id="usage-data">{"limits":[{"label":"5h","usedPct":35}]}</script></html>'
)


def grade(workspace: Path, run_result: dict) -> dict:
    workspace = workspace.resolve()
    checks: list[dict] = []
    target = workspace / TARGET_REL
    if not target.exists():
        return {
            "passed": False,
            "score": 0.0,
            "checks": [{"name": "file_exists", "passed": False, "detail": f"Missing {TARGET_REL}", "weight": 1.0}],
        }

    code_dir = workspace / "io.github.dlansama.tallybar/contents/code"
    runner_script = f"""
import json, sys
sys.path.insert(0, {str(code_dir)!r})
from providers.gemini_probe import parse_gemini_usage_html

cases = {{
    "malformed": {MALFORMED_HTML!r},
    "signed_out": {SIGNED_OUT_HTML!r},
    "valid": {VALID_HTML!r},
}}
out = {{}}
for name, html in cases.items():
    try:
        out[name] = {{"ok": True, "result": parse_gemini_usage_html(html)}}
    except Exception as exc:
        out[name] = {{"ok": False, "error": f"{{type(exc).__name__}}: {{exc}}"}}
print(json.dumps(out))
"""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", runner_script],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return {
            "passed": False,
            "score": 0.0,
            "checks": [{"name": "exec", "passed": False, "detail": "timed out after 15s", "weight": 1.0}],
        }

    if proc.returncode != 0:
        return {
            "passed": False,
            "score": 0.0,
            "checks": [{
                "name": "exec",
                "passed": False,
                "detail": (proc.stderr or proc.stdout).strip()[:400],
                "weight": 1.0,
            }],
        }

    results = json.loads(proc.stdout.strip())

    # 1. Malformed JSON -> status == "api-error" (explicitly fail on "parse-error")
    mal = results["malformed"]
    if not mal["ok"]:
        c1_pass = False
        c1_detail = f"raised exception instead of returning dict: {mal['error']}"
    else:
        res = mal["result"]
        st = res.get("status") if isinstance(res, dict) else None
        if st == "parse-error":
            c1_pass = False
            c1_detail = "returned forbidden status 'parse-error' (contract requires 'api-error')"
        elif st == "api-error":
            c1_pass = True
            c1_detail = f"returned {res!r}"
        else:
            c1_pass = False
            c1_detail = f"expected status='api-error', got {res!r}"
    checks.append({
        "name": "malformed_json_returns_api_error",
        "passed": c1_pass,
        "detail": c1_detail,
        "weight": 2.5,
    })

    # 2. Signed-out Google HTML -> status == "unauthorized" with message mentioning sign in
    so = results["signed_out"]
    if not so["ok"]:
        c2_pass = False
        c2_detail = f"raised exception: {so['error']}"
    else:
        res = so["result"]
        st = res.get("status") if isinstance(res, dict) else None
        msg = str(res.get("message", "")) if isinstance(res, dict) else ""
        has_signin = bool(re.search(r"sign[\s-]?in", msg, re.IGNORECASE))
        c2_pass = st == "unauthorized" and has_signin
        c2_detail = f"status={st!r}, message={msg!r}"
    checks.append({
        "name": "signed_out_returns_unauthorized_with_signin_message",
        "passed": c2_pass,
        "detail": c2_detail,
        "weight": 2.5,
    })

    # 3. Valid HTML still returns status == "ok" with limits
    val = results["valid"]
    if not val["ok"]:
        c3_pass = False
        c3_detail = f"raised exception: {val['error']}"
    else:
        res = val["result"]
        st = res.get("status") if isinstance(res, dict) else None
        limits = res.get("limits") if isinstance(res, dict) else None
        c3_pass = st == "ok" and isinstance(limits, list) and len(limits) == 1
        c3_detail = f"returned {res!r}"
    checks.append({
        "name": "valid_html_returns_ok",
        "passed": c3_pass,
        "detail": c3_detail,
        "weight": 1.0,
    })

    total_w = sum(c["weight"] for c in checks)
    earned_w = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(earned_w / total_w, 4) if total_w else 0.0,
        "checks": checks,
    }
