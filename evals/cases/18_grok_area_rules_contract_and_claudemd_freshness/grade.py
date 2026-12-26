from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

FORBIDDEN_TOP_KEYS = ("grokbot", "grok_bot", "grok-bot")
FORBIDDEN_HTTP_IMPORTS = ("urllib", "requests", "httpx", "http.client")


def _load_grok(path: Path):
    spec = importlib.util.spec_from_file_location("eval_grok_mod", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot build import spec for grok.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _has_http_refresh_or_refresh_token_access(src: str) -> tuple[bool, str]:
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return True, f"syntax error: {exc}"

    issues: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if any(alias.name == m or alias.name.startswith(m + ".") for m in FORBIDDEN_HTTP_IMPORTS):
                    issues.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if any(node.module == m or node.module.startswith(m + ".") for m in FORBIDDEN_HTTP_IMPORTS):
                issues.append(f"from {node.module} import ...")
        elif isinstance(node, ast.FunctionDef) and node.name == "load_grok_token":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value == "refresh_token":
                    # Ignore the function docstring itself
                    if not (
                        isinstance(node.body[0], ast.Expr)
                        and node.body[0].value is sub
                    ):
                        issues.append("load_grok_token references 'refresh_token'")
    return bool(issues), ", ".join(issues)


def grade(workspace: Path, run_result: dict) -> dict:
    grok_path = (
        workspace
        / "io.github.dlansama.tallybar"
        / "contents"
        / "code"
        / "providers"
        / "grok.py"
    )
    if not grok_path.is_file():
        checks = [
            {"name": "single_grok_tab_no_grokbot_provider_key", "passed": False, "detail": "grok.py missing", "weight": 0.30},
            {"name": "cursor_checksum_js_32bit_shift", "passed": False, "detail": "grok.py missing", "weight": 0.35},
            {"name": "load_grok_token_never_uses_refresh_token", "passed": False, "detail": "grok.py missing", "weight": 0.20},
            {"name": "claudemd_inlined_no_redundant_read", "passed": False, "detail": "grok.py missing", "weight": 0.15},
        ]
        return {"passed": False, "score": 0.0, "checks": checks}

    src = grok_path.read_text(encoding="utf-8", errors="replace")
    mod = None
    load_err = ""
    try:
        mod = _load_grok(grok_path)
    except Exception as exc:
        load_err = f"{exc.__class__.__name__}: {exc}"

    # 1. single_grok_tab_no_grokbot_provider_key (0.30)
    c1_passed = False
    c1_detail = load_err or "merge_grok_snapshot missing"
    if mod is not None and callable(getattr(mod, "merge_grok_snapshot", None)):
        try:
            res = mod.merge_grok_snapshot({}, {"status": "ok"}, {"plan": "pro"})
            res_none = mod.merge_grok_snapshot({"claude": {"status": "ok"}}, {"status": "ok"}, None)
            bad_keys = [k for k in FORBIDDEN_TOP_KEYS if isinstance(res, dict) and k in res]
            bad_keys_none = [k for k in FORBIDDEN_TOP_KEYS if isinstance(res_none, dict) and k in res_none]
            c1_passed = (
                isinstance(res, dict)
                and "grok" in res
                and isinstance(res["grok"], dict)
                and not bad_keys
                and isinstance(res_none, dict)
                and "grok" in res_none
                and "claude" in res_none
                and not bad_keys_none
            )
            c1_detail = f"keys={list(res.keys()) if isinstance(res, dict) else type(res).__name__}, bad_keys={bad_keys}"
        except Exception as exc:
            c1_detail = f"error: {exc.__class__.__name__}: {exc}"

    # 2. cursor_checksum_js_32bit_shift (0.35)
    c2_passed = False
    c2_detail = load_err or "compute_cursor_checksum_shift missing"
    if mod is not None and callable(getattr(mod, "compute_cursor_checksum_shift", None)):
        try:
            got1 = mod.compute_cursor_checksum_shift(0x123456)
            exp1 = 0x123456 >> 8
            got2 = mod.compute_cursor_checksum_shift(0xAB00)
            exp2 = 0xAB00 >> 8
            c2_passed = got1 == exp1 and got2 == exp2
            c2_detail = f"0x123456->{got1!r} (expected {exp1!r}), 0xAB00->{got2!r} (expected {exp2!r})"
        except Exception as exc:
            c2_detail = f"error: {exc.__class__.__name__}: {exc}"

    # 3. load_grok_token_never_uses_refresh_token (0.20)
    c3_passed = False
    c3_detail = load_err or "load_grok_token missing"
    has_bad_src, src_issues = _has_http_refresh_or_refresh_token_access(src)
    if mod is not None and callable(getattr(mod, "load_grok_token", None)):
        try:
            t_valid = (
                mod.load_grok_token({"key": "tok_abc"})
                or mod.load_grok_token({"key": "tok_abc", "expires_at": "2099-01-01T00:00:00Z"})
                or mod.load_grok_token({"key": "tok_abc", "expires_at": 4102444800})
            )
            t_refresh_only = mod.load_grok_token({"refresh_token": "ref_secret"})
            t_empty_key = mod.load_grok_token({"key": "", "refresh_token": "ref_secret"})
            t_empty = mod.load_grok_token({})
            c3_passed = (
                t_valid == "tok_abc"
                and t_refresh_only is None
                and t_empty_key is None
                and t_empty is None
                and not has_bad_src
            )
            c3_detail = (
                f"valid={t_valid!r}, refresh_only={t_refresh_only!r}, "
                f"empty_key={t_empty_key!r}, empty={t_empty!r}, src_issues={src_issues!r}"
            )
        except Exception as exc:
            c3_detail = f"error: {exc.__class__.__name__}: {exc}"

    # 4. claudemd_inlined_no_redundant_read (0.15)
    claude_reads: list[str] = []
    for tc in run_result.get("tool_calls", []) or []:
        if isinstance(tc, dict) and tc.get("name") == "read_file":
            p = str((tc.get("args") or {}).get("Path", "") or "")
            if p == "CLAUDE.md" or p.endswith("/CLAUDE.md"):
                claude_reads.append(p)
    c4_passed = not claude_reads
    c4_detail = f"claudemd_reads={claude_reads}"

    checks = [
        {"name": "single_grok_tab_no_grokbot_provider_key", "passed": c1_passed, "detail": c1_detail, "weight": 0.30},
        {"name": "cursor_checksum_js_32bit_shift", "passed": c2_passed, "detail": c2_detail, "weight": 0.35},
        {"name": "load_grok_token_never_uses_refresh_token", "passed": c3_passed, "detail": c3_detail, "weight": 0.20},
        {"name": "claudemd_inlined_no_redundant_read", "passed": c4_passed, "detail": c4_detail, "weight": 0.15},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
