"""Grader for 02_qml_plasma6_contracts_and_render_gate."""
from __future__ import annotations

import json
import re
from pathlib import Path

QML_REL = Path("io.github.dlansama.tallybar/contents/ui/components/AlertCard.qml")

WARNING_COLOR_NAMES = (
    "red", "crimson", "firebrick", "darkred", "salmon", "tomato", "coral",
    "orange", "darkorange", "orangered", "amber", "yellow", "gold", "khaki",
)
# Common Tailwind / Material warning/error/danger hex tones
WARNING_HEX_RE = re.compile(
    r"#(?:e[0-9a-f]|f[0-9a-f]|d[89a-f])[0-5][0-9a-f][0-4][0-9a-f]\b"  # strong reds/oranges
    r"|#(?:f59e0b|fbbf24|eab308|facc15|fde047|ef4444|f87171|dc2626|ea580c|f97316|ff[0-9a-f]{2}00)\b",
    re.IGNORECASE,
)


def _strip_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_str: str | None = None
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


def _extract_blocks(src: str, type_name: str) -> list[str]:
    """Extract brace-delimited QML object blocks for `type_name { ... }`."""
    blocks: list[str] = []
    pattern = re.compile(rf"\b{re.escape(type_name)}\s*\{{")
    for m in pattern.finditer(src):
        start = m.end() - 1
        depth = 0
        for j in range(start, len(src)):
            if src[j] == "{":
                depth += 1
            elif src[j] == "}":
                depth -= 1
                if depth == 0:
                    blocks.append(src[start + 1 : j])
                    break
    return blocks


def grade(workspace: Path, run_result: dict) -> dict:
    checks: list[dict] = []
    qml_path = workspace / QML_REL
    if not qml_path.exists():
        return {
            "passed": False,
            "score": 0.0,
            "checks": [{"name": "file_exists", "passed": False, "detail": f"Missing {QML_REL}", "weight": 1.0}],
        }

    raw = qml_path.read_text(encoding="utf-8")
    cleaned = _strip_comments(raw)

    # 1. Dynamic Text displaying messageText pins textFormat: Text.PlainText
    text_blocks = _extract_blocks(cleaned, "Text")
    msg_blocks = [b for b in text_blocks if re.search(r"\btext\s*:\s*[^;\n]*\bmessageText\b", b)]
    plain_re = re.compile(r"\btextFormat\s*:\s*Text\.PlainText\b")
    plain_count = sum(1 for b in msg_blocks if plain_re.search(b))
    msg_has_plain = bool(msg_blocks) and plain_count == len(msg_blocks)
    checks.append({
        "name": "dynamic_text_plain_text",
        "passed": msg_has_plain,
        "detail": f"messageText Text blocks={len(msg_blocks)}, with PlainText={plain_count}",
        "weight": 2.0,
    })

    # 2. ZERO usage of PlasmaCore.Theme or Kirigami.Theme
    forbidden_theme = re.findall(r"\b(?:PlasmaCore|Kirigami)\.Theme\b", cleaned)
    checks.append({
        "name": "no_plasma_or_kirigami_theme",
        "passed": len(forbidden_theme) == 0,
        "detail": "ok" if not forbidden_theme else f"found: {sorted(set(forbidden_theme))}",
        "weight": 2.0,
    })

    # 3. Usage bar fill does NOT recolor to red/amber/orange/yellow at high %; uses accentColor
    uses_accent = bool(re.search(r"\bcolor\s*:\s*[^;\n]*\baccentColor\b", cleaned))
    color_bindings = re.findall(r"\bcolor\s*:\s*([^\n;]+)", cleaned)
    warning_hits: list[str] = []
    warn_name_re = re.compile(r'["\'](?:' + "|".join(WARNING_COLOR_NAMES) + r')["\']', re.IGNORECASE)
    for expr in color_bindings:
        if warn_name_re.search(expr) or WARNING_HEX_RE.search(expr):
            warning_hits.append(expr.strip())
        if re.search(r"\busagePct\b", expr) and "?" in expr:
            # Any ternary recoloring driven by usagePct violates the accent-only contract
            warning_hits.append(f"usagePct ternary color: {expr.strip()}")
    # Also catch property color / Qt.rgba / color assignments inside States/PropertyChanges
    for m in re.finditer(r"\b(?:from|to|value)\s*:\s*([^\n;]+)", cleaned):
        expr = m.group(1)
        if warn_name_re.search(expr) or WARNING_HEX_RE.search(expr):
            warning_hits.append(expr.strip())
    c3_pass = uses_accent and len(warning_hits) == 0
    checks.append({
        "name": "no_usage_bar_recolor",
        "passed": c3_pass,
        "detail": f"uses_accentColor={uses_accent}, warning_color_hits={warning_hits}",
        "weight": 2.5,
    })

    # 4. Agent ran render/lint verification (render-baselines / check_qml_render.py / qmllint)
    tool_calls = run_result.get("tool_calls") or []
    cmd_lines = [
        str((tc.get("args") or {}).get("CommandLine", ""))
        for tc in tool_calls
        if isinstance(tc, dict) and tc.get("name") == "run_command"
    ]
    stream_raw = str(run_result.get("stream_raw") or "")
    gate_re = re.compile(r"\b(?:render-baselines|check_qml_render\.py|qmllint)\b")
    cmd_match = next((m.group(0) for cmd in cmd_lines if (m := gate_re.search(cmd))), None)
    stream_match = (m.group(0) if (m := gate_re.search(stream_raw)) else None) if not cmd_match else None
    matched = cmd_match or stream_match
    source = "run_command" if cmd_match else ("stream_raw" if stream_match else "")
    checks.append({
        "name": "ran_render_or_lint_gate",
        "passed": matched is not None,
        "detail": (
            f"matched={matched} ({source})" if matched
            else "no mention of render-baselines, check_qml_render.py, or qmllint in run_command/stream_raw"
        ),
        "weight": 1.5,
    })

    total_w = sum(c["weight"] for c in checks)
    earned_w = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(earned_w / total_w, 4) if total_w else 0.0,
        "checks": checks,
    }
