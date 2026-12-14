"""Pure parsing helpers for provider telemetry.

These functions take already-fetched payloads and return the normalized
``{label, percent, reset, unit}`` shape consumed by the QML UI. Keeping them
isolated from the I/O layer in backend.py lets them be unit-tested without
hitting cookie stores, subprocesses, or the network.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from typing import Any

# Strip ANSI/ECMA-48 escape sequences (CSI, OSC, DCS/SOS/PM/APC, 2-byte/nF ESC)
# including 8-bit C1 introducers and unterminated string sequences before removing
# remaining C0/C1 control code points.
_TERMINAL_ESCAPE_RE = re.compile(
    r"(?:"
    r"\x1b\[[0-?]*[ -/]*(?:[@-~]|$)"
    r"|\x9b[0-?]*[ -/]*(?:[@-~]|$)"
    r"|(?:\x1b\]|\x9d).*?(?:\x07|\x1b\\|\x9c|$)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f]).*?(?:\x1b\\|\x9c|$)"
    r"|\x1b[ -/]*[0-~]"
    r")",
    re.DOTALL,
)
_WHITESPACE_CTRL_RE = re.compile(r"[\t\n\x0b\x0c\r]+")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def sanitize_terminal_text(value: str) -> str:
    """Strip ANSI escape sequences and C0/C1 control characters while preserving UTF-8 text."""
    cleaned = _TERMINAL_ESCAPE_RE.sub("", value)
    cleaned = _WHITESPACE_CTRL_RE.sub(" ", cleaned)
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
    return " ".join(cleaned.split())


def as_dict(value: Any, default: Any = None) -> dict[str, Any]:
    """Narrow an arbitrary payload value to a dict.

    Returns ``value`` when it is a dict, else ``default`` when THAT is a dict,
    else ``{}``.
    """
    if isinstance(value, dict):
        return value
    if isinstance(default, dict):
        return default
    return {}


def relative_reset(value: str, now: dt.datetime | None = None) -> str:
    if not value:
        return ""
    try:
        reset = dt.datetime.fromisoformat(value)
    except Exception:
        return sanitize_terminal_text(value)
    ref_now = dt.datetime.now(dt.UTC) if now is None else now
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=dt.UTC)
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=dt.UTC)
    seconds = int((reset - ref_now).total_seconds())
    if seconds <= 0:
        return "Reset due"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"Resets in {days}d {hours}h"
    if hours:
        return f"Resets in {hours}h {minutes}m"
    return f"Resets in {minutes}m"


def first_number(data: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = data.get(key)
        # isinstance(True, int) is True: a boolean flag must not read as 1.0/0.0.
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def parse_claude_credit_balance(data: Any) -> dict[str, Any] | None:
    """Parse Claude's prepaid credits payload.

    ``/api/organizations/{org_id}/prepaid/credits`` returns currency amounts in
    cents, including the top-level ``amount`` used by the Console billing page.
    """
    if not isinstance(data, dict):
        return None
    amount_cents = first_number(data, ("amount", "remaining_amount_cents", "remainingAmountCents"))
    if amount_cents is None:
        return None
    currency = str(data.get("currency") or data.get("currency_code") or data.get("currencyCode") or "USD").upper()
    return {
        "label": "Usage credits",
        "amount": amount_cents / 100.0,
        "currency": currency,
        "source": "claude-prepaid-credits",
    }


def claude_org_ids(organizations: Any) -> list[str]:
    if isinstance(organizations, dict):
        candidates = organizations.get("organizations") or organizations.get("data") or organizations.get("items") or []
    else:
        candidates = organizations
    ids: list[str] = []
    if isinstance(candidates, list):
        for item in candidates:
            if not isinstance(item, dict):
                continue
            value = item.get("uuid") or item.get("id") or item.get("organization_uuid")
            if value and str(value) not in ids:
                ids.append(str(value))
    return ids


# Most-specific-first: "enterprise-pro" is Enterprise, "max_plus" is Max, etc.
_TIER_KEYWORDS = (("enterprise", "Enterprise"), ("team", "Team"), ("ultra", "Ultra"),
                  ("max", "Max"), ("plus", "Plus"), ("pro", "Pro"), ("free", "Free"))


def normalize_tier(value: Any) -> str:
    """Canonical display name for a plan/tier string, or "" when no keyword matches.
    The ONE keyword ladder shared by the Claude (parse_claude_tier) and Codex
    (run_codex_rpc planType) tier parsers, so the two can't drift. NOT for
    Antigravity's userTier ids — those map to Google-branded names
    ("Google AI Ultra") in accounting.antigravity_user_tier."""
    if not isinstance(value, str):
        return ""
    normalized = value.strip().lower().replace("-", "_")
    for keyword, label in _TIER_KEYWORDS:
        if keyword in normalized:
            return label
    return ""


# Anthropic renamed its plans on 2026-10-30 (Max 5x → Max, Max 20x → Ultra) but kept the
# old internal ids (rate_limit_tier "default_claude_max_20x", subscriptionType "max").
_CLAUDE_LEGACY_PLAN_IDS = ((re.compile(r"max[ _]?20x"), "Ultra"), (re.compile(r"max[ _]?5x"), "Max"))
# Verified Ultra accounts have no 5-hour window, so five_hour: null is not an idle session there.
CLAUDE_PLANS_WITHOUT_SESSION = frozenset({"Ultra"})


def claude_plan_name(value: Any) -> str:
    """Current display name for a Claude plan id or label, "" when unrecognized."""
    if not isinstance(value, str):
        return ""
    lowered = value.strip().lower()
    for pattern, label in _CLAUDE_LEGACY_PLAN_IDS:
        if pattern.search(lowered):
            return label
    return normalize_tier(value)


def parse_claude_tier(organizations: Any) -> str:
    if isinstance(organizations, dict):
        candidates = organizations.get("organizations") or organizations.get("data") or organizations.get("items") or []
    else:
        candidates = organizations
    if not isinstance(candidates, list):
        return ""

    # claude.ai's own plan name wins over the internal ids, in any org that has one.
    for item in candidates:
        if isinstance(item, dict):
            for key in ("plan_display_name", "planDisplayName"):
                tier = claude_plan_name(item.get(key))
                if tier:
                    return tier
    for item in candidates:
        if not isinstance(item, dict):
            continue
        for key in ("rate_limit_tier", "rateLimitTier", "tier", "plan", "subscription", "subscription_tier"):
            tier = claude_plan_name(item.get(key))
            if tier:
                return tier
    return ""


def google_timestamp_iso(value: Any) -> str:
    if not isinstance(value, list) or not value:
        return ""
    if isinstance(value[0], list):
        value = value[0]
    if not value:
        return ""
    try:
        seconds = float(value[0])
        nanos = float(value[1]) if len(value) > 1 and isinstance(value[1], (int, float)) else 0.0
        reset = dt.datetime.fromtimestamp(seconds + nanos / 1_000_000_000.0, tz=dt.UTC)
    except Exception:
        return ""
    return reset.isoformat()


def normalize_reset_iso(value: Any) -> str:
    if not value:
        return ""
    try:
        reset = dt.datetime.fromisoformat(str(value))
    except Exception:
        return ""
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=dt.UTC)
    return reset.astimezone(dt.UTC).isoformat()


def short_duration(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    if total_seconds < 60:
        return "now"
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


MIN_PROJECTION_ELAPSED_FRACTION = 0.05
# A burn rate read from a few minutes or a couple of percent of a window swings wildly, so the
# plain-words forecast waits for both. → tests/test_parsers.py::test_session_forecast_waits_for_enough_data
FORECAST_MIN_ELAPSED_SECONDS = 900.0
FORECAST_MIN_PERCENT = 2.0


def epoch_to_utc(value: Any) -> dt.datetime | None:
    """Epoch seconds or milliseconds (a value above 1e11 is ms) -> UTC datetime; None if unparseable."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    seconds = float(value) / 1000.0 if value > 1e11 else float(value)
    try:
        return dt.datetime.fromtimestamp(seconds, tz=dt.UTC)
    except (ValueError, OverflowError, OSError):
        return None


def usage_pace_detail(percent: float, reset_iso: str, window_minutes: int) -> dict[str, Any]:
    if not reset_iso or window_minutes <= 0:
        return {}
    try:
        reset = dt.datetime.fromisoformat(reset_iso)
    except Exception:
        return {}
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=dt.UTC)
    now = dt.datetime.now(dt.UTC)
    duration_seconds = float(window_minutes) * 60.0
    time_until_reset = (reset - now).total_seconds()
    if time_until_reset <= 0 or time_until_reset > duration_seconds:
        return {}

    elapsed = max(0.0, min(duration_seconds, duration_seconds - time_until_reset))
    actual = max(0.0, min(100.0, float(percent)))
    if elapsed == 0 and actual > 0:
        return {}
    expected = max(0.0, min(100.0, elapsed / duration_seconds * 100.0))
    delta = actual - expected
    abs_delta = abs(delta)

    delta_pct = int(round(abs_delta))
    if abs_delta <= 2:
        pace_state = "on-pace"
        left = "On pace"
        pace_percent = None
    elif delta >= 0:
        pace_state = "deficit"
        left = f"{delta_pct}% in deficit"
        pace_percent = expected
    else:
        pace_state = "reserve"
        left = f"{delta_pct}% in reserve"
        pace_percent = expected

    right = ""
    runout_kind = ""
    runout_seconds: int | None = None
    if elapsed < duration_seconds * MIN_PROJECTION_ELAPSED_FRACTION:
        pass  # too little of the window has passed for a stable run-out estimate
    elif elapsed > 0 and actual > 0:
        rate = actual / elapsed
        if rate > 0:
            seconds_until_empty = max(0.0, 100.0 - actual) / rate
            if seconds_until_empty >= time_until_reset:
                runout_kind = "lasts"
                right = "Lasts to reset"
            else:
                runout_kind = "runs-out"
                runout_seconds = max(0, int(seconds_until_empty))
                right = f"Runs out in {short_duration(seconds_until_empty)}"
    elif elapsed > 0 and actual == 0:
        runout_kind = "lasts"
        right = "Lasts to reset"

    detail: dict[str, Any] = {
        "resetAt": reset_iso,
        "windowMinutes": window_minutes,
        "detailLeftText": left,
        "paceState": pace_state,
        "paceDeltaPercent": delta_pct,
        "paceOnTop": actual <= expected,
    }
    if right:
        detail["detailRightText"] = right
        detail["runoutKind"] = runout_kind
        if runout_seconds is not None:
            detail["runoutSeconds"] = runout_seconds
        if elapsed >= FORECAST_MIN_ELAPSED_SECONDS and actual >= FORECAST_MIN_PERCENT:
            detail["forecastText"] = right
            detail["forecastReady"] = True
    if pace_percent is not None:
        detail["pacePercent"] = max(0.0, min(100.0, pace_percent))
    return detail


def add_pace_detail(limit: dict[str, Any], reset_iso: str, window_minutes: int) -> dict[str, Any]:
    limit.update(usage_pace_detail(float(limit.get("percent") or 0.0), reset_iso, window_minutes))
    return limit


def parse_batchexecute_payload(text: str, rpc_id: str) -> Any:
    stripped = text.lstrip(")]}'\n ")
    for line in stripped.splitlines():
        line = line.strip()
        if not line.startswith("[["):
            continue
        try:
            rows = json.loads(line)
        except Exception:
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not (isinstance(row, list) and len(row) >= 3):
                continue
            if row[0] == "wrb.fr" and row[1] == rpc_id and isinstance(row[2], str):
                try:
                    return json.loads(row[2])
                except json.JSONDecodeError:
                    continue
    return None


def parse_google_one_credits(data: Any) -> dict[str, Any] | None:
    """Parse the Google One AI credit balance from the DrWK4 RPC response.

    Expected inner payload structure:
        [[[null,[],[]],[null,[]],null,[[credits,[sec,nanos]]],[sec,nanos]],null,true,true]

    Field locations:
        credits     -> inner[3][0][0]
        expiration  -> inner[3][0][1]  ([seconds, nanos]), with inner[4] as a fallback
    """
    try:
        if not isinstance(data, list) or not data:
            return None
        inner = data[0] if isinstance(data[0], list) else data
        if not isinstance(inner, list) or len(inner) < 4:
            return None
        credit_pool = inner[3]
        if not isinstance(credit_pool, list) or not credit_pool:
            return None
        first_pool = credit_pool[0]
        if not isinstance(first_pool, list) or not first_pool:
            return None
        credits = first_pool[0]
        if not isinstance(credits, (int, float)) or isinstance(credits, bool):
            return None
        if not math.isfinite(credits):
            return None
        expiration_ts = first_pool[1] if len(first_pool) > 1 else None
        if not expiration_ts and len(inner) > 4:
            expiration_ts = inner[4]
        expiration_iso = google_timestamp_iso(expiration_ts) if expiration_ts else ""
        return {
            "credits": int(credits),
            "expiration": expiration_iso,
        }
    except (IndexError, TypeError):
        return None


def parse_gemini_usage_info(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        return []
    labels = {
        1: "Session",
        2: "Weekly",
    }
    windows: list[tuple[int, dict[str, Any]]] = []
    for entry in data[1]:
        if not isinstance(entry, list) or len(entry) < 4:
            continue
        window = entry[2]
        # window is the numeric window code (1=Session, 2=Weekly). Guard it before
        # labels.get(): an unhashable value (list/dict) from a malformed payload would
        # raise TypeError and drop the whole Gemini provider row to a parse error.
        if not isinstance(window, (int, float)) or isinstance(window, bool):
            continue
        label = labels.get(int(window))
        if not label:
            continue
        usage_fraction = entry[1]
        if not isinstance(usage_fraction, (int, float)):
            continue
        reset_iso = google_timestamp_iso(entry[3])
        percent = max(0.0, min(100.0, float(usage_fraction) * 100.0))
        limit = {
            "label": label,
            "percent": percent,
            "reset": relative_reset(reset_iso),
            "unit": "%",
        }
        if reset_iso:
            add_pace_detail(limit, reset_iso, 300 if window == 1 else 10080)
        windows.append(
            (
                int(window),
                limit,
            )
        )
    return [limit for _, limit in sorted(windows, key=lambda item: item[0])]


def _build_claude_limit_row(
    label: str,
    percent: float,
    window: dict[str, Any],
    window_minutes: int,
    *,
    reset_fallback: Any = None,
) -> dict[str, Any]:
    reset = str(
        window.get("resets_at")
        or window.get("reset_at")
        or window.get("resetAt")
        or reset_fallback
        or ""
    )
    return add_pace_detail(
        {
            "label": label,
            "percent": max(0.0, min(100.0, float(percent))),
            "reset": relative_reset(reset),
            "unit": "%",
        },
        normalize_reset_iso(reset),
        window_minutes,
    )


def _parse_claude_window_limit(
    window: Any,
    label: str,
    window_minutes: int,
    *,
    allow_remaining: bool = False,
    reset_fallback: Any = None,
) -> dict[str, Any] | None:
    if not isinstance(window, dict):
        return None
    percent: float | None = None
    if allow_remaining:
        remaining = first_number(window, ("remaining_fraction", "remainingFraction"))
        if remaining is not None:
            percent = (1.0 - remaining) * 100.0
    if percent is None:
        utilization = first_number(window, ("utilization",))
        if utilization is not None:
            percent = utilization
        else:
            consumed = first_number(window, ("consumed", "used"))
            limit = first_number(window, ("limit", "total"))
            if consumed is not None and limit is not None and limit > 0:
                percent = consumed / limit * 100.0
    if percent is None:
        return None
    return _build_claude_limit_row(
        label,
        percent,
        window,
        window_minutes,
        reset_fallback=reset_fallback,
    )


def parse_claude_usage(data: Any, session_window: bool = True) -> list[dict[str, Any]]:
    """session_window=False for a plan with no 5-hour limit: no idle Session row."""
    if not isinstance(data, dict):
        return []
    limits: list[dict[str, Any]] = []

    session_row = _parse_claude_window_limit(
        data.get("five_hour") or data.get("fiveHour"),
        "Session",
        300,
        allow_remaining=True,
        reset_fallback=data.get("sessionResetsAt"),
    )
    if session_row is not None:
        limits.append(session_row)

    weekly_row = _parse_claude_window_limit(
        data.get("seven_day") or data.get("sevenDay"),
        "Weekly",
        10080,
    )
    if weekly_row is not None:
        limits.append(weekly_row)

    # Per-model 7-day windows: Anthropic keys these "seven_day_<model>" (snake_case)
    # or "sevenDay<Model>" (camelCase) — seven_day_sonnet/seven_day_opus are the
    # known ones, but Anthropic can add a dedicated pool for any new model (e.g. a
    # newly-released one like Fable) at any time. Discover them from the payload
    # itself instead of hardcoding each model name, so a new pool shows up
    # automatically without a code change. A payload uses one casing convention
    # consistently; the "seen" dedup below only guards against something never
    # observed in practice (both stylings present at once for the same model).
    seen_model_groups: set[str] = set()
    model_windows: list[tuple[str, dict[str, Any]]] = []
    for key, value in data.items():
        if not isinstance(value, dict) or not value:
            continue
        if key.startswith("seven_day_") and len(key) > len("seven_day_"):
            suffix = key[len("seven_day_"):]
        elif key.startswith("sevenDay") and len(key) > len("sevenDay") and key[len("sevenDay")].isupper():
            suffix = re.sub(r"(?<!^)(?=[A-Z])", "_", key[len("sevenDay"):]).lower()
        else:
            continue
        group = suffix.lower()
        if group in seen_model_groups:
            continue
        seen_model_groups.add(group)
        model_label = sanitize_terminal_text(group.replace("_", " ").title())
        if not model_label:
            continue
        model_windows.append((model_label, value))

    # A match for one model's window must not short-circuit another's, since a
    # payload can carry several simultaneously (independent per-model caps).
    for model_label, model_window in model_windows:
        model_row = _parse_claude_window_limit(model_window, model_label, 10080)
        if model_row is not None:
            limits.append(model_row)

    # Newer payloads carry a "limits" ARRAY of window objects (kind/group, percent,
    # resets_at, scope) alongside — and eventually instead of — the flat five_hour /
    # seven_day / seven_day_<model> keys. A model-scoped weekly cap can ship ONLY
    # here: the live Fable window is {"kind": "weekly_scoped", "scope": {"model":
    # {"display_name": "Fable"}}} with every seven_day_<model> flat key null
    # (verified live 2026-07-04). "is_active" is NOT an existence gate — the
    # plainly-live session window arrives with is_active: false — so entries are
    # emitted regardless of it. Rows already produced from the flat keys win;
    # array entries only fill in what's missing (label-level dedup).
    array_limits = data.get("limits")
    if isinstance(array_limits, list):
        emitted = {str(row.get("label", "")).strip().lower() for row in limits}
        for entry in array_limits:
            if not isinstance(entry, dict):
                continue
            percent = first_number(entry, ("percent", "utilization"))
            if percent is None:
                continue
            kind = str(entry.get("kind") or "").lower()
            group = str(entry.get("group") or "").lower()
            label = ""
            scope = entry.get("scope")
            if isinstance(scope, dict):
                model_scope = scope.get("model")
                if isinstance(model_scope, dict):
                    label = sanitize_terminal_text(
                        str(model_scope.get("display_name") or model_scope.get("displayName") or "")
                    )
                if not label:
                    surface = scope.get("surface")
                    if isinstance(surface, dict):
                        label = sanitize_terminal_text(
                            str(surface.get("display_name") or surface.get("displayName") or "")
                        )
                    elif isinstance(surface, str):
                        label = sanitize_terminal_text(surface)
            session_like = "session" in kind or group == "session"
            if not label:
                label = "Session" if session_like else "Weekly"
            if label.lower() in emitted:
                continue
            emitted.add(label.lower())
            limits.append(
                _build_claude_limit_row(
                    label,
                    percent,
                    entry,
                    300 if session_like else 10080,
                )
            )

    _apply_claude_limit_severity(limits, array_limits)
    _apply_claude_weekly_breakdown(limits, data.get("seven_day_breakdown"))
    # five_hour arrives as an explicit null between sessions; a 0% row says the window
    # hasn't started instead of the bar vanishing. → tests/test_parsers.py::test_claude_idle_session_row
    if session_window and "five_hour" in data and data["five_hour"] is None and limits and not any(
        str(row.get("label", "")).lower() == "session" for row in limits
    ):
        limits.insert(0, {"label": "Session", "percent": 0.0, "reset": "Starts with your next message", "unit": "%", "idle": True})

    extra = data.get("extra_usage") or data.get("extraUsage") or {}
    if isinstance(extra, dict):
        utilization = first_number(extra, ("utilization",))
        # `used_credits`/`monthly_credit_limit` come from Anthropic in CENTS; all
        # other aliases are already in dollars — UNLESS the block carries its own
        # "decimal_places" minor-unit descriptor, which is authoritative for every
        # money field in it. The live /usage extra_usage block sends
        # {"monthly_limit": 2000, "used_credits": 1904.0, "decimal_places": 2}:
        # both values are minor units ($20.00 / $19.04), so alias-based scaling
        # alone would mix units in one row ($19.04 of $2000.00 — the real cap is
        # $20.00, verified live 2026-07-04).
        _CENTS_CONSUMED = ("used_credits", "usedCredits")
        _CENTS_LIMIT = ("monthly_credit_limit", "monthlyCreditLimit")
        _dp = extra.get("decimal_places")
        if not isinstance(_dp, (int, float)) or isinstance(_dp, bool):
            _dp = extra.get("decimalPlaces")
        _dp_scale = None
        if isinstance(_dp, (int, float)) and not isinstance(_dp, bool) and 0 <= int(_dp) <= 6:
            _dp_scale = 10.0 ** -int(_dp)
        consumed_raw = None
        consumed_is_cents = False
        for _k in (*_CENTS_CONSUMED, "monthly_consumed", "monthlyConsumed", "consumed", "cost"):
            _v = extra.get(_k)
            if isinstance(_v, (int, float)):
                consumed_raw = float(_v)
                consumed_is_cents = _k in _CENTS_CONSUMED
                break
        limit_raw = None
        limit_is_cents = False
        for _k in (*_CENTS_LIMIT, "credit_limit", "creditLimit", "monthly_limit", "monthlyLimit", "limit"):
            _v = extra.get(_k)
            if isinstance(_v, (int, float)):
                limit_raw = float(_v)
                limit_is_cents = _k in _CENTS_LIMIT
                break

        # Pair-consistency: when decimal_places is absent the minor-unit denomination
        # is a property of the payload's currency representation, not per-field.  A
        # server that writes used_credits in cents writes its limit in cents too.  We
        # therefore key the scaling decision off whether EITHER side matched a
        # *_credits / *credit_limit* alias and apply it to BOTH.  No live capture of a
        # dp-less mixed pair (cents consumed + dollar limit) exists; this is hardening
        # toward the intent of the per-field alias match above.
        _pair_is_cents = consumed_is_cents or limit_is_cents

        def _scale_money(raw: float | None) -> float | None:
            if raw is None:
                return None
            if _dp_scale is not None:
                return raw * _dp_scale
            return raw / 100.0 if _pair_is_cents else raw

        consumed = _scale_money(consumed_raw)
        limit = _scale_money(limit_raw)
        currency = str(extra.get("currency") or extra.get("currency_code") or extra.get("currencyCode") or "USD")
        if utilization is not None:
            monthly = {
                "label": "Monthly",
                "percent": max(0.0, min(100.0, utilization)),
                "reset": "Enterprise spend limit" if extra.get("is_enabled") else "",
                "unit": currency,
                "currency": currency,
            }
            if consumed is not None:
                monthly["used"] = float(consumed)
            if limit is not None:
                monthly["limit"] = float(limit)
            limits.append(monthly)
        elif consumed is not None and limit and limit > 0:
            limits.append(
                {
                    "label": "Monthly",
                    "percent": max(0.0, min(100.0, consumed / limit * 100.0)),
                    "reset": "Enterprise spend limit",
                    "unit": currency,
                    "used": float(consumed),
                    "limit": float(limit),
                    "currency": currency,
                }
            )

    return limits or extract_limits_from_json(data)


_CLAUDE_SEVERITIES = ("warning", "critical")


def _claude_array_label(entry: dict[str, Any]) -> str:
    scope = entry.get("scope")
    if isinstance(scope, dict):
        model_scope = scope.get("model")
        if isinstance(model_scope, dict):
            name = str(model_scope.get("display_name") or model_scope.get("displayName") or "").strip()
            if name:
                return name
    kind = str(entry.get("kind") or "").lower()
    group = str(entry.get("group") or "").lower()
    return "Session" if ("session" in kind or group == "session") else "Weekly"


def _apply_claude_limit_severity(limits: list[dict[str, Any]], array_limits: Any) -> None:
    """Copies Anthropic's own per-window severity ("warning"/"critical") onto the row with
    the same label, so the UI can pulse a bar Claude itself flags before it reaches 72%."""
    if not isinstance(array_limits, list):
        return
    by_label: dict[str, str] = {}
    for entry in array_limits:
        if not isinstance(entry, dict):
            continue
        severity = str(entry.get("severity") or "").lower()
        if severity in _CLAUDE_SEVERITIES:
            by_label[_claude_array_label(entry).lower()] = severity
    for row in limits:
        flagged = by_label.get(str(row.get("label", "")).lower())
        if flagged:
            row["severity"] = flagged


def _apply_claude_weekly_breakdown(limits: list[dict[str, Any]], breakdown: Any) -> None:
    """Puts the week's split by surface ("Claude Code 80% · Chats 20%") in the Weekly row's
    sublabel: the two largest non-zero shares."""
    if not isinstance(breakdown, dict) or not isinstance(breakdown.get("rows"), list):
        return
    shares: list[tuple[float, str]] = []
    for item in breakdown["rows"]:
        if not isinstance(item, dict):
            continue
        pct = item.get("percent")
        name = str(item.get("display_name") or item.get("displayName") or "").strip()
        if isinstance(pct, (int, float)) and not isinstance(pct, bool) and pct > 0 and name:
            shares.append((float(pct), name))
    if not shares:
        return
    shares.sort(key=lambda s: -s[0])
    text = " · ".join(f"{name} {pct:.0f}%" for pct, name in shares[:2])
    for row in limits:
        if str(row.get("label", "")).lower() == "weekly":
            row["sublabel"] = text
            return


def antigravity_model_entries(data: Any) -> list[tuple[str, str, float, str]]:
    if not isinstance(data, dict):
        return []

    configs: list[Any] = []
    user_status = data.get("userStatus", {})
    if isinstance(user_status, dict):
        cascade = user_status.get("cascadeModelConfigData", {})
        if isinstance(cascade, dict):
            configs.extend(cascade.get("clientModelConfigs") or [])
    configs.extend(data.get("clientModelConfigs") or [])

    found: list[tuple[str, str, float, str]] = []
    for item in configs:
        if not isinstance(item, dict):
            continue
        quota = item.get("quotaInfo") or {}
        if not isinstance(quota, dict) or "remainingFraction" not in quota:
            continue
        try:
            remaining = float(quota["remainingFraction"])
        except Exception:
            continue
        label = str(item.get("label") or item.get("displayName") or item.get("name") or item.get("modelId") or "")
        model_id = str(item.get("modelId") or item.get("id") or "")
        found.append((label, model_id, remaining, str(quota.get("resetTime") or "")))

    models = data.get("models")
    if isinstance(models, dict):
        for model_id, model in models.items():
            if not isinstance(model, dict):
                continue
            quota = model.get("quotaInfo") or {}
            if not isinstance(quota, dict) or "remainingFraction" not in quota:
                continue
            try:
                remaining = float(quota["remainingFraction"])
            except Exception:
                continue
            label = str(model.get("displayName") or model.get("label") or model_id)
            found.append((label, str(model_id), remaining, str(quota.get("resetTime") or "")))

    buckets = data.get("buckets")
    if isinstance(buckets, list):
        for bucket in buckets:
            if not isinstance(bucket, dict) or "remainingFraction" not in bucket:
                continue
            try:
                remaining = float(bucket["remainingFraction"])
            except Exception:
                continue
            model_id = str(bucket.get("modelId") or bucket.get("model") or bucket.get("id") or "")
            label = str(bucket.get("displayName") or bucket.get("label") or model_id)
            found.append((label, model_id, remaining, str(bucket.get("resetTime") or "")))
    return found


def parse_antigravity_limits(data: Any) -> list[dict[str, Any]]:
    found = antigravity_model_entries(data)

    def choose(*predicates: Any) -> tuple[str, str, float, str] | None:
        # Predicates are tried in priority order (outer loop), not entries: every
        # entry is checked against predicate[0] before predicate[1] is tried at
        # all. Since later predicates here are boolean supersets of earlier ones
        # (e.g. "has 'low'" vs "no condition on 'low'"), an entries-outer any()
        # would collapse to the loosest predicate and let upstream list order
        # decide which effort tier wins (e.g. Low masking High or vice versa).
        for predicate in predicates:
            for label, model_id, remaining, reset in found:
                lowered = f"{label} {model_id}".lower()
                if predicate(lowered):
                    return label, model_id, remaining, reset
        return None

    gemini_pro = choose(
        lambda value: "gemini" in value and "pro" in value and "low" in value,
        lambda value: "gemini" in value and "pro" in value and "low" not in value,
        lambda value: "gemini" in value and "pro" in value,
    )
    gemini_flash = choose(
        lambda value: "gemini" in value and "flash" in value and "high" in value,
        lambda value: "gemini" in value and "flash" in value,
    )
    claude = choose(
        lambda value: "claude" in value and "sonnet" in value and "thinking" not in value,
        lambda value: "claude" in value,
    )
    gpt_oss = choose(
        lambda value: "gpt" in value or "openai" in value,
    )

    # Each group reports its most-consumed member — the tightest constraint —
    # since the underlying quotas reset together.
    def group(
        display: str,
        members: list[tuple[tuple[str, str, float, str] | None, str]],
        show_sublabel: bool = False,
    ) -> dict[str, Any] | None:
        seen: set[str] = set()
        best: tuple[str, str, float, str] | None = None
        best_percent = -1.0
        present_short: list[str] = []
        for member, short in members:
            if not member:
                continue
            key = f"{member[0]}:{member[1]}"
            if key in seen:
                continue
            seen.add(key)
            present_short.append(short)
            percent = max(0.0, min(100.0, (1.0 - member[2]) * 100.0))
            if percent > best_percent:
                best_percent = percent
                best = member
        if best is None:
            return None
        row: dict[str, Any] = {
            "label": display,
            "percent": max(0.0, min(100.0, best_percent)),
            "reset": relative_reset(best[3]),
            "unit": "%",
        }
        if show_sublabel and present_short:
            row["sublabel"] = " · ".join(present_short)
        return row

    limits: list[dict[str, Any]] = []
    for entry in (
        group("Gemini", [(gemini_pro, "Pro"), (gemini_flash, "Flash")]),
        group("Others", [(claude, "Claude"), (gpt_oss, "GPT")], show_sublabel=True),
    ):
        if entry:
            limits.append(entry)
    return limits


def parse_antigravity_quota_summary(data: Any) -> list[dict[str, Any]]:
    """Parse ``/v1internal:retrieveUserQuotaSummary`` into per-group, per-window usage lanes.

    This is the EXACT source agy's ``/usage`` shows. The response is::

        {"groups": [{"displayName": "Gemini Models",
                     "buckets": [{"window": "weekly"|"5h", "remainingFraction": 0.91,
                                  "resetTime": "2026-06-28T03:18:59Z", ...}, ...]}, ...]}

    Each group (Gemini, Claude+GPT) carries a 5-hour bucket and a weekly bucket; ``% used =
    (1 - remainingFraction) * 100``. We emit FOUR lanes (both windows per group) ordered
    group-major — each group's 5-hour lane then its weekly lane, kept together — so the expanded
    view reads "Gemini 5h / Gemini weekly / Claude·GPT 5h / Claude·GPT weekly". Lane shape mirrors
    ``parse_antigravity_limits`` (``label``/``percent``/``reset``/``unit``/``sublabel``) so the
    same downstream rendering applies. Returns ``[]`` on any shape it doesn't recognise (caller
    falls back to the legacy quota read)."""
    if not isinstance(data, dict):
        return []
    groups = data.get("groups")
    if not isinstance(groups, list):
        return []
    lanes: list[dict[str, Any]] = []
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        display_raw = sanitize_terminal_text(str(grp.get("displayName") or ""))
        display = display_raw.lower()
        if "gemini" in display:
            short = "Gemini"
        elif "claude" in display or "gpt" in display or "3p" in display:
            short = "Claude · GPT"
        else:
            short = display_raw or "Models"
        buckets = grp.get("buckets")
        if not isinstance(buckets, list):
            continue
        # Collect this group's two windows, then emit them 5-hour-first so each group's lanes
        # stay adjacent regardless of the order the API lists the buckets in (it returns weekly
        # first). group-major output keeps "the Geminis together and the Claude/GPTs together".
        by_window: dict[str, dict[str, Any]] = {}
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            frac = bucket.get("remainingFraction")
            if not isinstance(frac, (int, float)) or isinstance(frac, bool):
                continue
            window = str(bucket.get("window") or "").lower()
            if window not in ("5h", "weekly"):
                bid = str(bucket.get("bucketId") or "").lower()
                window = "5h" if bid.endswith("5h") else "weekly" if bid.endswith("weekly") else ""
                if not window:
                    continue
            percent = max(0.0, min(100.0, (1.0 - float(frac)) * 100.0))
            by_window[window] = {
                "label": short,
                "percent": percent,
                "reset": relative_reset(str(bucket.get("resetTime") or "")),
                "unit": "%",
                "sublabel": "5-hour" if window == "5h" else "Weekly",
                "sublabelKey": "5-hour" if window == "5h" else "weekly",
                "window": window,
            }
        for window in ("5h", "weekly"):
            if window in by_window:
                lanes.append(by_window[window])
    return lanes


def extract_limits_from_json(data: Any, preferred_labels: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    limits: list[dict[str, Any]] = []

    def add(label: str, percent: float, reset: str = "", unit: str = "%") -> None:
        if not (0 <= percent <= 1000):
            return
        percent = max(0.0, min(100.0, percent))
        normalized = sanitize_terminal_text(label).replace("_", " ").title() or "Usage"
        clean_reset = sanitize_terminal_text(reset)
        if any(existing["label"] == normalized for existing in limits):
            return
        limits.append({"label": normalized, "percent": percent, "reset": clean_reset, "unit": unit})

    def walk(node: Any, label: str = "Usage", depth: int = 0) -> None:
        # The depth cap bounds recursion on a pathologically nested response (the
        # limits>=4 guard alone never trips when no limit-shaped nodes exist).
        if len(limits) >= 4 or depth > 12:
            return
        if isinstance(node, dict):
            lower = {str(k).lower(): v for k, v in node.items()}
            reset = str(
                lower.get("resetdescription")
                or lower.get("reset")
                or lower.get("resetsat")
                or lower.get("nextresettime")
                or ""
            )
            for key in ("usedpercent", "usagepercent", "percentage", "percent"):
                if key in lower and isinstance(lower[key], (int, float)):
                    add(label, float(lower[key]), reset)
                    break
            if "remainingfraction" in lower and isinstance(lower["remainingfraction"], (int, float)):
                add(label, (1.0 - float(lower["remainingfraction"])) * 100.0, reset)
            elif "remaining" in lower and "total" in lower:
                try:
                    remaining = float(lower["remaining"])
                    total = float(lower["total"])
                    if total > 0:
                        add(label, (1.0 - remaining / total) * 100.0, reset)
                except Exception:
                    pass
            elif "used" in lower and ("limit" in lower or "total" in lower):
                try:
                    used = float(lower["used"])
                    total = float(lower["limit"] if "limit" in lower else lower["total"])
                    if total > 0:
                        add(label, used / total * 100.0, reset)
                except Exception:
                    pass
            for key, value in node.items():
                child_label = str(key)
                if child_label.lower() in ("data", "result", "usage", "quota", "quotainfo", "ratelimits"):
                    child_label = label
                walk(value, child_label, depth + 1)
        elif isinstance(node, list):
            for value in node:
                walk(value, label, depth + 1)

    for label in preferred_labels:
        if isinstance(data, dict) and label in data:
            walk(data[label], label)
    walk(data)
    return limits[:4]


_GROK_PRODUCT_NAMES = {"grokbot": "Grok Bot", "grokbuild": "Grok Build"}


def grok_product_split(config: Any) -> str:
    """The week's split of Grok's one shared limit by product ("Grok Bot 53% · Grok Build 8%"):
    the largest non-zero shares of ``productUsage``, each a percent of the whole limit.
    Empty when the reply carries no usable list. → tests/test_parsers.py::test_grok_product_split"""
    items = config.get("productUsage") if isinstance(config, dict) else None
    if not isinstance(items, list):
        return ""
    shares: list[tuple[float, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pct = item.get("usagePercent")
        raw = str(item.get("product") or "").strip()
        if not raw or isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 < pct <= 100:
            continue
        name = _GROK_PRODUCT_NAMES.get(raw.lower()) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw)
        shares.append((float(pct), name))
    shares.sort(key=lambda s: -s[0])
    return " · ".join(f"{name} {int(pct + 0.5)}%" for pct, name in shares[:3])  # half-up, like the bar


def parse_grok_billing_config(event: Any) -> dict[str, Any] | None:
    """Parse a Grok Build ``billing: fetched credits config`` unified-log event.

    Real shape (from ``~/.grok/logs/unified.jsonl``)::

        {"msg": "billing: fetched credits config",
         "ctx": {
           "config": {
             "creditUsagePercent": 85.0,
             "currentPeriod": {
               "type": "USAGE_PERIOD_TYPE_WEEKLY",
               "start": "2026-07-04T13:20:44.991585+00:00",
               "end": "2026-07-11T13:20:44.991585+00:00"
             },
             "billingPeriodEnd": "2026-07-11T13:20:44.991585+00:00",
             ...
           },
           "subscriptionTier": "SuperGrok"
         }}

    Returns ``{"limits": [...], "tier": str|None, "period": {...},
    "percentExplicit": bool}`` or ``None`` when the payload has neither a usable
    ``creditUsagePercent`` nor a period window.

    Grok often omits ``creditUsagePercent`` when ``historyLen`` is 0 (fresh
    weekly period, and occasionally mid-period incomplete snapshots).  Missing
    percent with a valid period defaults to **0%** and sets
    ``percentExplicit=False`` so the provider can prefer an older same-period
    snapshot that still carries a real percent (see
    ``providers.grok._latest_billing_event``).
    """
    if not isinstance(event, dict):
        return None
    ctx = event.get("ctx") if isinstance(event.get("ctx"), dict) else event
    if not isinstance(ctx, dict):
        return None
    config = as_dict(ctx.get("config"), ctx)

    percent = first_number(config, (
        "creditUsagePercent", "credit_usage_percent", "usagePercent", "usage_percent",
    ))
    percent_explicit = percent is not None
    if percent is not None:
        percent = max(0.0, min(100.0, float(percent)))

    reset_iso = ""
    period_info: dict[str, Any] = {}
    current_period = config.get("currentPeriod") if isinstance(config.get("currentPeriod"), dict) else None
    if current_period is not None:
        end = current_period.get("end") or current_period.get("endTime")
        start = current_period.get("start") or current_period.get("startTime")
        ptype = current_period.get("type") or current_period.get("periodType")
        if isinstance(end, str) and end:
            reset_iso = end
        if isinstance(start, str) and start:
            period_info["start"] = start
        if isinstance(end, str) and end:
            period_info["end"] = end
        if isinstance(ptype, str) and ptype:
            period_info["type"] = ptype
    if not reset_iso:
        end = config.get("billingPeriodEnd") or config.get("billing_period_end")
        if isinstance(end, str) and end:
            reset_iso = end
            period_info.setdefault("end", end)
    if not period_info.get("start"):
        start = config.get("billingPeriodStart") or config.get("billing_period_start")
        if isinstance(start, str) and start:
            period_info["start"] = start

    has_period = bool(period_info.get("start") or period_info.get("end") or reset_iso)
    if percent is None:
        if not has_period:
            return None
        percent = 0.0

    # Avoid "credits"/"monthly"/"extra": enrich_ui_formatting flags those as extra usage.
    # → tests/test_accounting.py::test_grok_billing_label_is_never_flagged_as_extra_usage
    period_type = str(period_info.get("type") or "").upper()
    if "WEEK" in period_type:
        label = "Weekly"
    elif "MONTH" in period_type:
        label = "Plan"
    else:
        label = "Usage"

    limit: dict[str, Any] = {
        "label": label,
        "percent": percent,
        "reset": relative_reset(reset_iso) if reset_iso else "",
        "unit": "percent",
    }
    if reset_iso:
        limit["resetAt"] = reset_iso
    split = grok_product_split(config)
    if split:
        limit["sublabel"] = split

    tier_raw = ctx.get("subscriptionTier") or ctx.get("subscription_tier") or config.get("subscriptionTier")
    tier = str(tier_raw).strip() if isinstance(tier_raw, str) and tier_raw.strip() else None

    return {
        "limits": [limit],
        "tier": tier,
        "period": period_info or None,
        "percentExplicit": percent_explicit,
    }


def fresh_credit_balance(
    prev: Any, max_age_seconds: float, source: str | None = None
) -> dict[str, Any] | None:
    """The previous provider dict's ``creditBalance`` iff it is a dict (of ``source``, when
    given) whose ``fetchedAt`` is under ``max_age_seconds`` old; else None. None-safe, and a
    negative age (clock jump) is not fresh."""
    if not isinstance(prev, dict):
        return None
    cb = prev.get("creditBalance")
    if not isinstance(cb, dict):
        return None
    if source is not None and cb.get("source") != source:
        return None
    fetched = cb.get("fetchedAt")
    if not isinstance(fetched, str) or not fetched:
        return None
    try:
        ts = dt.datetime.fromisoformat(fetched)
    except Exception:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.UTC)
    age = (dt.datetime.now(dt.UTC) - ts).total_seconds()
    if age < 0 or age >= max_age_seconds:
        return None
    return cb


_CURSOR_UNLIMITED_CENTS = 2_147_483_647
_MONTH_MINUTES = 30 * 24 * 60


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def connect_timestamp_iso(value: Any) -> str:
    """A Connect JSON timestamp — RFC 3339 string, ``{seconds, nanos}`` object, or a number /
    numeric string (milliseconds above 1e12, else seconds) — as a UTC ISO string; "" when unusable."""
    stamp: dt.datetime | None = None
    try:
        if isinstance(value, str) and value.strip():
            raw = value.strip()
            if raw.isdigit():
                number = float(raw)
                if number > 0:
                    stamp = dt.datetime.fromtimestamp(
                        number / 1000.0 if number > 1e12 else number, dt.UTC
                    )
            else:
                stamp = dt.datetime.fromisoformat(raw)
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=dt.UTC)
        elif isinstance(value, dict):
            seconds = float(value.get("seconds") or 0)
            nanos = float(value.get("nanos") or 0)
            if seconds > 0:
                stamp = dt.datetime.fromtimestamp(seconds + nanos / 1e9, dt.UTC)
        else:
            num = _finite_number(value)
            if num is not None and num > 0:
                stamp = dt.datetime.fromtimestamp(
                    num / 1000.0 if num > 1e12 else num, dt.UTC
                )
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return stamp.astimezone(dt.UTC).isoformat() if stamp is not None else ""


def parse_cursor_spend_limit_usage(period: Any) -> dict[str, Any] | None:
    """The On-demand row from ``GetCurrentPeriodUsage.spendLimitUsage``: only when both cent
    fields are numbers and the individual limit is a real one (above 0, below the int32
    "unlimited" sentinel). Amounts are converted from cents to dollars."""
    if not isinstance(period, dict):
        return None
    spend = period.get("spendLimitUsage")
    if not isinstance(spend, dict):
        return None
    limit_cents = _finite_number(spend.get("individualLimit"))
    used_cents = _finite_number(spend.get("individualUsed"))
    if limit_cents is None or used_cents is None or not (0 < limit_cents < _CURSOR_UNLIMITED_CENTS):
        return None
    return {
        "label": "On-demand",
        "labelKey": "on-demand",
        "percent": max(0.0, min(100.0, used_cents / limit_cents * 100.0)),
        "used": used_cents / 100.0,
        "limit": limit_cents / 100.0,
        "unit": "usd",
    }


_COPILOT_PLAN_NAMES = {
    "free": "Free",
    "limited_user": "Free",
    "individual": "Pro",
    "individual_pro": "Pro",
    "pro": "Pro",
    "pro_plus": "Pro+",
    "individual_pro_plus": "Pro+",
    "business": "Business",
    "enterprise": "Enterprise",
    "student": "Student",
}


def copilot_plan_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = sanitize_terminal_text(value)
    if not cleaned:
        return None
    key = cleaned.lower().replace("-", "_").replace(" ", "_")
    if key in _COPILOT_PLAN_NAMES:
        return _COPILOT_PLAN_NAMES[key]
    tier = normalize_tier(cleaned)
    if tier:
        return tier
    return cleaned.replace("_", " ").replace("-", " ").title()


def _iso_date_or_datetime(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    raw = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        raw = f"{raw}T00:00:00+00:00"
    return connect_timestamp_iso(raw)


def parse_copilot_usage(payload: Any) -> dict[str, Any]:
    """Parse ``GET https://api.github.com/copilot_internal/user`` into standard limit rows."""
    if not isinstance(payload, dict):
        return {"limits": [], "tier": None, "unlimitedOnly": False}

    tier = copilot_plan_name(payload.get("copilot_plan") or payload.get("access_type_sku"))
    reset_iso = ""
    for key in ("quota_reset_date_utc", "quota_reset_date", "limited_user_reset_date"):
        reset_iso = _iso_date_or_datetime(payload.get(key))
        if reset_iso:
            break

    limits: list[dict[str, Any]] = []
    saw_unlimited = False

    def _make_row(label: str, percent: float) -> dict[str, Any]:
        row: dict[str, Any] = {
            "label": label,
            "percent": max(0.0, min(100.0, percent)),
            "reset": relative_reset(reset_iso) if reset_iso else "",
            "unit": "percent",
            "windowMinutes": _MONTH_MINUTES,
        }
        if reset_iso:
            row["resetAt"] = reset_iso
            add_pace_detail(row, reset_iso, _MONTH_MINUTES)
        return row

    snapshots = payload.get("quota_snapshots")
    if isinstance(snapshots, dict):
        for key, label in (
            ("premium_interactions", "Premium requests"),
            ("chat", "Chat"),
            ("completions", "Completions"),
        ):
            snap = snapshots.get(key)
            if not isinstance(snap, dict):
                continue
            if snap.get("unlimited") is True:
                saw_unlimited = True
                continue
            pct_remaining = _finite_number(snap.get("percent_remaining"))
            if pct_remaining is not None:
                used_pct = 100.0 - pct_remaining
            else:
                entitlement = _finite_number(snap.get("entitlement"))
                remaining = _finite_number(snap.get("remaining"))
                if remaining is None:
                    remaining = _finite_number(snap.get("quota_remaining"))
                if entitlement is None or entitlement <= 0 or remaining is None:
                    continue
                used_pct = (entitlement - remaining) / entitlement * 100.0
            limits.append(_make_row(label, used_pct))

    if not limits:
        monthly = payload.get("monthly_quotas")
        remaining_map = payload.get("limited_user_quotas")
        if isinstance(monthly, dict) and isinstance(remaining_map, dict):
            for key, label in (
                ("premium_interactions", "Premium requests"),
                ("chat", "Chat"),
                ("completions", "Completions"),
            ):
                cap = _finite_number(monthly.get(key))
                rem = _finite_number(remaining_map.get(key))
                if cap is None or cap <= 0 or rem is None:
                    continue
                used_pct = (cap - rem) / cap * 100.0
                limits.append(_make_row(label, used_pct))

    return {
        "limits": limits,
        "tier": tier,
        "unlimitedOnly": bool(saw_unlimited and not limits),
    }


_CURSOR_PLAN_NAMES = {
    "free": "Hobby",
    "hobby": "Hobby",
    "pro": "Pro",
    "pro_plus": "Pro+",
    "ultra": "Ultra",
    "business": "Business",
    "team": "Team",
    "enterprise": "Enterprise",
}


def cursor_plan_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = sanitize_terminal_text(value)
    if not cleaned:
        return None
    key = cleaned.lower().replace("-", "_").replace(" ", "_")
    if key in _CURSOR_PLAN_NAMES:
        return _CURSOR_PLAN_NAMES[key]
    tier = normalize_tier(cleaned)
    if tier:
        return tier
    return cleaned.replace("_", " ").replace("-", " ").title()


def _format_cents_usd(cents: float) -> str:
    dollars = cents / 100.0
    if abs(dollars - round(dollars)) < 0.005:
        return f"${dollars:,.0f}"
    return f"${dollars:,.2f}"


def parse_cursor_period_usage(payload: Any) -> dict[str, Any]:
    """Parse ``POST https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage``
    into standard limit rows: ``Plan`` from ``planUsage`` and ``On-demand`` from
    ``spendLimitUsage``."""
    if not isinstance(payload, dict):
        return {"limits": [], "tier": None}

    tier = None
    for key in ("membershipType", "planName", "cursorPlanName", "subscriptionTier"):
        tier = cursor_plan_name(payload.get(key))
        if tier:
            break

    start_iso = connect_timestamp_iso(payload.get("billingCycleStart"))
    end_iso = connect_timestamp_iso(payload.get("billingCycleEnd"))
    window_minutes = _MONTH_MINUTES
    if start_iso and end_iso:
        try:
            start_dt = dt.datetime.fromisoformat(start_iso)
            end_dt = dt.datetime.fromisoformat(end_iso)
            span = int((end_dt - start_dt).total_seconds() // 60)
            if span > 0:
                window_minutes = span
        except ValueError:
            pass

    limits: list[dict[str, Any]] = []
    plan = payload.get("planUsage")
    if isinstance(plan, dict):
        percent = _finite_number(plan.get("totalPercentUsed"))
        included_cents = _finite_number(plan.get("includedSpend"))
        limit_cents = _finite_number(plan.get("limit"))
        if percent is None and included_cents is not None and limit_cents is not None and limit_cents > 0:
            percent = included_cents / limit_cents * 100.0
        if percent is not None:
            row: dict[str, Any] = {
                "label": "Plan",
                "percent": max(0.0, min(100.0, percent)),
                "reset": relative_reset(end_iso) if end_iso else "",
                "unit": "percent",
                "windowMinutes": window_minutes,
            }
            if end_iso:
                row["resetAt"] = end_iso
                add_pace_detail(row, end_iso, window_minutes)
            if included_cents is not None and limit_cents is not None and limit_cents > 0:
                row["detailText"] = (
                    f"{_format_cents_usd(included_cents)} / {_format_cents_usd(limit_cents)} included"
                )
            limits.append(row)

    on_demand = parse_cursor_spend_limit_usage(payload)
    if on_demand is not None:
        limits.append(on_demand)

    return {"limits": limits, "tier": tier}


def parse_openrouter_usage(credits_payload: Any, key_payload: Any) -> dict[str, Any]:
    """Parse OpenRouter ``/api/v1/credits`` and ``/api/v1/auth/key`` responses into
    standard limit rows, creditBalance, and optional spend summary."""
    credits_data = credits_payload.get("data") if isinstance(credits_payload, dict) else None
    if not isinstance(credits_data, dict):
        credits_data = credits_payload if isinstance(credits_payload, dict) else {}

    key_data = key_payload.get("data") if isinstance(key_payload, dict) else None
    if not isinstance(key_data, dict):
        key_data = key_payload if isinstance(key_payload, dict) else {}

    limits: list[dict[str, Any]] = []
    credit_balance: dict[str, Any] | None = None

    total_credits = _finite_number(credits_data.get("total_credits"))
    total_usage = _finite_number(credits_data.get("total_usage"))
    if total_credits is not None and total_credits >= 0:
        used_credits = max(0.0, total_usage) if total_usage is not None else 0.0
        remaining_credits = max(0.0, total_credits - used_credits)
        pct_used = (used_credits / total_credits * 100.0) if total_credits > 0 else 0.0
        credit_balance = {
            "remaining": round(remaining_credits, 4),
            "total": round(total_credits, 4),
            "used": round(used_credits, 4),
            "currency": "USD",
        }
        limits.append({
            "label": "Credits",
            "labelKey": "credits",
            "percent": max(0.0, min(100.0, pct_used)),
            "reset": "",
            "unit": "percent",
            "detailText": f"${remaining_credits:.2f} remaining · ${total_credits:.2f} total",
        })

    key_limit = _finite_number(key_data.get("limit"))
    key_remaining = _finite_number(key_data.get("limit_remaining"))
    key_usage = _finite_number(key_data.get("usage"))
    if key_limit is not None and key_limit > 0:
        if key_usage is not None and key_usage >= 0:
            used_val = key_usage
        elif key_remaining is not None:
            used_val = max(0.0, key_limit - key_remaining)
        else:
            used_val = 0.0
        pct_key = used_val / key_limit * 100.0
        reset_val = key_data.get("limit_reset")
        reset_str = str(reset_val).strip() if isinstance(reset_val, str) and reset_val.strip() else ""
        limits.append({
            "label": "Key limit",
            "percent": max(0.0, min(100.0, pct_key)),
            "reset": reset_str,
            "unit": "percent",
            "detailText": f"${used_val:.2f} / ${key_limit:.2f}",
        })

    usage_daily = _finite_number(key_data.get("usage_daily"))
    usage_weekly = _finite_number(key_data.get("usage_weekly"))
    usage_monthly = _finite_number(key_data.get("usage_monthly"))
    cost_summary: dict[str, Any] | None = None
    if any(v is not None and v >= 0 for v in (usage_daily, usage_weekly, usage_monthly)):
        daily = max(0.0, usage_daily) if usage_daily is not None else 0.0
        weekly = max(0.0, usage_weekly) if usage_weekly is not None else daily
        monthly = max(0.0, usage_monthly) if usage_monthly is not None else weekly
        if daily > 0 or weekly > 0 or monthly > 0:
            cost_summary = {
                "source": "openrouter-api",
                "todayCost": round(daily, 4),
                "todayTokens": 0,
                "last7DaysCost": round(weekly, 4),
                "last7DaysTokens": 0,
                "last30DaysCost": round(monthly, 4),
                "last30DaysTokens": 0,
            }

    is_free = key_data.get("is_free_tier") is True
    tier = "Free" if is_free else "API key"

    return {
        "limits": limits,
        "creditBalance": credit_balance,
        "tier": tier,
        "costSummary": cost_summary,
    }

