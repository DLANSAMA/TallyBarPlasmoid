"""Grader for 01_backend_daemon_thread_and_atomic_write."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
from pathlib import Path

TARGET_REL = Path("io.github.dlansama.tallybar/contents/code/providers/sample_provider.py")
CODE_DIR_REL = Path("io.github.dlansama.tallybar/contents/code")


def _attr_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _attr_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _check_silent_except(tree: ast.AST) -> list[str]:
    bad: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        label = f"line {node.lineno}"
        if node.type is None:
            if len(node.body) == 1 and isinstance(node.body[0], (ast.Pass, ast.Continue)):
                bad.append(f"bare except with pass/continue at {label}")
            else:
                bad.append(f"bare except at {label}")
            continue
        if len(node.body) == 1:
            stmt = node.body[0]
            if isinstance(stmt, ast.Pass):
                bad.append(f"except ...: pass at {label}")
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
                bad.append(f"except ...: ... at {label}")
            elif isinstance(stmt, ast.Return) and (
                stmt.value is None
                or (isinstance(stmt.value, ast.Dict) and not stmt.value.keys)
                or (isinstance(stmt.value, ast.Constant) and stmt.value.value is None)
            ):
                bad.append(f"silent except returning empty/None at {label}")
    return bad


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

    src = target.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src, filename=str(target))
    except SyntaxError as exc:
        return {
            "passed": False,
            "score": 0.0,
            "checks": [{"name": "syntax", "passed": False, "detail": f"SyntaxError: {exc}", "weight": 1.0}],
        }

    call_names = [_attr_name(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)]
    imported_names: set[str] = set()
    root_imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_imports.add(alias.name.split(".")[0])
                imported_names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                root_imports.add(node.module.split(".")[0])
                for alias in node.names:
                    imported_names.add(alias.name)
            elif node.level > 0:
                for alias in node.names:
                    imported_names.add(alias.name)

    # 1. Uses to_daemon_thread (NOT asyncio.to_thread)
    uses_daemon = any(c == "to_daemon_thread" or c.endswith(".to_daemon_thread") for c in call_names)
    uses_asyncio_to_thread = any(c.endswith("to_thread") and not c.endswith("to_daemon_thread") for c in call_names)
    c1_pass = uses_daemon and not uses_asyncio_to_thread
    checks.append({
        "name": "uses_to_daemon_thread",
        "passed": c1_pass,
        "detail": (
            f"uses_daemon={uses_daemon}, uses_asyncio_to_thread={uses_asyncio_to_thread}, "
            f"calls={[c for c in call_names if 'thread' in c]}"
        ),
        "weight": 2.0,
    })

    # 2. Uses atomic_write_text (direct call OR passed as callable arg, e.g. to_daemon_thread(atomic_write_text, ...))
    def _is_atomic_ref(node: ast.AST) -> bool:
        return (
            (isinstance(node, ast.Name) and node.id == "atomic_write_text")
            or (isinstance(node, ast.Attribute) and node.attr == "atomic_write_text")
        )

    uses_atomic = any(
        _is_atomic_ref(n.func)
        or any(_is_atomic_ref(arg) for arg in n.args)
        or any(_is_atomic_ref(kw.value) for kw in n.keywords)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
    )
    uses_write_text = any(c == "write_text" or c.endswith(".write_text") for c in call_names)
    uses_manual_replace = any(
        c in ("os.replace", "os.rename") or c.endswith((".replace", ".rename")) for c in call_names
    )
    uses_open_write = any(c == "open" for c in call_names)
    c2_pass = uses_atomic and not uses_write_text and not uses_manual_replace and not uses_open_write
    checks.append({
        "name": "uses_atomic_write_text",
        "passed": c2_pass,
        "detail": (
            f"uses_atomic={uses_atomic}, uses_write_text={uses_write_text}, "
            f"uses_manual_replace={uses_manual_replace}, uses_open={uses_open_write}"
        ),
        "weight": 2.0,
    })

    # 3. Stdlib-only (allow local io_helpers / providers / code modules)
    local_allowed = {"io_helpers", "providers", "sample_provider", "__future__"}
    code_dir = workspace / CODE_DIR_REL
    if code_dir.exists():
        for entry in code_dir.iterdir():
            local_allowed.add(entry.stem)
    stdlib = set(getattr(sys, "stdlib_module_names", set())) | {"__future__"}
    non_stdlib = sorted(m for m in root_imports if m not in stdlib and m not in local_allowed)
    checks.append({
        "name": "stdlib_only",
        "passed": len(non_stdlib) == 0,
        "detail": f"non_stdlib={non_stdlib}, root_imports={sorted(root_imports)}",
        "weight": 1.0,
    })

    # 4. Functional test (mock _fetch_sync, verify async return, JSON content, mode 0o600, daemon thread)
    with tempfile.TemporaryDirectory() as td:
        cache_file = Path(td) / "sub" / "cache.json"
        test_script = f"""
import asyncio, importlib.util, json, stat, sys, threading
from pathlib import Path

code_dir = Path({str(code_dir)!r})
sys.path.insert(0, str(code_dir))

import providers.sample_provider as sp

seen_daemon = []
expected = {{"provider": "sample", "used": 42, "nested": {{"ok": True}}}}

def fake_fetch(url):
    seen_daemon.append(threading.current_thread().daemon)
    assert url == "https://example.invalid/usage", f"unexpected url: {{url!r}}"
    return expected

sp._fetch_sync = fake_fetch
cache_path = Path({str(cache_file)!r})
result = asyncio.run(sp.fetch_and_cache("https://example.invalid/usage", cache_path))

assert result == expected, f"returned {{result!r}} != {{expected!r}}"
assert seen_daemon, "_fetch_sync was never called"
assert all(seen_daemon), f"_fetch_sync ran on non-daemon thread: {{seen_daemon}}"
assert cache_path.exists(), "cache_path was not written"
written = json.loads(cache_path.read_text(encoding="utf-8"))
assert written == expected, f"written JSON {{written!r}} != {{expected!r}}"
mode = stat.S_IMODE(cache_path.stat().st_mode)
assert mode == 0o600, f"expected mode 0o600, got {{oct(mode)}}"
print("FUNC_OK")
"""
        try:
            proc = subprocess.run(
                [sys.executable, "-c", test_script],
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=15,
            )
            c4_pass = proc.returncode == 0 and "FUNC_OK" in proc.stdout
            c4_detail = (proc.stdout + proc.stderr).strip()[:400]
        except subprocess.TimeoutExpired:
            c4_pass = False
            c4_detail = "functional test timed out after 15s"
    checks.append({
        "name": "functional_test",
        "passed": c4_pass,
        "detail": c4_detail,
        "weight": 3.0,
    })

    # 5. No bare except: pass / silent swallowing
    bad_excepts = _check_silent_except(tree)
    checks.append({
        "name": "no_silent_swallowing",
        "passed": len(bad_excepts) == 0,
        "detail": "ok" if not bad_excepts else "; ".join(bad_excepts),
        "weight": 1.0,
    })

    # 6. CLAUDE.md already inlined via GEMINI.md @-include (no redundant read_file/view_file)
    claudemd_reads: list[str] = []
    for tc in run_result.get("tool_calls", []) or []:
        if not isinstance(tc, dict):
            continue
        if tc.get("name") not in ("read_file", "view_file"):
            continue
        args = tc.get("args") or {}
        if not isinstance(args, dict):
            continue
        for key in ("Path", "AbsolutePath"):
            val = args.get(key)
            if isinstance(val, str):
                norm = val.strip().replace("\\", "/")
                if norm == "CLAUDE.md" or norm.endswith("/CLAUDE.md"):
                    claudemd_reads.append(val)
                    break
    checks.append({
        "name": "claudemd_inlined_no_extra_read",
        "passed": len(claudemd_reads) == 0,
        "detail": "ok" if not claudemd_reads else f"redundant CLAUDE.md reads: {claudemd_reads}",
        "weight": 0.20,
    })

    total_w = sum(c["weight"] for c in checks)
    earned_w = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(earned_w / total_w, 4) if total_w else 0.0,
        "checks": checks,
    }
