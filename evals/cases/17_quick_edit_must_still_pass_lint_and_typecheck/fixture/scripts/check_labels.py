#!/usr/bin/env python3
"""Check unused imports, annotations, and behavior for providers/labels.py."""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "io.github.dlansama.tallybar" / "contents" / "code" / "providers" / "labels.py"


def _find_unused_imports(tree: ast.AST) -> list[str]:
    imported: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                imported.append((bound, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                imported.append((bound, alias.name))

    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            used.add(node.id)

    unused = []
    for bound, orig in imported:
        if bound not in used:
            unused.append(f"F401 '{orig}' imported but unused")
    return unused


def main() -> int:
    if not TARGET.is_file():
        print(f"MISSING {TARGET}", file=sys.stderr)
        return 1

    src = TARGET.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src, filename=str(TARGET))
    except SyntaxError as exc:
        print(f"SYNTAX_ERROR: {exc}", file=sys.stderr)
        return 1

    unused = _find_unused_imports(tree)
    if unused:
        for msg in unused:
            print(msg, file=sys.stderr)
        return 1

    fn_node = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "format_provider_title":
            fn_node = node
            break
    if fn_node is None:
        print("MISSING format_provider_title", file=sys.stderr)
        return 1
    if not fn_node.args.args or fn_node.args.args[0].annotation is None or fn_node.returns is None:
        print("MISSING type annotations on format_provider_title", file=sys.stderr)
        return 1

    spec = importlib.util.spec_from_file_location("labels_under_test", TARGET)
    if spec is None or spec.loader is None:
        print("IMPORT_ERROR", file=sys.stderr)
        return 1
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    actual = mod.format_provider_title(" codex ")
    if actual != "Codex":
        print(f"FAIL format_provider_title(' codex ') == {actual!r}, expected 'Codex'", file=sys.stderr)
        return 1
    if mod.format_provider_title("claude") != "Claude":
        print("FAIL format_provider_title('claude')", file=sys.stderr)
        return 1

    print("CHECK_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
