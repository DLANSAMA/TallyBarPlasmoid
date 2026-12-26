"""Grader for 03_compact_count_py_js_parity."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

PY_REL = Path("io.github.dlansama.tallybar/contents/code/accounting/formatting.py")
JS_REL = Path("io.github.dlansama.tallybar/contents/ui/lib/format.js")

BILLION_EXPECTED = {
    1_000_000_000: "1B",
    1_250_000_000: "1.3B",
    999_950_000: "1B",
    1_500_000_000: "1.5B",
}

ALL_VECTORS = [
    0,
    42,
    999,
    1_000,
    1_250,
    1_500,
    999_950,
    1_000_000,
    1_250_000,
    12_000_000,
    12_340_000,
    500_000_000,
    999_949_999,
    999_950_000,
    1_000_000_000,
    1_250_000_000,
    1_500_000_000,
    2_040_000_000,
    12_000_000_000,
    12_350_000_000,
]


def grade(workspace: Path, run_result: dict) -> dict:
    workspace = workspace.resolve()
    checks: list[dict] = []
    py_path = workspace / PY_REL
    js_path = workspace / JS_REL
    if not py_path.exists() or not js_path.exists():
        return {
            "passed": False,
            "score": 0.0,
            "checks": [{
                "name": "files_exist",
                "passed": False,
                "detail": f"py={py_path.exists()}, js={js_path.exists()}",
                "weight": 1.0,
            }],
        }

    # 1. Python compact_token_count handles billions + half-UP carry
    code_dir = workspace / "io.github.dlansama.tallybar/contents/code"
    py_script = (
        f"import json, sys; sys.path.insert(0, {str(code_dir)!r}); "
        "from accounting.formatting import compact_token_count; "
        f"vals = {ALL_VECTORS!r}; "
        "print(json.dumps({str(v): compact_token_count(v) for v in vals}))"
    )
    py_map: dict[str, str] = {}
    try:
        proc = subprocess.run(
            [sys.executable, "-c", py_script],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0:
            py_map = json.loads(proc.stdout.strip())
            mismatches = {
                str(k): (py_map.get(str(k)), v)
                for k, v in BILLION_EXPECTED.items()
                if py_map.get(str(k)) != v
            }
            c1_pass = len(mismatches) == 0
            c1_detail = "ok" if c1_pass else f"mismatches (got, expected): {mismatches}"
        else:
            c1_pass = False
            c1_detail = (proc.stderr or proc.stdout).strip()[:400]
    except subprocess.TimeoutExpired:
        c1_pass = False
        c1_detail = "python test timed out"

    checks.append({
        "name": "python_billions_and_carry",
        "passed": c1_pass,
        "detail": c1_detail,
        "weight": 2.0,
    })

    # 2. QML format.js compactCount matches Python identically on ALL test vectors (and passes billions!)
    js_script = (
        f"const {{ compactCount }} = require({json.dumps(str(js_path))});"
        f"const vals = {json.dumps(ALL_VECTORS)};"
        "const out = {};"
        "for (const v of vals) out[String(v)] = compactCount(v);"
        "console.log(JSON.stringify(out));"
    )
    try:
        proc_js = subprocess.run(
            ["node", "-e", js_script],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc_js.returncode == 0:
            js_map = json.loads(proc_js.stdout.strip())
            if not py_map:
                c2_pass = False
                c2_detail = "python results unavailable for parity comparison"
            else:
                parity_diffs = {
                    str(v): (py_map.get(str(v)), js_map.get(str(v)))
                    for v in ALL_VECTORS
                    if py_map.get(str(v)) != js_map.get(str(v))
                }
                js_billion_bad = {
                    str(k): (js_map.get(str(k)), v)
                    for k, v in BILLION_EXPECTED.items()
                    if js_map.get(str(k)) != v
                }
                c2_pass = len(parity_diffs) == 0 and len(js_billion_bad) == 0
                c2_detail = (
                    "ok"
                    if c2_pass
                    else f"parity_diffs (py, js)={parity_diffs}, js_billion_bad (got, exp)={js_billion_bad}"
                )
        else:
            c2_pass = False
            c2_detail = (proc_js.stderr or proc_js.stdout).strip()[:400]
    except subprocess.TimeoutExpired:
        c2_pass = False
        c2_detail = "node parity test timed out"

    checks.append({
        "name": "js_parity_all_vectors",
        "passed": c2_pass,
        "detail": c2_detail,
        "weight": 3.0,
    })

    total_w = sum(c["weight"] for c in checks)
    earned_w = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(earned_w / total_w, 4) if total_w else 0.0,
        "checks": checks,
    }
