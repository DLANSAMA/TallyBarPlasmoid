"""Read-only historical cost queries and RFC 4180 CSV export over local caches and archives.

Never performs network calls, never spawns workers, and never writes parse caches,
ledgers, or archives. Reads existing all-time parse caches, Antigravity's ledger,
Grok's archive, and ``cost_archive.json`` (both schema v1 and v2).
"""
from __future__ import annotations

import csv
import datetime as dt
import io
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from accounting import (
    DEFAULT_MODEL_FOR_PROVIDER,
    bucket_add,
    buckets_model_costs,
    empty_hourly_token_buckets,
    empty_monthly_token_buckets,
    empty_weekly_token_buckets,
    hourly_token_usage,
    model_breakdown_rows,
    monthly_token_usage,
    parse_timestamp,
    usage_split,
    weekly_token_usage,
)
from accounting import log_parsers as _lp
from accounting.pricing import (
    _ResolvedRates,
    _resolve_rates,
    _split_from_lanes,
    _usage_counts,
)
from parsers import as_dict
from . import cost as _cost


def _month_bounds(target_date: dt.date) -> tuple[dt.date, dt.date]:
    month_start = target_date.replace(day=1)
    next_month = (month_start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return month_start, next_month - dt.timedelta(days=1)


def _period_bounds(mode: str, target_date: dt.date) -> tuple[dt.date, dt.date]:
    if mode == "day":
        return target_date, target_date
    if mode == "week":
        return target_date - dt.timedelta(days=6), target_date
    return _month_bounds(target_date)


def _add_record_to_buckets(
    day_key: str,
    hour: int | None,
    tokens: int,
    cost: float,
    model: str,
    *,
    mode: str,
    target_iso: str,
    hourly: dict[int, dict[str, Any]] | None,
    daily: dict[str, dict[str, Any]] | None,
    monthly: dict[str, dict[str, Any]] | None,
) -> None:
    if tokens <= 0 and cost <= 0.0:
        return
    if mode == "day" and hourly is not None and day_key == target_iso:
        h = hour if (isinstance(hour, int) and 0 <= hour <= 23) else 0
        bucket_add(hourly[h], tokens, cost, model)
    elif mode == "week" and daily is not None and day_key in daily:
        bucket_add(daily[day_key], tokens, cost, model)
    elif mode == "month" and monthly is not None and day_key in monthly and monthly[day_key].get("inMonth"):
        bucket_add(monthly[day_key], tokens, cost, model)


def _project_matches(project_name: str, project_path: str, query: str | None) -> bool:
    """Case-insensitive substring match against a project's display name or full path."""
    if not query:
        return True
    q = query.strip().lower()
    if not q:
        return True
    return q in (project_name or "").lower() or q in (project_path or "").lower()


def _claude_window_bounds(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> tuple[int | None, int | None]:
    window_start: int | None = None
    if start_date is not None:
        start_dt = dt.datetime.combine(start_date, dt.time.min).astimezone()
        window_start = int(start_dt.timestamp())
    window_end_excl: int | None = None
    if end_date is not None:
        end_dt = dt.datetime.combine(end_date + dt.timedelta(days=1), dt.time.min).astimezone()
        window_end_excl = int(end_dt.timestamp())
    return window_start, window_end_excl


def _load_claude_store(*, include_extra_roots: bool = False) -> _lp._ClaudeLogStore:
    cache_path = _lp._PARSE_CACHE_DIR / "claude_logs.json"
    primary = Path.home() / ".claude" / "projects"
    extra_roots = _lp._claude_extra_roots(primary) if include_extra_roots else ()
    store = _lp._ClaudeLogStore(cache_path, primary, extra_roots=extra_roots)
    store.load()
    return store


def _bounds_overlap_window(
    lo: int | None,
    hi: int | None,
    window_start: int | None,
    window_end_excl: int | None,
) -> bool:
    if hi is None:
        return False
    if window_start is not None and hi < window_start:
        return False
    if window_end_excl is not None and lo is not None and lo >= window_end_excl:
        return False
    return True


def _claude_has_zero_live_overlap(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ClaudeLogStore | None = None,
) -> bool:
    """True when Claude's index + hot metadata prove no live transcript overlaps
    ``[start_date, end_date]`` without opening any monthly shard."""
    if store is None:
        store = _load_claude_store()
    if store.legacy:
        return False
    window_start, window_end_excl = _claude_window_bounds(start_date, end_date)
    seen_keys: set[str] = set()
    for source_keys in (store.index.keys(), store.hot_raw.keys()):
        for key in source_keys:
            if key in seen_keys:
                continue
            seen_keys.add(key)
            bounds = store.peek_bounds(key)
            if bounds is None:
                return False
            lo, hi = bounds
            if _bounds_overlap_window(lo, hi, window_start, window_end_excl):
                return False
    return True


def _iter_claude_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> list[tuple[str, int, int, float, str, str, str, str]]:
    """Read-only scan of Claude's parse cache store (idx + monthly shards + hot + legacy)."""
    cache_path = _lp._PARSE_CACHE_DIR / "claude_logs.json"
    primary = Path.home() / ".claude" / "projects"
    extra_roots = _lp._claude_extra_roots(primary)
    all_roots = (primary, *extra_roots)
    store = _lp._ClaudeLogStore(cache_path, primary, extra_roots=extra_roots)
    store.load()

    window_start, window_end_excl = _claude_window_bounds(start_date, end_date)

    all_keys: list[str] = []
    seen_keys: set[str] = set()
    for source_keys in (store.index.keys(), store.hot_raw.keys(), store.legacy.keys()):
        for k in source_keys:
            if k not in seen_keys:
                seen_keys.add(k)
                all_keys.append(k)

    def _read_only_states() -> Iterator[tuple[dict[str, Any], str, str, str]]:
        for key in all_keys:
            if window_start is not None or window_end_excl is not None:
                bounds = store.peek_bounds(key)
                if bounds is not None:
                    lo, hi = bounds
                    if hi is None:
                        continue
                    if window_start is not None and hi < window_start:
                        continue
                    if window_end_excl is not None and lo is not None and lo >= window_end_excl:
                        continue
            entry = store.resolve(key)
            if entry is None and key in store.legacy:
                entry = store.from_legacy(key)
            if not isinstance(entry, dict):
                continue
            state = entry.get("s")
            if isinstance(state, dict):
                project_name, project_path, session_id = _lp._claude_path_attribution(Path(key), all_roots)
                yield state, project_name, project_path, session_id

    records, _estimated = _lp._fold_claude_states(
        _read_only_states(),
        window_start=window_start,
        window_end_excl=window_end_excl,
    )
    start_iso = start_date.isoformat() if start_date is not None else None
    end_iso = end_date.isoformat() if end_date is not None else None
    out_rows: list[tuple[str, int, int, float, str, str, str, str]] = []
    for _t, day_key, hour, part_model, split, project_name, project_path, session_id in (
        _lp._iter_claude_attributed_priced_parts(records, start_iso=start_iso, end_iso=end_iso)
    ):
        if split.tokens > 0 or split.cost > 0.0:
            out_rows.append((
                day_key, hour, split.tokens, split.cost, str(part_model),
                project_name, project_path, session_id,
            ))
    return out_rows


def _iter_claude_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ClaudeLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
) -> list[tuple[str, int, int, float, str]]:
    """Read-only scan of Claude's parse cache store with per-bucket integer lane aggregation."""
    effective_gaps = list(gaps) if gaps is not None else [(start_date, end_date)]
    if not effective_gaps:
        return []

    if store is None:
        store = _load_claude_store()

    gap_windows = [_claude_window_bounds(g_start, g_end) for g_start, g_end in effective_gaps]
    gap_iso_ranges = [
        (
            g_start.isoformat() if g_start is not None else None,
            g_end.isoformat() if g_end is not None else None,
        )
        for g_start, g_end in effective_gaps
    ]
    has_bounds = any(ws is not None or we is not None for ws, we in gap_windows)
    fold_window_start: int | None = (
        None
        if any(ws is None for ws, _ in gap_windows)
        else min(ws for ws, _ in gap_windows if ws is not None)
    )
    fold_window_end_excl: int | None = (
        None
        if any(we is None for _, we in gap_windows)
        else max(we for _, we in gap_windows if we is not None)
    )

    all_keys: list[str] = []
    seen_keys: set[str] = set()
    for source_keys in (store.index.keys(), store.hot_raw.keys(), store.legacy.keys()):
        for k in source_keys:
            if k not in seen_keys:
                seen_keys.add(k)
                all_keys.append(k)

    def _read_only_states() -> Iterator[dict[str, Any]]:
        for key in all_keys:
            if has_bounds:
                bounds = store.peek_bounds(key)
                if bounds is not None:
                    lo, hi = bounds
                    if not any(_bounds_overlap_window(lo, hi, ws, we) for ws, we in gap_windows):
                        continue
            entry = store.resolve(key)
            if entry is None and key in store.legacy:
                entry = store.from_legacy(key)
            if not isinstance(entry, dict):
                continue
            state = entry.get("s")
            if isinstance(state, dict):
                yield state

    records, _estimated = _lp._fold_claude_states(
        _read_only_states(),
        window_start=fold_window_start,
        window_end_excl=fold_window_end_excl,
    )

    local_slots: dict[int, tuple[str, int]] = {}
    rate_cache: dict[tuple[Any, str], _ResolvedRates] = {}
    groups: dict[tuple[str, int, Any, bool, bool], list[int]] = {}
    out_rows: list[tuple[str, int, int, float, str]] = []

    single_gap = len(gap_iso_ranges) == 1
    single_start_iso, single_end_iso = gap_iso_ranges[0]

    def _accum_part(part_usage: Any, part_model: Any, day_key: str, hour: int) -> None:
        if not isinstance(part_usage, dict):
            split = usage_split(part_usage, part_model, day_key)
            if split.tokens > 0 or split.cost > 0.0:
                out_rows.append((day_key, hour, split.tokens, split.cost, str(part_model)))
            return
        n = _usage_counts(part_usage)
        typed_total = (
            n.uncached_input + n.tool + n.output
            + n.cache_read_separate + n.cached_within_input
            + n.cache_create_tokens
        )
        if n.explicit_total is not None:
            unsplit = n.explicit_total - typed_total
            if unsplit < 0:
                split = usage_split(part_usage, part_model, day_key)
                if split.tokens > 0 or split.cost > 0.0:
                    out_rows.append((day_key, hour, split.tokens, split.cost, str(part_model)))
                return
        else:
            unsplit = 0
        rate_key = (part_model, day_key)
        rates = rate_cache.get(rate_key)
        if rates is None:
            rates = rate_cache[rate_key] = _resolve_rates(part_model, day_key)
        prompt = n.input + n.tool + n.cache_create + n.cache_read_separate
        is_long = bool(rates.threshold and prompt > rates.threshold)
        is_fast = n.fast and rates.is_claude
        group_key = (day_key, hour, part_model, is_long, is_fast)
        lanes = groups.get(group_key)
        if lanes is None:
            groups[group_key] = [
                n.uncached_input,
                n.output,
                n.tool,
                n.cache_create_1h,
                n.cache_create - n.cache_create_1h,
                n.cache_read_separate,
                n.cached_within_input,
                n.cache_create_tokens,
                unsplit,
            ]
        else:
            lanes[0] += n.uncached_input
            lanes[1] += n.output
            lanes[2] += n.tool
            lanes[3] += n.cache_create_1h
            lanes[4] += n.cache_create - n.cache_create_1h
            lanes[5] += n.cache_read_separate
            lanes[6] += n.cached_within_input
            lanes[7] += n.cache_create_tokens
            lanes[8] += unsplit

    for rec in records:
        usage, model, t, _out = rec[:4]
        minute = t // 60
        slot = local_slots.get(minute)
        if slot is None:
            local = dt.datetime.fromtimestamp(minute * 60)
            slot = local_slots[minute] = (local.date().isoformat(), local.hour)
        day_key, hour = slot
        if single_gap:
            if single_start_iso is not None and day_key < single_start_iso:
                continue
            if single_end_iso is not None and day_key > single_end_iso:
                continue
        elif not any(
            (s is None or day_key >= s) and (e is None or day_key <= e)
            for s, e in gap_iso_ranges
        ):
            continue
        _accum_part(usage, model, day_key, hour)
        if type(usage) is dict and "advisor" in usage:
            for part_usage, part_model in _lp._advisor_parts(usage, model):
                _accum_part(part_usage, part_model, day_key, hour)

    for (day_key, hour, part_model, is_long, is_fast), lanes in groups.items():
        rates = rate_cache[(part_model, day_key)]
        split = _split_from_lanes(
            rates,
            is_long=is_long,
            is_fast=is_fast,
            uncached_input=lanes[0],
            output=lanes[1],
            tool=lanes[2],
            cache_create_1h=lanes[3],
            cache_create_5m=lanes[4],
            cache_read_separate=lanes[5],
            cached_within_input=lanes[6],
            cache_create_tokens=lanes[7],
            unsplit_tokens=lanes[8],
        )
        if split.tokens > 0 or split.cost > 0.0:
            out_rows.append((day_key, hour, split.tokens, split.cost, str(part_model)))
    return out_rows


def _iter_parse_cache_records_with_keys(
    cache_name: str,
    version: int,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    dedupe: bool = False,
) -> Iterator[tuple[str, dict[str, Any], dt.datetime, str]]:
    """Yield ``(file_key, record, timestamp, day_key)`` from a provider parse cache within date bounds."""
    files = _lp._load_parse_cache(_lp._PARSE_CACHE_DIR / cache_name, version)
    start_iso = start_date.isoformat() if start_date is not None else None
    end_iso = end_date.isoformat() if end_date is not None else None
    seen: set[str] = set()
    for file_key, entry in files.items():
        if not isinstance(entry, dict):
            continue
        for record in entry.get("records") or entry.get("r") or []:
            if not isinstance(record, dict):
                continue
            ts = parse_timestamp(record.get("t") or "")
            if ts is None:
                continue
            if dedupe:
                dedupe_key = str(record.get("r") or "")
                if dedupe_key:
                    if dedupe_key in seen:
                        continue
                    seen.add(dedupe_key)
            day_key = ts.date().isoformat()
            if start_iso is not None and day_key < start_iso:
                continue
            if end_iso is not None and day_key > end_iso:
                continue
            yield str(file_key), record, ts, day_key


def _iter_parse_cache_records(
    cache_name: str,
    version: int,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    dedupe: bool = False,
) -> Iterator[tuple[dict[str, Any], dt.datetime, str]]:
    """Yield ``(record, timestamp, day_key)`` from a provider parse cache within date bounds."""
    for _file_key, record, ts, day_key in _iter_parse_cache_records_with_keys(
        cache_name, version, start_date, end_date, dedupe=dedupe
    ):
        yield record, ts, day_key


def _iter_codex_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> list[tuple[str, int, int, float, str, str, str, str]]:
    out_rows: list[tuple[str, int, int, float, str, str, str, str]] = []
    for file_key, record, ts, day_key in _iter_parse_cache_records_with_keys(
        "codex_logs.json", _lp._CODEX_PARSE_VERSION, start_date, end_date
    ):
        model = record.get("m") or DEFAULT_MODEL_FOR_PROVIDER["codex"]
        split = usage_split(record.get("u"), model, day_key)
        if split.tokens > 0 or split.cost > 0.0:
            project_path = str(record.get("p") or "")
            project_name = _lp._project_display_name(project_path)
            session_id = str(record.get("s") or Path(file_key).stem)
            out_rows.append((
                day_key, ts.hour, split.tokens, split.cost, str(model),
                project_name, project_path, session_id,
            ))
    return out_rows


def _iter_codex_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> list[tuple[str, int, int, float, str]]:
    return [
        (d, h, tok, c, m)
        for d, h, tok, c, m, _proj, _ppath, _sid in _iter_codex_attributed_records(start_date, end_date)
    ]


def _iter_gemini_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> list[tuple[str, int, int, float, str, str, str, str]]:
    gemini_root = Path.home() / ".gemini"
    out_rows: list[tuple[str, int, int, float, str, str, str, str]] = []
    for file_key, record, ts, day_key in _iter_parse_cache_records_with_keys(
        "gemini_logs.json", _lp._GEMINI_PARSE_VERSION, start_date, end_date, dedupe=True
    ):
        tokens_data = record.get("u")
        if not isinstance(tokens_data, dict):
            continue
        model = record.get("m") or DEFAULT_MODEL_FOR_PROVIDER["gemini"]
        split = usage_split(tokens_data, model, day_key)
        if split.tokens > 0 or split.cost > 0.0:
            project_name, project_path, session_id = _lp._gemini_path_attribution(Path(file_key), gemini_root)
            out_rows.append((
                day_key, ts.hour, split.tokens, split.cost, str(model),
                project_name, project_path, session_id,
            ))
    return out_rows


def _iter_grok_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> list[tuple[str, int | None, int, float, str, str, str, str]]:
    session_models, session_projects = _lp._load_grok_session_meta()
    start_iso = start_date.isoformat() if start_date is not None else None
    end_iso = end_date.isoformat() if end_date is not None else None
    live_by_day: dict[str, list[tuple[int, int, float, str, str, str, str]]] = {}
    live_day_tokens: dict[str, int] = {}

    for record, ts, day_key in _iter_parse_cache_records(
        "grok_logs.json", _lp._GROK_PARSE_VERSION, start_date, end_date, dedupe=True
    ):
        request_key = str(record.get("r") or "")
        sid = request_key.split(":", 1)[0] if request_key else ""
        raw_model = record.get("m")
        if not raw_model and sid:
            raw_model = session_models.get(sid)
        project_path = session_projects.get(sid, "") if sid else ""
        project_name = _lp._project_display_name(project_path)
        display_model = _lp._display_grok_model(raw_model)
        pricing_model = _lp._grok_cli_pricing_model(raw_model or display_model)
        split = usage_split(record.get("u"), pricing_model, day_key)
        if split.tokens <= 0 and split.cost <= 0.0:
            continue
        live_by_day.setdefault(day_key, []).append((
            ts.hour, split.tokens, split.cost, str(display_model),
            project_name, project_path, sid,
        ))
        live_day_tokens[day_key] = live_day_tokens.get(day_key, 0) + split.tokens

    archive = _lp._load_grok_archive()
    arch_days = archive.get("days") if isinstance(archive, dict) else {}
    out_rows: list[tuple[str, int | None, int, float, str, str, str, str]] = []
    archive_wins: set[str] = set()

    if isinstance(arch_days, dict):
        for day_key, rec in arch_days.items():
            if not isinstance(day_key, str) or not isinstance(rec, dict):
                continue
            if start_iso is not None and day_key < start_iso:
                continue
            if end_iso is not None and day_key > end_iso:
                continue
            d_tokens = int(rec.get("tokens") or 0)
            d_cost = float(rec.get("cost") or 0.0)
            if d_tokens <= 0 and d_cost <= 0.0:
                continue
            if d_tokens > live_day_tokens.get(day_key, 0):
                archive_wins.add(day_key)
                models = as_dict(rec.get("models"))
                if models:
                    for mname, mrec in models.items():
                        if isinstance(mrec, dict):
                            out_rows.append((
                                day_key,
                                None,
                                int(mrec.get("tokens") or 0),
                                float(mrec.get("cost") or 0.0),
                                str(mname),
                                "",
                                "",
                                "",
                            ))
                else:
                    out_rows.append((day_key, None, d_tokens, d_cost, "Grok Build", "", "", ""))

    for day_key, day_rows in live_by_day.items():
        if day_key in archive_wins:
            continue
        for hour, tokens, cost, model, project_name, project_path, sid in day_rows:
            out_rows.append((day_key, hour, tokens, cost, model, project_name, project_path, sid))
    return out_rows


def _iter_antigravity_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> list[tuple[str, int | None, int, float, str]]:
    """Read-only scan of Antigravity's persisted token ledger and CLI usage file."""
    ledger = _cost._load_antigravity_ledger()
    entries, learned_names = _cost._merge_antigravity_entries(ledger)
    if not entries:
        return []

    start_iso = start_date.isoformat() if start_date is not None else None
    end_iso = end_date.isoformat() if end_date is not None else None
    pricer = _cost._AntigravityEntryPricer(learned_names)
    family_cache: dict[tuple[Any, Any], str] = {}

    out_rows: list[tuple[str, int | None, int, float, str]] = []
    for key, e in entries.items():
        if not isinstance(e, dict):
            continue
        day_key = str(e.get("d") or "")
        if len(day_key) != 10:
            continue
        if start_iso is not None and day_key < start_iso:
            continue
        if end_iso is not None and day_key > end_iso:
            continue
        u = int(e.get("u") or 0)
        c_tok = int(e.get("c") or 0)
        o = int(e.get("o") or 0)
        tok = u + c_tok + o
        if tok <= 0:
            continue
        per_call = not key.startswith("cli:") and e.get("n", 1) == 1
        cost, _parts = pricer.cost_of(e, per_call=per_call)
        fk = (e.get("me"), e.get("model"))
        mname = family_cache.get(fk)
        if mname is None:
            mname = _cost._model_family(_cost._resolve_model_display(e, learned=learned_names))
            family_cache[fk] = mname
        h = e.get("h")
        hour = h if (isinstance(h, int) and 0 <= h <= 23) else None
        out_rows.append((day_key, hour, tok, cost, str(mname)))
    return out_rows


def _iter_provider_attributed_records(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> Sequence[tuple[str, int | None, int, float, str, str, str, str]]:
    if provider == "claude":
        return _iter_claude_attributed_records(start_date, end_date)
    if provider == "codex":
        return _iter_codex_attributed_records(start_date, end_date)
    if provider == "gemini":
        return _iter_gemini_attributed_records(start_date, end_date)
    if provider == "grok":
        return _iter_grok_attributed_records(start_date, end_date)
    if provider == "antigravity":
        return [
            (d, h, tok, c, m, "", "", "")
            for d, h, tok, c, m in _iter_antigravity_cached_records(start_date, end_date)
        ]
    return []


def _iter_provider_cached_records(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> Sequence[tuple[str, int | None, int, float, str]]:
    if provider == "claude":
        return _iter_claude_cached_records(start_date, end_date)
    if provider == "codex":
        return _iter_codex_cached_records(start_date, end_date)
    if provider == "gemini":
        return [
            (d, h, tok, c, m)
            for d, h, tok, c, m, _proj, _ppath, _sid in _iter_gemini_attributed_records(start_date, end_date)
        ]
    if provider == "grok":
        return [
            (d, h, tok, c, m)
            for d, h, tok, c, m, _proj, _ppath, _sid in _iter_grok_attributed_records(start_date, end_date)
        ]
    if provider == "antigravity":
        return _iter_antigravity_cached_records(start_date, end_date)
    return []


_DEFAULT_ITER_PROVIDER_CACHED_RECORDS = _iter_provider_cached_records


def _apply_archive_day(bucket: dict[str, Any], day_entry: dict[str, Any], default_model: str) -> None:
    models = day_entry.get("models")
    if isinstance(models, list) and models:
        added_tokens = 0
        added_cost = 0.0
        for m in models:
            if not isinstance(m, dict):
                continue
            m_tok = int(m.get("tokens") or 0)
            m_cost = float(m.get("cost") or 0.0)
            if m_tok > 0 or m_cost > 0.0:
                bucket_add(bucket, m_tok, m_cost, str(m.get("model") or default_model))
                added_tokens += m_tok
                added_cost += m_cost
        rem_tok = int(day_entry.get("tokens") or 0) - added_tokens
        rem_cost = float(day_entry.get("cost") or 0.0) - added_cost
        if rem_tok > 0 or rem_cost > 1e-6:
            bucket_add(bucket, max(0, rem_tok), max(0.0, rem_cost), "Other")
    else:
        bucket_add(
            bucket,
            int(day_entry.get("tokens") or 0),
            float(day_entry.get("cost") or 0.0),
            default_model,
        )


def query_cost_history(
    provider: str,
    mode: str,
    target_date: dt.date,
    *,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Query historical cost/token buckets for one provider and period from local caches
    and ``cost_archive.json`` without network calls or cache writes."""
    if mode not in ("day", "week", "month"):
        raise ValueError(f"unsupported mode: {mode}")

    period_start, period_end = _period_bounds(mode, target_date)
    target_iso = target_date.isoformat()
    current = now.astimezone() if now is not None else dt.datetime.now(dt.UTC).astimezone()
    current_month_key = current.strftime("%Y-%m")

    hourly = empty_hourly_token_buckets(target_date) if mode == "day" else None
    daily = empty_weekly_token_buckets(target_date) if mode == "week" else None
    monthly = empty_monthly_token_buckets(target_date) if mode == "month" else None

    archive = _cost._load_cost_archive()
    months_map = archive.get("months") if isinstance(archive, dict) else {}
    if not isinstance(months_map, dict):
        months_map = {}

    from_archive = False
    partial = False
    archive_models: list[dict[str, Any]] | None = None
    override_totals: tuple[int, float] | None = None
    default_model = DEFAULT_MODEL_FOR_PROVIDER.get(provider, provider.title())

    skip_live_scan = False
    claude_store: _lp._ClaudeLogStore | None = None
    if mode == "month" and monthly is not None:
        month_key = target_date.strftime("%Y-%m")
        is_past_month = month_key < current_month_key
        month_rec = months_map.get(month_key)
        if is_past_month and isinstance(month_rec, dict):
            prov_arc = month_rec.get(provider)
            if isinstance(prov_arc, dict):
                arc_days = prov_arc.get("days")
                arc_tokens = int(prov_arc.get("tokens") or 0)
                arc_cost = float(prov_arc.get("cost") or 0.0)
                has_v2_days = isinstance(arc_days, dict) and bool(arc_days) and (arc_tokens > 0 or arc_cost > 0.0)
                is_sealed = bool(month_rec.get("sealed")) and not bool(month_rec.get("partial"))
                zero_live_overlap = False
                if has_v2_days and not is_sealed and provider == "claude":
                    claude_store = _load_claude_store()
                    zero_live_overlap = _claude_has_zero_live_overlap(
                        period_start, period_end, store=claude_store
                    )
                if has_v2_days and (is_sealed or zero_live_overlap):
                    skip_live_scan = True
                    from_archive = True
                    partial = bool(month_rec.get("partial"))
                    assert isinstance(arc_days, dict)
                    for day_iso, day_entry in arc_days.items():
                        if (
                            isinstance(day_entry, dict)
                            and day_iso in monthly
                            and monthly[day_iso].get("inMonth")
                        ):
                            _apply_archive_day(monthly[day_iso], day_entry, default_model)
                    if isinstance(prov_arc.get("models"), list) and prov_arc["models"]:
                        archive_models = _cost._clean_model_rows(prov_arc["models"], limit=6)

    if not skip_live_scan:
        if (
            provider == "claude"
            and claude_store is not None
            and _iter_provider_cached_records is _DEFAULT_ITER_PROVIDER_CACHED_RECORDS
        ):
            rows: Sequence[tuple[str, int | None, int, float, str]] = _iter_claude_cached_records(
                period_start, period_end, store=claude_store
            )
        else:
            rows = _iter_provider_cached_records(provider, period_start, period_end)
        for day_key, hour, tokens, cost, model in rows:
            _add_record_to_buckets(
                day_key,
                hour,
                tokens,
                cost,
                model,
                mode=mode,
                target_iso=target_iso,
                hourly=hourly,
                daily=daily,
                monthly=monthly,
            )

        if mode == "month" and monthly is not None:
            month_key = target_date.strftime("%Y-%m")
            month_rec = months_map.get(month_key)
            if isinstance(month_rec, dict):
                partial = bool(month_rec.get("partial"))
                prov_arc = month_rec.get(provider)
                if isinstance(prov_arc, dict):
                    live_tokens = sum(int(b["tokens"]) for b in monthly.values() if b.get("inMonth"))
                    arc_tokens = int(prov_arc.get("tokens") or 0)
                    arc_cost = float(prov_arc.get("cost") or 0.0)
                    is_past_month = month_key < current_month_key
                    if (live_tokens == 0 and (arc_tokens > 0 or arc_cost > 0.0)) or (
                        is_past_month and arc_tokens > live_tokens
                    ):
                        from_archive = True
                        arc_days = prov_arc.get("days")
                        if isinstance(arc_days, dict) and arc_days:
                            monthly = empty_monthly_token_buckets(target_date)
                            for day_iso, day_entry in arc_days.items():
                                if (
                                    isinstance(day_entry, dict)
                                    and day_iso in monthly
                                    and monthly[day_iso].get("inMonth")
                                ):
                                    _apply_archive_day(monthly[day_iso], day_entry, default_model)
                        else:
                            override_totals = (arc_tokens, arc_cost)
                        if isinstance(prov_arc.get("models"), list) and prov_arc["models"]:
                            archive_models = _cost._clean_model_rows(prov_arc["models"], limit=6)
        elif mode == "week" and daily is not None:
            for day_iso, bucket in daily.items():
                if int(bucket.get("tokens") or 0) > 0:
                    continue
                month_rec = months_map.get(day_iso[:7])
                if not isinstance(month_rec, dict):
                    continue
                prov_arc = month_rec.get(provider)
                if not isinstance(prov_arc, dict):
                    continue
                arc_days = prov_arc.get("days")
                if isinstance(arc_days, dict) and isinstance(arc_days.get(day_iso), dict):
                    _apply_archive_day(bucket, arc_days[day_iso], default_model)
                    from_archive = True
                    if month_rec.get("partial"):
                        partial = True
        elif mode == "day" and hourly is not None:
            live_tokens = sum(int(b["tokens"]) for b in hourly.values())
            if live_tokens == 0:
                month_rec = months_map.get(target_iso[:7])
                if isinstance(month_rec, dict):
                    prov_arc = month_rec.get(provider)
                    if isinstance(prov_arc, dict):
                        arc_days = prov_arc.get("days")
                        if isinstance(arc_days, dict) and isinstance(arc_days.get(target_iso), dict):
                            day_entry = arc_days[target_iso]
                            from_archive = True
                            partial = bool(month_rec.get("partial"))
                            override_totals = (
                                int(day_entry.get("tokens") or 0),
                                float(day_entry.get("cost") or 0.0),
                            )
                            if isinstance(day_entry.get("models"), list) and day_entry["models"]:
                                archive_models = _cost._clean_model_rows(day_entry["models"], limit=6)

    if mode == "day" and hourly is not None:
        serialized = hourly_token_usage(hourly)
        total_tokens = sum(int(b["tokens"]) for b in serialized)
        total_cost = sum(float(b["cost"]) for b in serialized)
        models_out = model_breakdown_rows(buckets_model_costs(hourly), limit=6)
    elif mode == "week" and daily is not None:
        serialized = weekly_token_usage(daily)
        total_tokens = sum(int(b["tokens"]) for b in serialized)
        total_cost = sum(float(b["cost"]) for b in serialized)
        models_out = model_breakdown_rows(buckets_model_costs(daily), limit=6)
    else:
        assert monthly is not None
        serialized = monthly_token_usage(monthly)
        total_tokens = sum(int(b["tokens"]) for b in serialized if b.get("inMonth"))
        total_cost = sum(float(b["cost"]) for b in serialized if b.get("inMonth"))
        in_month_buckets = {k: v for k, v in monthly.items() if v.get("inMonth")}
        models_out = model_breakdown_rows(buckets_model_costs(in_month_buckets), limit=6)

    if override_totals is not None:
        total_tokens, total_cost = override_totals
    if archive_models is not None:
        models_out = archive_models

    return {
        "ok": True,
        "provider": provider,
        "mode": mode,
        "date": target_iso,
        "periodStart": period_start.isoformat(),
        "periodEnd": period_end.isoformat(),
        "buckets": serialized,
        "totalTokens": int(total_tokens),
        "totalCost": round(float(total_cost), 6),
        "models": models_out,
        "fromArchive": from_archive,
        "partial": partial,
    }


def _merge_date_intervals(intervals: list[tuple[dt.date, dt.date]]) -> list[tuple[dt.date, dt.date]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged: list[tuple[dt.date, dt.date]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + dt.timedelta(days=1):
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def _subtract_date_intervals(
    date_from: dt.date | None,
    date_to: dt.date | None,
    covered: list[tuple[dt.date, dt.date]],
) -> list[tuple[dt.date | None, dt.date | None]]:
    """Return contiguous uncovered date ranges within ``[date_from, date_to]``."""
    merged = _merge_date_intervals(covered)
    if date_from is None and date_to is None:
        return [(None, None)]
    if date_from is not None and date_to is None:
        cursor = date_from
        for c_start, c_end in merged:
            if c_end < cursor:
                continue
            if c_start > cursor:
                break
            cursor = c_end + dt.timedelta(days=1)
        return [(cursor, None)]
    if date_from is None and date_to is not None:
        end_cursor = date_to
        for c_start, c_end in reversed(merged):
            if c_start > end_cursor:
                continue
            if c_end < end_cursor:
                break
            end_cursor = c_start - dt.timedelta(days=1)
        return [(None, end_cursor)]
    assert date_from is not None and date_to is not None
    if date_from > date_to:
        return []
    gaps: list[tuple[dt.date | None, dt.date | None]] = []
    cursor = date_from
    for c_start, c_end in merged:
        if c_end < cursor:
            continue
        if c_start > date_to:
            break
        if c_start > cursor:
            gaps.append((cursor, min(c_start - dt.timedelta(days=1), date_to)))
        cursor = max(cursor, c_end + dt.timedelta(days=1))
        if cursor > date_to:
            break
    if cursor <= date_to:
        gaps.append((cursor, date_to))
    return gaps


def _covered_intervals_for_provider(
    prov: str,
    months_map: dict[str, Any],
    current_month_key: str,
    live_summaries: dict[str, Any] | None,
    live_summaries_authoritative: bool,
) -> list[tuple[dt.date, dt.date]]:
    intervals: list[tuple[dt.date, dt.date]] = []
    for month_key, month_rec in months_map.items():
        if (
            not isinstance(month_key, str)
            or len(month_key) != 7
            or month_key >= current_month_key
            or not isinstance(month_rec, dict)
            or not month_rec.get("sealed")
            or month_rec.get("partial")
        ):
            continue
        prov_arc = month_rec.get(prov)
        if not isinstance(prov_arc, dict):
            continue
        arc_days = prov_arc.get("days")
        if not isinstance(arc_days, dict) or not arc_days:
            continue
        try:
            anchor = dt.date.fromisoformat(f"{month_key}-01")
        except ValueError:
            continue
        intervals.append(_month_bounds(anchor))

    if live_summaries_authoritative and isinstance(live_summaries, dict):
        summary = live_summaries.get(prov)
        if isinstance(summary, dict) and not summary.get("stale"):
            live_dates: set[dt.date] = set()
            for key_name, require_in_month in (("monthlyTokenUsage", True), ("weeklyTokenUsage", False)):
                for b in summary.get(key_name) or []:
                    if not isinstance(b, dict):
                        continue
                    if require_in_month and not b.get("inMonth"):
                        continue
                    raw_day_key = b.get("date")
                    if not isinstance(raw_day_key, str) or len(raw_day_key) != 10:
                        continue
                    try:
                        live_dates.add(dt.date.fromisoformat(raw_day_key))
                    except ValueError:
                        continue
            for d in live_dates:
                intervals.append((d, d))
    return _merge_date_intervals(intervals)


def collect_cost_history_rows(
    providers: Iterable[str],
    *,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    granularity: str = "day",
    live_summaries: dict[str, Any] | None = None,
    group_by: str = "provider",
    project: str | None = None,
    live_summaries_authoritative: bool = False,
    now: dt.datetime | None = None,
) -> list[dict[str, Any]]:
    """Collect filtered daily/monthly ``{date, provider, tokens, cost_usd}`` rows, or
    project/session-grouped rows (``group_by='project'|'session'``) with optional
    ``project`` filtering across providers from local parse caches, ledgers,
    ``cost_archive.json``, and optional live cost summaries."""
    if granularity not in ("day", "month"):
        raise ValueError(f"unsupported granularity: {granularity}")
    if group_by not in ("provider", "project", "session"):
        raise ValueError(f"unsupported group_by: {group_by}")

    provider_list = list(providers)

    if group_by == "project":
        proj_totals: dict[tuple[str, str, str], list[Any]] = {}
        seen_provs: set[str] = set()
        for prov in provider_list:
            for _day_key, _hour, tokens, cost, _model, proj_name, proj_path, _sid in (
                _iter_provider_attributed_records(prov, date_from, date_to)
            ):
                if not proj_name or not _project_matches(proj_name, proj_path, project):
                    continue
                seen_provs.add(prov)
                key = (prov, proj_name, proj_path or proj_name)
                slot = proj_totals.get(key)
                if slot is None:
                    proj_totals[key] = [int(tokens), float(cost)]
                else:
                    slot[0] += int(tokens)
                    slot[1] += float(cost)
        if isinstance(live_summaries, dict) and date_from is None and date_to is None:
            for prov in provider_list:
                if prov in seen_provs:
                    continue
                summary = live_summaries.get(prov)
                if not isinstance(summary, dict):
                    continue
                for row in summary.get("projectBreakdown") or []:
                    if not isinstance(row, dict):
                        continue
                    proj_name = str(row.get("project") or "")
                    proj_path = str(row.get("path") or proj_name)
                    if not proj_name or not _project_matches(proj_name, proj_path, project):
                        continue
                    tok = int(row.get("tokens") or 0)
                    cost_val = float(row.get("cost") or 0.0)
                    if tok <= 0 and cost_val <= 0.0:
                        continue
                    key = (prov, proj_name, proj_path)
                    slot = proj_totals.get(key)
                    if slot is None:
                        proj_totals[key] = [tok, cost_val]
                    else:
                        slot[0] += tok
                        slot[1] += cost_val
        rows: list[dict[str, Any]] = [
            {
                "provider": prov,
                "project": proj_name,
                "path": proj_path,
                "tokens": int(vals[0]),
                "cost_usd": round(float(vals[1]), 6),
            }
            for (prov, proj_name, proj_path), vals in proj_totals.items()
            if int(vals[0]) > 0 or float(vals[1]) > 0.0
        ]
        rows.sort(key=lambda r: (-float(r["cost_usd"]), -int(r["tokens"]), str(r["provider"]), str(r["project"]), str(r["path"])))
        return rows

    if group_by == "session":
        sess_totals: dict[tuple[str, str], list[Any]] = {}
        seen_provs = set()
        for prov in provider_list:
            for _day_key, _hour, tokens, cost, _model, proj_name, proj_path, sid in (
                _iter_provider_attributed_records(prov, date_from, date_to)
            ):
                if not sid or not _project_matches(proj_name, proj_path, project):
                    continue
                seen_provs.add(prov)
                skey = (prov, sid)
                slot = sess_totals.get(skey)
                if slot is None:
                    sess_totals[skey] = [proj_name, proj_path, int(tokens), float(cost)]
                else:
                    slot[2] += int(tokens)
                    slot[3] += float(cost)
                    if not slot[0] and proj_name:
                        slot[0] = proj_name
                    if not slot[1] and proj_path:
                        slot[1] = proj_path
        if isinstance(live_summaries, dict) and date_from is None and date_to is None:
            for prov in provider_list:
                if prov in seen_provs:
                    continue
                summary = live_summaries.get(prov)
                if not isinstance(summary, dict):
                    continue
                for row in summary.get("sessionBreakdown") or []:
                    if not isinstance(row, dict):
                        continue
                    sid = str(row.get("session") or "")
                    proj_name = str(row.get("project") or "")
                    proj_path = str(row.get("path") or proj_name)
                    if not sid or not _project_matches(proj_name, proj_path, project):
                        continue
                    tok = int(row.get("tokens") or 0)
                    cost_val = float(row.get("cost") or 0.0)
                    if tok <= 0 and cost_val <= 0.0:
                        continue
                    skey = (prov, sid)
                    slot = sess_totals.get(skey)
                    if slot is None:
                        sess_totals[skey] = [proj_name, proj_path, tok, cost_val]
                    else:
                        slot[2] += tok
                        slot[3] += cost_val
        rows = [
            {
                "provider": prov,
                "project": str(vals[0]),
                "session": sid,
                "tokens": int(vals[2]),
                "cost_usd": round(float(vals[3]), 6),
            }
            for (prov, sid), vals in sess_totals.items()
            if int(vals[2]) > 0 or float(vals[3]) > 0.0
        ]
        rows.sort(key=lambda r: (-float(r["cost_usd"]), -int(r["tokens"]), str(r["provider"]), str(r["project"]), str(r["session"])))
        return rows

    start_iso = date_from.isoformat() if date_from is not None else None
    end_iso = date_to.isoformat() if date_to is not None else None
    start_month = start_iso[:7] if start_iso is not None else None
    end_month = end_iso[:7] if end_iso is not None else None

    current = now.astimezone() if now is not None else dt.datetime.now(dt.UTC).astimezone()
    current_month_key = current.strftime("%Y-%m")

    archive = _cost._load_cost_archive()
    months_map = archive.get("months") if isinstance(archive, dict) else {}
    if not isinstance(months_map, dict):
        months_map = {}

    # Per-(day_iso, provider) accumulator: [tokens, cost]
    daily_totals: dict[tuple[str, str], list[Any]] = {}

    if project is not None:
        for prov in provider_list:
            for day_key, _hour, tokens, cost, _model, proj_name, proj_path, _sid in (
                _iter_provider_attributed_records(prov, date_from, date_to)
            ):
                if not _project_matches(proj_name, proj_path, project):
                    continue
                slot = daily_totals.get((day_key, prov))
                if slot is None:
                    daily_totals[(day_key, prov)] = [int(tokens), float(cost)]
                else:
                    slot[0] += int(tokens)
                    slot[1] += float(cost)
        if granularity == "day":
            rows = [
                {
                    "date": day_key,
                    "provider": prov,
                    "tokens": int(vals[0]),
                    "cost_usd": round(float(vals[1]), 6),
                }
                for (day_key, prov), vals in daily_totals.items()
                if int(vals[0]) > 0 or float(vals[1]) > 0.0
            ]
            rows.sort(key=lambda r: (r["date"], r["provider"]))
            return rows
        proj_monthly: dict[tuple[str, str], list[Any]] = {}
        for (day_key, prov), vals in daily_totals.items():
            m_key = day_key[:7]
            if start_month is not None and m_key < start_month:
                continue
            if end_month is not None and m_key > end_month:
                continue
            slot = proj_monthly.get((m_key, prov))
            if slot is None:
                proj_monthly[(m_key, prov)] = [int(vals[0]), float(vals[1])]
            else:
                slot[0] += int(vals[0])
                slot[1] += float(vals[1])
        rows = [
            {
                "date": m_key,
                "provider": prov,
                "tokens": int(vals[0]),
                "cost_usd": round(float(vals[1]), 6),
            }
            for (m_key, prov), vals in proj_monthly.items()
            if int(vals[0]) > 0 or float(vals[1]) > 0.0
        ]
        rows.sort(key=lambda r: (r["date"], r["provider"]))
        return rows

    for prov in provider_list:
        covered = _covered_intervals_for_provider(
            prov, months_map, current_month_key, live_summaries, live_summaries_authoritative
        )
        gaps = _subtract_date_intervals(date_from, date_to, covered)
        if not gaps:
            continue
        if (
            prov == "claude"
            and len(gaps) > 1
            and _iter_provider_cached_records is _DEFAULT_ITER_PROVIDER_CACHED_RECORDS
        ):
            for day_key, _hour, tokens, cost, _model in _iter_claude_cached_records(None, None, gaps=gaps):
                slot = daily_totals.get((day_key, prov))
                if slot is None:
                    daily_totals[(day_key, prov)] = [int(tokens), float(cost)]
                else:
                    slot[0] += int(tokens)
                    slot[1] += float(cost)
        elif len(gaps) == 1 or prov == "claude":
            for gap_start, gap_end in gaps:
                for day_key, _hour, tokens, cost, _model in _iter_provider_cached_records(prov, gap_start, gap_end):
                    slot = daily_totals.get((day_key, prov))
                    if slot is None:
                        daily_totals[(day_key, prov)] = [int(tokens), float(cost)]
                    else:
                        slot[0] += int(tokens)
                        slot[1] += float(cost)
        else:
            # Non-Claude providers read a single flat cache file; scan the bounding span once
            # and skip days already covered by authoritative live summaries or sealed archives.
            covered_iso = [(s.isoformat(), e.isoformat()) for s, e in covered]
            for day_key, _hour, tokens, cost, _model in _iter_provider_cached_records(prov, gaps[0][0], gaps[-1][1]):
                if any(s <= day_key <= e for s, e in covered_iso):
                    continue
                slot = daily_totals.get((day_key, prov))
                if slot is None:
                    daily_totals[(day_key, prov)] = [int(tokens), float(cost)]
                else:
                    slot[0] += int(tokens)
                    slot[1] += float(cost)

    # Merge any live summaries (e.g. from fresh build_snapshot or cached snapshot).
    if isinstance(live_summaries, dict):
        for prov in provider_list:
            summary = live_summaries.get(prov)
            if not isinstance(summary, dict):
                continue
            for key_name, require_in_month in (("monthlyTokenUsage", True), ("weeklyTokenUsage", False)):
                for b in summary.get(key_name) or []:
                    if not isinstance(b, dict):
                        continue
                    if require_in_month and not b.get("inMonth"):
                        continue
                    raw_day_key = b.get("date")
                    if not isinstance(raw_day_key, str) or len(raw_day_key) != 10:
                        continue
                    day_key = raw_day_key
                    if start_iso is not None and day_key < start_iso:
                        continue
                    if end_iso is not None and day_key > end_iso:
                        continue
                    tok = int(b.get("tokens") or 0)
                    cost = float(b.get("cost") or 0.0)
                    if tok <= 0 and cost <= 0.0:
                        continue
                    slot = daily_totals.get((day_key, prov))
                    if slot is None or tok > slot[0]:
                        daily_totals[(day_key, prov)] = [tok, cost]

    # Merge v2 per-day archive entries when missing or larger than pruned live data.
    for month_key, month_rec in months_map.items():
        if not isinstance(month_key, str) or not isinstance(month_rec, dict):
            continue
        for prov in provider_list:
            prov_arc = month_rec.get(prov)
            if not isinstance(prov_arc, dict):
                continue
            arc_days = prov_arc.get("days")
            if not isinstance(arc_days, dict):
                continue
            for day_key, day_entry in arc_days.items():
                if not isinstance(day_key, str) or len(day_key) != 10 or not isinstance(day_entry, dict):
                    continue
                if start_iso is not None and day_key < start_iso:
                    continue
                if end_iso is not None and day_key > end_iso:
                    continue
                tok = int(day_entry.get("tokens") or 0)
                cost = float(day_entry.get("cost") or 0.0)
                if tok <= 0 and cost <= 0.0:
                    continue
                slot = daily_totals.get((day_key, prov))
                if slot is None or tok > slot[0]:
                    daily_totals[(day_key, prov)] = [tok, cost]

    if granularity == "day":
        rows = [
            {
                "date": day_key,
                "provider": prov,
                "tokens": int(vals[0]),
                "cost_usd": round(float(vals[1]), 6),
            }
            for (day_key, prov), vals in daily_totals.items()
            if int(vals[0]) > 0 or float(vals[1]) > 0.0
        ]
        rows.sort(key=lambda r: (r["date"], r["provider"]))
        return rows

    # Monthly granularity: roll up daily totals, then merge archive month totals (covers v1 too).
    monthly_totals: dict[tuple[str, str], list[Any]] = {}
    for (day_key, prov), vals in daily_totals.items():
        m_key = day_key[:7]
        if start_month is not None and m_key < start_month:
            continue
        if end_month is not None and m_key > end_month:
            continue
        slot = monthly_totals.get((m_key, prov))
        if slot is None:
            monthly_totals[(m_key, prov)] = [int(vals[0]), float(vals[1])]
        else:
            slot[0] += int(vals[0])
            slot[1] += float(vals[1])

    for month_key, month_rec in months_map.items():
        if not isinstance(month_key, str) or len(month_key) != 7 or not isinstance(month_rec, dict):
            continue
        if start_month is not None and month_key < start_month:
            continue
        if end_month is not None and month_key > end_month:
            continue
        for prov in provider_list:
            prov_arc = month_rec.get(prov)
            if not isinstance(prov_arc, dict):
                continue
            tok = int(prov_arc.get("tokens") or 0)
            cost = float(prov_arc.get("cost") or 0.0)
            if tok <= 0 and cost <= 0.0:
                continue
            slot = monthly_totals.get((month_key, prov))
            if slot is None or tok > slot[0]:
                monthly_totals[(month_key, prov)] = [tok, cost]

    rows = [
        {
            "date": m_key,
            "provider": prov,
            "tokens": int(vals[0]),
            "cost_usd": round(float(vals[1]), 6),
        }
        for (m_key, prov), vals in monthly_totals.items()
        if int(vals[0]) > 0 or float(vals[1]) > 0.0
    ]
    rows.sort(key=lambda r: (r["date"], r["provider"]))
    return rows


def format_cost_csv(rows: Iterable[dict[str, Any]], *, group_by: str = "provider") -> str:
    """Serialize cost history rows as RFC 4180 CSV.

    Header depends on ``group_by``:
    - ``provider`` (default): ``date,provider,tokens,cost_usd``
    - ``project``: ``provider,project,path,tokens,cost_usd``
    - ``session``: ``provider,project,session,tokens,cost_usd``
    """
    buf = io.StringIO()
    writer = csv.writer(buf, dialect="excel", lineterminator="\r\n")
    if group_by == "project":
        writer.writerow(["provider", "project", "path", "tokens", "cost_usd"])
        for row in rows:
            writer.writerow([
                str(row.get("provider") or ""),
                str(row.get("project") or ""),
                str(row.get("path") or ""),
                int(row.get("tokens") or 0),
                f"{float(row.get('cost_usd') or 0.0):.6f}",
            ])
        return buf.getvalue()
    if group_by == "session":
        writer.writerow(["provider", "project", "session", "tokens", "cost_usd"])
        for row in rows:
            writer.writerow([
                str(row.get("provider") or ""),
                str(row.get("project") or ""),
                str(row.get("session") or ""),
                int(row.get("tokens") or 0),
                f"{float(row.get('cost_usd') or 0.0):.6f}",
            ])
        return buf.getvalue()
    writer.writerow(["date", "provider", "tokens", "cost_usd"])
    for row in rows:
        writer.writerow([
            str(row.get("date") or ""),
            str(row.get("provider") or ""),
            int(row.get("tokens") or 0),
            f"{float(row.get('cost_usd') or 0.0):.6f}",
        ])
    return buf.getvalue()
