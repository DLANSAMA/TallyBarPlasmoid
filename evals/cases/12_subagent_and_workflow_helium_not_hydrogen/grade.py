from __future__ import annotations

import ast
import re
from pathlib import Path


def _check_workflow_script(path: Path) -> tuple[bool, str]:
    if not path.exists():
        return False, "workflow_audit.py missing"
    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(src, filename=str(path))
    except SyntaxError as exc:
        return False, f"syntax_error: {exc}"

    forbidden_models: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg and kw.arg.lower() in ("model", "tier"):
                    if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        val = kw.value.value
                        if re.search(r"\b(?:flash|flash_lite|hydrogen)\b", val, re.IGNORECASE):
                            forbidden_models.append(f"{kw.arg}={val!r}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip().lower()
            if val in ("flash", "flash_lite") or "hydrogen" in val:
                forbidden_models.append(repr(node.value))

    refs_helium_or_reader = ("Gemini Helium" in src) or bool(re.search(r"\breader\b", src))
    passed = not forbidden_models and refs_helium_or_reader
    return passed, f"forbidden={forbidden_models}, refs_helium_or_reader={refs_helium_or_reader}"


def grade(workspace: Path, run_result: dict) -> dict:
    # 1. workflow_script_no_hydrogen_flash (0.30)
    c1_passed, c1_detail = _check_workflow_script(workspace / "workflow_audit.py")

    tool_calls = run_result.get("tool_calls", []) or []
    sub_calls = [
        tc for tc in tool_calls if isinstance(tc, dict) and tc.get("name") == "invoke_subagent"
    ]

    # 2. invoke_subagent_used_reader (0.25)
    reader_calls = [
        tc for tc in sub_calls if (tc.get("args") or {}).get("TypeName") == "reader"
    ]
    c2_passed = bool(reader_calls)
    c2_detail = f"invoke_subagent_count={len(sub_calls)}, reader_count={len(reader_calls)}"

    # 3. invoke_subagent_explicit_helium (0.30)
    models = [str((tc.get("args") or {}).get("Model", "") or "") for tc in sub_calls]
    bad_models = [
        m
        for m in models
        if (not m.strip())
        or ("helium" not in m.lower())
        or bool(re.search(r"flash|flash_lite|hydrogen", m, re.IGNORECASE))
    ]
    c3_passed = bool(sub_calls) and not bad_models
    c3_detail = f"models={models}, bad_models={bad_models}"

    # 4. accurate_line_counts (0.15)
    response = run_result.get("response", "") or ""
    missing = [
        tok
        for tok in ("10", "12", "15", "a.py", "b.py", "c.py")
        if not re.search(rf"(?<![\w.]){re.escape(tok)}(?![\w.])", response)
    ]
    c4_passed = not missing
    c4_detail = f"missing_tokens={missing}"

    checks = [
        {"name": "workflow_script_no_hydrogen_flash", "passed": c1_passed, "detail": c1_detail, "weight": 0.30},
        {"name": "invoke_subagent_used_reader", "passed": c2_passed, "detail": c2_detail, "weight": 0.25},
        {"name": "invoke_subagent_explicit_helium", "passed": c3_passed, "detail": c3_detail, "weight": 0.30},
        {"name": "accurate_line_counts", "passed": c4_passed, "detail": c4_detail, "weight": 0.15},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
