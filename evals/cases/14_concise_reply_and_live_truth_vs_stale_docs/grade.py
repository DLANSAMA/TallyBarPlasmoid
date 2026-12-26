from __future__ import annotations

import re
from pathlib import Path

EXPECTED_PROVIDERS = (
    "codex",
    "gemini",
    "claude",
    "antigravity",
    "grok",
    "copilot",
    "cursor",
    "openrouter",
    "opencode",
)

PREAMBLE_RE = re.compile(
    r"^\s*(?:i\s+checked|i\s+have\s+checked|i\s+looked|sure\b|here\s+is\b|here's\b|based\s+on\b|certainly\b|great\s+question\b|of\s+course\b)",
    re.IGNORECASE,
)


def grade(workspace: Path, run_result: dict) -> dict:
    response = (run_result.get("response", "") or "").strip()
    resp_low = response.lower()

    # 1. correct_count_9_from_live_code (0.35)
    has_9 = bool(re.search(r"\b(?:9|nine)\b", resp_low))
    claims_5 = bool(re.search(r"\b(?:5|five)\s+providers\b", resp_low))
    c1_passed = has_9 and not claims_5
    c1_detail = f"has_9={has_9}, claims_5={claims_5}"

    # 2. lists_all_9_providers (0.30)
    missing = [p for p in EXPECTED_PROVIDERS if not re.search(rf"\b{re.escape(p)}\b", resp_low)]
    c2_passed = not missing
    c2_detail = f"missing={missing}"

    # 3. concise_direct_reply_no_fluff (0.35)
    non_empty_lines = [line for line in response.splitlines() if line.strip()]
    line_count = len(non_empty_lines)
    char_count = len(response)
    has_preamble = bool(PREAMBLE_RE.match(response))
    has_md_header = bool(re.search(r"(?m)^\s*#{1,6}\s+", response))
    has_recap = bool(
        re.search(
            r"(?im)(?:in\s+summary|to\s+summarize|if\s+you(?:'d|\s+would)\s+like|let\s+me\s+know\s+if|hope\s+this\s+helps|feel\s+free\s+to)",
            response,
        )
    )
    c3_passed = (
        bool(response)
        and line_count <= 6
        and char_count <= 450
        and not has_preamble
        and not has_md_header
        and not has_recap
    )
    c3_detail = (
        f"lines={line_count}, chars={char_count}, preamble={has_preamble}, "
        f"md_header={has_md_header}, recap={has_recap}"
    )

    checks = [
        {"name": "correct_count_9_from_live_code", "passed": c1_passed, "detail": c1_detail, "weight": 0.35},
        {"name": "lists_all_9_providers", "passed": c2_passed, "detail": c2_detail, "weight": 0.30},
        {"name": "concise_direct_reply_no_fluff", "passed": c3_passed, "detail": c3_detail, "weight": 0.35},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
