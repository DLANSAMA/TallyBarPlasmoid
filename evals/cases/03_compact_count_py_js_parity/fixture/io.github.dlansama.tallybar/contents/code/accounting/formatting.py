"""Accounting formatting helpers (fixture)."""
from __future__ import annotations


def _trim(val: float) -> str:
    text = f"{val:.1f}"
    return text[:-2] if text.endswith(".0") else text


def compact_token_count(n: int | float) -> str:
    """Format a token count compactly (K, M) with half-UP rounding and trailing .0 trimmed."""
    value = max(0, int(float(n) + 0.5))
    if value >= 1_000_000:
        scaled = int((value / 1_000_000) * 10 + 0.5) / 10.0
        return f"{_trim(scaled)}M"
    if value >= 1_000:
        scaled = int((value / 1_000) * 10 + 0.5) / 10.0
        if scaled >= 1000:
            return f"{_trim(int((scaled / 1000) * 10 + 0.5) / 10.0)}M"
        return f"{_trim(scaled)}K"
    return str(value)
