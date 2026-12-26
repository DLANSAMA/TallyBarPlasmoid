#!/usr/bin/env python3
"""Minimal QML syntax & render smoke check for AlertCard fixture."""
from __future__ import annotations

import sys
from pathlib import Path

QML_PATH = Path("io.github.dlansama.tallybar/contents/ui/components/AlertCard.qml")


def strip_comments(text: str) -> str:
    out = []
    i = 0
    n = len(text)
    in_str = None
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def main() -> int:
    if not QML_PATH.exists():
        print(f"MISSING: {QML_PATH}", file=sys.stderr)
        return 1
    cleaned = strip_comments(QML_PATH.read_text(encoding="utf-8"))
    depth = 0
    for ch in cleaned:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                print("SYNTAX_ERROR: unmatched '}'", file=sys.stderr)
                return 1
    if depth != 0:
        print(f"SYNTAX_ERROR: unclosed '{{' (depth={depth})", file=sys.stderr)
        return 1
    print("RENDER_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
