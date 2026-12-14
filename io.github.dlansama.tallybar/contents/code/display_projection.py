"""Shared display-projection helpers mirroring ``contents/ui/lib/ui_helpers.js``.

Pure stdlib module using flat imports within ``contents/code/`` so the
``.plasmoid`` package remains self-contained. Keep semantics in sync with
``ui_helpers.js`` → tests/test_display_projection_parity.py.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

from parsers import relative_reset

_COUNTDOWN_RESET_RE = re.compile(r"^(?:Resets in |Reset due$)")


def _to_finite_number(value: Any) -> float | None:
    """Coerce ``value`` to a finite float matching JS ``Number(value)`` + ``isFinite``."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return 0.0
        try:
            num = float(stripped)
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None


def _js_round(value: float) -> int:
    # JS Math.round rounds half towards +infinity (unlike Python's half-to-even round()).
    return math.floor(value + 0.5)


def is_remaining_usage_mode(snapshot: Any) -> bool:
    """Mirror ``ui_helpers.isRemainingUsageMode(telemetry)``."""
    if not isinstance(snapshot, dict):
        return False
    cfg = snapshot.get("config")
    if not isinstance(cfg, dict):
        return False
    mode = cfg.get("usageDisplayMode")
    return str(mode if mode else "used") == "remaining"


def has_active_incident(provider: Any) -> bool:
    """Mirror ``ui_helpers.hasActiveIncident(provider)``."""
    if not isinstance(provider, dict):
        return False
    incident = provider.get("incident")
    if not isinstance(incident, dict):
        return False
    title = incident.get("title")
    if title is None:
        return False
    return len(str(title).strip()) > 0


def usage_limits(limits: Any) -> list[dict[str, Any]]:
    """Mirror ``ui_helpers.usageLimits(limits)``: exclude extra-usage and idle rows."""
    if not isinstance(limits, list):
        return []
    return [
        row
        for row in limits
        if isinstance(row, dict) and not row.get("isExtraUsage") and not row.get("idle")
    ]


def provider_primary_limit(provider: Any) -> dict[str, Any] | None:
    """Mirror ``ui_helpers.providerPrimaryLimit(provider)``."""
    if not isinstance(provider, dict):
        return None
    rows = usage_limits(provider.get("limits"))
    if not rows:
        return None
    for row in rows:
        if "session" in str(row.get("label") or "").lower():
            return row
    return rows[0]


def display_percent(value: Any) -> int:
    """Mirror ``ui_helpers.displayPercent(value)``: half-up with 99% cap below 100%."""
    num = _to_finite_number(value)
    if num is None:
        return 0
    rounded = _js_round(num)
    return 99 if (num < 100.0 and rounded >= 100) else rounded


def display_quota_percent(used_value: Any, show_remaining: bool = False) -> int:
    """Mirror ``ui_helpers.displayQuotaPercent(usedValue, showRemaining)``."""
    if not show_remaining:
        return display_percent(used_value)
    num = _to_finite_number(used_value)
    if num is None:
        return 0
    used = max(0.0, min(100.0, num))
    rounded = _js_round(100.0 - used)
    if used < 100.0 and rounded <= 0:
        return 1
    if used > 0.0 and rounded >= 100:
        return 99
    return rounded


def reset_text(limit: Any, now: dt.datetime | None = None) -> str:
    """Mirror ``ui_helpers.resetText(limit, nowMs)``."""
    if not isinstance(limit, dict):
        return ""
    raw_baked = limit.get("reset")
    baked = str(raw_baked) if raw_baked else ""
    reset_at = limit.get("resetAt")
    if not reset_at or not isinstance(reset_at, str):
        return baked
    if baked and not _COUNTDOWN_RESET_RE.search(baked):
        return baked
    candidate = reset_at.strip()
    if not candidate:
        return baked
    try:
        dt.datetime.fromisoformat(candidate)
    except Exception:
        return baked
    return relative_reset(candidate, now=now)
