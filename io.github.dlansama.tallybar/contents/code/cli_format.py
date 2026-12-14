"""Terminal and status bar formatters for TallyBar telemetry snapshots.

Pure stdlib module using flat imports within ``contents/code/`` so it ships
inside the ``.plasmoid`` package alongside ``backend.py``.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import math
import os
import sys
from collections.abc import Sequence
from typing import Any, TextIO

from accounting.formatting import compact_token_count, compact_usd, numeric_value, parse_timestamp
from display_projection import (
    display_percent,
    display_quota_percent,
    has_active_incident,
    is_remaining_usage_mode,
    provider_primary_limit,
    reset_text,
    usage_limits,
)
from parsers import _TERMINAL_ESCAPE_RE, sanitize_terminal_text

_DEFAULT_PROVIDER_ORDER = ("codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode")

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
    return [lim for lim in usage_limits(pdata.get("limits")) if _finite_float(lim.get("percent")) is not None]


def _percent_text(value: float, *, show_remaining: bool = False) -> str:
    return f"{display_quota_percent(max(0.0, value), show_remaining)}%"


def _incident_title(pdata: dict[str, Any]) -> str:
    if not has_active_incident(pdata):
        return ""
    incident = pdata.get("incident")
    if not isinstance(incident, dict):
        return ""
    return _sanitize_terminal_text(str(incident.get("title") or ""))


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


def _extract_limit_cells(
    pdata: dict[str, Any],
    *,
    color: bool,
    show_remaining: bool = False,
    now: dt.datetime | None = None,
) -> tuple[str, str, str, float | None]:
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
        pct_str = _percent_text(pct, show_remaining=show_remaining)
        if label and label.lower() not in default_labels:
            display = f"{label} {pct_str}"
        else:
            display = pct_str
        return _color_percent(display, pct, color=color)

    session_cell = _render_limit(session_lim, default_labels=("session",))
    weekly_cell = _render_limit(weekly_lim, default_labels=("weekly",))

    primary_for_reset = provider_primary_limit(pdata) or session_lim or weekly_lim or limits[0]
    reset_cell = _format_reset(reset_text(primary_for_reset, now=now))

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


def _resolve_now(now: dt.datetime | None) -> dt.datetime:
    ref = now if now is not None else dt.datetime.now(dt.UTC)
    return ref if ref.tzinfo is not None else ref.replace(tzinfo=dt.UTC)


def _provider_active_block(
    pdata: dict[str, Any],
    *,
    now: dt.datetime | None = None,
) -> dict[str, Any] | None:
    cost = pdata.get("costSummary")
    if not isinstance(cost, dict):
        return None
    block = cost.get("activeBlock")
    if not isinstance(block, dict):
        return None
    tokens = _finite_float(block.get("tokens")) or 0.0
    spend = _finite_float(block.get("cost")) or 0.0
    if tokens <= 0 and spend <= 0.0:
        return None
    end_dt = parse_timestamp(block.get("endTime"))
    if end_dt is not None:
        ref_now = _resolve_now(now)
        remaining_seconds = (end_dt - ref_now).total_seconds()
        if remaining_seconds <= 0:
            return None
        return {**block, "remainingMinutes": max(0, int(remaining_seconds // 60))}
    fallback = _finite_float(block.get("remainingMinutes"))
    if fallback is None or fallback <= 0:
        return None
    return dict(block)


def _format_remaining_short(minutes: int) -> str:
    mins = max(0, int(minutes))
    if mins <= 0:
        return "<1m"
    hours, rem = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h {rem:02d}m" if rem else f"{hours}h"
    return f"{rem}m"


def _format_block_cell(block: dict[str, Any] | None, *, color: bool) -> str:
    if block is None:
        return "-"
    spend = _finite_float(block.get("cost")) or 0.0
    burn = _finite_float(block.get("burnRatePerHour")) or 0.0
    tokens = int(_finite_float(block.get("tokens")) or 0)
    if spend > 0.0:
        usd = compact_usd(spend)
        if burn > 0.0:
            rate = _style(f"{compact_usd(burn)}/hr", _ANSI_CYAN, color=color)
            return f"{usd} ({rate})"
        return usd
    if tokens > 0:
        return f"{compact_token_count(tokens)} tok"
    return "-"


def _format_block_window(block: dict[str, Any]) -> str:
    start = parse_timestamp(block.get("startTime"))
    end = parse_timestamp(block.get("endTime"))
    if start is not None and end is not None:
        return f"{start.strftime('%H:%M')}–{end.strftime('%H:%M')}"
    return "-"


def _truncate(text: str, limit: int = 52) -> str:
    clean = _sanitize_terminal_text(text)
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _format_status_cell(pdata: dict[str, Any], *, color: bool) -> str:
    status = _sanitize_terminal_text(str(pdata.get("status") or "unknown")) or "unknown"
    has_incident = has_active_incident(pdata)
    inc_title = _incident_title(pdata) if has_incident else ""
    inc_text = f"incident: {_truncate(inc_title)}" if inc_title else ("incident" if has_incident else "")

    if status == "ok":
        if pdata.get("stale"):
            label = f"ok (stale; {inc_text})" if inc_text else "ok (stale)"
            return _style(label, _ANSI_YELLOW, color=color)
        if inc_text:
            label = f"ok (cached; {inc_text})" if pdata.get("cached") else f"ok ({inc_text})"
            return _style(label, _ANSI_YELLOW, color=color)
        label = "ok (cached)" if pdata.get("cached") else "ok"
        return _style(label, _ANSI_GREEN, color=color)

    msg = _sanitize_terminal_text(str(pdata.get("message") or ""))
    detail = f"{status}: {_truncate(msg)}" if msg else status
    if inc_text:
        detail = f"{detail}; {inc_text}"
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
    now: dt.datetime | None = None,
) -> str:
    """Format a telemetry snapshot as an aligned terminal table."""
    if not isinstance(snapshot, dict) or not snapshot:
        return "No cached snapshot available. Run 'tallybar' to fetch usage."

    selected = _select_providers(snapshot, provider=provider)
    if not selected:
        if provider is not None:
            return f"Provider '{_sanitize_terminal_text(provider)}' not found in snapshot."
        return "No providers available in snapshot."

    ref_now = _resolve_now(now)
    show_remaining = is_remaining_usage_mode(snapshot)
    blocks_by_key = {key: _provider_active_block(pdata, now=ref_now) for key, pdata in selected}
    any_block = any(block is not None for block in blocks_by_key.values())
    headers: tuple[str, ...] = (
        ("Provider", "Plan", "Session", "Weekly", "Reset", "Today", "5h Block", "Status")
        if any_block
        else ("Provider", "Plan", "Session", "Weekly", "Reset", "Today", "Status")
    )
    rows: list[tuple[str, ...]] = []
    total_today = 0.0
    any_cost = False

    for key, pdata in selected:
        label = _sanitize_terminal_text(str(pdata.get("label") or "")) or _sanitize_terminal_text(key.title()) or "-"
        tier = _sanitize_terminal_text(str(pdata.get("tier") or "")) or "-"
        session_cell, weekly_cell, reset_cell, _ = _extract_limit_cells(
            pdata, color=color, show_remaining=show_remaining, now=ref_now
        )
        cost_today, _, today_cell = _provider_today_cost(pdata)
        if cost_today is not None:
            total_today += max(0.0, cost_today)
            any_cost = True
        status_cell = _format_status_cell(pdata, color=color)
        if any_block:
            block_cell = _format_block_cell(blocks_by_key[key], color=color)
            rows.append((label, tier, session_cell, weekly_cell, reset_cell, today_cell, block_cell, status_cell))
        else:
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
    now: dt.datetime | None = None,
) -> str:
    """Format a telemetry snapshot as a single compact statusline."""
    if not isinstance(snapshot, dict) or not snapshot:
        return "tallybar: no data"

    selected = _select_providers(snapshot, provider=provider)
    if not selected:
        safe_provider = _sanitize_terminal_text(provider) if provider else ""
        return f"tallybar: no data ({safe_provider})" if safe_provider else "tallybar: no data"

    ref_now = _resolve_now(now)
    show_remaining = is_remaining_usage_mode(snapshot)
    segments: list[str] = []
    total_today = 0.0
    any_cost = False
    total_block_cost = 0.0
    total_block_burn = 0.0
    total_block_tokens = 0
    any_block = False

    for key, pdata in selected:
        label = _sanitize_terminal_text(str(pdata.get("label") or "")) or _sanitize_terminal_text(key.title()) or "-"
        status = _sanitize_terminal_text(str(pdata.get("status") or "unknown")) or "unknown"
        cost_today, _, _ = _provider_today_cost(pdata)
        if cost_today is not None:
            total_today += max(0.0, cost_today)
            any_cost = True
        block = _provider_active_block(pdata, now=ref_now)
        if block is not None:
            any_block = True
            total_block_cost += max(0.0, _finite_float(block.get("cost")) or 0.0)
            total_block_burn += max(0.0, _finite_float(block.get("burnRatePerHour")) or 0.0)
            total_block_tokens += max(0, int(_finite_float(block.get("tokens")) or 0))

        primary_lim = provider_primary_limit(pdata)
        primary_pct = _finite_float(primary_lim.get("percent")) if primary_lim is not None else None
        is_stale = bool(pdata.get("stale"))
        has_incident = has_active_incident(pdata)
        if status == "ok":
            if primary_pct is not None:
                pct_str = _percent_text(primary_pct, show_remaining=show_remaining)
                if is_stale and has_incident:
                    pct_txt = _style(f"{pct_str} (stale, incident)", _ANSI_YELLOW, color=color)
                elif is_stale:
                    pct_txt = _style(f"{pct_str} (stale)", _ANSI_YELLOW, color=color)
                elif has_incident:
                    tone = _ANSI_RED if primary_pct >= 90.0 else _ANSI_YELLOW
                    pct_txt = _style(f"{pct_str} (incident)", tone, color=color)
                else:
                    pct_txt = _color_percent(pct_str, primary_pct, color=color)
                segments.append(f"{label} {pct_txt}")
            else:
                if is_stale and has_incident:
                    ok_txt = _style("ok (stale, incident)", _ANSI_YELLOW, color=color)
                elif is_stale:
                    ok_txt = _style("ok (stale)", _ANSI_YELLOW, color=color)
                elif has_incident:
                    ok_txt = _style("ok (incident)", _ANSI_YELLOW, color=color)
                else:
                    ok_txt = "ok"
                segments.append(f"{label} {ok_txt}")
        else:
            short = _short_status(status)
            short_txt = f"{short} (incident)" if has_incident else short
            tone = _ANSI_YELLOW if status in ("not-running", "api-empty", "partial") else _ANSI_RED
            segments.append(f"{label} {_style(short_txt, tone, color=color)}")

    if any_block:
        if total_block_cost > 0.0:
            if total_block_burn > 0.0:
                blk_txt = f"5h {compact_usd(total_block_cost)} ({compact_usd(total_block_burn)}/hr)"
            else:
                blk_txt = f"5h {compact_usd(total_block_cost)}"
            segments.append(_style(blk_txt, _ANSI_CYAN, color=color))
        elif total_block_tokens > 0:
            segments.append(_style(f"5h {compact_token_count(total_block_tokens)}", _ANSI_CYAN, color=color))

    if any_cost and total_today > 0:
        segments.append(_style(compact_usd(total_today), _ANSI_CYAN, color=color))

    line = " | ".join(segments) if segments else "tallybar: no data"
    return " ".join(line.splitlines())


def format_blocks(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
    color: bool = False,
    now: dt.datetime | None = None,
) -> str:
    """Format active 5-hour billing blocks as an aligned terminal table."""
    if not isinstance(snapshot, dict) or not snapshot:
        return "No cached snapshot available. Run 'tallybar' to fetch usage."

    selected = _select_providers(snapshot, provider=provider)
    if not selected:
        if provider is not None:
            return f"Provider '{_sanitize_terminal_text(provider)}' not found in snapshot."
        return "No providers available in snapshot."

    ref_now = _resolve_now(now)
    headers = ("Provider", "Window", "Left", "Spend", "Tokens", "Burn/hr", "Projected", "Source")
    rows: list[tuple[str, str, str, str, str, str, str, str]] = []
    total_cost = 0.0
    total_tokens = 0
    total_burn = 0.0
    total_proj = 0.0
    any_proj = False

    for key, pdata in selected:
        block = _provider_active_block(pdata, now=ref_now)
        if block is None:
            continue
        label = _sanitize_terminal_text(str(pdata.get("label") or "")) or _sanitize_terminal_text(key.title()) or "-"
        window = _format_block_window(block)
        rem_min = int(_finite_float(block.get("remainingMinutes")) or 0)
        left_cell = _format_remaining_short(rem_min)
        spend = _finite_float(block.get("cost")) or 0.0
        tokens = int(_finite_float(block.get("tokens")) or 0)
        burn = _finite_float(block.get("burnRatePerHour")) or 0.0
        proj = _finite_float(block.get("projectedCost"))
        source = _sanitize_terminal_text(str(block.get("windowSource") or "")) or "inferred"

        total_cost += max(0.0, spend)
        total_tokens += max(0, tokens)
        total_burn += max(0.0, burn)
        if proj is not None and proj > 0.0:
            total_proj += proj
            any_proj = True

        spend_cell = compact_usd(spend) if spend > 0.0 else "-"
        tok_cell = compact_token_count(tokens) if tokens > 0 else "-"
        burn_cell = _style(f"{compact_usd(burn)}/hr", _ANSI_CYAN, color=color) if burn > 0.0 else "-"
        proj_cell = f"~{compact_usd(proj)}" if proj is not None and proj > 0.0 else "-"
        rows.append((label, window, left_cell, spend_cell, tok_cell, burn_cell, proj_cell, source))

    lines: list[str] = [_style(_format_timestamp_header(snapshot), _ANSI_BOLD, color=color)]
    if not rows:
        lines.append("No active 5-hour billing blocks.")
        return "\n".join(lines)

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], _visible_len(cell))

    def _pad(cell: str, width: int) -> str:
        return cell + (" " * max(0, width - _visible_len(cell)))

    header_line = "  ".join(_pad(_style(h, _ANSI_BOLD, color=color), widths[i]) for i, h in enumerate(headers))
    sep_line = "  ".join("-" * widths[i] for i in range(len(headers)))
    lines.append(header_line.rstrip())
    lines.append(_style(sep_line, _ANSI_DIM, color=color))
    for row in rows:
        lines.append("  ".join(_pad(row[i], widths[i]) for i in range(len(headers))).rstrip())

    if total_cost > 0.0:
        footer_parts = [f"Active 5h total: {compact_usd(total_cost)}"]
        if total_tokens > 0:
            footer_parts.append(f"{compact_token_count(total_tokens)} tok")
        if total_burn > 0.0:
            footer_parts.append(f"{compact_usd(total_burn)}/hr")
        if any_proj:
            footer_parts.append(f"~{compact_usd(total_proj)} proj")
        lines.append(_style(" · ".join(footer_parts), _ANSI_CYAN, color=color))

    return "\n".join(lines)


def format_blocks_statusline(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
    color: bool = False,
    now: dt.datetime | None = None,
) -> str:
    """Format active 5-hour billing blocks as a single compact statusline."""
    if not isinstance(snapshot, dict) or not snapshot:
        return "tallybar: no active 5h blocks"
    selected = _select_providers(snapshot, provider=provider)
    if not selected:
        safe_provider = _sanitize_terminal_text(provider) if provider else ""
        return f"tallybar: no active 5h blocks ({safe_provider})" if safe_provider else "tallybar: no active 5h blocks"
    ref_now = _resolve_now(now)
    segments: list[str] = []
    for key, pdata in selected:
        block = _provider_active_block(pdata, now=ref_now)
        if block is None:
            continue
        label = _sanitize_terminal_text(str(pdata.get("label") or "")) or _sanitize_terminal_text(key.title()) or "-"
        spend = _finite_float(block.get("cost")) or 0.0
        burn = _finite_float(block.get("burnRatePerHour")) or 0.0
        tokens = int(_finite_float(block.get("tokens")) or 0)
        left = _format_remaining_short(int(_finite_float(block.get("remainingMinutes")) or 0))
        if spend > 0.0:
            rate = f", {compact_usd(burn)}/hr" if burn > 0.0 else ""
            seg = f"{label} 5h {compact_usd(spend)} ({left} left{rate})"
        else:
            seg = f"{label} 5h {compact_token_count(tokens)} ({left} left)"
        segments.append(_style(seg, _ANSI_CYAN, color=color))
    if not segments:
        return "tallybar: no active 5h blocks"
    return " | ".join(segments)


def format_waybar(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
    now: dt.datetime | None = None,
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

    ref_now = _resolve_now(now)
    text = html.escape(format_statusline(snapshot, provider=provider, color=False, now=ref_now), quote=False)
    tooltip = f"<tt>{html.escape(format_table(snapshot, provider=provider, color=False, now=ref_now), quote=False)}</tt>"

    max_pct: float | None = None
    has_error = False
    has_stale = False
    has_incident = False
    for _, pdata in selected:
        status = _sanitize_terminal_text(str(pdata.get("status") or "unknown"))
        if status != "ok":
            has_error = True
        elif pdata.get("stale"):
            has_stale = True
        if has_active_incident(pdata):
            has_incident = True
        for lim in _primary_limits(pdata):
            pct = _finite_float(lim.get("percent"))
            if pct is not None and (max_pct is None or pct > max_pct):
                max_pct = pct

    diags = snapshot.get("diagnostics")
    has_fatal = isinstance(diags, dict) and bool(diags.get("fatal"))

    if has_fatal or (max_pct is not None and max_pct >= 90.0):
        css_class = "critical"
    elif has_error or has_stale or has_incident or (max_pct is not None and max_pct >= 75.0):
        css_class = "warning"
    else:
        css_class = "ok"

    payload = {
        "text": text,
        "tooltip": tooltip,
        "class": css_class,
    }
    if max_pct is not None:
        payload["percentage"] = display_percent(max(0.0, min(100.0, max_pct)))

    return json.dumps(payload, separators=(",", ":"), allow_nan=False)


def _format_usd_cell(value: Any) -> str:
    num = _finite_float(value)
    if num is None:
        return "-"
    return compact_usd(num)


def _format_token_cell(value: Any) -> str:
    num = _finite_float(value)
    if num is None or num < 0:
        return "-"
    return compact_token_count(int(num))


def _format_timestamp_value(ts_raw: Any) -> str | None:
    parsed = parse_timestamp(ts_raw)
    if parsed is not None:
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(ts_raw, str):
        clean = _sanitize_terminal_text(ts_raw)
        if clean:
            return clean
    return None


def _render_aligned_table(
    headers: tuple[str, ...],
    rows: Sequence[tuple[str, ...]],
    *,
    right_align: frozenset[int] = frozenset(),
    footer_row: tuple[str, ...] | None = None,
    color: bool = False,
) -> list[str]:
    """Render an aligned plain/ANSI table with optional right-aligned columns and footer."""
    widths = [len(h) for h in headers]
    all_rows = [*rows, footer_row] if footer_row is not None else rows
    for row in all_rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], _visible_len(cell))

    def _pad(cell: str, width: int, idx: int) -> str:
        pad_len = max(0, width - _visible_len(cell))
        if idx in right_align:
            return (" " * pad_len) + cell
        return cell + (" " * pad_len)

    header_line = "  ".join(
        _pad(_style(h, _ANSI_BOLD, color=color), widths[i], i) for i, h in enumerate(headers)
    )
    sep_line = "  ".join("-" * widths[i] for i in range(len(headers)))

    lines = [header_line.rstrip(), _style(sep_line, _ANSI_DIM, color=color)]
    for row in rows:
        line = "  ".join(_pad(row[i], widths[i], i) for i in range(len(headers)))
        lines.append(line.rstrip())

    if footer_row is not None:
        lines.append(_style(sep_line, _ANSI_DIM, color=color))
        styled_footer = "  ".join(
            _pad(_style(footer_row[i], _ANSI_CYAN, color=color), widths[i], i)
            for i in range(len(headers))
        )
        lines.append(styled_footer.rstrip())
    return lines


def _ordered_provider_entries(providers: Any) -> list[tuple[str, dict[str, Any]]]:
    if not isinstance(providers, dict) or not providers:
        return []
    ordered_keys: list[str] = []
    for key in _DEFAULT_PROVIDER_ORDER:
        if key in providers:
            ordered_keys.append(key)
    for key in providers:
        skey = str(key)
        if skey not in ordered_keys:
            ordered_keys.append(skey)
    return [(k, entry) for k in ordered_keys if isinstance((entry := providers.get(k)), dict)]


def _extract_type_tokens(tb: Any) -> tuple[int, int, int, int] | None:
    """Extract ``(input, output, cacheRead, cacheWrite)`` token counts from a single-window typeBreakdown."""
    if not isinstance(tb, dict) or not tb:
        return None
    found = False
    vals: list[int] = []
    for key in ("input", "output", "cacheRead", "cacheWrite"):
        slot = tb.get(key)
        if isinstance(slot, dict):
            raw = _finite_float(slot.get("tokens"))
            if raw is not None:
                found = True
                vals.append(max(0, int(raw)))
                continue
        vals.append(0)
    if not found:
        return None
    return (vals[0], vals[1], vals[2], vals[3])


def _provider_model_breakdown_rows(
    entry: dict[str, Any],
) -> list[tuple[str, float | None, float | None, float | None]]:
    """Merge per-model costs from 30d/7d/1d modelBreakdown arrays for a provider summary entry."""
    by_model: dict[str, list[float | None]] = {}
    order_keys: list[str] = []

    def _ingest(raw: Any, idx: int) -> None:
        if not isinstance(raw, list):
            return
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = _sanitize_terminal_text(str(item.get("model") or ""))
            if not name:
                continue
            cost = _finite_float(item.get("cost"))
            tok = _finite_float(item.get("tokens"))
            if (cost is None or cost <= 0.0) and (tok is None or tok <= 0.0):
                continue
            slot = by_model.get(name)
            if slot is None:
                slot = [None, None, None]
                by_model[name] = slot
                order_keys.append(name)
            if cost is not None:
                slot[idx] = max(0.0, cost)

    _ingest(entry.get("modelBreakdown"), 2)
    _ingest(entry.get("modelBreakdown7d"), 1)
    _ingest(entry.get("modelBreakdown1d"), 0)
    return [(name, by_model[name][0], by_model[name][1], by_model[name][2]) for name in order_keys]


def _row_model_breakdown_items(row: dict[str, Any]) -> list[tuple[str, int, float]]:
    """Extract sanitized ``(model, tokens, cost)`` items from a row or bucket's ``models`` list."""
    raw = row.get("models")
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, int, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = _sanitize_terminal_text(str(item.get("model") or ""))
        if not name:
            continue
        tok_raw = _finite_float(item.get("tokens"))
        cost_raw = _finite_float(item.get("cost"))
        tok = max(0, int(tok_raw)) if tok_raw is not None else 0
        cost = max(0.0, cost_raw) if cost_raw is not None else 0.0
        if tok > 0 or cost > 0.0:
            out.append((name, tok, cost))
    return out


def format_cost_table(
    export: dict[str, Any],
    *,
    color: bool = False,
    breakdown: bool = False,
    order: str | None = None,
) -> str:
    """Format a ``cost_export`` payload as aligned terminal table(s)."""
    if not isinstance(export, dict) or not export:
        return "No cost data available."

    degraded = bool(export.get("degraded"))
    ts_str = _format_timestamp_value(export.get("generatedAt"))
    title = f"TallyBar Cost Summary — {ts_str}" if ts_str else "TallyBar Cost Summary"
    if degraded:
        title += " (degraded)"

    lines: list[str] = [_style(title, _ANSI_BOLD, color=color)]

    ordered_providers = _ordered_provider_entries(export.get("providers"))
    if order == "asc":
        ordered_providers = sorted(
            ordered_providers,
            key=lambda kv: (_finite_float(kv[1].get("cost30d")) or 0.0, kv[0]),
        )
    elif order == "desc":
        ordered_providers = sorted(
            ordered_providers,
            key=lambda kv: (-(_finite_float(kv[1].get("cost30d")) or 0.0), kv[0]),
        )

    has_history = isinstance(export.get("history"), list)
    has_rows = isinstance(export.get("rows"), list)
    raw_project_filter = export.get("projectFilter")
    has_project_filter = isinstance(raw_project_filter, str) and bool(raw_project_filter.strip())
    clean_project_filter = _sanitize_terminal_text(raw_project_filter) if isinstance(raw_project_filter, str) else ""
    show_provider_summary = bool(ordered_providers) and not (has_project_filter and has_rows)

    if show_provider_summary:
        prov_type_splits: dict[str, tuple[int, int, int, int] | None] = {}
        show_type_cols = False
        if breakdown:
            for key, entry in ordered_providers:
                tb_raw = entry.get("typeBreakdown")
                tb_30d = tb_raw.get("30d") if isinstance(tb_raw, dict) else None
                parsed_tb = _extract_type_tokens(tb_30d)
                prov_type_splits[key] = parsed_tb
                if parsed_tb is not None:
                    show_type_cols = True

        headers: tuple[str, ...] = (
            ("Provider", "Today", "7d", "30d", "Burn/Day", "Est. Month", "Input", "Output", "Cache Read", "Cache Write")
            if show_type_cols
            else ("Provider", "Today", "7d", "30d", "Burn/Day", "Est. Month")
        )
        rows: list[tuple[str, ...]] = []
        sum_today = sum_7d = sum_30d = sum_burn = sum_proj = 0.0
        any_today = any_7d = any_30d = any_burn = any_proj = False
        sum_in = sum_out = sum_cr = sum_cw = 0

        for key, entry in ordered_providers:
            label = (_sanitize_terminal_text(key) or "unknown").title()
            if entry.get("stale"):
                label = f"{label} (stale)"
            c_today = _finite_float(entry.get("costToday"))
            c_7d = _finite_float(entry.get("cost7d"))
            c_30d = _finite_float(entry.get("cost30d"))
            c_burn = _finite_float(entry.get("burnRatePerDay"))
            c_proj = _finite_float(entry.get("projectedMonthlyCost"))
            if c_proj is None and c_burn is not None:
                c_proj = c_burn * 30.0

            if c_today is not None:
                sum_today += max(0.0, c_today)
                any_today = True
            if c_7d is not None:
                sum_7d += max(0.0, c_7d)
                any_7d = True
            if c_30d is not None:
                sum_30d += max(0.0, c_30d)
                any_30d = True
            if c_burn is not None:
                sum_burn += max(0.0, c_burn)
                any_burn = True
            if c_proj is not None:
                sum_proj += max(0.0, c_proj)
                any_proj = True

            base_cells: tuple[str, ...] = (
                label,
                _format_usd_cell(c_today),
                _format_usd_cell(c_7d),
                _format_usd_cell(c_30d),
                _format_usd_cell(c_burn),
                _format_usd_cell(c_proj),
            )
            if show_type_cols:
                tb_vals = prov_type_splits.get(key)
                if tb_vals is not None:
                    sum_in += tb_vals[0]
                    sum_out += tb_vals[1]
                    sum_cr += tb_vals[2]
                    sum_cw += tb_vals[3]
                    type_cells = (
                        _format_token_cell(tb_vals[0]),
                        _format_token_cell(tb_vals[1]),
                        _format_token_cell(tb_vals[2]),
                        _format_token_cell(tb_vals[3]),
                    )
                else:
                    type_cells = ("-", "-", "-", "-")
                rows.append((*base_cells, *type_cells))
            else:
                rows.append(base_cells)

            if breakdown:
                for m_name, m_1d, m_7d, m_30d in _provider_model_breakdown_rows(entry):
                    m_label = _style(f"  - {m_name}", _ANSI_DIM, color=color)
                    m_base = (
                        m_label,
                        _format_usd_cell(m_1d),
                        _format_usd_cell(m_7d),
                        _format_usd_cell(m_30d),
                        "-",
                        "-",
                    )
                    rows.append((*m_base, "", "", "", "") if show_type_cols else m_base)

        totals_raw = export.get("totals")
        totals = totals_raw if isinstance(totals_raw, dict) else {}
        t_30d = _finite_float(totals.get("cost30d"))
        if t_30d is None and any_30d:
            t_30d = sum_30d
        t_burn = _finite_float(totals.get("burnRatePerDay"))
        if t_burn is None and any_burn:
            t_burn = sum_burn
        t_proj = _finite_float(totals.get("projectedMonthlyCost"))
        if t_proj is None:
            t_proj = (t_burn * 30.0) if t_burn is not None else (sum_proj if any_proj else None)

        footer_base: tuple[str, ...] = (
            "Total",
            _format_usd_cell(sum_today if any_today else None),
            _format_usd_cell(sum_7d if any_7d else None),
            _format_usd_cell(t_30d),
            _format_usd_cell(t_burn),
            _format_usd_cell(t_proj),
        )
        footer = (
            (
                *footer_base,
                _format_token_cell(sum_in),
                _format_token_cell(sum_out),
                _format_token_cell(sum_cr),
                _format_token_cell(sum_cw),
            )
            if show_type_cols
            else footer_base
        )
        right_cols = frozenset(range(1, len(headers)))
        lines.extend(
            _render_aligned_table(
                headers,
                rows,
                right_align=right_cols,
                footer_row=footer,
                color=color,
            )
        )
    elif not has_history and not has_rows:
        lines.append("No cost data available.")

    if has_history:
        history = [r for r in export["history"] if isinstance(r, dict)]
        if order == "asc":
            history.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("provider") or "")))
        elif order == "desc":
            history.sort(key=lambda r: str(r.get("provider") or ""))
            history.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
        if show_provider_summary:
            lines.append("")
            lines.append(_style("History", _ANSI_BOLD, color=color))
        if not history:
            lines.append("No cost history for the selected date range.")
        else:
            hist_show_types = breakdown and any(
                _extract_type_tokens(item.get("typeBreakdown")) is not None for item in history
            )
            hist_rows: list[tuple[str, ...]] = []
            tot_tokens = 0
            tot_cost = 0.0
            h_in = h_out = h_cr = h_cw = 0
            for item in history:
                tok = _finite_float(item.get("tokens"))
                cost = _finite_float(item.get("cost_usd"))
                if tok is not None and tok > 0:
                    tot_tokens += int(tok)
                if cost is not None and cost > 0:
                    tot_cost += cost
                date_cell = _sanitize_terminal_text(str(item.get("date") or "")) or "-"
                prov_cell = (_sanitize_terminal_text(str(item.get("provider") or "")) or "-").title()
                tok_cell = _format_token_cell(tok if tok is not None else 0)
                cost_cell = _format_usd_cell(cost if cost is not None else 0.0)
                if hist_show_types:
                    tb_vals = _extract_type_tokens(item.get("typeBreakdown"))
                    if tb_vals is not None:
                        h_in += tb_vals[0]
                        h_out += tb_vals[1]
                        h_cr += tb_vals[2]
                        h_cw += tb_vals[3]
                        t_cells = (
                            _format_token_cell(tb_vals[0]),
                            _format_token_cell(tb_vals[1]),
                            _format_token_cell(tb_vals[2]),
                            _format_token_cell(tb_vals[3]),
                        )
                    else:
                        t_cells = ("-", "-", "-", "-")
                    hist_rows.append((date_cell, prov_cell, *t_cells, tok_cell, cost_cell))
                else:
                    hist_rows.append((date_cell, prov_cell, tok_cell, cost_cell))
                if breakdown:
                    for m_name, m_tok, m_cost in _row_model_breakdown_items(item):
                        m_label = _style(f"  - {m_name}", _ANSI_DIM, color=color)
                        if hist_show_types:
                            hist_rows.append(
                                ("", m_label, "", "", "", "", _format_token_cell(m_tok), _format_usd_cell(m_cost))
                            )
                        else:
                            hist_rows.append(("", m_label, _format_token_cell(m_tok), _format_usd_cell(m_cost)))

            if hist_show_types:
                h_headers: tuple[str, ...] = ("Date", "Provider", "Input", "Output", "Cache Read", "Cache Write", "Tokens", "Cost")
                h_right = frozenset({2, 3, 4, 5, 6, 7})
                h_footer: tuple[str, ...] = (
                    "Total",
                    "",
                    _format_token_cell(h_in),
                    _format_token_cell(h_out),
                    _format_token_cell(h_cr),
                    _format_token_cell(h_cw),
                    compact_token_count(tot_tokens),
                    compact_usd(tot_cost),
                )
            else:
                h_headers = ("Date", "Provider", "Tokens", "Cost")
                h_right = frozenset({2, 3})
                h_footer = ("Total", "", compact_token_count(tot_tokens), compact_usd(tot_cost))
            lines.extend(
                _render_aligned_table(
                    h_headers,
                    hist_rows,
                    right_align=h_right,
                    footer_row=h_footer,
                    color=color,
                )
            )

    if has_rows:
        grouped_rows = [r for r in export["rows"] if isinstance(r, dict)]
        group_by = _sanitize_terminal_text(str(export.get("groupBy") or "")) or "provider"
        if order in ("asc", "desc"):
            if group_by in ("project", "session"):
                if order == "asc":
                    grouped_rows.sort(
                        key=lambda r: (
                            _finite_float(r.get("cost_usd")) or 0.0,
                            _finite_float(r.get("tokens")) or 0.0,
                            str(r.get("provider") or ""),
                            str(r.get("project") or ""),
                            str(r.get("session") or r.get("path") or ""),
                        )
                    )
                else:
                    grouped_rows.sort(
                        key=lambda r: (
                            -(_finite_float(r.get("cost_usd")) or 0.0),
                            -(_finite_float(r.get("tokens")) or 0.0),
                            str(r.get("provider") or ""),
                            str(r.get("project") or ""),
                            str(r.get("session") or r.get("path") or ""),
                        )
                    )
            else:
                if order == "asc":
                    grouped_rows.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("provider") or "")))
                else:
                    grouped_rows.sort(key=lambda r: str(r.get("provider") or ""))
                    grouped_rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
        if show_provider_summary:
            lines.append("")
        subtitle = f"Breakdown by {group_by}"
        if clean_project_filter:
            subtitle += f" (filter: {clean_project_filter})"
        lines.append(_style(subtitle, _ANSI_BOLD, color=color))
        if not grouped_rows:
            lines.append("No matching cost rows.")
        else:
            row_show_types = breakdown and any(
                _extract_type_tokens(item.get("typeBreakdown")) is not None for item in grouped_rows
            )
            tot_tokens = 0
            tot_cost = 0.0
            g_in = g_out = g_cr = g_cw = 0
            rendered_rows: list[tuple[str, ...]] = []
            for item in grouped_rows:
                tok = _finite_float(item.get("tokens"))
                cost = _finite_float(item.get("cost_usd"))
                if tok is not None and tok > 0:
                    tot_tokens += int(tok)
                if cost is not None and cost > 0:
                    tot_cost += cost
                tok_cell = _format_token_cell(tok if tok is not None else 0)
                cost_cell = _format_usd_cell(cost if cost is not None else 0.0)
                prov_cell = (_sanitize_terminal_text(str(item.get("provider") or "")) or "-").title()
                if row_show_types:
                    tb_vals = _extract_type_tokens(item.get("typeBreakdown"))
                    if tb_vals is not None:
                        g_in += tb_vals[0]
                        g_out += tb_vals[1]
                        g_cr += tb_vals[2]
                        g_cw += tb_vals[3]
                        rt_cells: tuple[str, ...] = (
                            _format_token_cell(tb_vals[0]),
                            _format_token_cell(tb_vals[1]),
                            _format_token_cell(tb_vals[2]),
                            _format_token_cell(tb_vals[3]),
                        )
                    else:
                        rt_cells = ("-", "-", "-", "-")
                else:
                    rt_cells = ()

                if group_by == "project":
                    proj_cell = (
                        _sanitize_terminal_text(str(item.get("project") or ""))
                        or _sanitize_terminal_text(str(item.get("path") or ""))
                        or "-"
                    )
                    rendered_rows.append((prov_cell, proj_cell, *rt_cells, tok_cell, cost_cell))
                elif group_by == "session":
                    rendered_rows.append((
                        prov_cell,
                        _sanitize_terminal_text(str(item.get("project") or "")) or "-",
                        _sanitize_terminal_text(str(item.get("session") or "")) or "-",
                        *rt_cells,
                        tok_cell,
                        cost_cell,
                    ))
                else:
                    rendered_rows.append((
                        _sanitize_terminal_text(str(item.get("date") or "")) or "-",
                        prov_cell,
                        *rt_cells,
                        tok_cell,
                        cost_cell,
                    ))

                if breakdown:
                    empty_t = ("", "", "", "") if row_show_types else ()
                    for m_name, m_tok, m_cost in _row_model_breakdown_items(item):
                        m_label = _style(f"  - {m_name}", _ANSI_DIM, color=color)
                        if group_by == "session":
                            rendered_rows.append(("", "", m_label, *empty_t, _format_token_cell(m_tok), _format_usd_cell(m_cost)))
                        else:
                            rendered_rows.append(("", m_label, *empty_t, _format_token_cell(m_tok), _format_usd_cell(m_cost)))

            type_hdrs = ("Input", "Output", "Cache Read", "Cache Write") if row_show_types else ()
            type_ftr = (
                (_format_token_cell(g_in), _format_token_cell(g_out), _format_token_cell(g_cr), _format_token_cell(g_cw))
                if row_show_types
                else ()
            )
            if group_by == "project":
                g_headers: tuple[str, ...] = ("Provider", "Project", *type_hdrs, "Tokens", "Cost")
                g_right = frozenset(range(2, len(g_headers)))
                g_footer: tuple[str, ...] = ("Total", "", *type_ftr, compact_token_count(tot_tokens), compact_usd(tot_cost))
            elif group_by == "session":
                g_headers = ("Provider", "Project", "Session", *type_hdrs, "Tokens", "Cost")
                g_right = frozenset(range(3, len(g_headers)))
                g_footer = ("Total", "", "", *type_ftr, compact_token_count(tot_tokens), compact_usd(tot_cost))
            else:
                g_headers = ("Date", "Provider", *type_hdrs, "Tokens", "Cost")
                g_right = frozenset(range(2, len(g_headers)))
                g_footer = ("Total", "", *type_ftr, compact_token_count(tot_tokens), compact_usd(tot_cost))

            lines.extend(
                _render_aligned_table(
                    g_headers,
                    rendered_rows,
                    right_align=g_right,
                    footer_row=g_footer,
                    color=color,
                )
            )

    if degraded:
        reason = _sanitize_terminal_text(str(export.get("degradedReason") or "").replace("_", " ")) or "scan incomplete"
        warning = f"Warning: Cost scan degraded ({reason}) — totals may be incomplete or stale."
        lines.append(_style(warning, _ANSI_RED, color=color))

    return "\n".join(lines)


def format_cost_history_table(
    result: dict[str, Any],
    *,
    color: bool = False,
    breakdown: bool = False,
    order: str | None = None,
) -> str:
    """Format a ``query_cost_history`` payload as an aligned terminal table."""
    if not isinstance(result, dict) or not result:
        return "No cost history available."

    if result.get("ok") is False:
        err = _sanitize_terminal_text(str(result.get("error") or "")) or "unknown error"
        return _style(f"Error: {err}", _ANSI_RED, color=color)

    prov = (_sanitize_terminal_text(str(result.get("provider") or "")) or "unknown").title()
    mode = (_sanitize_terminal_text(str(result.get("mode") or "")) or "week").lower()
    p_start = _sanitize_terminal_text(str(result.get("periodStart") or ""))
    p_end = _sanitize_terminal_text(str(result.get("periodEnd") or ""))
    anchor = _sanitize_terminal_text(str(result.get("date") or ""))
    if p_start and p_end:
        period_desc = p_start if p_start == p_end else f"{p_start} to {p_end}"
    else:
        period_desc = anchor or "unknown period"

    flags: list[str] = []
    if result.get("fromArchive"):
        flags.append("archive")
    if result.get("partial"):
        flags.append("partial")
    flag_suffix = f" [{', '.join(flags)}]" if flags else ""

    header = f"TallyBar Cost History — {prov} ({mode}: {period_desc}){flag_suffix}"
    lines: list[str] = [_style(header, _ANSI_BOLD, color=color)]

    raw_buckets = result.get("buckets")
    buckets = [b for b in raw_buckets if isinstance(b, dict)] if isinstance(raw_buckets, list) else []
    if mode == "month":
        buckets = [b for b in buckets if b.get("inMonth") is not False]

    def _bucket_tokens(b: dict[str, Any]) -> int:
        val = _finite_float(b.get("tokens"))
        return max(0, int(val)) if val is not None else 0

    def _bucket_cost(b: dict[str, Any]) -> float:
        val = _finite_float(b.get("cost"))
        return max(0.0, val) if val is not None else 0.0

    t_tok_raw = _finite_float(result.get("totalTokens"))
    total_tokens = max(0, int(t_tok_raw)) if t_tok_raw is not None else sum(_bucket_tokens(b) for b in buckets)
    t_cost_raw = _finite_float(result.get("totalCost"))
    total_cost = max(0.0, t_cost_raw) if t_cost_raw is not None else sum(_bucket_cost(b) for b in buckets)

    active_buckets = [b for b in buckets if _bucket_tokens(b) > 0 or _bucket_cost(b) > 0.0]

    if total_tokens == 0 and total_cost == 0.0 and not active_buckets:
        lines.append("No usage recorded for this period.")
    else:
        display_buckets = list(buckets) if (mode == "week" and buckets) else list(active_buckets)
        if order in ("asc", "desc") and display_buckets:
            reverse = order == "desc"
            if mode == "day":
                display_buckets.sort(key=lambda b: int(b.get("hour", 0)), reverse=reverse)
            else:
                display_buckets.sort(key=lambda b: str(b.get("date") or ""), reverse=reverse)
        if display_buckets:
            show_type_cols = breakdown and any(
                _extract_type_tokens(b.get("typeBreakdown")) is not None for b in display_buckets
            )
            b_in = b_out = b_cr = b_cw = 0
            type_hdrs = ("Input", "Output", "Cache Read", "Cache Write") if show_type_cols else ()
            empty_t = ("", "", "", "") if show_type_cols else ()
            b_rows: list[tuple[str, ...]] = []

            for b in display_buckets:
                if show_type_cols:
                    tb_vals = _extract_type_tokens(b.get("typeBreakdown"))
                    if tb_vals is not None:
                        b_in += tb_vals[0]
                        b_out += tb_vals[1]
                        b_cr += tb_vals[2]
                        b_cw += tb_vals[3]
                        bt_cells: tuple[str, ...] = (
                            _format_token_cell(tb_vals[0]),
                            _format_token_cell(tb_vals[1]),
                            _format_token_cell(tb_vals[2]),
                            _format_token_cell(tb_vals[3]),
                        )
                    else:
                        bt_cells = ("-", "-", "-", "-")
                else:
                    bt_cells = ()

                if mode == "day":
                    b_rows.append((
                        _sanitize_terminal_text(str(b.get("label") or "")) or f"{int(b.get('hour', 0)):02d}:00",
                        *bt_cells,
                        compact_token_count(_bucket_tokens(b)),
                        compact_usd(_bucket_cost(b)),
                    ))
                elif mode == "week":
                    b_rows.append((
                        _sanitize_terminal_text(str(b.get("date") or "")) or "-",
                        _sanitize_terminal_text(str(b.get("day") or "")) or "-",
                        *bt_cells,
                        compact_token_count(_bucket_tokens(b)),
                        compact_usd(_bucket_cost(b)),
                    ))
                else:
                    b_rows.append((
                        _sanitize_terminal_text(str(b.get("date") or "")) or "-",
                        *bt_cells,
                        compact_token_count(_bucket_tokens(b)),
                        compact_usd(_bucket_cost(b)),
                    ))

                if breakdown:
                    for bm_name, bm_tok, bm_cost in _row_model_breakdown_items(b):
                        bm_label = _style(f"  - {bm_name}", _ANSI_DIM, color=color)
                        if mode == "week":
                            b_rows.append((
                                bm_label,
                                "",
                                *empty_t,
                                compact_token_count(bm_tok),
                                compact_usd(bm_cost),
                            ))
                        else:
                            b_rows.append((
                                bm_label,
                                *empty_t,
                                compact_token_count(bm_tok),
                                compact_usd(bm_cost),
                            ))

            if show_type_cols:
                top_tb = _extract_type_tokens(result.get("typeBreakdown"))
                if top_tb is not None:
                    ftr_t: tuple[str, ...] = (
                        _format_token_cell(top_tb[0]),
                        _format_token_cell(top_tb[1]),
                        _format_token_cell(top_tb[2]),
                        _format_token_cell(top_tb[3]),
                    )
                else:
                    ftr_t = (
                        _format_token_cell(b_in),
                        _format_token_cell(b_out),
                        _format_token_cell(b_cr),
                        _format_token_cell(b_cw),
                    )
            else:
                ftr_t = ()

            if mode == "day":
                b_headers: tuple[str, ...] = ("Hour", *type_hdrs, "Tokens", "Cost")
                b_right = frozenset(range(1, len(b_headers)))
                b_footer: tuple[str, ...] = ("Total", *ftr_t, compact_token_count(total_tokens), compact_usd(total_cost))
            elif mode == "week":
                b_headers = ("Date", "Day", *type_hdrs, "Tokens", "Cost")
                b_right = frozenset(range(2, len(b_headers)))
                b_footer = ("Total", "", *ftr_t, compact_token_count(total_tokens), compact_usd(total_cost))
            else:
                b_headers = ("Date", *type_hdrs, "Tokens", "Cost")
                b_right = frozenset(range(1, len(b_headers)))
                b_footer = ("Total", *ftr_t, compact_token_count(total_tokens), compact_usd(total_cost))

            lines.extend(
                _render_aligned_table(
                    b_headers,
                    b_rows,
                    right_align=b_right,
                    footer_row=b_footer,
                    color=color,
                )
            )
        else:
            summary = f"Total: {compact_token_count(total_tokens)} tokens, {compact_usd(total_cost)}"
            lines.append(_style(summary, _ANSI_CYAN, color=color))

    raw_models = result.get("models")
    models = [m for m in raw_models if isinstance(m, dict)] if isinstance(raw_models, list) else []
    if models:
        lines.append("")
        lines.append(_style("Top models", _ANSI_BOLD, color=color))
        model_rows: list[tuple[str, ...]] = []
        for m in models:
            m_name = _sanitize_terminal_text(str(m.get("model") or "")) or "unknown"
            m_tok = _finite_float(m.get("tokens"))
            m_cost = _finite_float(m.get("cost"))
            model_rows.append((
                m_name,
                _format_token_cell(m_tok if m_tok is not None else 0),
                _format_usd_cell(m_cost if m_cost is not None else 0.0),
            ))
        lines.extend(
            _render_aligned_table(
                ("Model", "Tokens", "Cost"),
                model_rows,
                right_align=frozenset({1, 2}),
                color=color,
            )
        )

    return "\n".join(lines)


def _doctor_status_badge(status: Any, *, color: bool) -> str:
    clean = _sanitize_terminal_text(str(status or "warn")).lower()
    if clean == "pass":
        return _style("[PASS]", _ANSI_GREEN, color=color)
    if clean == "fail":
        return _style("[FAIL]", _ANSI_RED, color=color)
    return _style("[WARN]", _ANSI_YELLOW, color=color)


def _doctor_detail_cell(item: dict[str, Any]) -> str:
    detail = _sanitize_terminal_text(str(item.get("detail") or ""))
    hint = _sanitize_terminal_text(str(item.get("hint") or ""))
    if detail and hint:
        return f"{detail} — {hint}"
    return detail or hint or "-"


def format_doctor_table(
    report: dict[str, Any],
    *,
    color: bool = False,
) -> str:
    """Format a ``build_doctor_report`` payload as grouped, aligned terminal tables."""
    if not isinstance(report, dict) or not report:
        return "No diagnostic report available."

    ts_str = _format_timestamp_value(report.get("timestamp"))
    version = _sanitize_terminal_text(str(report.get("version") or ""))
    header_parts = ["TallyBar Doctor"]
    if ts_str:
        header_parts.append(ts_str)
    title = " — ".join(header_parts)
    if report.get("ok") is False:
        title += " (blocking issues found)"
    lines: list[str] = [_style(title, _ANSI_BOLD, color=color)]
    if version:
        lines.append(_style(version, _ANSI_DIM, color=color))

    def _append_section(heading: str, col0: str, raw_items: Any) -> None:
        items = [it for it in raw_items if isinstance(it, dict)] if isinstance(raw_items, list) else []
        lines.append("")
        lines.append(_style(heading, _ANSI_BOLD, color=color))
        if not items:
            lines.append("No checks reported.")
            return
        rows: list[tuple[str, ...]] = []
        for item in items:
            name = (
                _sanitize_terminal_text(str(item.get("label") or ""))
                or _sanitize_terminal_text(str(item.get("name") or ""))
                or "-"
            )
            badge = _doctor_status_badge(item.get("status"), color=color)
            detail = _doctor_detail_cell(item)
            rows.append((name, badge, detail))
        lines.extend(_render_aligned_table((col0, "Status", "Details"), rows, color=color))

    _append_section("System Tools", "Tool", report.get("systemTools"))
    _append_section("Keyring and Browsers", "Check", report.get("keyringAndBrowsers"))
    _append_section("Providers", "Provider", report.get("providers"))
    _append_section("Integrations", "Hook", report.get("integrations"))
    _append_section("Pricing", "Check", report.get("pricing"))

    summary = report.get("summary")
    if isinstance(summary, dict):
        n_pass = int(_finite_float(summary.get("pass")) or 0)
        n_warn = int(_finite_float(summary.get("warn")) or 0)
        n_fail = int(_finite_float(summary.get("fail")) or 0)
        lines.append("")
        summary_text = f"Summary: {n_pass} pass, {n_warn} warn, {n_fail} fail"
        tone = _ANSI_RED if n_fail > 0 else (_ANSI_YELLOW if n_warn > 0 else _ANSI_GREEN)
        lines.append(_style(summary_text, tone, color=color))

    fatal = report.get("fatal")
    if isinstance(fatal, str) and fatal.strip():
        clean_fatal = _sanitize_terminal_text(fatal)
        if clean_fatal:
            lines.append(_style(f"Fatal: {clean_fatal}", _ANSI_RED, color=color))

    return "\n".join(lines)


def format_snapshot(
    snapshot: dict[str, Any],
    fmt: str,
    *,
    provider: str | None = None,
    color: bool = False,
    now: dt.datetime | None = None,
) -> str:
    """Dispatch a telemetry snapshot to the requested CLI formatter."""
    if fmt == "table":
        return format_table(snapshot, provider=provider, color=color, now=now)
    if fmt == "statusline":
        return format_statusline(snapshot, provider=provider, color=color, now=now)
    if fmt == "waybar":
        return format_waybar(snapshot, provider=provider, now=now)
    raise ValueError(f"unsupported CLI format: {fmt!r}")
