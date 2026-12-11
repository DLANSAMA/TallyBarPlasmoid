from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Any

from .formatting import compact_token_count, exact_usd, parse_timestamp
from .pricing import USAGE_TYPES, UsageSplit, cost_breakdown_line

ACTIVE_BLOCK_SECONDS = 5 * 3600
ACTIVE_BLOCK_HOURS = 5
MIN_BLOCK_PROJECTION_SECONDS = 15 * 60
_QUOTA_WINDOW_SLACK_SECONDS = 300


def _resolve_target_date(current: dt.datetime | dt.date, target_date: dt.date | None = None) -> dt.date:
    if target_date is not None:
        return target_date
    if isinstance(current, dt.datetime):
        return current.date()
    return current


def empty_weekly_token_buckets(
    current: dt.datetime | dt.date,
    target_date: dt.date | None = None,
) -> dict[str, dict[str, Any]]:
    end_day = _resolve_target_date(current, target_date)
    buckets: dict[str, dict[str, Any]] = {}
    for offset in range(6, -1, -1):
        day = end_day - dt.timedelta(days=offset)
        buckets[day.isoformat()] = {
            "date": day.isoformat(),
            "day": day.strftime("%a"),
            "tokens": 0,
            "cost": 0.0,
            "models": {},
        }
    return buckets


def empty_hourly_token_buckets(
    current: dt.datetime | dt.date,
    target_date: dt.date | None = None,
) -> dict[int, dict[str, Any]]:
    _resolve_target_date(current, target_date)
    buckets: dict[int, dict[str, Any]] = {}
    for hour in range(24):
        h12 = hour % 12 or 12
        buckets[hour] = {
            "hour": hour,
            "label": f"{h12}{'a' if hour < 12 else 'p'}",
            "tokens": 0,
            "cost": 0.0,
            "models": {},
        }
    return buckets


def empty_monthly_token_buckets(
    current: dt.datetime | dt.date,
    target_date: dt.date | None = None,
) -> dict[str, dict[str, Any]]:
    month_start = _resolve_target_date(current, target_date).replace(day=1)
    next_month = (month_start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    days_in_month = (next_month - month_start).days
    leading_blanks = (month_start.weekday() + 1) % 7
    buckets: dict[str, dict[str, Any]] = {}

    for cell in range(42):
        month_day_index = cell - leading_blanks
        day = month_start + dt.timedelta(days=month_day_index)
        in_month = 0 <= month_day_index < days_in_month
        key = day.isoformat()
        buckets[key] = {
            "date": key,
            "inMonth": in_month,
            "tokens": 0,
            "cost": 0.0,
            "models": {},
        }
    return buckets


def bucket_add(bucket: dict[str, Any], tokens: int, cost: float, model: Any) -> None:
    """Accumulate one usage record into a day/hour/month bucket, including its
    per-model attribution (rendered by the cost popout's pinned click-tooltip)."""
    bucket["tokens"] += tokens
    bucket["cost"] += cost
    models = bucket.get("models")
    if models is None:
        models = {}
        bucket["models"] = models
    key = model if type(model) is str else str(model)
    slot = models.get(key)
    if slot is None:
        models[key] = {"cost": 0.0 + cost, "tokens": tokens}
    else:
        slot["cost"] += cost
        slot["tokens"] += tokens


# The keys of one window's type split: USAGE_TYPES, then "unsplit" for tokens a record's
# own total holds beyond its typed parts (usage_split) — reported, never guessed at.
_SPLIT_KEYS = (*USAGE_TYPES, "unsplit")


def empty_type_split() -> dict[str, dict[str, Any]]:
    """A ``{type: {tokens, cost}}`` accumulator for one window (Today, 7 days, 30 days)."""
    return {key: {"tokens": 0, "cost": 0.0} for key in _SPLIT_KEYS}


def type_split_add(acc: dict[str, dict[str, Any]], split: UsageSplit) -> None:
    """Add one request to a window's type split. Called exactly where the request's
    ``tokens``/``cost`` go into that window's total, the split adds up to the total."""
    in_tok, out_tok, cr_tok, cw_tok = split.type_tokens
    in_cost, out_cost, cr_cost, cw_cost = split.type_costs
    slot = acc["input"]
    slot["tokens"] += in_tok
    slot["cost"] += in_cost
    slot = acc["output"]
    slot["tokens"] += out_tok
    slot["cost"] += out_cost
    slot = acc["cacheRead"]
    slot["tokens"] += cr_tok
    slot["cost"] += cr_cost
    slot = acc["cacheWrite"]
    slot["tokens"] += cw_tok
    slot["cost"] += cw_cost
    extra = split.tokens - (in_tok + out_tok + cr_tok + cw_tok)
    if extra > 0:
        acc["unsplit"]["tokens"] += extra


def type_split_merge(acc: dict[str, dict[str, Any]], other: dict[str, Any] | None) -> None:
    for key in _SPLIT_KEYS:
        slot = (other or {}).get(key)
        if isinstance(slot, dict):
            acc[key]["tokens"] += int(slot.get("tokens") or 0)
            acc[key]["cost"] += float(slot.get("cost") or 0.0)


def type_split_rows(acc: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Serialize one window's split: every USAGE_TYPES key (zeros included, so the
    contract is fixed), plus "unsplit" only when it holds anything."""
    out: dict[str, dict[str, Any]] = {}
    for key in _SPLIT_KEYS:
        slot = acc.get(key) or {}
        tokens = int(slot.get("tokens") or 0)
        cost = round(float(slot.get("cost") or 0.0), 6)
        if key == "unsplit" and tokens <= 0 and cost <= 0.0:
            continue
        out[key] = {"tokens": tokens, "cost": cost}
    return out


def type_breakdown(today: dict[str, dict[str, Any]], week: dict[str, dict[str, Any]],
                   month: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The summary's ``typeBreakdown``: each window's split, keyed like the totals
    (``costToday``/``cost7d``/``cost30d``)."""
    return {"today": type_split_rows(today), "7d": type_split_rows(week),
            "30d": type_split_rows(month)}


def breakdown_from_split(month: dict[str, dict[str, Any]]) -> tuple[int, int, int]:
    """The 30-day ``(input, output, cached)`` triple of the ``breakdown`` line, where
    cached is cache reads and writes together."""
    return (int(month["input"]["tokens"]), int(month["output"]["tokens"]),
            int(month["cacheRead"]["tokens"]) + int(month["cacheWrite"]["tokens"]))


def weekly_token_usage(buckets: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "date": item["date"],
            "day": item["day"],
            "tokens": int(item.get("tokens", 0)),
            "cost": round(float(item.get("cost", 0.0)), 6),
            "label": compact_token_count(item.get("tokens", 0)),
            "models": model_breakdown_rows(item.get("models"), limit=4),
        }
        for item in buckets.values()
    ]


def monthly_token_usage(buckets: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "date": item["date"],
            "inMonth": bool(item.get("inMonth", False)),
            "tokens": int(item.get("tokens", 0)),
            "cost": round(float(item.get("cost", 0.0)), 6),
            "label": compact_token_count(item.get("tokens", 0)),
            "models": model_breakdown_rows(item.get("models"), limit=4),
        }
        for item in buckets.values()
    ]


def hourly_token_usage(buckets: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "hour": int(item["hour"]),
            "label": item["label"],
            "tokens": int(item.get("tokens", 0)),
            "cost": round(float(item.get("cost", 0.0)), 6),
            "models": model_breakdown_rows(item.get("models"), limit=4),
        }
        for item in buckets.values()
    ]


def trailing_week_days(now: dt.datetime | None = None) -> float:
    """Effective number of days in the trailing 7-day burn window: six whole days plus
    the part of today gone by at ``now`` (local time; default the real clock). A summary
    passes its own ``now``, so a summary computed for a fixed moment has one burn rate
    rather than one that moves with the wall clock between calls."""
    _now = now if now is not None else dt.datetime.now()
    elapsed = (_now.hour * 3600 + _now.minute * 60 + _now.second) / 86400.0
    return 6.0 + elapsed


def model_breakdown_rows(model_costs: dict[str, dict[str, Any]] | None, limit: int = 6) -> list[dict[str, Any]]:
    """Turn a {model: {cost, tokens}} accumulator into a top-N list sorted by cost
    descending — the per-model attribution shown in the cost section / export."""
    if not model_costs:
        return []
    rows = [
        {"model": str(name), "cost": round(float(v.get("cost", 0.0)), 6), "tokens": int(v.get("tokens", 0))}
        for name, v in model_costs.items()
        if (float(v.get("cost", 0.0)) > 0.0 or int(v.get("tokens", 0)) > 0)
    ]
    rows.sort(key=lambda r: (r["cost"], r["tokens"]), reverse=True)
    return rows[:limit]


def project_breakdown_rows(project_costs: dict[str, dict[str, Any]] | None, limit: int = 6) -> list[dict[str, Any]]:
    """Turn a {key: {project, path, cost, tokens}} accumulator into a top-N list sorted by cost
    descending."""
    if not project_costs:
        return []
    rows = [
        {
            "project": str(v.get("project") or name),
            "path": str(v.get("path") or v.get("project") or name),
            "cost": round(float(v.get("cost", 0.0)), 6),
            "tokens": int(v.get("tokens", 0)),
        }
        for name, v in project_costs.items()
        if (float(v.get("cost", 0.0)) > 0.0 or int(v.get("tokens", 0)) > 0)
    ]
    rows.sort(key=lambda r: (r["cost"], r["tokens"]), reverse=True)
    return rows[:limit]


def session_breakdown_rows(session_costs: dict[str, dict[str, Any]] | None, limit: int = 6) -> list[dict[str, Any]]:
    """Turn a {sid: {session, project, path, cost, tokens}} accumulator into a top-N list sorted
    by cost descending."""
    if not session_costs:
        return []
    rows = [
        {
            "session": str(v.get("session") or sid),
            "project": str(v.get("project") or ""),
            "path": str(v.get("path") or ""),
            "cost": round(float(v.get("cost", 0.0)), 6),
            "tokens": int(v.get("tokens", 0)),
        }
        for sid, v in session_costs.items()
        if (float(v.get("cost", 0.0)) > 0.0 or int(v.get("tokens", 0)) > 0)
    ]
    rows.sort(key=lambda r: (r["cost"], r["tokens"]), reverse=True)
    return rows[:limit]


def buckets_model_costs(buckets: dict[Any, dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not buckets:
        return out
    for b in buckets.values():
        models = b.get("models")
        if not isinstance(models, dict):
            continue
        for name, v in models.items():
            key = name if type(name) is str else str(name)
            v_cost = float(v.get("cost", 0.0))
            v_tokens = int(v.get("tokens", 0))
            slot = out.get(key)
            if slot is None:
                out[key] = {"cost": v_cost, "tokens": v_tokens}
            else:
                slot["cost"] += v_cost
                slot["tokens"] += v_tokens
    return out


def infer_active_block_window(
    active_hours: Iterable[int],
    now: dt.datetime,
) -> tuple[int, int] | None:
    """Infer the active 5-hour block ``(start_ts, end_ts)`` from epoch-hour activity.

    Floors the first activity to its UTC epoch hour and rolls forward a new 5-hour
    (18,000 s) block whenever activity occurs at or past the previous block's end.
    Using epoch seconds keeps every block exactly 5 elapsed hours across midnight
    and DST transitions. Returns ``None`` when no block contains ``now``."""
    hours = sorted(set(active_hours))
    if not hours:
        return None
    now_ts = int(now.timestamp())
    block_start_hour: int | None = None
    block_end_hour = 0
    for hour in hours:
        if hour * 3600 > now_ts + _QUOTA_WINDOW_SLACK_SECONDS:
            break
        if block_start_hour is None or hour >= block_end_hour:
            block_start_hour = hour
            block_end_hour = hour + ACTIVE_BLOCK_HOURS
    if block_start_hour is None:
        return None
    start_ts = block_start_hour * 3600
    end_ts = block_end_hour * 3600
    if start_ts <= now_ts < end_ts:
        return start_ts, end_ts
    return None


def resolve_quota_block_window(
    quota_reset_at: dt.datetime | str | None,
    now: dt.datetime,
) -> tuple[int, int] | None:
    """Resolve a remote 5-hour quota ``resetAt`` into ``(start_ts, end_ts)`` if active."""
    if quota_reset_at is None:
        return None
    if isinstance(quota_reset_at, dt.datetime):
        reset_dt = quota_reset_at if quota_reset_at.tzinfo is not None else quota_reset_at.replace(tzinfo=dt.UTC)
    elif isinstance(quota_reset_at, str):
        parsed = parse_timestamp(quota_reset_at)
        if parsed is None:
            return None
        reset_dt = parsed
    else:
        return None
    now_ts = int(now.timestamp())
    end_ts = int(reset_dt.timestamp())
    remaining = end_ts - now_ts
    if remaining <= 0 or remaining > ACTIVE_BLOCK_SECONDS + _QUOTA_WINDOW_SLACK_SECONDS:
        return None
    return end_ts - ACTIVE_BLOCK_SECONDS, end_ts


def build_active_block_summary(
    start_ts: int,
    end_ts: int,
    now: dt.datetime,
    tokens: int,
    cost: float,
    model_costs: dict[str, dict[str, Any]] | None,
    window_source: str,
) -> dict[str, Any] | None:
    """Assemble the ``activeBlock`` summary payload for an active 5-hour billing window."""
    if tokens <= 0 and cost <= 0.0:
        return None
    tz = now.tzinfo if now.tzinfo is not None else dt.datetime.now(dt.UTC).astimezone().tzinfo
    now_ts = now.timestamp()
    start_dt = dt.datetime.fromtimestamp(start_ts, dt.UTC).astimezone(tz)
    end_dt = dt.datetime.fromtimestamp(end_ts, dt.UTC).astimezone(tz)
    remaining_seconds = max(0.0, end_ts - now_ts)
    remaining_minutes = max(0, int(remaining_seconds // 60))
    elapsed_seconds = max(0.0, now_ts - start_ts)
    if cost > 0.0:
        elapsed_hours = max(60.0, elapsed_seconds) / 3600.0
        burn_rate = cost / elapsed_hours
        projected: float | None = (
            round(burn_rate * float(ACTIVE_BLOCK_HOURS), 6)
            if elapsed_seconds >= MIN_BLOCK_PROJECTION_SECONDS
            else None
        )
    else:
        burn_rate = 0.0
        projected = None
    return {
        "startTime": start_dt.isoformat(timespec="seconds"),
        "endTime": end_dt.isoformat(timespec="seconds"),
        "remainingMinutes": remaining_minutes,
        "tokens": int(tokens),
        "cost": round(float(cost), 6),
        "burnRatePerHour": round(burn_rate, 6),
        "projectedCost": projected,
        "models": model_breakdown_rows(model_costs, limit=6),
        "windowSource": window_source,
    }


def active_block_from_samples(
    samples: Iterable[dict[str, Any]],
    active_hours: Iterable[int],
    now: dt.datetime,
    *,
    quota_reset_at: dt.datetime | str | None = None,
    hour_granularity: bool = False,
) -> dict[str, Any] | None:
    """Compute ``activeBlock`` from bucketed minute/hour samples and active epoch hours."""
    quota_window = resolve_quota_block_window(quota_reset_at, now)
    if quota_window is not None:
        start_ts, end_ts = quota_window
        window_source = "quota"
    else:
        inferred = infer_active_block_window(active_hours, now)
        if inferred is None:
            return None
        start_ts, end_ts = inferred
        window_source = "inferred"

    tokens = 0
    cost = 0.0
    models: dict[str, dict[str, Any]] = {}
    span = 3600 if hour_granularity else 60
    for sample in samples:
        ts = int(sample.get("ts") or 0)
        if hour_granularity:
            if ts + span <= start_ts or ts >= end_ts:
                continue
        else:
            if ts + span <= start_ts or ts >= end_ts:
                continue
        tokens += int(sample.get("tokens") or 0)
        cost += float(sample.get("cost") or 0.0)
        s_models = sample.get("models")
        if isinstance(s_models, dict):
            for name, v in s_models.items():
                key = name if type(name) is str else str(name)
                v_cost = float(v.get("cost", 0.0))
                v_tokens = int(v.get("tokens", 0))
                slot = models.get(key)
                if slot is None:
                    models[key] = {"cost": v_cost, "tokens": v_tokens}
                else:
                    slot["cost"] += v_cost
                    slot["tokens"] += v_tokens
    return build_active_block_summary(start_ts, end_ts, now, tokens, cost, models, window_source)


def token_summary(
    today_tokens: int,
    month_tokens: int,
    source: str,
    today_cost: float = 0.0,
    month_cost: float = 0.0,
    breakdown: tuple[int, int, int] | None = None,
    daily: list[dict[str, Any]] | None = None,
    monthly: list[dict[str, Any]] | None = None,
    hourly: list[dict[str, Any]] | None = None,
    model_costs: dict[str, dict[str, Any]] | None = None,
    model_costs_7d: dict[str, dict[str, Any]] | None = None,
    model_costs_1d: dict[str, dict[str, Any]] | None = None,
    project_costs: dict[str, dict[str, Any]] | None = None,
    project_costs_7d: dict[str, dict[str, Any]] | None = None,
    project_costs_1d: dict[str, dict[str, Any]] | None = None,
    session_costs: dict[str, dict[str, Any]] | None = None,
    session_costs_7d: dict[str, dict[str, Any]] | None = None,
    session_costs_1d: dict[str, dict[str, Any]] | None = None,
    estimated_output_tokens: int = 0,
    type_split: dict[str, dict[str, dict[str, Any]]] | None = None,
    now: dt.datetime | None = None,
    active_block: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Assemble a provider's cost summary. ``type_split`` holds the "today", "7d" and
    "30d" accumulators (empty_type_split); it becomes ``typeBreakdown`` and, unless
    ``breakdown`` is given, the 30-day ``breakdown`` line. ``now`` is the summarizer's
    own local time, which the burn rate's partial day is measured from."""
    if month_tokens <= 0 and today_tokens <= 0:
        return None

    history = daily or []
    month_history = monthly or []
    hour_history = hourly or []
    week_tokens = sum(int(d.get("tokens", 0)) for d in history)
    week_cost = sum(float(d.get("cost", 0.0)) for d in history)
    month_to_date_cost = sum(
        float(d.get("cost", 0.0))
        for d in month_history
        if isinstance(d, dict) and d.get("inMonth")
    )
    burn_rate = week_cost / trailing_week_days(now)
    model_rows = model_breakdown_rows(model_costs)
    model_rows_7d = model_breakdown_rows(model_costs_7d)
    model_rows_1d = model_breakdown_rows(model_costs_1d)
    project_rows = project_breakdown_rows(project_costs)
    project_rows_7d = project_breakdown_rows(project_costs_7d)
    project_rows_1d = project_breakdown_rows(project_costs_1d)
    session_rows = session_breakdown_rows(session_costs)
    session_rows_7d = session_breakdown_rows(session_costs_7d)
    session_rows_1d = session_breakdown_rows(session_costs_1d)

    raw: dict[str, Any] = {
        "costToday": round(float(today_cost), 6),
        "cost7d": round(float(week_cost), 6),
        "cost30d": round(float(month_cost), 6),
        "costMonthToDate": round(month_to_date_cost, 6),
        "tokensToday": int(today_tokens),
        "tokens7d": int(week_tokens),
        "tokens30d": int(month_tokens),
        "burnRatePerDay": round(burn_rate, 6),
        "projectedMonthlyCost": round(burn_rate * 30.0, 6),
        "modelBreakdown": model_rows,
        "modelBreakdown7d": model_rows_7d,
        "modelBreakdown1d": model_rows_1d,
        "projectBreakdown": project_rows,
        "projectBreakdown7d": project_rows_7d,
        "projectBreakdown1d": project_rows_1d,
        "sessionBreakdown": session_rows,
        "sessionBreakdown7d": session_rows_7d,
        "sessionBreakdown1d": session_rows_1d,
    }
    if type_split is not None:
        raw["typeBreakdown"] = type_breakdown(type_split["today"], type_split["7d"],
                                              type_split["30d"])
        if breakdown is None:
            breakdown = breakdown_from_split(type_split["30d"])
    if estimated_output_tokens > 0:
        # Output tokens in the 30-day totals that were estimated rather than read from a
        # logged usage figure; the cost section explains them in a tooltip.
        raw["estimatedOutputTokens"] = int(estimated_output_tokens)
    if active_block is not None:
        raw["activeBlock"] = active_block

    if today_cost > 0.0 or month_cost > 0.0:
        result: dict[str, Any] = {
            "title": "Cost (if pay-per-use)",
            "today": f"Today: {exact_usd(today_cost)} · {compact_token_count(today_tokens)} tok",
            "last7Days": f"Last 7 days: {exact_usd(week_cost)} · {compact_token_count(week_tokens)} tok",
            "last30Days": f"Last 30 days: {exact_usd(month_cost)} · {compact_token_count(month_tokens)} tok",
            "source": source,
            "weeklyTokenUsage": history,
            "monthlyTokenUsage": month_history,
            "hourlyTokenUsage": hour_history,
            **raw,
        }
        if breakdown:
            line = cost_breakdown_line(*breakdown)
            if line:
                result["breakdown"] = line
        return result

    return {
        "title": "Tokens",
        "today": f"Today: {compact_token_count(today_tokens)} tokens",
        "last7Days": f"Last 7 days: {compact_token_count(week_tokens)} tokens",
        "last30Days": f"Last 30 days: {compact_token_count(month_tokens)} tokens",
        "source": source,
        "weeklyTokenUsage": history,
        "monthlyTokenUsage": month_history,
        "hourlyTokenUsage": hour_history,
        **raw,
    }
