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
from typing import Any, Generic, TypeVar

_BucketKey = TypeVar("_BucketKey")

from accounting import (
    DEFAULT_MODEL_FOR_PROVIDER,
    UsageSplit,
    bucket_add,
    buckets_model_costs,
    empty_hourly_token_buckets,
    empty_monthly_token_buckets,
    empty_type_split,
    empty_weekly_token_buckets,
    hourly_token_usage,
    model_breakdown_rows,
    monthly_token_usage,
    type_split_add,
    type_split_merge,
    type_split_rows,
    usage_split,
    weekly_token_usage,
)
from accounting import log_parsers as _lp
from accounting.pricing import (
    _ResolvedRates,
    _claude_usage_lanes,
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


def _type_split_has_data(acc: dict[str, dict[str, Any]] | None) -> bool:
    if not isinstance(acc, dict):
        return False
    for slot in acc.values():
        if isinstance(slot, dict) and (int(slot.get("tokens") or 0) > 0 or float(slot.get("cost") or 0.0) > 0.0):
            return True
    return False


def _validate_order(order: str | None) -> None:
    if order is not None and order not in ("asc", "desc"):
        raise ValueError(f"unsupported order: {order}")


_SHARDED_PROVIDERS = frozenset({"claude", "codex", "gemini", "grok", "opencode"})


def _window_bounds(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> tuple[int | None, int | None]:
    window_start: int | None = None
    if start_date is not None:
        start_dt = (
            dt.datetime.combine(start_date, dt.time.min, tzinfo=tz)
            if tz is not None
            else dt.datetime.combine(start_date, dt.time.min).astimezone()
        )
        window_start = int(start_dt.timestamp())
    window_end_excl: int | None = None
    if end_date is not None:
        end_dt = (
            dt.datetime.combine(end_date + dt.timedelta(days=1), dt.time.min, tzinfo=tz)
            if tz is not None
            else dt.datetime.combine(end_date + dt.timedelta(days=1), dt.time.min).astimezone()
        )
        window_end_excl = int(end_dt.timestamp())
    return window_start, window_end_excl


_claude_window_bounds = _window_bounds


def _prepare_gap_filters(
    start_date: dt.date | None,
    end_date: dt.date | None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    *,
    tz: dt.tzinfo | None = None,
) -> tuple[
    list[tuple[int | None, int | None]],
    list[tuple[str | None, str | None]],
    int | None,
    int | None,
]:
    effective_gaps = list(gaps) if gaps is not None else [(start_date, end_date)]
    if not effective_gaps:
        return [], [], None, None
    gap_windows = [_window_bounds(g_start, g_end, tz=tz) for g_start, g_end in effective_gaps]
    gap_iso_ranges = [
        (
            g_start.isoformat() if g_start is not None else None,
            g_end.isoformat() if g_end is not None else None,
        )
        for g_start, g_end in effective_gaps
    ]
    min_start: int | None = (
        None
        if any(ws is None for ws, _ in gap_windows)
        else min(ws for ws, _ in gap_windows if ws is not None)
    )
    max_end_excl: int | None = (
        None
        if any(we is None for _, we in gap_windows)
        else max(we for _, we in gap_windows if we is not None)
    )
    return gap_windows, gap_iso_ranges, min_start, max_end_excl


def _load_claude_store(*, include_extra_roots: bool = False) -> _lp._ClaudeLogStore:
    cache_path = _lp._PARSE_CACHE_DIR / "claude_logs.json"
    primary = Path.home() / ".claude" / "projects"
    extra_roots = _lp._claude_extra_roots(primary) if include_extra_roots else ()
    store = _lp._ClaudeLogStore(cache_path, primary, extra_roots=extra_roots)
    store.load()
    return store


def _load_codex_store() -> _lp._ShardedLogStore:
    store = _lp._ShardedLogStore(
        _lp._PARSE_CACHE_DIR / "codex_logs.json",
        _lp._CODEX_PARSE_VERSION,
        _lp._RECORD_STATE_VERSION,
        _lp._valid_record_state,
        _lp._merge_list_state,
        _lp._codex_state,
        valid_ps=_lp._valid_codex_ps,
    )
    store.load()
    return store


def _load_gemini_store() -> _lp._ShardedLogStore:
    store = _lp._ShardedLogStore(
        _lp._PARSE_CACHE_DIR / "gemini_logs.json",
        _lp._GEMINI_PARSE_VERSION,
        _lp._RECORD_STATE_VERSION,
        _lp._valid_record_state,
        _lp._merge_gemini_state,
        _lp._gemini_state,
    )
    store.load()
    return store


def _load_grok_store() -> _lp._ShardedLogStore:
    store = _lp._ShardedLogStore(
        _lp._PARSE_CACHE_DIR / "grok_logs.json",
        _lp._GROK_PARSE_VERSION,
        _lp._RECORD_STATE_VERSION,
        _lp._valid_record_state,
        _lp._merge_list_state,
        _lp._grok_state,
        valid_ps=_lp._valid_grok_ps,
    )
    store.load()
    return store


def _load_opencode_store() -> _lp._ShardedLogStore:
    store = _lp._ShardedLogStore(
        _lp._PARSE_CACHE_DIR / "opencode_logs.json",
        _lp._OPENCODE_PARSE_VERSION,
        _lp._RECORD_STATE_VERSION,
        _lp._valid_record_state,
        _lp._merge_gemini_state,
        _lp._gemini_state,
    )
    store.load()
    return store


def _load_sharded_store(provider: str) -> _lp._ShardedLogStore | None:
    if provider == "claude":
        return _load_claude_store()
    if provider == "codex":
        return _load_codex_store()
    if provider == "gemini":
        return _load_gemini_store()
    if provider == "grok":
        return _load_grok_store()
    if provider == "opencode":
        return _load_opencode_store()
    return None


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


def _store_has_zero_live_overlap(
    store: _lp._ShardedLogStore,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> bool:
    """True when a sharded store's index + hot metadata prove no live transcript overlaps
    ``[start_date, end_date]`` without opening any monthly shard."""
    if store.legacy:
        return False
    window_start, window_end_excl = _window_bounds(start_date, end_date, tz=tz)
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


def _grok_archive_has_overlap(
    start_date: dt.date | None,
    end_date: dt.date | None,
) -> bool:
    """True when ``grok_archive.json`` carries any positive day inside ``[start_date, end_date]``."""
    archive = _lp._load_grok_archive()
    arch_days = archive.get("days") if isinstance(archive, dict) else {}
    if not isinstance(arch_days, dict) or not arch_days:
        return False
    start_iso = start_date.isoformat() if start_date is not None else None
    end_iso = end_date.isoformat() if end_date is not None else None
    for day_key, rec in arch_days.items():
        if not isinstance(day_key, str) or not isinstance(rec, dict):
            continue
        if start_iso is not None and day_key < start_iso:
            continue
        if end_iso is not None and day_key > end_iso:
            continue
        if int(rec.get("tokens") or 0) > 0 or float(rec.get("cost") or 0.0) > 0.0:
            return True
    return False


def _claude_has_zero_live_overlap(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ClaudeLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> bool:
    """True when Claude's index + hot metadata prove no live transcript overlaps
    ``[start_date, end_date]`` without opening any monthly shard."""
    if store is None:
        store = _load_claude_store()
    return _store_has_zero_live_overlap(store, start_date, end_date, tz=tz)


def _iter_store_states(
    store: _lp._ShardedLogStore,
    windows: Sequence[tuple[int | None, int | None]],
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield ``(key, state)`` for sharded cache entries whose bounds overlap any window.

    Keys present only in ``store.legacy`` have ``peek_bounds(key) is None`` and remain
    unpruned. For sharded Gemini and Grok stores, file-level bounds pruning matches
    ``local_gemini_token_summary`` and ``local_grok_token_summary``.
    """
    has_bounds = any(ws is not None or we is not None for ws, we in windows)
    all_keys: list[str] = []
    seen_keys: set[str] = set()
    for source_keys in (store.index.keys(), store.hot_raw.keys(), store.legacy.keys()):
        for k in source_keys:
            if k not in seen_keys:
                seen_keys.add(k)
                all_keys.append(k)
    for key in all_keys:
        if has_bounds:
            bounds = store.peek_bounds(key)
            if bounds is not None:
                lo, hi = bounds
                if not any(_bounds_overlap_window(lo, hi, ws, we) for ws, we in windows):
                    continue
        entry = store.resolve(key)
        if entry is None and key in store.legacy:
            entry = store.from_legacy(key)
        if not isinstance(entry, dict):
            continue
        state = entry.get("s")
        if isinstance(state, dict):
            yield key, state


_iter_claude_store_states = _iter_store_states


class _LaneAccumulator(Generic[_BucketKey]):
    """Aggregate integer token lanes per bucket and price each bucket once via ``_split_from_lanes``."""

    __slots__ = ("_rate_cache", "_groups", "_fallback")

    def __init__(self) -> None:
        self._rate_cache: dict[tuple[Any, str], _ResolvedRates] = {}
        self._groups: dict[tuple[_BucketKey, Any, str, bool, bool], list[int]] = {}
        self._fallback: list[tuple[_BucketKey, UsageSplit]] = []

    def add(self, bucket_key: _BucketKey, usage: Any, pricing_model: Any, day_key: str) -> None:
        if not isinstance(usage, dict):
            split = usage_split(usage, pricing_model, day_key)
            if split.tokens > 0 or split.cost > 0.0:
                self._fallback.append((bucket_key, split))
            return
        n = _usage_counts(usage)
        typed_total = (
            n.uncached_input + n.tool + n.output
            + n.cache_read_separate + n.cached_within_input
            + n.cache_create_tokens
        )
        if n.explicit_total is not None:
            unsplit = n.explicit_total - typed_total
            if unsplit < 0:
                split = usage_split(usage, pricing_model, day_key)
                if split.tokens > 0 or split.cost > 0.0:
                    self._fallback.append((bucket_key, split))
                return
        else:
            unsplit = 0
        rate_key = (pricing_model, day_key)
        rates = self._rate_cache.get(rate_key)
        if rates is None:
            rates = self._rate_cache[rate_key] = _resolve_rates(pricing_model, day_key)
        prompt = n.input + n.tool + n.cache_create + n.cache_read_separate
        is_long = bool(rates.threshold and prompt > rates.threshold)
        is_fast = n.fast and rates.is_claude
        group_key = (bucket_key, pricing_model, day_key, is_long, is_fast)
        lanes = self._groups.get(group_key)
        if lanes is None:
            self._groups[group_key] = [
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

    def iter_splits(self) -> Iterator[tuple[_BucketKey, UsageSplit]]:
        yield from self._fallback
        rate_cache = self._rate_cache
        for (bucket_key, pricing_model, day_key, is_long, is_fast), lanes in self._groups.items():
            rates = rate_cache[(pricing_model, day_key)]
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
                yield bucket_key, split

    def iter_priced(self) -> Iterator[tuple[_BucketKey, int, float]]:
        for bucket_key, split in self.iter_splits():
            yield bucket_key, split.tokens, split.cost


def _iter_claude_attributed_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str, UsageSplit]]:
    """Read-only scan of Claude's parse cache store (idx + monthly shards + hot + legacy)."""
    cache_path = _lp._PARSE_CACHE_DIR / "claude_logs.json"
    primary = Path.home() / ".claude" / "projects"
    extra_roots = _lp._claude_extra_roots(primary)
    all_roots = (primary, *extra_roots)
    store = _lp._ClaudeLogStore(cache_path, primary, extra_roots=extra_roots)
    store.load()

    window_start, window_end_excl = _window_bounds(start_date, end_date, tz=tz)

    def _read_only_states() -> Iterator[tuple[dict[str, Any], str, str, str]]:
        for key, state in _iter_store_states(store, [(window_start, window_end_excl)]):
            project_name, project_path, session_id = _lp._claude_path_attribution(Path(key), all_roots)
            yield state, project_name, project_path, session_id

    records, _estimated = _lp._fold_claude_states(
        _read_only_states(),
        window_start=window_start,
        window_end_excl=window_end_excl,
    )
    start_iso = start_date.isoformat() if start_date is not None else None
    end_iso = end_date.isoformat() if end_date is not None else None
    out_rows: list[tuple[str, int, int, float, str, str, str, str, UsageSplit]] = []
    for _t, day_key, hour, part_model, split, project_name, project_path, session_id in (
        _lp._iter_claude_attributed_priced_parts(records, start_iso=start_iso, end_iso=end_iso, tz=tz)
    ):
        if split.tokens > 0 or split.cost > 0.0:
            out_rows.append((
                day_key, hour, split.tokens, split.cost, str(part_model),
                project_name, project_path, session_id, split,
            ))
    return out_rows


def _iter_claude_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str]]:
    return [
        (d, h, tok, c, m, proj, ppath, sid)
        for d, h, tok, c, m, proj, ppath, sid, _split in _iter_claude_attributed_records_with_splits(
            start_date, end_date, tz=tz
        )
    ]


def _iter_claude_cached_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, UsageSplit]]:
    """Read-only scan of Claude's parse cache store with per-bucket integer lane aggregation."""
    gap_windows, gap_iso_ranges, fold_window_start, fold_window_end_excl = _prepare_gap_filters(
        start_date, end_date, gaps, tz=tz
    )
    if not gap_windows:
        return []

    if store is None:
        store = _load_claude_store()

    records, _estimated = _lp._fold_claude_states(
        (state for _key, state in _iter_claude_store_states(store, gap_windows)),
        window_start=fold_window_start,
        window_end_excl=fold_window_end_excl,
    )

    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str]] = _LaneAccumulator()

    single_gap = len(gap_iso_ranges) == 1
    single_start_iso, single_end_iso = gap_iso_ranges[0]

    local_slots_get = local_slots.get
    rate_cache = acc._rate_cache
    rate_cache_get = rate_cache.get
    groups = acc._groups
    groups_get = groups.get
    fromtimestamp = dt.datetime.fromtimestamp
    claude_lanes = _claude_usage_lanes
    resolve_rates = _resolve_rates

    for rec in records:
        usage = rec[0]
        model = rec[1]
        t = rec[2]
        minute = t // 60
        slot = local_slots_get(minute)
        if slot is None:
            local = fromtimestamp(minute * 60, tz=tz)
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
        parsed = claude_lanes(usage)
        if parsed is not None:
            in_tok, out_tok, cc_1h, cc_5m, cr_tok, cc_tok, fast = parsed
            rate_key = (model, day_key)
            rates = rate_cache_get(rate_key)
            if rates is None:
                rates = rate_cache[rate_key] = resolve_rates(model, day_key)
            threshold = rates.threshold
            is_long = threshold != 0.0 and (in_tok + cc_1h + cc_5m + cr_tok) > threshold
            is_fast = fast and rates.is_claude
            group_key = ((day_key, hour, str(model)), model, day_key, is_long, is_fast)
            lanes = groups_get(group_key)
            if lanes is None:
                groups[group_key] = [
                    in_tok,
                    out_tok,
                    0,
                    cc_1h,
                    cc_5m,
                    cr_tok,
                    0,
                    cc_tok,
                    0,
                ]
            else:
                lanes[0] += in_tok
                lanes[1] += out_tok
                lanes[3] += cc_1h
                lanes[4] += cc_5m
                lanes[5] += cr_tok
                lanes[7] += cc_tok
        else:
            acc.add((day_key, hour, str(model)), usage, model, day_key)
        if type(usage) is dict and "advisor" in usage:
            for part_usage, part_model in _lp._advisor_parts(usage, model):
                acc.add((day_key, hour, str(part_model)), part_usage, part_model, day_key)

    return [
        (day_key, hour, split.tokens, split.cost, model, split)
        for (day_key, hour, model), split in acc.iter_splits()
    ]


def _iter_claude_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str]]:
    return [
        (d, h, tok, c, m)
        for d, h, tok, c, m, _split in _iter_claude_cached_records_with_splits(
            start_date, end_date, store=store, gaps=gaps, tz=tz
        )
    ]


def _iter_codex_attributed_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str, UsageSplit]]:
    """Read-only scan of Codex's sharded parse cache store with per-bucket lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, tz=tz
    )
    if store is None:
        store = _load_codex_store()

    default_model = DEFAULT_MODEL_FOR_PROVIDER["codex"]
    start_iso, end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    local_slots: dict[int, tuple[str, int]] = {}
    project_name_cache: dict[str, str] = {}
    acc: _LaneAccumulator[tuple[str, int, str, str, str, str]] = _LaneAccumulator()

    for file_key, state in _iter_store_states(store, gap_windows):
        fallback_sid: str | None = None
        for row in state["r"]:
            t, raw_model, usage = row[0], row[1], row[2]
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
                slot = local_slots[minute] = (local.date().isoformat(), local.hour)
            day_key, hour = slot
            if start_iso is not None and day_key < start_iso:
                continue
            if end_iso is not None and day_key > end_iso:
                continue
            model = raw_model or default_model
            project_path = str(row[3] or "") if len(row) > 3 else ""
            project_name = project_name_cache.get(project_path)
            if project_name is None:
                project_name = project_name_cache[project_path] = _lp._project_display_name(project_path)
            raw_sid = str(row[4] or "") if len(row) > 4 else ""
            if raw_sid:
                session_id = raw_sid
            else:
                if fallback_sid is None:
                    fallback_sid = Path(file_key).stem
                session_id = fallback_sid
            acc.add((day_key, hour, str(model), project_name, project_path, session_id), usage, model, day_key)

    return [
        (day_key, hour, split.tokens, split.cost, model, project_name, project_path, session_id, split)
        for (day_key, hour, model, project_name, project_path, session_id), split in acc.iter_splits()
    ]


def _iter_codex_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str]]:
    return [
        (d, h, tok, c, m, proj, ppath, sid)
        for d, h, tok, c, m, proj, ppath, sid, _split in _iter_codex_attributed_records_with_splits(
            start_date, end_date, store=store, tz=tz
        )
    ]


def _iter_codex_cached_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, UsageSplit]]:
    """Read-only unattributed scan of Codex's sharded parse cache store with lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, gaps, tz=tz
    )
    if not gap_windows:
        return []
    if store is None:
        store = _load_codex_store()

    default_model = DEFAULT_MODEL_FOR_PROVIDER["codex"]
    single_gap = len(gap_iso_ranges) == 1
    single_start_iso, single_end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str]] = _LaneAccumulator()

    for _file_key, state in _iter_store_states(store, gap_windows):
        for row in state["r"]:
            t, raw_model, usage = row[0], row[1], row[2]
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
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
            model = raw_model or default_model
            acc.add((day_key, hour, str(model)), usage, model, day_key)

    return [
        (day_key, hour, split.tokens, split.cost, model, split)
        for (day_key, hour, model), split in acc.iter_splits()
    ]


def _iter_codex_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str]]:
    return [
        (d, h, tok, c, m)
        for d, h, tok, c, m, _split in _iter_codex_cached_records_with_splits(
            start_date, end_date, store=store, gaps=gaps, tz=tz
        )
    ]


def _iter_gemini_attributed_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str, UsageSplit]]:
    """Read-only scan of Gemini's sharded parse cache store with per-file attribution and lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, tz=tz
    )
    if store is None:
        store = _load_gemini_store()

    gemini_root = Path.home() / ".gemini"
    default_model = DEFAULT_MODEL_FOR_PROVIDER["gemini"]
    start_iso, end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    seen_ids: set[str] = set()
    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str, str, str, str]] = _LaneAccumulator()

    for file_key, state in _iter_store_states(store, gap_windows):
        attribution: tuple[str, str, str] | None = None
        for row in state["r"]:
            t, raw_model, tokens_data, msg_id = row[0], row[1], row[2], row[3]
            if t is None:
                continue
            if msg_id:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
                slot = local_slots[minute] = (local.date().isoformat(), local.hour)
            day_key, hour = slot
            if start_iso is not None and day_key < start_iso:
                continue
            if end_iso is not None and day_key > end_iso:
                continue
            if not isinstance(tokens_data, dict):
                continue
            if attribution is None:
                attribution = _lp._gemini_path_attribution(Path(file_key), gemini_root)
            project_name, project_path, session_id = attribution
            model = raw_model or default_model
            acc.add((day_key, hour, str(model), project_name, project_path, session_id), tokens_data, model, day_key)

    return [
        (day_key, hour, split.tokens, split.cost, model, project_name, project_path, session_id, split)
        for (day_key, hour, model, project_name, project_path, session_id), split in acc.iter_splits()
    ]


def _iter_gemini_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str]]:
    return [
        (d, h, tok, c, m, proj, ppath, sid)
        for d, h, tok, c, m, proj, ppath, sid, _split in _iter_gemini_attributed_records_with_splits(
            start_date, end_date, store=store, tz=tz
        )
    ]


def _iter_gemini_cached_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, UsageSplit]]:
    """Read-only unattributed scan of Gemini's sharded parse cache store with lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, gaps, tz=tz
    )
    if not gap_windows:
        return []
    if store is None:
        store = _load_gemini_store()

    default_model = DEFAULT_MODEL_FOR_PROVIDER["gemini"]
    single_gap = len(gap_iso_ranges) == 1
    single_start_iso, single_end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    seen_ids: set[str] = set()
    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str]] = _LaneAccumulator()

    for _file_key, state in _iter_store_states(store, gap_windows):
        for row in state["r"]:
            t, raw_model, tokens_data, msg_id = row[0], row[1], row[2], row[3]
            if t is None:
                continue
            if msg_id:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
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
            if not isinstance(tokens_data, dict):
                continue
            model = raw_model or default_model
            acc.add((day_key, hour, str(model)), tokens_data, model, day_key)

    return [
        (day_key, hour, split.tokens, split.cost, model, split)
        for (day_key, hour, model), split in acc.iter_splits()
    ]


def _iter_gemini_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str]]:
    return [
        (d, h, tok, c, m)
        for d, h, tok, c, m, _split in _iter_gemini_cached_records_with_splits(
            start_date, end_date, store=store, gaps=gaps, tz=tz
        )
    ]


def _iter_opencode_attributed_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str, UsageSplit]]:
    """Read-only scan of OpenCode's sharded parse cache store with per-file attribution and lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, tz=tz
    )
    if store is None:
        store = _load_opencode_store()

    opencode_root = _lp._opencode_data_root()
    default_model = DEFAULT_MODEL_FOR_PROVIDER["opencode"]
    start_iso, end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    seen_ids: set[str] = set()
    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str, str, str, str]] = _LaneAccumulator()

    for file_key, state in _iter_store_states(store, gap_windows):
        attribution: tuple[str, str, str] | None = None
        for row in state["r"]:
            t, raw_model, tokens_data, msg_id = row[0], row[1], row[2], row[3]
            if t is None:
                continue
            if msg_id:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
                slot = local_slots[minute] = (local.date().isoformat(), local.hour)
            day_key, hour = slot
            if start_iso is not None and day_key < start_iso:
                continue
            if end_iso is not None and day_key > end_iso:
                continue
            if not isinstance(tokens_data, dict):
                continue
            if attribution is None:
                attribution = _lp._opencode_path_attribution(Path(file_key), opencode_root)
            project_name, project_path, session_id = attribution
            model = raw_model or default_model
            acc.add((day_key, hour, str(model), project_name, project_path, session_id), tokens_data, model, day_key)

    return [
        (day_key, hour, split.tokens, split.cost, model, project_name, project_path, session_id, split)
        for (day_key, hour, model, project_name, project_path, session_id), split in acc.iter_splits()
    ]


def _iter_opencode_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, str, str, str]]:
    return [
        (d, h, tok, c, m, proj, ppath, sid)
        for d, h, tok, c, m, proj, ppath, sid, _split in _iter_opencode_attributed_records_with_splits(
            start_date, end_date, store=store, tz=tz
        )
    ]


def _iter_opencode_cached_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str, UsageSplit]]:
    """Read-only unattributed scan of OpenCode's sharded parse cache store with lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, gaps, tz=tz
    )
    if not gap_windows:
        return []
    if store is None:
        store = _load_opencode_store()

    default_model = DEFAULT_MODEL_FOR_PROVIDER["opencode"]
    single_gap = len(gap_iso_ranges) == 1
    single_start_iso, single_end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    seen_ids: set[str] = set()
    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str]] = _LaneAccumulator()

    for _file_key, state in _iter_store_states(store, gap_windows):
        for row in state["r"]:
            t, raw_model, tokens_data, msg_id = row[0], row[1], row[2], row[3]
            if t is None:
                continue
            if msg_id:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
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
            if not isinstance(tokens_data, dict):
                continue
            model = raw_model or default_model
            acc.add((day_key, hour, str(model)), tokens_data, model, day_key)

    return [
        (day_key, hour, split.tokens, split.cost, model, split)
        for (day_key, hour, model), split in acc.iter_splits()
    ]


def _iter_opencode_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int, int, float, str]]:
    return [
        (d, h, tok, c, m)
        for d, h, tok, c, m, _split in _iter_opencode_cached_records_with_splits(
            start_date, end_date, store=store, gaps=gaps, tz=tz
        )
    ]


def _iter_grok_attributed_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int | None, int, float, str, str, str, str, UsageSplit | None]]:
    """Read-only scan of Grok's sharded parse cache store with lazy session metadata and lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, tz=tz
    )
    if store is None:
        store = _load_grok_store()

    start_iso, end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    seen: set[str] = set()
    session_models: dict[str, str] | None = None
    session_projects: dict[str, str] | None = None
    project_name_cache: dict[str, str] = {}
    grok_model_cache: dict[Any, tuple[str, str]] = {}
    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str, str, str, str]] = _LaneAccumulator()

    for _file_key, state in _iter_store_states(store, gap_windows):
        for row in state["r"]:
            t, raw_model, usage, request_key = row[0], row[1], row[2], row[3]
            if request_key:
                if request_key in seen:
                    continue
                seen.add(request_key)
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
                slot = local_slots[minute] = (local.date().isoformat(), local.hour)
            day_key, hour = slot
            if start_iso is not None and day_key < start_iso:
                continue
            if end_iso is not None and day_key > end_iso:
                continue
            sid = request_key.split(":", 1)[0] if request_key else ""
            if not raw_model and sid:
                if session_models is None:
                    session_models = _lp._load_grok_session_models()
                raw_model = session_models.get(sid)
            if sid:
                if session_projects is None:
                    session_projects = _lp._load_grok_session_projects()
                project_path = session_projects.get(sid, "")
            else:
                project_path = ""
            project_name = project_name_cache.get(project_path)
            if project_name is None:
                project_name = project_name_cache[project_path] = _lp._project_display_name(project_path)
            resolved_model = grok_model_cache.get(raw_model)
            if resolved_model is None:
                dm = _lp._display_grok_model(raw_model)
                pm = _lp._grok_cli_pricing_model(raw_model or dm)
                resolved_model = grok_model_cache[raw_model] = (str(dm), pm)
            display_model, pricing_model = resolved_model
            acc.add(
                (day_key, hour, display_model, project_name, project_path, sid),
                usage,
                pricing_model,
                day_key,
            )

    live_by_day: dict[str, list[tuple[int, int, float, str, str, str, str, UsageSplit]]] = {}
    live_day_tokens: dict[str, int] = {}
    for (day_key, hour, display_model, project_name, project_path, sid), split in acc.iter_splits():
        live_by_day.setdefault(day_key, []).append((
            hour, split.tokens, split.cost, display_model, project_name, project_path, sid, split,
        ))
        live_day_tokens[day_key] = live_day_tokens.get(day_key, 0) + split.tokens

    archive = _lp._load_grok_archive()
    arch_days = archive.get("days") if isinstance(archive, dict) else {}
    out_rows: list[tuple[str, int | None, int, float, str, str, str, str, UsageSplit | None]] = []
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
                                None,
                            ))
                else:
                    out_rows.append((day_key, None, d_tokens, d_cost, "Grok Build", "", "", "", None))

    for day_key, day_rows in live_by_day.items():
        if day_key in archive_wins:
            continue
        for hour, tokens, cost, model, project_name, project_path, sid, split in day_rows:
            out_rows.append((day_key, hour, tokens, cost, model, project_name, project_path, sid, split))
    return out_rows


def _iter_grok_attributed_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int | None, int, float, str, str, str, str]]:
    return [
        (d, h, tok, c, m, proj, ppath, sid)
        for d, h, tok, c, m, proj, ppath, sid, _split in _iter_grok_attributed_records_with_splits(
            start_date, end_date, store=store, tz=tz
        )
    ]


def _iter_grok_cached_records_with_splits(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int | None, int, float, str, UsageSplit | None]]:
    """Read-only unattributed scan of Grok's sharded parse cache store with lane aggregation."""
    gap_windows, gap_iso_ranges, min_start, max_end_excl = _prepare_gap_filters(
        start_date, end_date, gaps, tz=tz
    )
    if not gap_windows:
        return []
    if store is None:
        store = _load_grok_store()

    single_gap = len(gap_iso_ranges) == 1
    single_start_iso, single_end_iso = gap_iso_ranges[0]
    epoch_lo = min_start - 3600 if min_start is not None else None
    epoch_hi = max_end_excl + 3600 if max_end_excl is not None else None

    seen: set[str] = set()
    session_models: dict[str, str] | None = None
    grok_model_cache: dict[Any, tuple[str, str]] = {}
    local_slots: dict[int, tuple[str, int]] = {}
    acc: _LaneAccumulator[tuple[str, int, str]] = _LaneAccumulator()

    for _file_key, state in _iter_store_states(store, gap_windows):
        for row in state["r"]:
            t, raw_model, usage, request_key = row[0], row[1], row[2], row[3]
            if request_key:
                if request_key in seen:
                    continue
                seen.add(request_key)
            if epoch_lo is not None and t < epoch_lo:
                continue
            if epoch_hi is not None and t >= epoch_hi:
                continue
            minute = t // 60
            slot = local_slots.get(minute)
            if slot is None:
                local = dt.datetime.fromtimestamp(minute * 60, tz=tz)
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
            if not raw_model and request_key:
                sid = request_key.split(":", 1)[0]
                if sid:
                    if session_models is None:
                        session_models = _lp._load_grok_session_models()
                    raw_model = session_models.get(sid)
            resolved_model = grok_model_cache.get(raw_model)
            if resolved_model is None:
                dm = _lp._display_grok_model(raw_model)
                pm = _lp._grok_cli_pricing_model(raw_model or dm)
                resolved_model = grok_model_cache[raw_model] = (str(dm), pm)
            display_model, pricing_model = resolved_model
            acc.add((day_key, hour, display_model), usage, pricing_model, day_key)

    live_by_day: dict[str, list[tuple[int, int, float, str, UsageSplit]]] = {}
    live_day_tokens: dict[str, int] = {}
    for (day_key, hour, display_model), split in acc.iter_splits():
        live_by_day.setdefault(day_key, []).append((hour, split.tokens, split.cost, display_model, split))
        live_day_tokens[day_key] = live_day_tokens.get(day_key, 0) + split.tokens

    archive = _lp._load_grok_archive()
    arch_days = archive.get("days") if isinstance(archive, dict) else {}
    out_rows: list[tuple[str, int | None, int, float, str, UsageSplit | None]] = []
    archive_wins: set[str] = set()

    if isinstance(arch_days, dict):
        for day_key, rec in arch_days.items():
            if not isinstance(day_key, str) or not isinstance(rec, dict):
                continue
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
                                None,
                            ))
                else:
                    out_rows.append((day_key, None, d_tokens, d_cost, "Grok Build", None))

    for day_key, day_rows in live_by_day.items():
        if day_key in archive_wins:
            continue
        for hour, tokens, cost, model, split in day_rows:
            out_rows.append((day_key, hour, tokens, cost, model, split))
    return out_rows


def _iter_grok_cached_records(
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> list[tuple[str, int | None, int, float, str]]:
    return [
        (d, h, tok, c, m)
        for d, h, tok, c, m, _split in _iter_grok_cached_records_with_splits(
            start_date, end_date, store=store, gaps=gaps, tz=tz
        )
    ]


def _iter_sharded_provider_cached_records_with_splits(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> Sequence[tuple[str, int | None, int, float, str, UsageSplit | None]]:
    if provider == "claude":
        return _iter_claude_cached_records_with_splits(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "codex":
        return _iter_codex_cached_records_with_splits(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "gemini":
        return _iter_gemini_cached_records_with_splits(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "grok":
        return _iter_grok_cached_records_with_splits(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "opencode":
        return _iter_opencode_cached_records_with_splits(start_date, end_date, store=store, gaps=gaps, tz=tz)
    return []


def _iter_sharded_provider_cached_records(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    store: _lp._ShardedLogStore | None = None,
    gaps: Sequence[tuple[dt.date | None, dt.date | None]] | None = None,
    tz: dt.tzinfo | None = None,
) -> Sequence[tuple[str, int | None, int, float, str]]:
    if provider == "claude":
        return _iter_claude_cached_records(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "codex":
        return _iter_codex_cached_records(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "gemini":
        return _iter_gemini_cached_records(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "grok":
        return _iter_grok_cached_records(start_date, end_date, store=store, gaps=gaps, tz=tz)
    if provider == "opencode":
        return _iter_opencode_cached_records(start_date, end_date, store=store, gaps=gaps, tz=tz)
    return []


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
    groups = _cost._aggregate_antigravity_entries(
        entries,
        learned_names,
        start_iso=start_iso,
        end_iso=end_iso,
        require_iso_day=True,
        skip_zero_tokens=True,
        hour_day=None,
        track_estimated=False,
    )
    return [
        (g.day, g.hour, g.u + g.c + g.o, g.cost, g.family)
        for g in groups
    ]


def _iter_provider_attributed_records_with_splits(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> Sequence[tuple[str, int | None, int, float, str, str, str, str, UsageSplit | None]]:
    if provider == "claude":
        return _iter_claude_attributed_records_with_splits(start_date, end_date, tz=tz)
    if provider == "codex":
        return _iter_codex_attributed_records_with_splits(start_date, end_date, tz=tz)
    if provider == "gemini":
        return _iter_gemini_attributed_records_with_splits(start_date, end_date, tz=tz)
    if provider == "grok":
        return _iter_grok_attributed_records_with_splits(start_date, end_date, tz=tz)
    if provider == "opencode":
        return _iter_opencode_attributed_records_with_splits(start_date, end_date, tz=tz)
    if provider == "antigravity":
        return [
            (d, h, tok, c, m, "", "", "", None)
            for d, h, tok, c, m in _iter_antigravity_cached_records(start_date, end_date)
        ]
    return []


def _iter_provider_attributed_records(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> Sequence[tuple[str, int | None, int, float, str, str, str, str]]:
    return [
        (d, h, tok, c, m, proj, ppath, sid)
        for d, h, tok, c, m, proj, ppath, sid, _split in _iter_provider_attributed_records_with_splits(
            provider, start_date, end_date, tz=tz
        )
    ]


def _iter_provider_cached_records_with_splits(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> Sequence[tuple[str, int | None, int, float, str, UsageSplit | None]]:
    if provider in _SHARDED_PROVIDERS:
        return _iter_sharded_provider_cached_records_with_splits(provider, start_date, end_date, tz=tz)
    if provider == "antigravity":
        return [
            (d, h, tok, c, m, None)
            for d, h, tok, c, m in _iter_antigravity_cached_records(start_date, end_date)
        ]
    return []


def _iter_provider_cached_records(
    provider: str,
    start_date: dt.date | None,
    end_date: dt.date | None,
    *,
    tz: dt.tzinfo | None = None,
) -> Sequence[tuple[str, int | None, int, float, str]]:
    if provider in _SHARDED_PROVIDERS:
        return _iter_sharded_provider_cached_records(provider, start_date, end_date, tz=tz)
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


def _apply_monthly_archive_days(
    monthly: dict[str, dict[str, Any]],
    arc_days: dict[str, Any],
    default_model: str,
) -> None:
    for day_iso, day_entry in arc_days.items():
        if (
            isinstance(day_entry, dict)
            and day_iso in monthly
            and monthly[day_iso].get("inMonth")
        ):
            _apply_archive_day(monthly[day_iso], day_entry, default_model)


def _clean_archive_models(source: dict[str, Any]) -> list[dict[str, Any]] | None:
    models = source.get("models")
    if isinstance(models, list) and models:
        return _cost._clean_model_rows(models, limit=6)
    return None


def query_cost_history(
    provider: str,
    mode: str,
    target_date: dt.date,
    *,
    now: dt.datetime | None = None,
    tz: dt.tzinfo | None = None,
    order: str | None = None,
    include_breakdown: bool = False,
) -> dict[str, Any]:
    """Query historical cost/token buckets for one provider and period from local caches
    and ``cost_archive.json`` without network calls or cache writes."""
    if mode not in ("day", "week", "month"):
        raise ValueError(f"unsupported mode: {mode}")
    _validate_order(order)

    period_start, period_end = _period_bounds(mode, target_date)
    target_iso = target_date.isoformat()
    current = now.astimezone(tz) if now is not None else dt.datetime.now(dt.UTC).astimezone(tz)
    current_month_key = current.strftime("%Y-%m")

    hourly = empty_hourly_token_buckets(target_date) if mode == "day" else None
    daily = empty_weekly_token_buckets(target_date) if mode == "week" else None
    monthly = empty_monthly_token_buckets(target_date) if mode == "month" else None
    bucket_splits: dict[Any, dict[str, dict[str, Any]]] = {}
    period_split = empty_type_split()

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
    sharded_store: _lp._ShardedLogStore | None = None
    if mode == "month" and monthly is not None and tz is None and not include_breakdown:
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
                if has_v2_days and not is_sealed and provider in _SHARDED_PROVIDERS:
                    sharded_store = _load_sharded_store(provider)
                    if sharded_store is not None:
                        zero_live_overlap = _store_has_zero_live_overlap(
                            sharded_store, period_start, period_end, tz=tz
                        )
                        if zero_live_overlap and provider == "grok" and _grok_archive_has_overlap(
                            period_start, period_end
                        ):
                            zero_live_overlap = False
                if has_v2_days and (is_sealed or zero_live_overlap):
                    skip_live_scan = True
                    from_archive = True
                    partial = bool(month_rec.get("partial"))
                    assert isinstance(arc_days, dict)
                    _apply_monthly_archive_days(monthly, arc_days, default_model)
                    archive_models = _clean_archive_models(prov_arc)

    if not skip_live_scan:
        use_default_iter = _iter_provider_cached_records is _DEFAULT_ITER_PROVIDER_CACHED_RECORDS
        if include_breakdown and use_default_iter:
            if sharded_store is not None:
                split_rows: Sequence[tuple[str, int | None, int, float, str, UsageSplit | None]] = (
                    _iter_sharded_provider_cached_records_with_splits(
                        provider, period_start, period_end, store=sharded_store, tz=tz
                    )
                )
            else:
                split_rows = _iter_provider_cached_records_with_splits(
                    provider, period_start, period_end, tz=tz
                )
            for day_key, hour, tokens, cost, model, split in split_rows:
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
                if split is not None and (tokens > 0 or cost > 0.0):
                    bkey: Any = None
                    if mode == "day" and hourly is not None and day_key == target_iso:
                        bkey = hour if (isinstance(hour, int) and 0 <= hour <= 23) else 0
                    elif mode == "week" and daily is not None and day_key in daily:
                        bkey = day_key
                    elif mode == "month" and monthly is not None and day_key in monthly and monthly[day_key].get("inMonth"):
                        bkey = day_key
                    if bkey is not None:
                        bslot = bucket_splits.get(bkey)
                        if bslot is None:
                            bslot = bucket_splits[bkey] = empty_type_split()
                        type_split_add(bslot, split)
                        type_split_add(period_split, split)
        else:
            if sharded_store is not None and use_default_iter:
                rows: Sequence[tuple[str, int | None, int, float, str]] = (
                    _iter_sharded_provider_cached_records(
                        provider, period_start, period_end, store=sharded_store, tz=tz
                    )
                )
            elif use_default_iter:
                rows = _iter_provider_cached_records(provider, period_start, period_end, tz=tz)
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
                        bucket_splits.clear()
                        period_split = empty_type_split()
                        arc_days = prov_arc.get("days")
                        if isinstance(arc_days, dict) and arc_days:
                            monthly = empty_monthly_token_buckets(target_date)
                            _apply_monthly_archive_days(monthly, arc_days, default_model)
                        else:
                            override_totals = (arc_tokens, arc_cost)
                        archive_models = _clean_archive_models(prov_arc)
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
                            archive_models = _clean_archive_models(day_entry)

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

    if include_breakdown and bucket_splits:
        for b in serialized:
            bkey = b["hour"] if mode == "day" else b.get("date")
            bslot = bucket_splits.get(bkey)
            if _type_split_has_data(bslot):
                assert bslot is not None
                b["typeBreakdown"] = type_split_rows(bslot)

    if order == "desc":
        serialized.reverse()

    if override_totals is not None:
        total_tokens, total_cost = override_totals
    if archive_models is not None:
        models_out = archive_models

    result: dict[str, Any] = {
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
    if include_breakdown and _type_split_has_data(period_split):
        result["typeBreakdown"] = type_split_rows(period_split)
    return result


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


def _iter_live_summary_buckets(summary: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield ``(day_key, bucket)`` from a live summary's monthly (in-month) and weekly buckets."""
    for key_name, require_in_month in (("monthlyTokenUsage", True), ("weeklyTokenUsage", False)):
        for b in summary.get(key_name) or []:
            if not isinstance(b, dict):
                continue
            if require_in_month and not b.get("inMonth"):
                continue
            day_key = b.get("date")
            if not isinstance(day_key, str) or len(day_key) != 10:
                continue
            yield day_key, b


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
            for day_key, _bucket in _iter_live_summary_buckets(summary):
                try:
                    live_dates.add(dt.date.fromisoformat(day_key))
                except ValueError:
                    continue
            for d in live_dates:
                intervals.append((d, d))
    return _merge_date_intervals(intervals)


def _add_bucket_total(
    totals: dict[_BucketKey, list[Any]],
    key: _BucketKey,
    tokens: int,
    cost: float,
) -> None:
    slot = totals.get(key)
    if slot is None:
        totals[key] = [int(tokens), float(cost)]
    else:
        slot[0] += int(tokens)
        slot[1] += float(cost)


def _add_model_total(
    model_totals: dict[_BucketKey, dict[str, dict[str, Any]]],
    key: _BucketKey,
    model: str,
    tokens: int,
    cost: float,
) -> None:
    if not model or (tokens <= 0 and cost <= 0.0):
        return
    per_key = model_totals.get(key)
    if per_key is None:
        per_key = model_totals[key] = {}
    slot = per_key.get(model)
    if slot is None:
        per_key[model] = {"tokens": int(tokens), "cost": float(cost)}
    else:
        slot["tokens"] += int(tokens)
        slot["cost"] += float(cost)


def _add_split_total(
    split_totals: dict[_BucketKey, dict[str, dict[str, Any]]],
    key: _BucketKey,
    split: UsageSplit | None,
) -> None:
    if split is None:
        return
    acc = split_totals.get(key)
    if acc is None:
        acc = split_totals[key] = empty_type_split()
    type_split_add(acc, split)


def _models_dict_from_list(raw_models: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw_models, list):
        return out
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        name = str(item.get("model") or "")
        tok = int(item.get("tokens") or 0)
        cost = float(item.get("cost") or 0.0)
        if not name or (tok <= 0 and cost <= 0.0):
            continue
        slot = out.get(name)
        if slot is None:
            out[name] = {"tokens": tok, "cost": cost}
        else:
            slot["tokens"] += tok
            slot["cost"] += cost
    return out


def _rollup_daily_to_monthly(
    daily_totals: dict[tuple[str, str], list[Any]],
    start_month: str | None,
    end_month: str | None,
) -> dict[tuple[str, str], list[Any]]:
    monthly_totals: dict[tuple[str, str], list[Any]] = {}
    for (day_key, prov), vals in daily_totals.items():
        m_key = day_key[:7]
        if start_month is not None and m_key < start_month:
            continue
        if end_month is not None and m_key > end_month:
            continue
        _add_bucket_total(monthly_totals, (m_key, prov), int(vals[0]), float(vals[1]))
    return monthly_totals


def _rollup_daily_breakdowns_to_monthly(
    daily_models: dict[tuple[str, str], dict[str, dict[str, Any]]],
    daily_splits: dict[tuple[str, str], dict[str, dict[str, Any]]],
    start_month: str | None,
    end_month: str | None,
) -> tuple[
    dict[tuple[str, str], dict[str, dict[str, Any]]],
    dict[tuple[str, str], dict[str, dict[str, Any]]],
]:
    monthly_models: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    monthly_splits: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for (day_key, prov), per_model in daily_models.items():
        m_key = day_key[:7]
        if start_month is not None and m_key < start_month:
            continue
        if end_month is not None and m_key > end_month:
            continue
        for m_name, vals in per_model.items():
            _add_model_total(monthly_models, (m_key, prov), m_name, int(vals.get("tokens") or 0), float(vals.get("cost") or 0.0))
    for (day_key, prov), split_acc in daily_splits.items():
        m_key = day_key[:7]
        if start_month is not None and m_key < start_month:
            continue
        if end_month is not None and m_key > end_month:
            continue
        m_acc = monthly_splits.get((m_key, prov))
        if m_acc is None:
            m_acc = monthly_splits[(m_key, prov)] = empty_type_split()
        type_split_merge(m_acc, split_acc)
    return monthly_models, monthly_splits


def _build_dated_rows(
    totals: dict[tuple[str, str], list[Any]],
    *,
    model_totals: dict[tuple[str, str], dict[str, dict[str, Any]]] | None = None,
    split_totals: dict[tuple[str, str], dict[str, dict[str, Any]]] | None = None,
    include_breakdown: bool = False,
    order: str | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for (date_key, prov), vals in totals.items():
        if int(vals[0]) <= 0 and float(vals[1]) <= 0.0:
            continue
        row: dict[str, Any] = {
            "date": date_key,
            "provider": prov,
            "tokens": int(vals[0]),
            "cost_usd": round(float(vals[1]), 6),
        }
        if include_breakdown:
            if model_totals is not None:
                m_rows = model_breakdown_rows(model_totals.get((date_key, prov)), limit=10)
                if m_rows:
                    row["models"] = m_rows
            if split_totals is not None:
                s_acc = split_totals.get((date_key, prov))
                if _type_split_has_data(s_acc):
                    assert s_acc is not None
                    row["typeBreakdown"] = type_split_rows(s_acc)
        rows.append(row)
    if order == "desc":
        rows.sort(key=lambda r: str(r["provider"]))
        rows.sort(key=lambda r: str(r["date"]), reverse=True)
    else:
        rows.sort(key=lambda r: (r["date"], r["provider"]))
    return rows


def _iter_unseen_live_summary_rows(
    provider_list: Sequence[str],
    seen_provs: set[str],
    live_summaries: dict[str, Any] | None,
    date_from: dt.date | None,
    date_to: dt.date | None,
    key: str,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield ``(provider, row)`` from ``live_summaries[provider][key]`` for unseen providers on unbounded queries."""
    if not isinstance(live_summaries, dict) or date_from is not None or date_to is not None:
        return
    for prov in provider_list:
        if prov in seen_provs:
            continue
        summary = live_summaries.get(prov)
        if not isinstance(summary, dict):
            continue
        for row in summary.get(key) or []:
            if isinstance(row, dict):
                yield prov, row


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
    tz: dt.tzinfo | None = None,
    order: str | None = None,
    include_breakdown: bool = False,
) -> list[dict[str, Any]]:
    """Collect filtered daily/monthly ``{date, provider, tokens, cost_usd}`` rows, or
    project/session-grouped rows (``group_by='project'|'session'``) with optional
    ``project`` filtering across providers from local parse caches, ledgers,
    ``cost_archive.json``, and optional live cost summaries."""
    if granularity not in ("day", "month"):
        raise ValueError(f"unsupported granularity: {granularity}")
    if group_by not in ("provider", "project", "session"):
        raise ValueError(f"unsupported group_by: {group_by}")
    _validate_order(order)

    provider_list = list(providers)

    if group_by == "project":
        proj_totals: dict[tuple[str, str, str], list[Any]] = {}
        proj_models: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = {}
        proj_splits: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = {}
        seen_provs: set[str] = set()
        for prov in provider_list:
            for _day_key, _hour, tokens, cost, model, proj_name, proj_path, _sid, split in (
                _iter_provider_attributed_records_with_splits(prov, date_from, date_to, tz=tz)
            ):
                if not proj_name or not _project_matches(proj_name, proj_path, project):
                    continue
                seen_provs.add(prov)
                pkey = (prov, proj_name, proj_path or proj_name)
                _add_bucket_total(proj_totals, pkey, tokens, cost)
                if include_breakdown:
                    _add_model_total(proj_models, pkey, model, tokens, cost)
                    _add_split_total(proj_splits, pkey, split)
        for prov, row in _iter_unseen_live_summary_rows(
            provider_list, seen_provs, live_summaries, date_from, date_to, "projectBreakdown"
        ):
            proj_name = str(row.get("project") or "")
            proj_path = str(row.get("path") or proj_name)
            if not proj_name or not _project_matches(proj_name, proj_path, project):
                continue
            tok = int(row.get("tokens") or 0)
            cost_val = float(row.get("cost") or 0.0)
            if tok <= 0 and cost_val <= 0.0:
                continue
            _add_bucket_total(proj_totals, (prov, proj_name, proj_path), tok, cost_val)
        rows: list[dict[str, Any]] = []
        for pkey, vals in proj_totals.items():
            if int(vals[0]) <= 0 and float(vals[1]) <= 0.0:
                continue
            prov, proj_name, proj_path = pkey
            out_row: dict[str, Any] = {
                "provider": prov,
                "project": proj_name,
                "path": proj_path,
                "tokens": int(vals[0]),
                "cost_usd": round(float(vals[1]), 6),
            }
            if include_breakdown:
                m_rows = model_breakdown_rows(proj_models.get(pkey), limit=10)
                if m_rows:
                    out_row["models"] = m_rows
                s_acc = proj_splits.get(pkey)
                if _type_split_has_data(s_acc):
                    assert s_acc is not None
                    out_row["typeBreakdown"] = type_split_rows(s_acc)
            rows.append(out_row)
        if order == "asc":
            rows.sort(key=lambda r: (float(r["cost_usd"]), int(r["tokens"]), str(r["provider"]), str(r["project"]), str(r["path"])))
        else:
            rows.sort(key=lambda r: (-float(r["cost_usd"]), -int(r["tokens"]), str(r["provider"]), str(r["project"]), str(r["path"])))
        return rows

    if group_by == "session":
        sess_totals: dict[tuple[str, str], list[Any]] = {}
        sess_models: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
        sess_splits: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
        seen_provs = set()
        for prov in provider_list:
            for _day_key, _hour, tokens, cost, model, proj_name, proj_path, sid, split in (
                _iter_provider_attributed_records_with_splits(prov, date_from, date_to, tz=tz)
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
                if include_breakdown:
                    _add_model_total(sess_models, skey, model, tokens, cost)
                    _add_split_total(sess_splits, skey, split)
        for prov, row in _iter_unseen_live_summary_rows(
            provider_list, seen_provs, live_summaries, date_from, date_to, "sessionBreakdown"
        ):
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
        rows = []
        for skey, vals in sess_totals.items():
            if int(vals[2]) <= 0 and float(vals[3]) <= 0.0:
                continue
            prov, sid = skey
            out_row = {
                "provider": prov,
                "project": str(vals[0]),
                "session": sid,
                "tokens": int(vals[2]),
                "cost_usd": round(float(vals[3]), 6),
            }
            if include_breakdown:
                m_rows = model_breakdown_rows(sess_models.get(skey), limit=10)
                if m_rows:
                    out_row["models"] = m_rows
                s_acc = sess_splits.get(skey)
                if _type_split_has_data(s_acc):
                    assert s_acc is not None
                    out_row["typeBreakdown"] = type_split_rows(s_acc)
            rows.append(out_row)
        if order == "asc":
            rows.sort(key=lambda r: (float(r["cost_usd"]), int(r["tokens"]), str(r["provider"]), str(r["project"]), str(r["session"])))
        else:
            rows.sort(key=lambda r: (-float(r["cost_usd"]), -int(r["tokens"]), str(r["provider"]), str(r["project"]), str(r["session"])))
        return rows

    start_iso = date_from.isoformat() if date_from is not None else None
    end_iso = date_to.isoformat() if date_to is not None else None
    start_month = start_iso[:7] if start_iso is not None else None
    end_month = end_iso[:7] if end_iso is not None else None

    current = now.astimezone(tz) if now is not None else dt.datetime.now(dt.UTC).astimezone(tz)
    current_month_key = current.strftime("%Y-%m")

    archive = _cost._load_cost_archive()
    months_map = archive.get("months") if isinstance(archive, dict) else {}
    if not isinstance(months_map, dict):
        months_map = {}

    # Per-(day_iso, provider) accumulator: [tokens, cost]
    daily_totals: dict[tuple[str, str], list[Any]] = {}
    daily_models: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    daily_splits: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}

    if project is not None:
        for prov in provider_list:
            for day_key, _hour, tokens, cost, model, proj_name, proj_path, _sid, split in (
                _iter_provider_attributed_records_with_splits(prov, date_from, date_to, tz=tz)
            ):
                if not _project_matches(proj_name, proj_path, project):
                    continue
                dkey = (day_key, prov)
                _add_bucket_total(daily_totals, dkey, tokens, cost)
                if include_breakdown:
                    _add_model_total(daily_models, dkey, model, tokens, cost)
                    _add_split_total(daily_splits, dkey, split)
        if granularity == "day":
            return _build_dated_rows(
                daily_totals,
                model_totals=daily_models,
                split_totals=daily_splits,
                include_breakdown=include_breakdown,
                order=order,
            )
        monthly_totals = _rollup_daily_to_monthly(daily_totals, start_month, end_month)
        monthly_models, monthly_splits = (
            _rollup_daily_breakdowns_to_monthly(daily_models, daily_splits, start_month, end_month)
            if include_breakdown
            else ({}, {})
        )
        return _build_dated_rows(
            monthly_totals,
            model_totals=monthly_models,
            split_totals=monthly_splits,
            include_breakdown=include_breakdown,
            order=order,
        )

    use_default_iter = _iter_provider_cached_records is _DEFAULT_ITER_PROVIDER_CACHED_RECORDS
    effective_live_auth = bool(live_summaries_authoritative and tz is None and not include_breakdown)

    for prov in provider_list:
        covered = _covered_intervals_for_provider(
            prov, months_map, current_month_key, live_summaries, effective_live_auth
        )
        gaps = _subtract_date_intervals(date_from, date_to, covered)
        if not gaps:
            continue
        if include_breakdown and use_default_iter:
            if prov in _SHARDED_PROVIDERS and len(gaps) > 1:
                for day_key, _hour, tokens, cost, model, split in _iter_sharded_provider_cached_records_with_splits(
                    prov, None, None, gaps=gaps, tz=tz
                ):
                    dkey = (day_key, prov)
                    _add_bucket_total(daily_totals, dkey, tokens, cost)
                    _add_model_total(daily_models, dkey, model, tokens, cost)
                    _add_split_total(daily_splits, dkey, split)
            elif len(gaps) == 1 or prov in _SHARDED_PROVIDERS:
                for gap_start, gap_end in gaps:
                    for day_key, _hour, tokens, cost, model, split in _iter_provider_cached_records_with_splits(
                        prov, gap_start, gap_end, tz=tz
                    ):
                        dkey = (day_key, prov)
                        _add_bucket_total(daily_totals, dkey, tokens, cost)
                        _add_model_total(daily_models, dkey, model, tokens, cost)
                        _add_split_total(daily_splits, dkey, split)
            else:
                covered_iso = [(s.isoformat(), e.isoformat()) for s, e in covered]
                for day_key, _hour, tokens, cost, model, split in _iter_provider_cached_records_with_splits(
                    prov, gaps[0][0], gaps[-1][1], tz=tz
                ):
                    if any(s <= day_key <= e for s, e in covered_iso):
                        continue
                    dkey = (day_key, prov)
                    _add_bucket_total(daily_totals, dkey, tokens, cost)
                    _add_model_total(daily_models, dkey, model, tokens, cost)
                    _add_split_total(daily_splits, dkey, split)
        elif prov in _SHARDED_PROVIDERS and len(gaps) > 1 and use_default_iter:
            for day_key, _hour, tokens, cost, _model in _iter_sharded_provider_cached_records(
                prov, None, None, gaps=gaps, tz=tz
            ):
                _add_bucket_total(daily_totals, (day_key, prov), tokens, cost)
        elif len(gaps) == 1 or prov in _SHARDED_PROVIDERS:
            for gap_start, gap_end in gaps:
                gap_rows = (
                    _iter_provider_cached_records(prov, gap_start, gap_end, tz=tz)
                    if use_default_iter
                    else _iter_provider_cached_records(prov, gap_start, gap_end)
                )
                for day_key, _hour, tokens, cost, _model in gap_rows:
                    _add_bucket_total(daily_totals, (day_key, prov), tokens, cost)
        else:
            # Flat ledger providers (Antigravity) read a single file; scan the bounding span once
            # and skip days already covered by authoritative live summaries or sealed archives.
            covered_iso = [(s.isoformat(), e.isoformat()) for s, e in covered]
            span_rows = (
                _iter_provider_cached_records(prov, gaps[0][0], gaps[-1][1], tz=tz)
                if use_default_iter
                else _iter_provider_cached_records(prov, gaps[0][0], gaps[-1][1])
            )
            for day_key, _hour, tokens, cost, _model in span_rows:
                if any(s <= day_key <= e for s, e in covered_iso):
                    continue
                _add_bucket_total(daily_totals, (day_key, prov), tokens, cost)

    # Merge any live summaries (e.g. from fresh build_snapshot or cached snapshot) when using local tz.
    if isinstance(live_summaries, dict) and tz is None:
        for prov in provider_list:
            summary = live_summaries.get(prov)
            if not isinstance(summary, dict):
                continue
            for day_key, b in _iter_live_summary_buckets(summary):
                if start_iso is not None and day_key < start_iso:
                    continue
                if end_iso is not None and day_key > end_iso:
                    continue
                tok = int(b.get("tokens") or 0)
                cost = float(b.get("cost") or 0.0)
                if tok <= 0 and cost <= 0.0:
                    continue
                dkey = (day_key, prov)
                slot = daily_totals.get(dkey)
                if slot is None or tok > slot[0]:
                    daily_totals[dkey] = [tok, cost]
                    if include_breakdown:
                        live_models = _models_dict_from_list(b.get("models"))
                        if live_models:
                            daily_models[dkey] = live_models
                        daily_splits.pop(dkey, None)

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
                dkey = (day_key, prov)
                slot = daily_totals.get(dkey)
                if slot is None or tok > slot[0]:
                    daily_totals[dkey] = [tok, cost]
                    if include_breakdown:
                        arc_models = _models_dict_from_list(day_entry.get("models"))
                        if arc_models:
                            daily_models[dkey] = arc_models
                        else:
                            daily_models.pop(dkey, None)
                        daily_splits.pop(dkey, None)

    if granularity == "day":
        return _build_dated_rows(
            daily_totals,
            model_totals=daily_models,
            split_totals=daily_splits,
            include_breakdown=include_breakdown,
            order=order,
        )

    # Monthly granularity: roll up daily totals, then merge archive month totals (covers v1 too).
    monthly_totals = _rollup_daily_to_monthly(daily_totals, start_month, end_month)
    monthly_models, monthly_splits = (
        _rollup_daily_breakdowns_to_monthly(daily_models, daily_splits, start_month, end_month)
        if include_breakdown
        else ({}, {})
    )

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
            mkey = (month_key, prov)
            slot = monthly_totals.get(mkey)
            if slot is None or tok > slot[0]:
                monthly_totals[mkey] = [tok, cost]
                if include_breakdown:
                    arc_models = _models_dict_from_list(prov_arc.get("models"))
                    if arc_models:
                        monthly_models[mkey] = arc_models
                    else:
                        monthly_models.pop(mkey, None)
                    monthly_splits.pop(mkey, None)

    return _build_dated_rows(
        monthly_totals,
        model_totals=monthly_models,
        split_totals=monthly_splits,
        include_breakdown=include_breakdown,
        order=order,
    )


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CSV_FORMULA_TRIGGERS = ("=", "+", "-", "@")


def _neutralize_csv_cell(value: str) -> str:
    """Prefix spreadsheet formula triggers so exported CSV text cells open as plain text."""
    if not value:
        return value
    if value.startswith(_CSV_FORMULA_PREFIXES) or value.lstrip(" \t\r\n").startswith(_CSV_FORMULA_TRIGGERS):
        return f"'{value}"
    return value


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
                _neutralize_csv_cell(str(row.get("provider") or "")),
                _neutralize_csv_cell(str(row.get("project") or "")),
                _neutralize_csv_cell(str(row.get("path") or "")),
                int(row.get("tokens") or 0),
                f"{float(row.get('cost_usd') or 0.0):.6f}",
            ])
        return buf.getvalue()
    if group_by == "session":
        writer.writerow(["provider", "project", "session", "tokens", "cost_usd"])
        for row in rows:
            writer.writerow([
                _neutralize_csv_cell(str(row.get("provider") or "")),
                _neutralize_csv_cell(str(row.get("project") or "")),
                _neutralize_csv_cell(str(row.get("session") or "")),
                int(row.get("tokens") or 0),
                f"{float(row.get('cost_usd') or 0.0):.6f}",
            ])
        return buf.getvalue()
    writer.writerow(["date", "provider", "tokens", "cost_usd"])
    for row in rows:
        writer.writerow([
            _neutralize_csv_cell(str(row.get("date") or "")),
            _neutralize_csv_cell(str(row.get("provider") or "")),
            int(row.get("tokens") or 0),
            f"{float(row.get('cost_usd') or 0.0):.6f}",
        ])
    return buf.getvalue()
