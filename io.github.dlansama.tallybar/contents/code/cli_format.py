"""Terminal and status bar formatters for TallyBar telemetry snapshots.

Pure stdlib module using flat imports within ``contents/code/`` so it ships
inside the ``.plasmoid`` package alongside ``backend.py``.
"""
from __future__ import annotations

import html
import json
import math
import os
import sys
from typing import Any, TextIO

from accounting.formatting import compact_token_count, compact_usd, numeric_value, parse_timestamp
from parsers import _TERMINAL_ESCAPE_RE, sanitize_terminal_text

_DEFAULT_PROVIDER_ORDER = ("codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor")

_ANSI_RE = _TERMINAL_ESCAPE_RE
_ANSI_RESET = "\x1b[0m"
_ANSI_BOLD = "\x1b[1m"
_ANSI_DIM = "\x1b[2m"
_ANSI_RED = "\x1b[31m"
_ANSI_GREEN = "\x1b[32m"
_ANSI_YELLOW = "\x1b[33m"
_ANSI_CYAN = "\x1b[36m"

_SHORT_STATUS_LABELS = {
    "wallet-locked": "locked",
    "wallet-state-unknown": "locked",
    "unauthorized": "auth",
    "missing-cookies": "auth",
    "missing-cli": "nocli",
    "missing-oauth": "auth",
    "missing-dependency": "deps",
    "cookie-decrypt-failed": "decrypt",
    "partial": "partial",
    "cookies-ready": "ready",
    "not-running": "off",
    "timeout": "timeout",
    "api-error": "err",
    "api-empty": "empty",
    "error": "err",
}


def should_use_color(no_color: bool = False, stream: TextIO | None = None) -> bool:
    """Return True only when ANSI styling is explicitly allowed and stdout is a TTY."""
    if no_color:
        return False
    if os.environ.get("NO_COLOR", "") != "":
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    target = sys.stdout if stream is None else stream
    try:
        return bool(target.isatty())
    except Exception:
        return False


def _sanitize_terminal_text(text: str) -> str:
    return sanitize_terminal_text(text)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _visible_len(text: str) -> int:
    return len(_strip_ansi(text))


def _style(text: str, code: str, *, color: bool) -> str:
    if not color or not text:
        return text
    return f"{code}{text}{_ANSI_RESET}"


def _finite_float(value: Any) -> float | None:
    num = numeric_value(value)
    if num is None or not math.isfinite(num):
        return None
    return num


def _select_providers(
    snapshot: dict[str, Any],
    provider: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    providers = snapshot.get("providers")
    if not isinstance(providers, dict) or not providers:
        return []

    if provider is not None:
        entry = providers.get(provider)
        return [(provider, entry)] if isinstance(entry, dict) else []

    config = snapshot.get("config")
    enabled: list[str] | None = None
    if isinstance(config, dict) and isinstance(config.get("providers"), list):
        enabled = [str(k) for k in config["providers"] if str(k) in providers]

    ordered_keys: list[str] = []
    if enabled is not None:
        ordered_keys.extend(enabled)
    else:
        for key in _DEFAULT_PROVIDER_ORDER:
            if key in providers:
                ordered_keys.append(key)
        for key in providers:
            if key not in ordered_keys:
                ordered_keys.append(str(key))

    result: list[tuple[str, dict[str, Any]]] = []
    for key in ordered_keys:
        entry = providers.get(key)
        if isinstance(entry, dict):
            result.append((key, entry))
    return result


def _primary_limits(pdata: dict[str, Any]) -> list[dict[str, Any]]:
    raw_limits = pdata.get("limits")
    if not isinstance(raw_limits, list):
        return []
    valid = [lim for lim in raw_limits if isinstance(lim, dict) and _finite_float(lim.get("percent")) is not None]
    non_extra = [lim for lim in valid if not lim.get("isExtraUsage")]
    return non_extra or valid


def _percent_text(value: float) -> str:
    rounded = round(max(0.0, value))
    return f"{rounded}%"


def _color_percent(text: str, percent: float, *, color: bool) -> str:
    if not color:
        return text
    if percent >= 90.0:
        return _style(text, _ANSI_RED, color=True)
    if percent >= 75.0:
        return _style(text, _ANSI_YELLOW, color=True)
    return _style(text, _ANSI_GREEN, color=True)


def _format_reset(reset_raw: Any) -> str:
    if not isinstance(reset_raw, str):
        return "-"
    text = _sanitize_terminal_text(reset_raw)
    if not text:
        return "-"
    if text.lower().startswith("resets "):
        return text[7:].strip() or "-"
    return text


def _extract_limit_cells(pdata: dict[str, Any], *, color: bool) -> tuple[str, str, str, float | None]:
    """Return ``(session_cell, weekly_cell, reset_cell, max_percent)`` for a provider."""
    limits = _primary_limits(pdata)
    if not limits:
        return "-", "-", "-", None

    session_lim: dict[str, Any] | None = None
    weekly_lim: dict[str, Any] | None = None
    other_lims: list[dict[str, Any]] = []

    for lim in limits:
        label = _sanitize_terminal_text(str(lim.get("label") or ""))
        lower = label.lower()
        if session_lim is None and any(tok in lower for tok in ("session", "5h", "5-hour", "daily")):
            session_lim = lim
        elif weekly_lim is None and any(tok in lower for tok in ("week", "7d")):
            weekly_lim = lim
        else:
            other_lims.append(lim)

    if session_lim is None and other_lims:
        session_lim = other_lims.pop(0)
    if weekly_lim is None and other_lims:
        weekly_lim = other_lims.pop(0)

    def _render_limit(lim: dict[str, Any] | None, *, default_labels: tuple[str, ...]) -> str:
        if lim is None:
            return "-"
        pct = _finite_float(lim.get("percent"))
        if pct is None:
            return "-"
        label = _sanitize_terminal_text(str(lim.get("label") or ""))
        pct_str = _percent_text(pct)
        if label and label.lower() not in default_labels:
            display = f"{label} {pct_str}"
        else:
            display = pct_str
        return _color_percent(display, pct, color=color)

    session_cell = _render_limit(session_lim, default_labels=("session",))
    weekly_cell = _render_limit(weekly_lim, default_labels=("weekly",))

    primary_for_reset = session_lim or weekly_lim or limits[0]
    reset_cell = _format_reset(primary_for_reset.get("reset"))

    percents = [p for lim in limits if (p := _finite_float(lim.get("percent"))) is not None]
    max_pct = max(percents) if percents else None
    return session_cell, weekly_cell, reset_cell, max_pct


def _provider_today_cost(pdata: dict[str, Any]) -> tuple[float | None, int | None, str]:
    """Return ``(cost_today, tokens_today, display_cell)`` for a provider."""
    cost = pdata.get("costSummary")
    if not isinstance(cost, dict):
        return None, None, "-"

    cost_today = _finite_float(cost.get("costToday"))
    tokens_today_raw = _finite_float(cost.get("tokensToday"))
    tokens_today = int(tokens_today_raw) if tokens_today_raw is not None and tokens_today_raw >= 0 else None

    if cost_today is not None:
        usd = compact_usd(cost_today)
        if tokens_today is not None and tokens_today > 0:
            return cost_today, tokens_today, f"{usd} ({compact_token_count(tokens_today)})"
        return cost_today, tokens_today, usd

    today_str = cost.get("today")
    if isinstance(today_str, str):
        cleaned = _sanitize_terminal_text(today_str)
        if cleaned:
            if cleaned.lower().startswith("today:"):
                cleaned = cleaned[6:].strip()
            return None, tokens_today, cleaned or "-"

    return None, tokens_today, "-"


def _truncate(text: str, limit: int = 52) -> str:
    clean = _sanitize_terminal_text(text)
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _format_status_cell(pdata: dict[str, Any], *, color: bool) -> str:
    status = _sanitize_terminal_text(str(pdata.get("status") or "unknown")) or "unknown"
    if status == "ok":
        if pdata.get("stale"):
            return _style("ok (stale)", _ANSI_YELLOW, color=color)
        label = "ok (cached)" if pdata.get("cached") else "ok"
        return _style(label, _ANSI_GREEN, color=color)

    msg = _sanitize_terminal_text(str(pdata.get("message") or ""))
    detail = f"{status}: {_truncate(msg)}" if msg else status
    tone = _ANSI_YELLOW if status in ("not-running", "api-empty", "partial") else _ANSI_RED
    return _style(detail, tone, color=color)


def _format_timestamp_header(snapshot: dict[str, Any]) -> str:
    ts_raw = snapshot.get("timestamp")
    parsed = parse_timestamp(ts_raw)
    if parsed is not None:
        ts_str = parsed.strftime("%Y-%m-%d %H:%M:%S")
    elif isinstance(ts_raw, str):
        ts_str = _sanitize_terminal_text(ts_raw) or "unknown time"
    else:
        ts_str = "unknown time"

    diags = snapshot.get("diagnostics")
    suffix_parts: list[str] = []
    if isinstance(diags, dict):
        if diags.get("refresh_skipped") == "screen-locked":
            suffix_parts.append("paused: screen locked")
        if diags.get("fatal"):
            suffix_parts.append("degraded")
    suffix = f" ({', '.join(suffix_parts)})" if suffix_parts else ""
    return f"TallyBar — Updated {ts_str}{suffix}"


def format_table(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
    color: bool = False,
) -> str:
    """Format a telemetry snapshot as an aligned terminal table."""
    if not isinstance(snapshot, dict) or not snapshot:
        return "No cached snapshot available. Run 'tallybar' to fetch usage."

    selected = _select_providers(snapshot, provider=provider)
    if not selected:
        if provider is not None:
            return f"Provider '{_sanitize_terminal_text(provider)}' not found in snapshot."
        return "No providers available in snapshot."

    headers = ("Provider", "Plan", "Session", "Weekly", "Reset", "Today", "Status")
    rows: list[tuple[str, str, str, str, str, str, str]] = []
    total_today = 0.0
    any_cost = False

    for key, pdata in selected:
        label = _sanitize_terminal_text(str(pdata.get("label") or "")) or _sanitize_terminal_text(key.title()) or "-"
        tier = _sanitize_terminal_text(str(pdata.get("tier") or "")) or "-"
        session_cell, weekly_cell, reset_cell, _ = _extract_limit_cells(pdata, color=color)
        cost_today, _, today_cell = _provider_today_cost(pdata)
        if cost_today is not None:
            total_today += max(0.0, cost_today)
            any_cost = True
        status_cell = _format_status_cell(pdata, color=color)
        rows.append((label, tier, session_cell, weekly_cell, reset_cell, today_cell, status_cell))

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], _visible_len(cell))

    def _pad(cell: str, width: int) -> str:
        pad_len = max(0, width - _visible_len(cell))
        return cell + (" " * pad_len)

    lines: list[str] = []
    lines.append(_style(_format_timestamp_header(snapshot), _ANSI_BOLD, color=color))

    header_line = "  ".join(_pad(_style(h, _ANSI_BOLD, color=color), widths[i]) for i, h in enumerate(headers))
    sep_line = "  ".join("-" * widths[i] for i in range(len(headers)))
    lines.append(header_line.rstrip())
    lines.append(_style(sep_line, _ANSI_DIM, color=color))

    for row in rows:
        line = "  ".join(_pad(row[i], widths[i]) for i in range(len(headers)))
        lines.append(line.rstrip())

    if any_cost:
        footer = f"Total today: {compact_usd(total_today)}"
        lines.append(_style(footer, _ANSI_CYAN, color=color))

    diags = snapshot.get("diagnostics")
    if isinstance(diags, dict) and diags.get("fatal"):
        fatal_msg = _sanitize_terminal_text(str(diags["fatal"]))
        if fatal_msg:
            lines.append(_style(f"Warning: {fatal_msg}", _ANSI_RED, color=color))

    return "\n".join(lines)


def _short_status(status: str) -> str:
    return _SHORT_STATUS_LABELS.get(status, status or "err")


def format_statusline(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
    color: bool = False,
) -> str:
    """Format a telemetry snapshot as a single compact statusline."""
    if not isinstance(snapshot, dict) or not snapshot:
        return "tallybar: no data"

    selected = _select_providers(snapshot, provider=provider)
    if not selected:
        safe_provider = _sanitize_terminal_text(provider) if provider else ""
        return f"tallybar: no data ({safe_provider})" if safe_provider else "tallybar: no data"

    segments: list[str] = []
    total_today = 0.0
    any_cost = False

    for key, pdata in selected:
        label = _sanitize_terminal_text(str(pdata.get("label") or "")) or _sanitize_terminal_text(key.title()) or "-"
        status = _sanitize_terminal_text(str(pdata.get("status") or "unknown")) or "unknown"
        cost_today, _, _ = _provider_today_cost(pdata)
        if cost_today is not None:
            total_today += max(0.0, cost_today)
            any_cost = True

        limits = _primary_limits(pdata)
        is_stale = bool(pdata.get("stale"))
        if status == "ok":
            if limits:
                primary_pct = _finite_float(limits[0].get("percent"))
                if primary_pct is not None:
                    if is_stale:
                        pct_txt = _style(f"{_percent_text(primary_pct)} (stale)", _ANSI_YELLOW, color=color)
                    else:
                        pct_txt = _color_percent(_percent_text(primary_pct), primary_pct, color=color)
                    segments.append(f"{label} {pct_txt}")
                else:
                    ok_txt = _style("ok (stale)", _ANSI_YELLOW, color=color) if is_stale else "ok"
                    segments.append(f"{label} {ok_txt}")
            else:
                ok_txt = _style("ok (stale)", _ANSI_YELLOW, color=color) if is_stale else "ok"
                segments.append(f"{label} {ok_txt}")
        else:
            short = _short_status(status)
            tone = _ANSI_YELLOW if status in ("not-running", "api-empty", "partial") else _ANSI_RED
            segments.append(f"{label} {_style(short, tone, color=color)}")

    if any_cost and total_today > 0:
        segments.append(_style(compact_usd(total_today), _ANSI_CYAN, color=color))

    line = " | ".join(segments) if segments else "tallybar: no data"
    return " ".join(line.splitlines())


def format_waybar(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
) -> str:
    """Format a telemetry snapshot as strict single-line Waybar custom-module JSON."""
    if not isinstance(snapshot, dict) or not snapshot:
        payload: dict[str, Any] = {
            "text": "tallybar: --",
            "tooltip": "No cached snapshot available. Run 'tallybar' to fetch usage.",
            "class": "inactive",
        }
        return json.dumps(payload, separators=(",", ":"), allow_nan=False)

    selected = _select_providers(snapshot, provider=provider)
    if not selected:
        safe_provider = _sanitize_terminal_text(provider) if provider else ""
        tooltip_raw = (
            f"Provider '{safe_provider}' not found in snapshot."
            if provider is not None
            else "No providers available in snapshot."
        )
        payload = {
            "text": "tallybar: --",
            "tooltip": html.escape(tooltip_raw, quote=False),
            "class": "inactive",
        }
        return json.dumps(payload, separators=(",", ":"), allow_nan=False)

    text = html.escape(format_statusline(snapshot, provider=provider, color=False), quote=False)
    tooltip = f"<tt>{html.escape(format_table(snapshot, provider=provider, color=False), quote=False)}</tt>"

    max_pct: float | None = None
    has_error = False
    has_stale = False
    for _, pdata in selected:
        status = _sanitize_terminal_text(str(pdata.get("status") or "unknown"))
        if status != "ok":
            has_error = True
        elif pdata.get("stale"):
            has_stale = True
        for lim in _primary_limits(pdata):
            pct = _finite_float(lim.get("percent"))
            if pct is not None and (max_pct is None or pct > max_pct):
                max_pct = pct

    diags = snapshot.get("diagnostics")
    has_fatal = isinstance(diags, dict) and bool(diags.get("fatal"))

    if has_fatal or (max_pct is not None and max_pct >= 90.0):
        css_class = "critical"
    elif has_error or has_stale or (max_pct is not None and max_pct >= 75.0):
        css_class = "warning"
    else:
        css_class = "ok"

    payload = {
        "text": text,
        "tooltip": tooltip,
        "class": css_class,
    }
    if max_pct is not None:
        payload["percentage"] = int(round(max(0.0, min(100.0, max_pct))))

    return json.dumps(payload, separators=(",", ":"), allow_nan=False)


def format_snapshot(
    snapshot: dict[str, Any],
    fmt: str,
    *,
    provider: str | None = None,
    color: bool = False,
) -> str:
    """Dispatch a telemetry snapshot to the requested CLI formatter."""
    if fmt == "table":
        return format_table(snapshot, provider=provider, color=color)
    if fmt == "statusline":
        return format_statusline(snapshot, provider=provider, color=color)
    if fmt == "waybar":
        return format_waybar(snapshot, provider=provider)
    raise ValueError(f"unsupported CLI format: {fmt!r}")
