"""Local provider log parsers (Claude, Codex, Grok, Gemini) with incremental disk caching."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import time
import urllib.parse
import zlib
from collections.abc import Callable, Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO

from io_helpers import atomic_write_text, load_json_with_backup, save_json_with_backup
from parsers import as_dict
from . import pricing as _pricing
from .pricing import (
    DEFAULT_MODEL_FOR_PROVIDER,
    UsageSplit,
    _ResolvedRates,
    _claude_usage_lanes,
    _resolve_rates,
    _split_from_lanes,
    _usage_counts,
    has_catalog_price,
    slim_claude_usage_if_nonzero,
    slim_usage,
    usage_split,
    usage_token_total,
)
from .buckets import (
    ACTIVE_BLOCK_SECONDS,
    active_block_from_samples,
    bucket_add,
    buckets_model_costs,
    build_active_block_summary,
    empty_hourly_token_buckets,
    empty_monthly_token_buckets,
    empty_type_split,
    empty_weekly_token_buckets,
    hourly_token_usage,
    monthly_token_usage,
    resolve_quota_block_window,
    token_summary,
    type_split_add,
    type_split_merge,
    weekly_token_usage,
)

_UNSET = object()

_PARSE_CACHE_DIR = Path.home() / ".tallybar" / "cache"
_CACHE_SCHEMA_VERSION = 1          # bump to invalidate ALL parse caches at once
# A cached record is only valid for the output shape that wrote it, so a shape change
# bumps its version. → tests/test_accounting.py::test_parse_cache_versions_track_output_shape
_CLAUDE_PARSE_VERSION = 7
_CODEX_PARSE_VERSION = 4
_GROK_PARSE_VERSION = 3
_GEMINI_PARSE_VERSION = 4
_OPENCODE_PARSE_VERSION = 1
OPENCODE_STORAGE_DIR = Path.home() / ".local" / "share" / "opencode" / "storage"
# The shape of a Claude file's folded state (_claude_state) in the Claude store; bump it
# on any change to that shape. → tests/test_claude_log_store.py::test_state_shape_is_pinned
_CLAUDE_STATE_VERSION = 1
# The shape of a Codex/Grok/Gemini file's folded state in the sharded log store.
_RECORD_STATE_VERSION = 1
# A deadline-cut walk stops this long BEFORE the deadline so its checkpoint save lands
# while the process is still alive (the scan runs on a daemon thread that dies with the
# one-shot backend). A checkpoint writes one file: a 45 MB cache saves in ~0.2 s, and
# 1.5 s leaves room for a larger one and for GIL contention with the provider fetches.
_CHECKPOINT_MARGIN_SECONDS = 1.5
# Sharded log store (_ShardedLogStore / _ClaudeLogStore): cold entries are partitioned by
# UTC calendar month of state["hi"] (<stem>.mYYYY-MM.json, m0000-00 for hi is None) with a
# compact metadata index (<stem>.idx.json), and the hot file is folded into them once it
# passes the hot limit. _CLAUDE_SHARDS is kept for migrating pre-index Claude hash shards.
_CLAUDE_SHARDS = 64
_CLAUDE_HOT_LIMIT = 256 * 1024
_LOG_HOT_LIMIT = 256 * 1024
_BUCKET_RE = re.compile(r"^m\d{4}-\d{2}$")


class LogScanIncomplete(TimeoutError):
    """A parse-cache walk ran out of time. Its progress is checkpointed to the cache, but
    the records are partial, so no summary may be built from them. A TimeoutError, so the
    cost scan reports ``cost_summary_timeout`` exactly like the outer timeout."""


def _load_parse_cache(cache_path: Path, parse_version: int) -> dict[str, dict[str, Any]]:
    try:
        with cache_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if (not isinstance(data, dict)
            or data.get("schema") != _CACHE_SCHEMA_VERSION
            or data.get("version") != parse_version
            or not isinstance(data.get("files"), dict)):
        return {}
    return data["files"]


def _save_parse_cache(cache_path: Path, parse_version: int,
                      files: dict[str, dict[str, Any]]) -> None:
    try:
        body = json.dumps({"schema": _CACHE_SCHEMA_VERSION, "version": parse_version,
                            "files": files}, separators=(",", ":"))
    except (TypeError, ValueError):
        return
    try:
        atomic_write_text(cache_path, body, fsync=False)
    except OSError:
        pass


def _safe_resume_offset(path: Path) -> int | None:
    """Byte offset just past the file's LAST newline — i.e. the end of the last COMPLETE
    line (0 when there is none; None when the file cannot be read). Resuming here can never
    land mid-record: a partially written trailing line (the agent is still streaming into
    this file) is excluded, so it gets parsed whole on the next refresh instead of being
    split across two parses and lost. Scans backwards from EOF in 8 KiB chunks, so it costs
    a couple of reads rather than a full file scan."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            pos = handle.tell()
            while pos > 0:
                start = max(0, pos - 8192)
                handle.seek(start)
                buf = handle.read(pos - start)
                idx = buf.rfind(b"\n")
                if idx != -1:
                    return start + idx + 1
                pos = start
    except OSError:
        return None
    return 0


def _offset_fingerprint(path: Path, offset: int) -> int | None:
    """CRC32 of the (up to) 256 bytes that END at ``offset``. Stored beside ``off`` so a
    later tail parse can prove the bytes it is about to skip are still the bytes it parsed:
    a file REWRITTEN to a larger size passes the grew-only size check, but its content
    before the old offset differs, so the fingerprint does not match."""
    try:
        with path.open("rb") as handle:
            start = max(0, offset - 256)
            handle.seek(start)
            buf = handle.read(offset - start)
    except OSError:
        return None
    if len(buf) != offset - start:
        return None
    return zlib.crc32(buf)


def _tail_parse(path: Path, prev: dict[str, Any], parser, size: int,
                end: int, state: dict[str, Any] | None = None) -> list[dict[str, Any]] | None:
    """The records of only the complete lines appended since a cached parse, i.e. the
    bytes ``[prev["off"], end)``; the caller folds them onto what it already holds.

    Returns None when anything looks off — the caller then falls back to a full reparse.
    FAIL-CLOSED by design: every bail-out costs one ordinary full parse, whereas a wrong
    incremental result would silently corrupt the cost history until the cache version is
    next bumped.

    Bails out when the previous entry lacks a usable offset/fingerprint/size, when the
    file SHRANK (truncated or rotated — the old offset now points into unrelated bytes),
    when the size is unchanged but the mtime moved (an in-place rewrite), and when the
    bytes just before the old offset no longer match their fingerprint (rewritten AND
    grown). Append-only growth is the only case it accepts.
    """
    prev_off = prev.get("off")
    prev_fp = prev.get("fp")
    prev_size = prev.get("size")
    if (not isinstance(prev_off, int) or not isinstance(prev_fp, int)
            or not isinstance(prev_size, int)):
        return None
    if size <= prev_size:
        return None
    if prev_off < 0 or prev_off > end:
        return None
    if _offset_fingerprint(path, prev_off) != prev_fp:
        return None
    if end == prev_off:
        return []
    if state is not None:
        return parser(path, prev_off, end, state)
    return parser(path, prev_off, end)


def _cached_log_records(root: Path, pattern: str, cache_path: Path | None,
                        parser, parse_version: int, walker=None,
                        deadline: float | None = None,
                        with_paths: bool = False) -> list[Any]:
    """Every record under ``root``, re-parsing only files whose bytes changed since the
    cached parse. Each changed file is parsed whole: these parsers carry per-line state
    (Codex's current model, Grok's model per session), so resuming mid-file would
    mis-attribute models. The Claude logs, whose parser is stateless, go through
    _cached_claude_states instead.

    When ``with_paths=True``, returns ``[(path, records), ...]`` per file so callers
    can derive path-based attribution without changing cached record shapes.

    A walk cut by ``deadline`` CHECKPOINTS what it parsed and raises LogScanIncomplete. It
    stops ``_CHECKPOINT_MARGIN_SECONDS`` early so the save lands before the backend exits.
    Without the checkpoint, a cold cache (first run, or a parse-version bump) whose full
    parse doesn't fit one refresh would restart from zero every time and never finish. A
    partial cache is safe because each entry is reused only while its file's mtime and size
    match, and a file missing from the cache is simply parsed. Partial records are not
    safe, hence the raise."""
    old_files = _load_parse_cache(cache_path, parse_version) if cache_path is not None else {}
    new_files: dict[str, dict[str, Any]] = {}
    records: list[Any] = []
    changed = False
    complete = True
    stop_at = None if deadline is None else deadline - _CHECKPOINT_MARGIN_SECONDS
    for path in (walker(root) if walker is not None else root.rglob(pattern)):
        if stop_at is not None and time.time() >= stop_at:
            complete = False
            break
        try:
            st = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        key = str(path)
        prev = old_files.get(key)
        if (prev is not None and prev.get("mtime") == st.st_mtime_ns
                and prev.get("size") == st.st_size):
            recs = prev.get("records") or []
        else:
            parsed = parser(path)
            if parsed is None:
                continue
            recs = parsed
            changed = True
        new_files[key] = {"mtime": st.st_mtime_ns, "size": st.st_size, "records": recs}
        if with_paths:
            records.append((path, recs))
        else:
            records.extend(recs)
    if cache_path is not None and complete and (changed or len(new_files) != len(old_files)):
        _save_parse_cache(cache_path, parse_version, new_files)
    elif cache_path is not None and not complete and changed:
        # Unvisited files keep their old (still-valid) entries; a later COMPLETE walk
        # rebuilds the map from scratch, which prunes deleted files.
        _save_parse_cache(cache_path, parse_version, {**old_files, **new_files})
    if not complete:
        raise LogScanIncomplete(f"log scan of {root.name or root} ran out of time; progress saved")
    return records


_HEX_HASH_RE = re.compile(r"^[0-9a-fA-F]{16,}$")


@lru_cache(maxsize=4096)
def _project_display_name(raw_path: str) -> str:
    """Short readable leaf directory name for a project path or hash."""
    if not raw_path:
        return ""
    cleaned = raw_path.strip().rstrip("/\\") if type(raw_path) is str else str(raw_path).strip().rstrip("/\\")
    if not cleaned:
        return ""
    slash = cleaned.rfind("/")
    leaf = cleaned[slash + 1:] if slash >= 0 else cleaned
    if leaf == "." and slash >= 0:
        leaf = Path(cleaned).name or cleaned
    elif not leaf:
        leaf = cleaned
    if _HEX_HASH_RE.match(leaf):
        return leaf[:12]
    return leaf


def _claude_path_attribution(path: Path, roots: tuple[Path, ...]) -> tuple[str, str, str]:
    """Derive ``(project_name, project_path, session_id)`` from a Claude transcript path
    using the same two-part relative path convention as ``_ClaudeLogStore._shard_of``."""
    parts = path.parts
    for root in roots:
        try:
            parts = path.relative_to(root).parts
            break
        except ValueError:
            continue
    if len(parts) >= 2:
        slug = parts[0]
        session_id = parts[1].removesuffix(".jsonl")
    elif len(parts) == 1:
        slug = ""
        session_id = parts[0].removesuffix(".jsonl")
    else:
        slug = ""
        session_id = ""
    if slug.startswith("-") and len(slug) > 1:
        project_path = "/" + slug[1:].replace("-", "/")
    else:
        project_path = slug
    project_name = _project_display_name(project_path)
    return project_name, project_path, session_id


def _gemini_path_attribution(path: Path, root: Path) -> tuple[str, str, str]:
    """Derive ``(project_name, project_path, session_id)`` from a Gemini session file path."""
    session_id = path.stem.removeprefix("session-") or path.stem
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        rel_parts = path.parts
    project_hash = ""
    if len(rel_parts) >= 3 and rel_parts[0] == "tmp":
        project_hash = rel_parts[1]
    elif len(rel_parts) >= 2 and rel_parts[0] not in ("tmp", "chats"):
        project_hash = rel_parts[0]
    project_name = _project_display_name(project_hash)
    return project_name, project_hash, session_id


# --- Claude: per-file folded state, hot/cold store ------------------------------------
#
# The Claude history is the big one (tens of thousands of transcripts, over half a million
# usage lines), and its summary needs nearly all of it on every refresh, so the cache
# stores each file's records already FOLDED the way the summarizer folds them
# (_claude_state) and keeps that fold in a store whose refresh writes scale with what
# changed (_ClaudeLogStore). Both stay pure functions of file bytes: the state holds token
# counts and timestamps, never a price.

_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _epoch_seconds(value: Any) -> int | None:
    """parse_timestamp's instant as whole seconds since the epoch, rounded down. Every
    window and day boundary the summary compares against is a whole second, so the
    rounded value lands on the same side of each as the exact instant."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    delta = parsed - _EPOCH
    return delta.days * 86400 + delta.seconds


def _out_tokens(usage: Any) -> int:
    if isinstance(usage, dict):
        v = usage.get("output_tokens")
        if isinstance(v, (int, float)) and v > 0:
            return int(v)
    return 0


def _claude_state(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold one file's Claude records the way local_claude_token_summary folds them.

    ``g`` maps each request key ``r`` (first-seen order) to ``[t, m, u, lo, hi, f, vd]``:
    the FIRST record with the most output tokens (its epoch second, model and usage), the
    earliest and latest epoch second of all the key's records, whether any of them is a
    final-usage line, and — while none is — the visible output chars by line uuid. ``k``
    holds the keyless records as ``[t, m, u]`` in order; ``lo``/``hi`` bound every epoch
    second in the file. Records with no readable timestamp are dropped, as the summary
    drops them.

    A group only stands in for its records when ALL of them fall inside the summary's
    window; local_claude_token_summary re-folds a file whose group straddles the window
    start from its records."""
    groups: dict[str, list[Any]] = {}
    keyless: list[list[Any]] = []
    lo: int | None = None
    hi: int | None = None
    for record in records:
        t = _epoch_seconds(record["t"])
        if t is None:
            continue
        if lo is None or t < lo:
            lo = t
        if hi is None or t > hi:
            hi = t
        usage = record["u"]
        model = record["m"]
        key = record["r"]
        if not key:
            keyless.append([t, model, usage])
            continue
        group = groups.get(key)
        if group is None:
            group = groups[key] = [t, model, usage, t, t, 0, None]
        else:
            if _out_tokens(usage) > _out_tokens(group[2]):
                group[0], group[1], group[2] = t, model, usage
            if t < group[3]:
                group[3] = t
            if t > group[4]:
                group[4] = t
        if record.get("f"):
            group[5], group[6] = 1, None
        elif not group[5]:
            visible = record.get("v")
            if visible:
                if group[6] is None:
                    group[6] = {}
                group[6][record.get("i") or ""] = visible
    return {"g": groups, "k": keyless, "lo": lo, "hi": hi}


def _merge_claude_state(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """The state of a file's records ``A + B`` from the states of ``A`` and ``B``:
    exactly ``_claude_state(A + B)``, which is what lets a tail parse extend a state.
    Neither input is modified."""
    if not b["g"] and not b["k"]:
        return a
    groups = dict(a["g"])
    for key, row in b["g"].items():
        prev = groups.get(key)
        if prev is None:
            groups[key] = row
            continue
        win = prev if _out_tokens(prev[2]) >= _out_tokens(row[2]) else row
        final = 1 if prev[5] or row[5] else 0
        visible = None
        if not final:
            visible = {**prev[6], **row[6]} if prev[6] and row[6] else (prev[6] or row[6])
        groups[key] = [win[0], win[1], win[2], min(prev[3], row[3]), max(prev[4], row[4]),
                       final, visible]
    bounds = [x for x in (a["lo"], a["hi"], b["lo"], b["hi"]) if x is not None]
    return {"g": groups, "k": a["k"] + b["k"],
            "lo": min(bounds) if bounds else None, "hi": max(bounds) if bounds else None}


_EMPTY_CLAUDE_STATE: dict[str, Any] = {"g": {}, "k": [], "lo": None, "hi": None}
_EMPTY_RECORD_STATE: dict[str, Any] = {"r": [], "lo": None, "hi": None}


def _codex_state(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold Codex records into compact ``[epoch_sec, model, usage, project_path, session_id]`` rows with ``lo``/``hi``."""
    rows: list[list[Any]] = []
    lo: int | None = None
    hi: int | None = None
    for record in records:
        t = _epoch_seconds(record.get("t"))
        if t is None:
            continue
        if lo is None or t < lo:
            lo = t
        if hi is None or t > hi:
            hi = t
        rows.append([
            t,
            record.get("m"),
            record.get("u"),
            record.get("p") or "",
            record.get("s") or "",
        ])
    return {"r": rows, "lo": lo, "hi": hi}


def _grok_state(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold Grok records into compact ``[epoch_sec, model, usage, request_key]`` rows."""
    rows: list[list[Any]] = []
    lo: int | None = None
    hi: int | None = None
    for record in records:
        t = _epoch_seconds(record.get("t"))
        if t is None:
            continue
        if lo is None or t < lo:
            lo = t
        if hi is None or t > hi:
            hi = t
        rows.append([t, record.get("m"), record.get("u"), str(record.get("r") or "")])
    return {"r": rows, "lo": lo, "hi": hi}


def _gemini_state(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold Gemini records into ``[epoch_sec_or_None, model, usage, msg_id]`` rows.
    Keeps ``t=None`` rows so by-id max-token replacement during tail merges matches full parses."""
    rows: list[list[Any]] = []
    lo: int | None = None
    hi: int | None = None
    for record in records:
        t = _epoch_seconds(record.get("t") or "")
        if t is not None:
            if lo is None or t < lo:
                lo = t
            if hi is None or t > hi:
                hi = t
        rows.append([t, record.get("m"), record.get("u"), str(record.get("r") or "")])
    return {"r": rows, "lo": lo, "hi": hi}


def _merge_list_state(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Append-only merge for Codex and Grok record states."""
    if not b["r"]:
        return a
    a_lo, b_lo = a.get("lo"), b.get("lo")
    if a_lo is None:
        lo = b_lo
    elif b_lo is None:
        lo = a_lo
    else:
        lo = min(a_lo, b_lo)
    a_hi, b_hi = a["hi"], b["hi"]
    if a_hi is None:
        hi = b_hi
    elif b_hi is None:
        hi = a_hi
    else:
        hi = max(a_hi, b_hi)
    return {"r": a["r"] + b["r"], "lo": lo, "hi": hi}


def _merge_gemini_state(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Merge Gemini ``.jsonl`` tail records onto an existing state, keeping the max-token
    record per message ``id`` at its first-seen position."""
    if not b["r"]:
        return a
    merged = list(a["r"])
    by_id: dict[str, int] = {}
    for idx, row in enumerate(merged):
        rid = row[3]
        if rid and rid not in by_id:
            by_id[rid] = idx
    for row in b["r"]:
        rid = row[3]
        if rid and rid in by_id:
            at = by_id[rid]
            if usage_token_total(row[2]) > usage_token_total(merged[at][2]):
                merged[at] = row
        else:
            if rid:
                by_id[rid] = len(merged)
            merged.append(row)
    lo: int | None = None
    hi: int | None = None
    for row in merged:
        t = row[0]
        if t is not None:
            if lo is None or t < lo:
                lo = t
            if hi is None or t > hi:
                hi = t
    return {"r": merged, "lo": lo, "hi": hi}


def _valid_claude_state(state: Any) -> bool:
    return (isinstance(state, dict) and isinstance(state.get("g"), dict)
            and isinstance(state.get("k"), list) and "lo" in state and "hi" in state)


def _valid_record_state(state: Any) -> bool:
    return (isinstance(state, dict) and isinstance(state.get("r"), list)
            and "hi" in state and (state["hi"] is None or type(state["hi"]) is int)
            and ("lo" not in state or state["lo"] is None or type(state["lo"]) is int))


def _valid_codex_ps(ps: Any) -> bool:
    return (isinstance(ps, dict)
            and "m" in ps and (ps["m"] is None or isinstance(ps["m"], str))
            and "pt" in ps and (ps["pt"] is None or isinstance(ps["pt"], dict))
            and ("p" not in ps or ps["p"] is None or isinstance(ps["p"], str))
            and ("s" not in ps or ps["s"] is None or isinstance(ps["s"], str)))


def _copy_codex_ps(ps: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"m": ps["m"], "pt": dict(ps["pt"]) if isinstance(ps["pt"], dict) else None}
    if ps.get("p") is not None:
        out["p"] = ps["p"]
    if ps.get("s") is not None:
        out["s"] = ps["s"]
    return out


def _valid_grok_ps(ps: Any) -> bool:
    return (isinstance(ps, dict)
            and isinstance(ps.get("ms"), dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in ps["ms"].items())
            and "lg" in ps and (ps["lg"] is None or isinstance(ps["lg"], str)))


def _copy_grok_ps(ps: dict[str, Any]) -> dict[str, Any]:
    return {"ms": dict(ps["ms"]), "lg": ps["lg"]}


def _bucket_for_hi(hi: int | None) -> str:
    if hi is None:
        return "m0000-00"
    try:
        day = dt.datetime.fromtimestamp(hi, tz=dt.UTC)
    except (OverflowError, OSError, ValueError):
        return "m0000-00"
    return f"m{day.year:04d}-{day.month:02d}"


def _valid_index_row(row: Any) -> bool:
    return (isinstance(row, list) and len(row) in (4, 5)
            and isinstance(row[0], str) and bool(_BUCKET_RE.match(row[0]))
            and type(row[1]) is int and type(row[2]) is int
            and (row[3] is None or type(row[3]) is int)
            and (len(row) == 4 or row[4] is None or type(row[4]) is int))


def _read_store_file(path: Path, parse_version: int,
                     state_version: int) -> tuple[dict[str, Any], bool]:
    """A store file's entries, and whether the file exists but can't be used."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}, False
    except (OSError, ValueError):
        return {}, True
    if (not isinstance(data, dict)
            or data.get("schema") != _CACHE_SCHEMA_VERSION
            or data.get("version") != parse_version
            or data.get("state") != state_version
            or not isinstance(data.get("files"), dict)):
        return {}, True
    return data["files"], False


def _estimate_hot_bytes(hot: dict[str, dict[str, Any]]) -> int:
    """Conservative lower-bound estimate of ``len(store._dump_files(hot))`` in O(len(hot))
    time so compaction can skip a discarded JSON serialization of ``hot``."""
    total = 45  # JSON envelope overhead
    for key, entry in hot.items():
        total += len(key) + 80
        state = entry.get("s")
        if isinstance(state, dict):
            groups = state.get("g")
            if isinstance(groups, dict):
                total += len(groups) * 140
            keyless = state.get("k")
            if isinstance(keyless, list):
                total += len(keyless) * 90
            records = state.get("r")
            if isinstance(records, list):
                total += len(records) * 25
    return total


def _dump_store_file(files: dict[str, Any], parse_version: int, state_version: int) -> str:
    return json.dumps({"schema": _CACHE_SCHEMA_VERSION, "version": parse_version,
                       "state": state_version, "files": files},
                      separators=(",", ":"))


class _ShardedLogStore:
    """Hot-cold monthly-sharded parse cache shared across Claude, Codex, Grok, and Gemini.

    ``<stem>.mYYYY-MM.json`` (cold shards, ``m0000-00`` for ``hi is None``): full entries
    ``{mtime, size, off, fp, (ps), s}``, partitioned by the UTC calendar month of
    ``s["hi"]``.
    ``<stem>.idx.json`` (metadata index): maps each cold file path key to
    ``[bucket, mtime, size, hi, lo]`` (4-element rows without ``lo`` are accepted and
    self-heal) so unchanged out-of-window files are skipped without opening their
    monthly shard.
    ``<stem>.hot.json``: entries that changed since the shards were last written — a whole
    entry for a new or reparsed file, or, for a file that only grew, a DELTA tagged with
    its cold entry's ``off`` and ``fp`` (``base``/``bfp``). Once the hot file passes the
    hot limit, a complete walk folds it into the target monthly shards.

    Every file goes through atomic_write_text. Dirty monthly shards are written before
    ``<stem>.hot.json``, and ``<stem>.idx.json`` is written last; a delta whose base no
    longer matches its cold entry is dropped on load, and ``idx`` self-heals on mismatch.
    A legacy single-file cache (``<stem>.json``) is folded in entry by entry and unlinked
    after a complete walk."""

    def __init__(
        self,
        legacy_path: Path | None,
        parse_version: int,
        state_version: int,
        valid_state: Callable[[Any], bool],
        merge_state: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
        fold_records: Callable[[list[dict[str, Any]]], dict[str, Any]],
        valid_ps: Callable[[Any], bool] | None = None,
    ) -> None:
        self.legacy_path = legacy_path
        self.parse_version = parse_version
        self.state_version = state_version
        self._valid_state = valid_state
        self._merge_state = merge_state
        self._fold_records = fold_records
        self._valid_ps = valid_ps
        self.cold: dict[str, dict[str, dict[str, Any]]] = {}
        self.loaded_buckets: set[str] = set()
        self.bad_buckets: set[str] = set()
        self.index: dict[str, list[Any]] = {}
        self.index_dirty = False
        self.hot_raw: dict[str, dict[str, Any]] = {}
        self.hot_keys: set[str] = set()
        self.hot_dirty = False
        self.migrated_hash_shards: list[Path] = []
        self.migrated_buckets: set[str] = set()
        self.legacy: dict[str, dict[str, Any]] = {}

    def _path(self, label: str) -> Path:
        assert self.legacy_path is not None
        return self.legacy_path.with_name(f"{self.legacy_path.stem}.{label}.json")

    def _hot_limit(self) -> int:
        return _LOG_HOT_LIMIT

    def _read_file(self, path: Path) -> tuple[dict[str, Any], bool]:
        return _read_store_file(path, self.parse_version, self.state_version)

    def _dump_files(self, files: dict[str, Any]) -> str:
        return _dump_store_file(files, self.parse_version, self.state_version)

    def _valid_entry(self, entry: Any) -> bool:
        if not isinstance(entry, dict):
            return False
        if not (isinstance(entry.get("mtime"), int) and isinstance(entry.get("size"), int)
                and isinstance(entry.get("off"), int)
                and (entry.get("fp") is None or isinstance(entry.get("fp"), int))
                and self._valid_state(entry.get("s"))):
            return False
        if "ps" in entry and entry["ps"] is not None:
            if self._valid_ps is not None and not self._valid_ps(entry["ps"]):
                return False
        return True

    def _load_bucket(self, bucket: str) -> dict[str, dict[str, Any]]:
        if bucket in self.loaded_buckets:
            return self.cold.setdefault(bucket, {})
        self.loaded_buckets.add(bucket)
        files, bad = self._read_file(self._path(bucket))
        if bad:
            self.bad_buckets.add(bucket)
        shard = self.cold.setdefault(bucket, {})
        for key, entry in files.items():
            if self._valid_entry(entry):
                shard[key] = entry
            else:
                self.bad_buckets.add(bucket)
        return shard

    def _rebuild_index_from_shards(self) -> None:
        assert self.legacy_path is not None
        parent = self.legacy_path.parent
        prefix = f"{self.legacy_path.stem}."
        if parent.is_dir():
            for path in sorted(parent.glob(f"{prefix}m*.json")):
                bucket = path.name[len(prefix):-len(".json")]
                if not _BUCKET_RE.match(bucket):
                    continue
                shard = self._load_bucket(bucket)
                self.index_dirty = True
                for key, entry in shard.items():
                    self.index[key] = [bucket, entry["mtime"], entry["size"],
                                       entry["s"]["hi"], entry["s"].get("lo")]

    def load(self) -> None:
        """Load only ``<stem>.hot.json`` and ``<stem>.idx.json`` upfront.
        Monthly shards are decoded lazily on demand via ``resolve()``."""
        if self.legacy_path is None:
            return
        idx_path = self._path("idx")
        idx_exists = idx_path.exists()
        idx_files, idx_bad = self._read_file(idx_path)
        if idx_exists and not idx_bad:
            for key, row in idx_files.items():
                if _valid_index_row(row):
                    self.index[key] = row
                else:
                    self.index_dirty = True
        else:
            if idx_bad:
                self.index_dirty = True
            self._rebuild_index_from_shards()
        hot, self.hot_dirty = self._read_file(self._path("hot"))
        self.hot_keys = set(hot)
        for key, entry in hot.items():
            if not self._valid_entry(entry):
                self.hot_dirty = True
                continue
            self.hot_raw[key] = entry
        if self.legacy_path.is_file():
            self.legacy = _load_parse_cache(self.legacy_path, self.parse_version)

    def peek(self, key: str) -> tuple[int, int, int | None] | None:
        """Lightweight ``(mtime, size, hi)`` for ``key`` without opening any monthly shard."""
        hot_entry = self.hot_raw.get(key)
        if hot_entry is not None:
            if "base" not in hot_entry:
                return (hot_entry["mtime"], hot_entry["size"], hot_entry["s"]["hi"])
            idx_row = self.index.get(key)
            if idx_row is None:
                return None
            cold_hi = idx_row[3]
            delta_hi = hot_entry["s"]["hi"]
            if cold_hi is None:
                hi = delta_hi
            elif delta_hi is None:
                hi = cold_hi
            else:
                hi = max(cold_hi, delta_hi)
            return (hot_entry["mtime"], hot_entry["size"], hi)
        idx_row = self.index.get(key)
        if idx_row is not None:
            return (idx_row[1], idx_row[2], idx_row[3])
        return None

    def peek_bounds(self, key: str) -> tuple[int | None, int | None] | None:
        """Lightweight ``(lo, hi)`` epoch bounds for ``key`` without opening any monthly shard.
        Returns ``lo=None`` when a cold 4-element index row lacks ``lo`` so callers never
        falsely prune by an upper window bound."""
        hot_entry = self.hot_raw.get(key)
        if hot_entry is not None:
            delta_lo = hot_entry["s"].get("lo")
            delta_hi = hot_entry["s"]["hi"]
            if "base" not in hot_entry:
                return (delta_lo, delta_hi)
            idx_row = self.index.get(key)
            if idx_row is None:
                return None
            cold_hi = idx_row[3]
            if cold_hi is None:
                hi = delta_hi
            elif delta_hi is None:
                hi = cold_hi
            else:
                hi = max(cold_hi, delta_hi)
            if len(idx_row) < 5:
                lo = delta_lo if cold_hi is None else None
            else:
                cold_lo = idx_row[4]
                if cold_lo is None:
                    lo = delta_lo
                elif delta_lo is None:
                    lo = cold_lo
                else:
                    lo = min(cold_lo, delta_lo)
            return (lo, hi)
        idx_row = self.index.get(key)
        if idx_row is not None:
            return (idx_row[4] if len(idx_row) >= 5 else None, idx_row[3])
        return None

    def _cold_entry(self, key: str) -> dict[str, Any] | None:
        row = self.index.get(key)
        if row is None:
            return None
        bucket = row[0]
        shard = self._load_bucket(bucket)
        cold = shard.get(key)
        if cold is None:
            del self.index[key]
            self.index_dirty = True
            return None
        expected = [bucket, cold["mtime"], cold["size"], cold["s"]["hi"], cold["s"].get("lo")]
        if row != expected:
            self.index[key] = expected
            self.index_dirty = True
        return cold

    @staticmethod
    def _meta(entry: dict[str, Any]) -> dict[str, Any]:
        meta: dict[str, Any] = {k: entry[k] for k in ("mtime", "size", "off", "fp")}
        if entry.get("ps") is not None:
            meta["ps"] = entry["ps"]
        return meta

    def resolve(self, key: str) -> dict[str, Any] | None:
        """Resolve ``key`` to ``{mtime, size, off, fp, (ps), s, cold, delta, hot}``, lazily
        loading its monthly shard only if needed."""
        hot_entry = self.hot_raw.get(key)
        if hot_entry is not None:
            meta = self._meta(hot_entry)
            if "base" not in hot_entry:
                return {**meta, "s": hot_entry["s"], "cold": None, "delta": None, "hot": True}
            cold = self._cold_entry(key)
            if (cold is not None and cold["off"] == hot_entry.get("base")
                    and cold["fp"] == hot_entry.get("bfp")):
                return {**meta, "s": self._merge_state(cold["s"], hot_entry["s"]),
                        "cold": cold, "delta": hot_entry["s"], "hot": False}
            del self.hot_raw[key]
            self.hot_dirty = True
            if cold is None:
                return None
            return {**self._meta(cold), "s": cold["s"], "cold": cold, "delta": None, "hot": False}
        cold = self._cold_entry(key)
        if cold is None:
            return None
        return {**self._meta(cold), "s": cold["s"], "cold": cold, "delta": None, "hot": False}

    def from_legacy(self, key: str) -> dict[str, Any] | None:
        """The single-file cache's entry for ``key``, folded into a whole hot entry."""
        old = self.legacy.get(key)
        if not isinstance(old, dict):
            return None
        records = old.get("records")
        if not isinstance(records, list):
            records = old.get("r")
        mtime, size = old.get("mtime"), old.get("size")
        if not isinstance(records, list) or not isinstance(mtime, int) or not isinstance(size, int):
            return None
        if not all(isinstance(rec, dict) for rec in records):
            records = [rec for rec in records if isinstance(rec, dict)]
        off = old.get("off")
        fp = old.get("fp")
        return {"mtime": mtime, "size": size,
                "off": off if isinstance(off, int) else 0,
                "fp": fp if isinstance(fp, int) else None,
                "s": self._fold_records(records), "cold": None, "delta": None, "hot": True}

    def save(self, live_keys: set[str], updated: dict[str, dict[str, Any]],
             complete: bool, changed: bool) -> None:
        """Persist changes. Skips all work on unchanged refreshes; otherwise writes dirty
        monthly shards first, then ``<stem>.hot.json``, then ``<stem>.idx.json``."""
        if self.legacy_path is None:
            return
        dirty: set[str] = set()
        hot_dirty = self.hot_dirty or changed
        index_dirty = self.index_dirty
        if complete:
            dirty |= self.bad_buckets | self.migrated_buckets
            removed = [k for k in self.index if k not in live_keys]
            for key in removed:
                old_bucket = self.index.pop(key)[0]
                shard = self._load_bucket(old_bucket)
                if key in shard:
                    del shard[key]
                    dirty.add(old_bucket)
                index_dirty = True
            if self.bad_buckets:
                for key in [k for k, row in self.index.items()
                            if row[0] in self.bad_buckets
                            and k not in self.cold.get(row[0], {})]:
                    del self.index[key]
                    index_dirty = True
            if not self.hot_keys.issubset(live_keys):
                hot_dirty = True
        if (not hot_dirty and not dirty and not index_dirty
                and not (complete and (self.migrated_hash_shards or self.legacy_path.exists()))):
            return
        body: str | None = None
        if hot_dirty:
            hot: dict[str, dict[str, Any]] = {}
            for key, raw in self.hot_raw.items():
                if complete and key not in live_keys:
                    continue
                if key not in updated:
                    hot[key] = raw
            for key, entry in updated.items():
                meta = self._meta(entry)
                if entry["hot"]:
                    hot[key] = {**meta, "s": entry["s"]}
                elif entry["delta"] is not None:
                    hot[key] = {**meta, "s": entry["delta"], "base": entry["cold"]["off"],
                                "bfp": entry["cold"]["fp"]}
            limit = self._hot_limit()
            compact = complete and bool(hot) and _estimate_hot_bytes(hot) > limit
            if not compact:
                body = self._dump_files(hot)
                compact = complete and bool(hot) and len(body) > limit
            if compact:
                for key in hot:
                    folded = updated.get(key)
                    if folded is None:
                        folded = self.resolve(key)
                    if folded is None:
                        continue
                    new_bucket = _bucket_for_hi(folded["s"]["hi"])
                    old_row = self.index.get(key)
                    if old_row is not None and old_row[0] != new_bucket:
                        old_bucket = old_row[0]
                        old_shard = self._load_bucket(old_bucket)
                        if key in old_shard:
                            del old_shard[key]
                            dirty.add(old_bucket)
                    new_shard = self._load_bucket(new_bucket)
                    new_shard[key] = {**self._meta(folded), "s": folded["s"]}
                    dirty.add(new_bucket)
                    self.index[key] = [new_bucket, folded["mtime"], folded["size"],
                                       folded["s"]["hi"], folded["s"].get("lo")]
                    index_dirty = True
                body = self._dump_files({})
        try:
            for bucket in sorted(dirty):
                atomic_write_text(self._path(bucket),
                                  self._dump_files(self.cold.get(bucket, {})),
                                  fsync=False)
            if body is not None:
                atomic_write_text(self._path("hot"), body, fsync=False)
            if complete and index_dirty:
                atomic_write_text(self._path("idx"), self._dump_files(self.index),
                                  fsync=False)
            if complete:
                for old_path in self.migrated_hash_shards:
                    try:
                        old_path.unlink()
                    except FileNotFoundError:
                        pass
                if self.legacy_path.exists():
                    self.legacy_path.unlink()
        except OSError:
            pass


class _ClaudeLogStore(_ShardedLogStore):
    """Claude specialization of ``_ShardedLogStore`` adding multi-root shard hashing and
    pre-index 64-shard (``claude_logs.sNN.json``) migration."""

    def __init__(self, legacy_path: Path | None, root: Path, extra_roots: tuple[Path, ...] = ()):
        super().__init__(
            legacy_path=legacy_path,
            parse_version=_CLAUDE_PARSE_VERSION,
            state_version=_CLAUDE_STATE_VERSION,
            valid_state=_valid_claude_state,
            merge_state=_merge_claude_state,
            fold_records=_claude_state,
        )
        self.root = root
        self.roots = (root, *extra_roots)

    def _hot_limit(self) -> int:
        return _CLAUDE_HOT_LIMIT

    @staticmethod
    def _read(path: Path) -> tuple[dict[str, Any], bool]:
        return _read_store_file(path, _CLAUDE_PARSE_VERSION, _CLAUDE_STATE_VERSION)

    @staticmethod
    def _dump(files: dict[str, Any]) -> str:
        return _dump_store_file(files, _CLAUDE_PARSE_VERSION, _CLAUDE_STATE_VERSION)

    def _read_file(self, path: Path) -> tuple[dict[str, Any], bool]:
        return self._read(path)

    def _dump_files(self, files: dict[str, Any]) -> str:
        return self._dump(files)

    def _shard_of(self, key: str) -> int:
        parts = Path(key).parts
        for root in self.roots:
            try:
                parts = Path(key).relative_to(root).parts
                break
            except ValueError:
                continue
        session = "/".join(parts[:2]).removesuffix(".jsonl")
        return zlib.crc32(session.encode("utf-8", "surrogateescape")) % _CLAUDE_SHARDS

    def _rebuild_index_from_shards(self) -> None:
        super()._rebuild_index_from_shards()
        for index in range(_CLAUDE_SHARDS):
            old_path = self._path(f"s{index:02d}")
            if not old_path.exists():
                continue
            self.migrated_hash_shards.append(old_path)
            self.index_dirty = True
            files, _bad = self._read_file(old_path)
            for key, entry in files.items():
                if not self._valid_entry(entry) or key in self.index:
                    continue
                bucket = _bucket_for_hi(entry["s"]["hi"])
                shard = self._load_bucket(bucket)
                shard[key] = entry
                self.migrated_buckets.add(bucket)
                self.index[key] = [bucket, entry["mtime"], entry["size"],
                                   entry["s"]["hi"], entry["s"].get("lo")]

    def from_legacy(self, key: str) -> dict[str, Any] | None:
        old = self.legacy.get(key)
        if not isinstance(old, dict):
            return None
        records, off, fp = old.get("records"), old.get("off"), old.get("fp")
        if (not isinstance(records, list) or not isinstance(off, int)
                or not isinstance(fp, int)):
            return None
        return {"mtime": old.get("mtime"), "size": old.get("size"), "off": off, "fp": fp,
                "s": _claude_state(records), "cold": None, "delta": None, "hot": True}


def _cached_sharded_states(
    paths: Iterable[Path],
    store: _ShardedLogStore,
    parser: Callable[..., list[dict[str, Any]] | None],
    fold_records: Callable[[list[dict[str, Any]]], dict[str, Any]],
    merge_state: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    empty_state: dict[str, Any],
    *,
    root_name: str,
    deadline: float | None = None,
    window_start: int | None = None,
    can_tail: Callable[[Path], bool] | None = None,
    stateful: bool = False,
    valid_ps: Callable[[Any], bool] | None = None,
    copy_ps: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    fold_file: Callable[[Path, int, int | None], dict[str, Any] | None] | None = None,
) -> list[tuple[Path, int, dict[str, Any]]]:
    """``(path, off, state)`` for every in-window log file in ``paths``, using ``store``
    to skip unchanged out-of-window files via ``idx`` and tail-parse append-only JSONL
    files from ``off`` with fail-closed CRC32 + resume-state checks.

    A walk cut by ``deadline`` checkpoints and raises ``LogScanIncomplete``."""
    store.load()
    live_keys: set[str] = set()
    updated: dict[str, dict[str, Any]] = {}
    out: list[tuple[Path, int, dict[str, Any]]] = []
    changed = False
    complete = True
    stop_at = None if deadline is None else deadline - _CHECKPOINT_MARGIN_SECONDS
    for path in paths:
        if stop_at is not None and time.time() >= stop_at:
            complete = False
            break
        try:
            st = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        key = str(path)
        if key in live_keys:
            continue
        live_keys.add(key)
        meta = store.peek(key)
        if (meta is not None
                and meta[0] == st.st_mtime_ns
                and meta[1] == st.st_size
                and window_start is not None
                and (meta[2] is None or meta[2] < window_start)):
            continue
        prev = store.resolve(key)
        from_legacy = False
        if prev is None and store.legacy:
            prev = store.from_legacy(key)
            if prev is not None:
                from_legacy = True
                changed = True
        if (prev is not None and prev["mtime"] == st.st_mtime_ns
                and prev["size"] == st.st_size):
            entry = prev
            if from_legacy:
                updated[key] = entry
        elif can_tail is None or can_tail(path):
            # The window end is fixed before any read.
            # → tests/test_accounting.py::test_append_during_the_parse_is_neither_lost_nor_doubled
            end = _safe_resume_offset(path)
            if end is None:
                continue
            tail: list[dict[str, Any]] | None = None
            next_ps: dict[str, Any] | None = None
            if prev is not None:
                if stateful:
                    prev_ps = prev.get("ps")
                    if (isinstance(prev_ps, dict) and valid_ps is not None
                            and copy_ps is not None and valid_ps(prev_ps)):
                        next_ps = copy_ps(prev_ps)
                        tail = _tail_parse(path, prev, parser, st.st_size, end, next_ps)
                else:
                    tail = _tail_parse(path, prev, parser, st.st_size, end)
            if tail is not None and prev is not None:
                tail_state = fold_records(tail)
                entry = {**prev, "s": merge_state(prev["s"], tail_state)}
                if not prev["hot"]:
                    entry["delta"] = merge_state(prev["delta"] or empty_state, tail_state)
                if stateful and next_ps is not None:
                    entry["ps"] = next_ps
            else:
                if stateful:
                    fresh_ps: dict[str, Any] = {}
                    records = parser(path, 0, end, fresh_ps)
                    if records is None:
                        continue
                    entry = {"s": fold_records(records), "cold": None, "delta": None,
                             "hot": True, "ps": fresh_ps}
                elif fold_file is not None:
                    folded = fold_file(path, 0, end)
                    if folded is None:
                        continue
                    entry = {"s": folded, "cold": None, "delta": None, "hot": True}
                else:
                    records = parser(path, 0, end)
                    if records is None:
                        continue
                    entry = {"s": fold_records(records), "cold": None, "delta": None, "hot": True}
            entry.update(mtime=st.st_mtime_ns, size=st.st_size, off=end,
                         fp=_offset_fingerprint(path, end))
            updated[key] = entry
            changed = True
        else:
            records = parser(path)
            if records is None:
                continue
            entry = {"s": fold_records(records), "cold": None, "delta": None, "hot": True,
                     "mtime": st.st_mtime_ns, "size": st.st_size, "off": 0, "fp": None}
            updated[key] = entry
            changed = True
        out.append((path, entry["off"], entry["s"]))
    store.save(live_keys, updated, complete, changed)
    if not complete:
        raise LogScanIncomplete(f"log scan of {root_name} ran out of time; progress saved")
    return out


def _cached_claude_states(root: Path, legacy_path: Path | None,
                          deadline: float | None = None,
                          extra_roots: tuple[Path, ...] = (),
                          window_start: int | None = None) -> list[tuple[Path, int, dict[str, Any]]]:
    """``(path, off, state)`` for every in-window Claude transcript under ``root`` and
    ``extra_roots``, in walk order (a file's key is its absolute path, so roots share one
    store without colliding),
    where ``state`` is _claude_state of the parse of bytes ``[0, off)``. Files whose mtime
    and size match their stored entry are not read; unchanged files whose ``hi`` precedes
    ``window_start`` are skipped without opening their monthly shard. A file that grew is
    extended from ``off`` (tail-incremental) and anything else is parsed whole."""
    store = _ClaudeLogStore(legacy_path, root, extra_roots)
    paths = (p for r in (root, *extra_roots) if r.is_dir() for p in r.rglob("*.jsonl"))
    direct_fold = (
        _parse_claude_file_to_state
        if (_parse_claude_file is _DEFAULT_PARSE_CLAUDE_FILE
            and _claude_state is _DEFAULT_CLAUDE_STATE)
        else None
    )
    return _cached_sharded_states(
        paths, store, _parse_claude_file, _claude_state, _merge_claude_state,
        _EMPTY_CLAUDE_STATE, root_name=root.name or str(root),
        deadline=deadline, window_start=window_start,
        fold_file=direct_fold,
    )


# Directories under the Claude desktop app's local-agent-mode-sessions tree that hold
# plugins, mounts or bulk files and never a transcript root.
_COWORK_SKIP_DIRS = frozenset({"skills-plugin", "cowork_plugins", "node_modules", "rpm",
                               "backups", "sessions", "mnt", "outputs", "uploads"})
_COWORK_MAX_DEPTH = 8


def _claude_extra_roots(primary: Path, deadline: float | None = None) -> tuple[Path, ...]:
    """Claude transcript roots besides ``primary`` (``~/.claude/projects``) that exist:
    ``$CLAUDE_CONFIG_DIR/projects``, ``<config>/claude/projects`` and every
    ``.claude/projects`` the Claude desktop app keeps under ``<config>/Claude/
    local-agent-mode-sessions`` (Cowork and agent sessions, at varying depth), where
    ``<config>`` is ``$XDG_CONFIG_HOME`` or ``~/.config``. A ``.jsonl`` elsewhere in that
    tree (an audit log) is not a transcript. Missing directories are normal.

    The walk stops descending where it finds a root and skips bulk directories, because it
    runs on every refresh inside the cost-scan deadline; one that runs out of time raises
    LogScanIncomplete, since a partial root list would make the store drop the transcripts
    of the roots it did not reach."""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    candidates: list[Path] = []
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    if override:
        candidates.append(Path(override) / "projects")
    candidates.append(config / "claude" / "projects")
    base = config / "Claude" / "local-agent-mode-sessions"
    stop_at = None if deadline is None else deadline - _CHECKPOINT_MARGIN_SECONDS
    if base.is_dir():
        for dirpath, dirnames, _files in os.walk(base):
            if stop_at is not None and time.time() >= stop_at:
                raise LogScanIncomplete("transcript root discovery ran out of time")
            here = Path(dirpath)
            if ".claude" in dirnames and (here / ".claude" / "projects").is_dir():
                candidates.append(here / ".claude" / "projects")
                dirnames[:] = []
                continue
            depth = len(here.relative_to(base).parts)
            dirnames[:] = [] if depth >= _COWORK_MAX_DEPTH else sorted(
                d for d in dirnames if d not in _COWORK_SKIP_DIRS
                and (not d.startswith(".") or d == ".claude"))
    seen = {primary.resolve()}
    roots: list[Path] = []
    for candidate in candidates:
        if not candidate.is_dir():
            continue
        real = candidate.resolve()
        if real in seen:
            continue
        seen.add(real)
        roots.append(candidate)
    return tuple(roots)


def _resolve_cache_path(explicit_dir, provided_root, name: str) -> Path | None:
    if explicit_dir is _UNSET:
        return None if provided_root is not None else _PARSE_CACHE_DIR / name
    if explicit_dir is None:
        return None
    return Path(explicit_dir) / name


def _visible_output_chars(content: Any) -> int:
    """Characters of model output a transcript line shows: text blocks plus the compact
    JSON of each tool_use input. Thinking is excluded (current models log it empty), so
    this undercounts what the model generated — callers use it only as a lower bound."""
    if isinstance(content, str):
        return len(content)
    if not isinstance(content, list):
        return 0
    total = 0
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            if isinstance(text, str):
                total += len(text)
        elif kind == "tool_use":
            try:
                total += len(json.dumps(block.get("input"), ensure_ascii=False,
                                        separators=(",", ":")))
            except (TypeError, ValueError):
                pass
    return total


def _advisor_usages(usage: Any) -> list[list[Any]]:
    """``[model, usage]`` for each advisor sub-inference of one message, in order.

    The Messages API lists every sub-inference of a request in ``usage.iterations``. The
    top-level usage is the sum of the ``message`` entries (the model that answered) and
    leaves the ``advisor_message`` entries out, because each is billed at its own
    ``model``'s rates. Only those are returned: a ``message`` entry would count the
    top-level usage twice."""
    iterations = usage.get("iterations") if isinstance(usage, dict) else None
    if not isinstance(iterations, list):
        return []
    out: list[list[Any]] = []
    for entry in iterations:
        if not isinstance(entry, dict) or entry.get("type") != "advisor_message":
            continue
        slim = slim_claude_usage_if_nonzero(entry)
        if slim is None:
            continue
        model = entry.get("model")
        out.append([model if isinstance(model, str) and model else None, slim])
    return out


def _advisor_parts(usage: Any, model: Any) -> list[tuple[Any, Any]]:
    """``(usage, model)`` per advisor sub-inference carried in one kept request's usage;
    one that names no model bills at the request's own."""
    advisor = usage.get("advisor") if isinstance(usage, dict) else None
    if not isinstance(advisor, list):
        return []
    return [(entry[1], entry[0] or model) for entry in advisor
            if isinstance(entry, (list, tuple)) and len(entry) == 2 and isinstance(entry[1], dict)]


_CLAUDE_SKIP = object()
_CLAUDE_FALLBACK = object()
_CLAUDE_READ_BUFFER = 256 * 1024
_CLAUDE_KEY_BOUNDARY = frozenset((44, 32, 9, 10, 13, 123))  # , \s {

# Linear-time byte regexes (no nested quantifiers) for framing guards and field extraction.
# Pure character classes use CPython's fast charset bitmap scan; any backslash falls back to
# full json.loads (covering \u escapes and escaped quotes in one pass).
_CLAUDE_BRACES_BS_RE = re.compile(rb"[{}\\]")
_CLAUDE_BRACES_BRACKET_BS_RE = re.compile(rb"[{}\]\\]")

# Single-pass framing-guard + field-capture regexes for standard compact Claude JSONL slices.
_CLAUDE_TH_FAST_RE = re.compile(rb'(?:[^{}\\]*,)?"type":"assistant",[^{}\\]*')
_CLAUDE_MH_FAST_RE = re.compile(rb'"model":"([^"\\\x00-\x1f]*)","id":"([^"\\\x00-\x1f]*)"[^{}\\]*')
_CLAUDE_TT_FAST_RE = re.compile(rb'[^{}\]\\]*,"timestamp":"([^"\\\x00-\x1f]*)"[^{}\]\\]*')

_CLAUDE_TYPE_ASSISTANT_RE = re.compile(rb'"type": ?"assistant"')
_CLAUDE_MODEL_RE = re.compile(rb'"model": ?"([^"\\\x00-\x1f]*)"')
_CLAUDE_ID_RE = re.compile(rb'"id": ?"([^"\\\x00-\x1f]*)"')
_CLAUDE_TIMESTAMP_RE = re.compile(rb'"timestamp": ?"([^"\\\x00-\x1f]*)"')

# Single-pass canonical Anthropic compact usage layout: bounds u_end and extracts all token
# counts + cache_creation + speed in one C call (zero nested quantifiers, linear time).
_CLAUDE_USAGE_CANONICAL_RE = re.compile(
    rb'\{"input_tokens":([0-9]+)'
    rb'(?:,"cache_creation_input_tokens":([0-9]+))?'
    rb'(?:,"cache_read_input_tokens":([0-9]+))?'
    rb'(?:,"cache_creation":\{'
    rb'(?:"ephemeral_5m_input_tokens":([0-9]+)(?:,"ephemeral_1h_input_tokens":([0-9]+))?'
    rb'|"ephemeral_1h_input_tokens":([0-9]+)(?:,"ephemeral_5m_input_tokens":([0-9]+))?)'
    rb'\})?'
    rb'(?:,"output_tokens":([0-9]+))?'
    rb'(?:,"service_tier":"[a-z_]+")?'
    rb'(?:,"speed":"(fast|standard)")?'
    rb'\}'
)

# General compact-JSON bytes usage parser for non-canonical key orders or extra metadata fields.
# Rejects spaces/control chars/non-ASCII/escapes/arrays (such as "iterations":[...]) so those
# fall back to json.loads.
_CLAUDE_USAGE_BAD_CHAR_RE = re.compile(rb"[\x00-\x20\x7f-\xff\\\[\]]")
_CLAUDE_USAGE_KV_RE = re.compile(
    rb'[{,]"([^",:{}]+)":(0|[1-9][0-9]*|"[^",:{}]*"|true|false|null|\{[^{}]*\})'
)
_CLAUDE_USAGE_FLAT_KV_RE = re.compile(
    rb'[{,]"([^",:{}]+)":(0|[1-9][0-9]*|"[^",:{}]*"|true|false|null)'
)
_CLAUDE_USAGE_FALLBACK_KEYS: frozenset[bytes] = (
    frozenset(k.encode("ascii") for k in _pricing._NON_CLAUDE_USAGE_SCALAR_FIELDS)
    | {b"iterations"}
)


def _parse_claude_usage_bytes_general(
    line: bytes,
    u_start: int,
    u_end: int,
) -> dict[str, Any] | object | None:
    """General bytes-level parser for arbitrary-order compact Claude ``"usage":{...}`` slices.

    Returns a slim usage dict, ``_CLAUDE_SKIP`` when no scalar token field is >= 1, or
    ``None`` when any fallback trigger is encountered (``iterations``, non-Claude scalar
    aliases, floats, negatives, escapes, non-ASCII, duplicate keys, whitespace, or malformed
    syntax)."""
    raw = line[u_start:u_end]
    raw_len = len(raw)
    if raw_len == 2:
        return _CLAUDE_SKIP if raw == b"{}" else None
    if _CLAUDE_USAGE_BAD_CHAR_RE.search(raw) is not None:
        return None

    pairs = _CLAUDE_USAGE_KV_RE.findall(raw)
    n_pairs = len(pairs)
    if n_pairs == 0:
        return None
    total = 4 * n_pairs + 1
    for k, v in pairs:
        total += len(k) + len(v)
    if total != raw_len:
        return None

    d = dict(pairs)
    if len(d) != n_pairs or not _CLAUDE_USAGE_FALLBACK_KEYS.isdisjoint(d):
        return None

    slim: dict[str, Any] = {}
    v = d.get(b"input_tokens")
    if v is not None:
        if not v.isdigit():
            return None
        iv = int(v)
        if iv > 0:
            slim["input_tokens"] = iv
    v = d.get(b"output_tokens")
    if v is not None:
        if not v.isdigit():
            return None
        iv = int(v)
        if iv > 0:
            slim["output_tokens"] = iv
    v = d.get(b"cache_creation_input_tokens")
    if v is not None:
        if not v.isdigit():
            return None
        iv = int(v)
        if iv > 0:
            slim["cache_creation_input_tokens"] = iv
    v = d.get(b"cache_read_input_tokens")
    if v is not None:
        if not v.isdigit():
            return None
        iv = int(v)
        if iv > 0:
            slim["cache_read_input_tokens"] = iv

    cc_kept: dict[str, Any] | None = None
    cc_raw = d.get(b"cache_creation")
    if cc_raw is not None:
        if cc_raw[0] != 123:
            return None
        if len(cc_raw) > 2:
            cc_pairs = _CLAUDE_USAGE_FLAT_KV_RE.findall(cc_raw)
            cn = len(cc_pairs)
            if cn == 0:
                return None
            ctotal = 4 * cn + 1
            for ck, cv in cc_pairs:
                ctotal += len(ck) + len(cv)
            if ctotal != len(cc_raw):
                return None
            cd = dict(cc_pairs)
            if len(cd) != cn:
                return None
            kept: dict[str, Any] = {}
            e1 = cd.get(b"ephemeral_1h_input_tokens")
            if e1 is not None:
                if not e1.isdigit():
                    return None
                iv = int(e1)
                if iv > 0:
                    kept["ephemeral_1h_input_tokens"] = iv
            e5 = cd.get(b"ephemeral_5m_input_tokens")
            if e5 is not None:
                if not e5.isdigit():
                    return None
                iv = int(e5)
                if iv > 0:
                    kept["ephemeral_5m_input_tokens"] = iv
            if kept:
                cc_kept = kept

    # Validate any other nested objects (e.g. server_tool_use, output_tokens_details)
    # so malformed JSON inside ignored nested dicts still falls back to json.loads.
    if raw.count(b"{") > (2 if cc_raw is not None else 1):
        for k, v in pairs:
            if k != b"cache_creation" and v[0] == 123 and len(v) > 2:
                op = _CLAUDE_USAGE_FLAT_KV_RE.findall(v)
                on = len(op)
                if on == 0:
                    return None
                ot = 4 * on + 1
                for ok, ov in op:
                    ot += len(ok) + len(ov)
                if ot != len(v) or len(dict(op)) != on:
                    return None

    if not slim:
        return _CLAUDE_SKIP
    if cc_kept is not None:
        slim["cache_creation"] = cc_kept
    if d.get(b"speed") == b'"fast"':
        slim["speed"] = "fast"
    return slim


def _bound_claude_usage_end(line: bytes, u_start: int, end_idx: int) -> int:
    """Find the byte index immediately after the closing ``}`` of ``"usage":{...}``."""
    depth = 1
    pos = u_start + 1
    while depth:
        nxt_close = line.find(b"}", pos, end_idx)
        if nxt_close == -1:
            return -1
        nxt_open = line.find(b"{", pos, nxt_close)
        if nxt_open != -1:
            depth += 1
            pos = nxt_open + 1
        else:
            depth -= 1
            pos = nxt_close + 1
    return pos


def _extract_claude_plain_str(
    key_token: bytes,
    compact_prefix: bytes,
    spaced_prefix: bytes,
    null_compact: bytes,
    null_spaced: bytes,
    a: bytes,
    b: bytes,
) -> tuple[bool, str | None]:
    """Extract a plain unescaped JSON string (or ``null``) for ``key_token`` from two flat
    framing slices using ``bytes.find``. Returns ``(False, None)`` if the key is present
    with escapes, non-string values, or invalid UTF-8 so the caller falls back to full
    ``json.loads``."""
    for part in (a, b):
        if not part:
            continue
        i = part.find(compact_prefix)
        plen = len(compact_prefix)
        if i == -1:
            if key_token not in part:
                continue
            i = part.find(spaced_prefix)
            plen = len(spaced_prefix)
            if i == -1:
                ni = part.find(null_compact)
                nlen = len(null_compact)
                if ni == -1:
                    ni = part.find(null_spaced)
                    nlen = len(null_spaced)
                if ni != -1 and (ni == 0 or part[ni - 1] in _CLAUDE_KEY_BOUNDARY):
                    after = ni + nlen
                    if after == len(part) or part[after] in (44, 32, 9, 10, 13, 125):
                        return True, None
                return False, None
        if i > 0 and part[i - 1] not in _CLAUDE_KEY_BOUNDARY:
            return False, None
        j = part.find(b'"', i + plen)
        if j == -1:
            return False, None
        raw = part[i + plen : j]
        if b"\\" in raw:
            return False, None
        try:
            return True, raw.decode("utf-8")
        except UnicodeDecodeError:
            return False, None
    return True, None


def _extract_claude_main_bytes(
    line: bytes,
    u_pos: int,
    loads: Callable[[str], Any] = json.loads,
    *,
    _th_fast_match: Callable[..., re.Match[bytes] | None] = _CLAUDE_TH_FAST_RE.match,
    _mh_fast_match: Callable[..., re.Match[bytes] | None] = _CLAUDE_MH_FAST_RE.match,
    _tt_fast_match: Callable[..., re.Match[bytes] | None] = _CLAUDE_TT_FAST_RE.match,
    _canon_match: Callable[..., re.Match[bytes] | None] = _CLAUDE_USAGE_CANONICAL_RE.match,
    _braces_search: Callable[..., re.Match[bytes] | None] = _CLAUDE_BRACES_BS_RE.search,
    _braces_bracket_search: Callable[..., re.Match[bytes] | None] = _CLAUDE_BRACES_BRACKET_BS_RE.search,
) -> tuple[Any, Any, dict[str, Any], str] | object:
    """Fast bytes-level metadata extractor for main-session Claude assistant lines.

    Extracts ``(timestamp, model, slim_usage, request_key)`` directly from bytes without
    decoding or scanning ``message.content`` and without ``json.loads`` on standard compact
    usage payloads. Returns ``_CLAUDE_SKIP`` when the line is definitively not a kept
    assistant usage record, or ``_CLAUDE_FALLBACK`` whenever escapes, ambiguous nested
    ``"usage"`` keys, top-level ``usage``/``model`` layouts, or unexpected framing require
    full-line ``json.loads``."""
    if u_pos > 0 and line[u_pos - 1] == 92:
        return _CLAUDE_FALLBACK

    n = len(line)
    if n < 2:
        return _CLAUDE_FALLBACK
    if line[n - 1] == 10 and line[n - 2] == 125:
        end_idx = n - 1
    elif line[n - 1] == 125:
        end_idx = n
    else:
        end_idx = n
        while end_idx > 0 and line[end_idx - 1] in (10, 13, 32, 9):
            end_idx -= 1
        if end_idx < 2 or line[end_idx - 1] != 125:
            return _CLAUDE_FALLBACK

    start_idx = 0
    if line[0] != 123:
        while start_idx < end_idx and line[start_idx] in (32, 9):
            start_idx += 1
        if start_idx >= end_idx or line[start_idx] != 123:
            return _CLAUDE_FALLBACK

    # Locate "message":{ (compact or single-space) before u_pos.
    m_pos = line.find(b'"message":{', start_idx + 1, u_pos)
    if m_pos != -1:
        m_open = m_pos + 10
    else:
        m_pos = line.find(b'"message": {', start_idx + 1, u_pos)
        if m_pos == -1:
            return _CLAUDE_FALLBACK
        m_open = m_pos + 11

    # Locate "usage":{ (compact or single-space).
    u_colon = u_pos + 7
    if u_colon + 1 >= end_idx or line[u_colon] != 58:  # ':'
        return _CLAUDE_FALLBACK
    u_start = u_colon + 1
    if line[u_start] != 123:  # '{'
        if u_start + 1 < end_idx and line[u_start] == 32 and line[u_start + 1] == 123:
            u_start += 1
        else:
            return _CLAUDE_FALLBACK

    th_lo = start_idx + 1
    mh_lo = m_open + 1
    c_pos = line.find(b'"content":', mh_lo, u_pos)
    if c_pos != -1:
        mh_end = c_pos
        has_content = True
    else:
        mh_end = u_pos
        has_content = False

    if line.find(b'"usage"', th_lo, m_pos) != -1:
        return _CLAUDE_FALLBACK

    # Single-pass framing guard + "type":"assistant" check on top-level head.
    thm = _th_fast_match(line, th_lo, m_pos)
    if thm is not None and thm.end() == m_pos:
        type_ok = True
    else:
        if _braces_search(line, th_lo, m_pos) is not None:
            return _CLAUDE_FALLBACK
        type_ok = False

    # Single-pass framing guard + "model"/"id" capture on message head.
    mhm = _mh_fast_match(line, mh_lo, mh_end)
    if mhm is not None and mhm.end() == mh_end:
        try:
            msg_model: str | None = mhm.group(1).decode("utf-8")
            msg_id: str | None = mhm.group(2).decode("utf-8")
        except UnicodeDecodeError:
            return _CLAUDE_FALLBACK
        mh_parsed = True
    else:
        if _braces_search(line, mh_lo, mh_end) is not None:
            return _CLAUDE_FALLBACK
        msg_model = None
        msg_id = None
        mh_parsed = False

    # Parse "usage":{...} directly from bytes without json.loads.
    # Canonical single-pass regex simultaneously bounds u_end; non-canonical layouts bound
    # u_end and use the general bytes parser before falling back to json.loads.
    parsed_usage: dict[str, Any] | object | None = None
    cm = _canon_match(line, u_start, end_idx)
    if cm is not None:
        g1, g2, g3, g4, g5, g6, g7, g8, g9 = cm.groups()
        u_end = cm.end()
        slim_fast: dict[str, Any] = {}
        valid_canon = True
        if g1 != b"0":
            if g1[0] == 48:
                valid_canon = False
            else:
                slim_fast["input_tokens"] = int(g1)
        if g8 is not None and g8 != b"0":
            if g8[0] == 48:
                valid_canon = False
            else:
                slim_fast["output_tokens"] = int(g8)
        if g2 is not None and g2 != b"0":
            if g2[0] == 48:
                valid_canon = False
            else:
                slim_fast["cache_creation_input_tokens"] = int(g2)
        if g3 is not None and g3 != b"0":
            if g3[0] == 48:
                valid_canon = False
            else:
                slim_fast["cache_read_input_tokens"] = int(g3)
        e5 = g4 if g4 is not None else g7
        e1 = g5 if g5 is not None else g6
        if valid_canon and (
            (e1 is not None and e1 != b"0" and e1[0] == 48)
            or (e5 is not None and e5 != b"0" and e5[0] == 48)
        ):
            valid_canon = False
        if valid_canon:
            if not slim_fast:
                parsed_usage = _CLAUDE_SKIP
            else:
                if (e1 is not None and e1 != b"0") or (e5 is not None and e5 != b"0"):
                    cc: dict[str, Any] = {}
                    if e1 is not None and e1 != b"0":
                        cc["ephemeral_1h_input_tokens"] = int(e1)
                    if e5 is not None and e5 != b"0":
                        cc["ephemeral_5m_input_tokens"] = int(e5)
                    slim_fast["cache_creation"] = cc
                if g9 == b"fast":
                    slim_fast["speed"] = "fast"
                parsed_usage = slim_fast
    else:
        u_end = _bound_claude_usage_end(line, u_start, end_idx)
        if u_end == -1:
            return _CLAUDE_FALLBACK
        parsed_usage = _parse_claude_usage_bytes_general(line, u_start, u_end)

    if u_end >= end_idx - 1:
        return _CLAUDE_FALLBACK

    # Locate closing '}' of "message" (almost always immediately at u_end).
    tt_hi = end_idx - 1
    if line[u_end] == 125:
        m_close = u_end
    else:
        m_close = line.find(b"}", u_end, tt_hi)
        if m_close == -1:
            return _CLAUDE_FALLBACK

    tt_lo = m_close + 1

    # Reject trailing message fields containing braces, brackets, escapes, or "content".
    if u_end != m_close and (
        _braces_bracket_search(line, u_end, m_close) is not None
        or line.find(b'"content"', u_end, m_close) != -1
    ):
        return _CLAUDE_FALLBACK

    # Single-pass framing guard + "timestamp" capture on top-level tail.
    ttm = _tt_fast_match(line, tt_lo, tt_hi)
    if ttm is not None and ttm.end() == tt_hi:
        try:
            ts: str | None = ttm.group(1).decode("utf-8")
        except UnicodeDecodeError:
            return _CLAUDE_FALLBACK
        tt_parsed = True
    else:
        if _braces_bracket_search(line, tt_lo, tt_hi) is not None:
            return _CLAUDE_FALLBACK
        ts = None
        tt_parsed = False

    if parsed_usage is _CLAUDE_SKIP:
        return _CLAUDE_SKIP

    # Verify top-level "type" == "assistant" when not already matched in th_fast.
    if not type_ok:
        tm = _CLAUDE_TYPE_ASSISTANT_RE.search(line, th_lo, m_pos)
        if tm is None or (tm.start() != th_lo and line[tm.start() - 1] not in _CLAUDE_KEY_BOUNDARY):
            tm = _CLAUDE_TYPE_ASSISTANT_RE.search(line, tt_lo, tt_hi)
            if tm is None or (tm.start() != tt_lo and line[tm.start() - 1] not in _CLAUDE_KEY_BOUNDARY):
                ok, rec_type = _extract_claude_plain_str(
                    b'"type"', b'"type":"', b'"type": "', b'"type":null', b'"type": null',
                    line[th_lo:m_pos], line[tt_lo:tt_hi],
                )
                if not ok:
                    return _CLAUDE_FALLBACK
                if rec_type != "assistant":
                    return _CLAUDE_SKIP

    if not mh_parsed:
        mm = _CLAUDE_MODEL_RE.search(line, mh_lo, mh_end)
        if mm is not None and (mm.start() == mh_lo or line[mm.start() - 1] in _CLAUDE_KEY_BOUNDARY):
            try:
                msg_model = mm.group(1).decode("utf-8")
            except UnicodeDecodeError:
                return _CLAUDE_FALLBACK
        else:
            ok, msg_model = _extract_claude_plain_str(
                b'"model"', b'"model":"', b'"model": "', b'"model":null', b'"model": null',
                line[mh_lo:mh_end], line[u_end:m_close] if u_end != m_close else b"",
            )
            if not ok:
                return _CLAUDE_FALLBACK

        im = _CLAUDE_ID_RE.search(line, mh_lo, mh_end)
        if im is not None and (im.start() == mh_lo or line[im.start() - 1] in _CLAUDE_KEY_BOUNDARY):
            try:
                msg_id = im.group(1).decode("utf-8")
            except UnicodeDecodeError:
                return _CLAUDE_FALLBACK
        else:
            ok, msg_id = _extract_claude_plain_str(
                b'"id"', b'"id":"', b'"id": "', b'"id":null', b'"id": null',
                line[mh_lo:mh_end], line[u_end:m_close] if u_end != m_close else b"",
            )
            if not ok:
                return _CLAUDE_FALLBACK

    if has_content and (msg_id is None or msg_model is None):
        return _CLAUDE_FALLBACK

    if msg_model:
        model: Any = msg_model
    else:
        ok, top_model = _extract_claude_plain_str(
            b'"model"', b'"model":"', b'"model": "', b'"model":null', b'"model": null',
            line[th_lo:m_pos], line[tt_lo:tt_hi],
        )
        if not ok:
            return _CLAUDE_FALLBACK
        model = top_model

    if not tt_parsed:
        tsm = _CLAUDE_TIMESTAMP_RE.search(line, tt_lo, tt_hi)
        if tsm is not None and (tsm.start() == tt_lo or line[tsm.start() - 1] in _CLAUDE_KEY_BOUNDARY):
            try:
                ts = tsm.group(1).decode("utf-8")
            except UnicodeDecodeError:
                return _CLAUDE_FALLBACK
        else:
            ok, ts = _extract_claude_plain_str(
                b'"timestamp"', b'"timestamp":"', b'"timestamp": "',
                b'"timestamp":null', b'"timestamp": null',
                line[tt_lo:tt_hi], line[th_lo:m_pos],
            )
            if not ok:
                return _CLAUDE_FALLBACK

    if msg_id:
        req_key = msg_id
    else:
        top_tail = line[tt_lo:tt_hi]
        top_head = line[th_lo:m_pos]
        ok, request_id = _extract_claude_plain_str(
            b'"requestId"', b'"requestId":"', b'"requestId": "',
            b'"requestId":null', b'"requestId": null',
            top_tail, top_head,
        )
        if not ok:
            return _CLAUDE_FALLBACK
        if request_id:
            req_key = request_id
        else:
            ok, line_uuid = _extract_claude_plain_str(
                b'"uuid"', b'"uuid":"', b'"uuid": "',
                b'"uuid":null', b'"uuid": null',
                top_tail, top_head,
            )
            if not ok:
                return _CLAUDE_FALLBACK
            req_key = line_uuid or ""

    if isinstance(parsed_usage, dict):
        return (ts, model, parsed_usage, req_key)

    if line.find(b"\\u", u_start, u_end) != -1:
        return _CLAUDE_FALLBACK
    try:
        usage = loads(line[u_start:u_end].decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _CLAUDE_FALLBACK
    if type(usage) is not dict:
        return _CLAUDE_FALLBACK

    slim = slim_claude_usage_if_nonzero(usage)
    if slim is None:
        return _CLAUDE_SKIP
    if "iterations" in usage:
        advisor = _advisor_usages(usage)
        if advisor:
            slim["advisor"] = advisor
    return (ts, model, slim, req_key)


def _parse_claude_line_full(
    line: bytes,
    subagent: bool,
) -> tuple[Any, Any, dict[str, Any], str, int, int, str] | None:
    """Full-line UTF-8 decode + ``json.loads`` fallback for Claude transcript lines."""
    try:
        record = json.loads(line.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get("type") != "assistant":
        return None
    message = as_dict(record.get("message"))
    usage = message.get("usage") or record.get("usage")
    slim = slim_claude_usage_if_nonzero(usage)
    if slim is None:
        return None
    advisor = _advisor_usages(usage)
    if advisor:
        slim["advisor"] = advisor
    ts = record.get("timestamp")
    model = message.get("model") or record.get("model")
    req_key = str(message.get("id") or record.get("requestId") or record.get("uuid") or "")
    if subagent:
        if (message.get("stop_reason") is not None
                or (isinstance(usage, dict) and "output_tokens_details" in usage)):
            return (ts, model, slim, req_key, 1, 0, "")
        visible = _visible_output_chars(message.get("content"))
        if visible > 0:
            return (ts, model, slim, req_key, 0, visible, str(record.get("uuid") or ""))
    return (ts, model, slim, req_key, 0, 0, "")


def _iter_claude_entries(
    handle: BinaryIO,
    subagent: bool,
    start: int,
    end: int | None,
) -> Iterator[tuple[Any, Any, dict[str, Any], str, int, int, str]]:
    """Yield parsed 7-tuples from bytes ``[start, end)`` of an open Claude JSONL handle."""
    loads = json.loads
    extract = _extract_claude_main_bytes
    skip = _CLAUDE_SKIP
    if start > 0:
        handle.seek(start)
    remaining = None if end is None else end - start
    for line in handle:
        if remaining is not None:
            remaining -= len(line)
            if remaining < 0:
                break
        u_pos = line.rfind(b'"usage"') if b'"assistant"' in line else -1
        if u_pos == -1:
            if b"\\u00" not in line or (b"\\u006" not in line and b"\\u007" not in line):
                continue
            if line.startswith(b"\xef\xbb\xbf"):
                line = line[3:]
        else:
            if line.startswith(b"\xef\xbb\xbf"):
                line = line[3:]
                u_pos -= 3
            if not subagent:
                extracted = extract(line, u_pos, loads)
                if extracted is skip:
                    continue
                if isinstance(extracted, tuple):
                    ts, model, slim, req_key = extracted
                    yield (ts, model, slim, req_key, 0, 0, "")
                    continue
        parsed = _parse_claude_line_full(line, subagent)
        if parsed is not None:
            yield parsed


def _parse_claude_file(path: Path, start: int = 0,
                       end: int | None = None) -> list[dict[str, Any]] | None:
    """Parse a Claude session JSONL — the BYTE range ``[start, end)`` of it when given
    (both must sit on line boundaries; ``end=None`` reads to EOF).

    Safe to resume because this parser is stateless across lines — each record is decided
    entirely by its own line. ``_parse_codex_file`` (carries ``current_model``) and
    ``_parse_grok_file`` (carry ``model_by_sid``/``last_global_model``) are NOT, which is
    why only this one is parsed incrementally (``_cached_claude_states``).

    Opened in binary so ``start`` is a real byte offset: text-mode ``seek()`` only accepts
    opaque cookies from ``tell()``. Candidate lines are decoded as UTF-8 (stripping any
    leading BOM) before ``json.loads``; a mangled line raises UnicodeDecodeError, which is
    skipped alongside JSONDecodeError.

    The dedup key ``r`` is the API message id, falling back to ``requestId`` and then the
    line uuid. Every line of one message (one per content block, each carrying the full
    usage) shares that id, and so does a copy of the message in another transcript. Some
    transcripts carry no ``requestId`` on any line (they have no ``version`` field either,
    and some repeat another session's messages).

    Subagent transcripts (any file under a ``subagents/`` directory) carry two extra
    per-line fields for the summarizer's output estimate: ``f`` marks a line that holds
    final usage (a non-null ``stop_reason`` or ``usage.output_tokens_details``), and a
    non-final line records its visible output size ``v`` keyed by its line uuid ``i``.
    Several Claude Code versions log only the start-of-message usage for many subagent
    turns, so no line of such a request ever
    holds the real ``output_tokens`` and the max-output fold has nothing to recover.
    Main-session lines never carry these fields. The flag derives from the path, which is
    the parse cache's key, so the cache stays a pure function of each entry's file.

    A message that consulted an advisor model carries those sub-inferences inside its
    usage as ``u["advisor"]`` (``_advisor_usages``). They sit in the usage, not beside
    it, so they are deduplicated with the message: every line of a message, and every
    copy of it in another transcript, repeats the same list.
    """
    try:
        handle = path.open("rb", buffering=_CLAUDE_READ_BUFFER)
    except OSError:
        return None
    subagent = "subagents" in path.parts
    out: list[dict[str, Any]] = []
    with handle:
        for ts, model, slim, req_key, final, visible, line_uuid in _iter_claude_entries(
            handle, subagent, start, end
        ):
            rec: dict[str, Any] = {"t": ts, "m": model, "u": slim, "r": req_key}
            if final:
                rec["f"] = 1
            elif visible > 0:
                rec["v"] = visible
                rec["i"] = line_uuid
            out.append(rec)
    return out


def _parse_claude_file_to_state(
    path: Path,
    start: int = 0,
    end: int | None = None,
    *,
    window_start: int | None = None,
) -> dict[str, Any] | None:
    """Parse bytes ``[start, end)`` of a Claude transcript directly into a folded
    ``_claude_state`` dict without allocating intermediate per-line record dicts."""
    try:
        handle = path.open("rb", buffering=_CLAUDE_READ_BUFFER)
    except OSError:
        return None
    subagent = "subagents" in path.parts
    groups: dict[str, list[Any]] = {}
    keyless: list[list[Any]] = []
    lo: int | None = None
    hi: int | None = None
    epoch = _epoch_seconds
    out_tokens = _out_tokens
    with handle:
        for ts, model, slim, req_key, final, visible, line_uuid in _iter_claude_entries(
            handle, subagent, start, end
        ):
            t = epoch(ts)
            if t is None:
                continue
            if window_start is not None and t < window_start:
                continue
            if lo is None or t < lo:
                lo = t
            if hi is None or t > hi:
                hi = t
            if not req_key:
                keyless.append([t, model, slim])
                continue
            group = groups.get(req_key)
            if group is None:
                group = groups[req_key] = [t, model, slim, t, t, 0, None]
            else:
                if out_tokens(slim) > out_tokens(group[2]):
                    group[0], group[1], group[2] = t, model, slim
                if t < group[3]:
                    group[3] = t
                if t > group[4]:
                    group[4] = t
            if final:
                group[5], group[6] = 1, None
            elif not group[5] and visible:
                if group[6] is None:
                    group[6] = {}
                group[6][line_uuid] = visible
    return {"g": groups, "k": keyless, "lo": lo, "hi": hi}


_DEFAULT_PARSE_CLAUDE_FILE = _parse_claude_file
_DEFAULT_CLAUDE_STATE = _claude_state


def _usage_delta(total: dict[str, Any], prev: dict[str, Any] | None) -> dict[str, Any]:
    """Per-field increase of a cumulative usage dict over the previous one (numeric fields)."""
    if not prev:
        return dict(total)
    out: dict[str, Any] = {}
    for key, value in total.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            before = prev.get(key)
            out[key] = max(0, value - before) if isinstance(before, (int, float)) else value
    return out


def _parse_codex_file(path: Path, start: int = 0, end: int | None = None,
                      state: dict[str, Any] | None = None) -> list[dict[str, Any]] | None:
    """Per-turn usage records from a Codex session JSONL over byte range ``[start, end)``.

    Each ``token_count`` event carries the turn's ``last_token_usage`` and the session's
    cumulative ``total_token_usage``. Codex re-emits the event without new usage (e.g. a
    rate-limit refresh) — same cumulative total, same ``last_token_usage`` — so an event
    whose total hasn't moved since the previous one is a REPEAT and is skipped (observed:
    100 of 13,809 real events). An event with only the cumulative total contributes its
    increase over the previous total, never the whole running sum.

    When ``state`` is supplied, resumes ``current_model`` and ``prev_total`` from it and
    updates ``state`` in place with the end-of-range values for stateful tail parsing."""
    try:
        handle = path.open("rb")
    except OSError:
        return None
    out: list[dict[str, Any]] = []
    with handle:
        if start > 0:
            handle.seek(start)
        remaining = None if end is None else end - start
        current_model: str | None = state.get("m") if state is not None else None
        prev_total: dict[str, Any] | None = state.get("pt") if state is not None else None
        session_cwd: str | None = state.get("p") if state is not None else None
        session_id: str | None = state.get("s") if state is not None else None
        for line in handle:
            if remaining is not None:
                remaining -= len(line)
                if remaining < 0:
                    break
            has_smeta = b'"session_meta"' in line
            has_model = b'"model"' in line
            has_usage = b"last_token_usage" in line or b"total_token_usage" in line
            if not has_smeta and not has_model and not has_usage:
                continue
            # errors="replace": one stray non-UTF-8 byte in a log must cost its line, not the file.
            try:
                record = json.loads(line.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            if has_smeta and record.get("type") == "session_meta":
                spayload = as_dict(record.get("payload"), record)
                cwd = spayload.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    session_cwd = cwd.strip()
                sid = spayload.get("id")
                if isinstance(sid, str) and sid.strip():
                    session_id = sid.strip()
            if has_model:
                payload_m = as_dict(record.get("payload"), record)
                m = payload_m.get("model") if isinstance(payload_m, dict) else None
                if isinstance(m, str) and m:
                    current_model = m
            if not has_usage:
                continue
            payload = as_dict(record.get("payload"))
            info = as_dict(payload.get("info"))
            last = info.get("last_token_usage")
            total = info.get("total_token_usage")
            total = total if isinstance(total, dict) and total else None
            if total is not None and prev_total is not None and total == prev_total:
                continue
            if isinstance(last, dict) and last:
                usage: Any = last
            elif total is not None:
                usage = _usage_delta(total, prev_total)
            else:
                usage = {}
            if total is not None:
                prev_total = total
            if usage_token_total(usage) <= 0:
                continue
            rec: dict[str, Any] = {
                "t": record.get("timestamp"),
                "m": current_model,
                "u": slim_usage(usage),
                "s": session_id or path.stem,
            }
            if session_cwd:
                rec["p"] = session_cwd
            out.append(rec)
    if state is not None:
        state["m"] = current_model
        state["pt"] = prev_total
        if session_cwd is not None:
            state["p"] = session_cwd
        else:
            state.pop("p", None)
        if session_id is not None:
            state["s"] = session_id
        else:
            state.pop("s", None)
    return out


_GROK_COMPOSER_VER_RE = re.compile(r"composer-?(\d+(?:\.\d+)*)")
_GROK_COMPOSER_SPACE_VER_RE = re.compile(r"composer\s+(\d+(?:\.\d+)*)")
_GROK_VER_PREFIX_RE = re.compile(r"grok-?(\d+(?:\.\d+)*)")
_GROK_CLI_SIMPLE_MODEL_RE = re.compile(r"grok-\d+(?:\.\d+)*")
_GROK_VER_SEARCH_RE = re.compile(r"(?:grok[-\s]?)(\d+(?:\.\d+)*)")


@lru_cache(maxsize=1024)
def _display_grok_model(model: str | None) -> str:
    if not model or not str(model).strip():
        return "Grok Build"
    m = model.strip() if type(model) is str else str(model).strip()
    if " " in m:
        return m
    low = m.lower().replace("_", "-")

    if "composer" in low:
        ver = _GROK_COMPOSER_VER_RE.search(low)
        return f"Composer {ver.group(1)}" if ver else "Composer"

    if "build" in low:
        return "Grok Build"

    ver = _GROK_VER_PREFIX_RE.match(low)
    if ver:
        return f"Grok {ver.group(1)}"

    if low.startswith("grok-"):
        return "Grok " + m[5:].replace("-", " ").strip().title()
    return m


@lru_cache(maxsize=1024)
def _grok_cli_pricing_model(model: str | None) -> str:
    key = _grok_pricing_model(model)
    if _GROK_CLI_SIMPLE_MODEL_RE.fullmatch(key):
        return "grok-build-0.1"
    return key


@lru_cache(maxsize=1024)
def _grok_pricing_model(model: str | None) -> str:
    if not model or not str(model).strip():
        return DEFAULT_MODEL_FOR_PROVIDER["grok"]
    raw = model.strip() if type(model) is str else str(model).strip()
    low = raw.lower().replace("_", "-")

    if "composer" in low:
        ver = _GROK_COMPOSER_VER_RE.search(low) or _GROK_COMPOSER_SPACE_VER_RE.search(low)
        if ver:
            return f"grok-composer-{ver.group(1)}-fast"
        return "grok-composer-2.5-fast"
    if "build" in low:
        return "grok-build-0.1"
    ver = _GROK_VER_SEARCH_RE.search(low)
    if ver:
        return f"grok-{ver.group(1)}"
    if low.startswith("grok-"):
        return raw
    return raw


def _parse_grok_file(path: Path, start: int = 0, end: int | None = None,
                     state: dict[str, Any] | None = None) -> list[dict[str, Any]] | None:
    try:
        handle = path.open("rb")
    except OSError:
        return None
    out: list[dict[str, Any]] = []
    model_by_sid: dict[str, str] = dict(state["ms"]) if state is not None and isinstance(state.get("ms"), dict) else {}
    last_global_model: str | None = state.get("lg") if state is not None else None

    def _remember(model: Any, sid_key: str) -> None:
        nonlocal last_global_model
        if not isinstance(model, str) or not model.strip():
            return
        name = model.strip()
        last_global_model = name
        if sid_key:
            model_by_sid[sid_key] = name

    with handle:
        if start > 0:
            handle.seek(start)
        remaining = None if end is None else end - start
        for line in handle:
            if remaining is not None:
                remaining -= len(line)
                if remaining < 0:
                    break
            if (
                b"shell.turn.inference_done" not in line
                and b"model changed" not in line
                and b"model switch" not in line
                and b"current_model_id" not in line
                and b"new_model" not in line
                and b"session_model_id" not in line
            ):
                continue
            try:
                record = json.loads(line.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            msg = record.get("msg")
            ctx = as_dict(record.get("ctx"))
            sid = record.get("sid")
            sid_key = str(sid) if isinstance(sid, str) and sid else ""

            if msg == "model changed":
                _remember(ctx.get("model"), sid_key)
                continue

            if msg == "backend_search: model switch":
                _remember(ctx.get("new_model") or ctx.get("model"), sid_key)
                continue

            if msg != "shell.turn.inference_done":
                for key in (
                    "current_model_id",
                    "session_model_id",
                    "global_model_id",
                    "new_model",
                    "model_id",
                    "canonical_model",
                    "effective_model",
                ):
                    if key in ctx:
                        _remember(ctx.get(key), sid_key)
                        break
                continue

            prompt = ctx.get("prompt_tokens")
            completion = ctx.get("completion_tokens")
            if not isinstance(prompt, (int, float)) and not isinstance(completion, (int, float)):
                continue
            prompt_i = int(prompt) if isinstance(prompt, (int, float)) and prompt > 0 else 0
            completion_i = int(completion) if isinstance(completion, (int, float)) and completion > 0 else 0
            cached = ctx.get("cached_prompt_tokens")
            cached_i = int(cached) if isinstance(cached, (int, float)) and cached > 0 else 0
            if cached_i > prompt_i:
                cached_i = prompt_i

            usage = {
                "input_tokens": prompt_i,
                "cached_input_tokens": cached_i,
                "output_tokens": completion_i,
            }
            if usage_token_total(usage) <= 0:
                continue

            model = model_by_sid.get(sid_key) or last_global_model
            loop = ctx.get("loop_index")
            dedup = f"{sid_key}:{loop}:{record.get('ts')}"
            out.append({
                "t": record.get("ts"),
                "m": model,
                "u": slim_usage(usage),
                "r": dedup,
            })
    if state is not None:
        state["ms"] = model_by_sid
        state["lg"] = last_global_model
    return out


def _claude_state_in_window(path: Path, off: int, state: dict[str, Any],
                            window_start: int) -> dict[str, Any]:
    """``state`` as if the file held only its records from ``window_start`` on. The
    summary keeps or skips a group lying wholly on one side of the start as a unit; one
    that straddles it (a message whose lines span that instant) needs its in-window
    records folded again, from a re-read of the file's ``[0, off)``. Rare: a message's
    lines are seconds apart."""
    if not any(row[3] < window_start <= row[4] for row in state["g"].values()):
        return state
    if (_parse_claude_file is _DEFAULT_PARSE_CLAUDE_FILE
            and _claude_state is _DEFAULT_CLAUDE_STATE):
        folded = _parse_claude_file_to_state(path, 0, off, window_start=window_start)
        return state if folded is None else folded
    records = _parse_claude_file(path, 0, off)
    if records is None:
        return state
    return _claude_state([r for r in records
                          if (t := _epoch_seconds(r["t"])) is not None and t >= window_start])


def _with_unpriced(summary: dict[str, Any] | None, models: Any) -> dict[str, Any] | None:
    """``summary`` with ``unpricedModels`` naming each of ``models`` that has no price of
    its own (one newer than both the live catalog and the embedded fallback, billed at a
    sibling's or the family default's rate), so build_snapshot can surface it as a
    diagnostic rather than mis-price it silently."""
    unpriced = sorted(m for m in models if not has_catalog_price(m))
    if summary is not None and unpriced:
        summary["unpricedModels"] = unpriced
    return summary


class _SummaryAccumulator:
    """Shared 30-day window setup, bucket/type-split accumulation, and summary assembly
    for the four local-log token summarizers."""

    def __init__(
        self,
        now: dt.datetime | None,
        *,
        quota_reset_at: dt.datetime | str | None = None,
        include_block_samples: bool = False,
    ) -> None:
        self.current = now.astimezone() if now is not None else dt.datetime.now(dt.UTC).astimezone()
        self.today = self.current.date()
        # "Last 30 days" = 30 local calendar dates including today. Counting dates rather than
        # subtracting a timedelta from now keeps it 30 across a DST change.
        # → tests/test_log_windows.py
        self.thirty_days_ago = dt.datetime.combine(self.today - dt.timedelta(days=29), dt.time.min).astimezone()
        self.current_month_start = self.current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        self.history_start = min(self.thirty_days_ago, self.current_month_start)
        self.first_day = self.thirty_days_ago.date()
        self.window_start = int(self.history_start.timestamp())
        self.month_window_start = int(self.thirty_days_ago.timestamp())
        self.now_ts = int(self.current.timestamp())
        self.recent_block_start = self.now_ts - ACTIVE_BLOCK_SECONDS - 3600
        self._quota_window = resolve_quota_block_window(quota_reset_at, self.current)
        self._include_block_samples = include_block_samples
        self._active_hours: set[int] = set()
        self._recent_block_minutes: dict[int, dict[str, Any]] = {}
        self._quota_block_tokens = 0
        self._quota_block_cost = 0.0
        self._quota_block_models: dict[str, dict[str, Any]] = {}

        self.today_tokens = 0
        self.month_tokens = 0
        self.today_cost = 0.0
        self.month_cost = 0.0
        self.split_today = empty_type_split()
        self.split_week = empty_type_split()
        self.split_month = empty_type_split()
        self.model_costs: dict[str, dict[str, Any]] = {}
        self.project_costs: dict[str, dict[str, Any]] = {}
        self.project_costs_7d: dict[str, dict[str, Any]] = {}
        self.project_costs_1d: dict[str, dict[str, Any]] = {}
        self.session_costs: dict[str, dict[str, Any]] = {}
        self.session_costs_7d: dict[str, dict[str, Any]] = {}
        self.session_costs_1d: dict[str, dict[str, Any]] = {}
        self.daily = empty_weekly_token_buckets(self.current)
        self.monthly_buckets = empty_monthly_token_buckets(self.current)
        self.hourly = empty_hourly_token_buckets(self.current)
        # Local day and hour per epoch MINUTE: every zone's offset is a whole number of
        # minutes, so all seconds of a minute share them.
        self._local_slots: dict[int, tuple[str, int, bool]] = {}

    def local_slot(self, t: int) -> tuple[str, int, bool]:
        minute = t // 60
        slot = self._local_slots.get(minute)
        if slot is None:
            local = dt.datetime.fromtimestamp(minute * 60)
            slot = self._local_slots[minute] = (
                local.date().isoformat(), local.hour, local.date() == self.today,
            )
        return slot

    @staticmethod
    def _add_project(
        target: dict[str, dict[str, Any]],
        project: str,
        project_path: str,
        tokens: int,
        cost: float,
    ) -> None:
        if not project:
            return
        key = project_path or project
        slot = target.get(key)
        if slot is None:
            target[key] = {"project": project, "path": project_path or project, "cost": 0.0 + cost, "tokens": tokens}
        else:
            slot["cost"] += cost
            slot["tokens"] += tokens

    @staticmethod
    def _add_session(
        target: dict[str, dict[str, Any]],
        session: str,
        project: str,
        project_path: str,
        tokens: int,
        cost: float,
    ) -> None:
        if not session:
            return
        slot = target.get(session)
        if slot is None:
            target[session] = {
                "session": session,
                "project": project,
                "path": project_path,
                "cost": 0.0 + cost,
                "tokens": tokens,
            }
        else:
            slot["cost"] += cost
            slot["tokens"] += tokens
            if not slot["project"] and project:
                slot["project"] = project
            if not slot["path"] and project_path:
                slot["path"] = project_path

    def add_hourly(self, hour: int, split: UsageSplit, model: str) -> None:
        bucket_add(self.hourly[hour], split.tokens, split.cost, model)

    def add_block_split(
        self,
        t: int,
        split: UsageSplit,
        model: str,
        *,
        in_quota_block: bool | None = None,
        record_hour: bool = True,
    ) -> None:
        tokens, cost = split.tokens, split.cost
        if tokens <= 0 and cost <= 0.0:
            return
        if record_hour:
            self._active_hours.add(t // 3600)
        if self._quota_window is not None:
            in_q = (
                in_quota_block
                if in_quota_block is not None
                else (self._quota_window[0] <= t < self._quota_window[1])
            )
            if in_q:
                self._quota_block_tokens += tokens
                self._quota_block_cost += cost
                key = model if type(model) is str else str(model)
                slot = self._quota_block_models.get(key)
                if slot is None:
                    self._quota_block_models[key] = {"cost": 0.0 + cost, "tokens": tokens}
                else:
                    slot["cost"] += cost
                    slot["tokens"] += tokens
        if t >= self.recent_block_start:
            minute = t // 60
            bucket = self._recent_block_minutes.get(minute)
            if bucket is None:
                bucket = {"ts": minute * 60, "tokens": 0, "cost": 0.0, "models": {}}
                self._recent_block_minutes[minute] = bucket
            bucket_add(bucket, tokens, cost, model)

    def add_split(
        self,
        split: UsageSplit,
        model: str,
        day_key: str,
        hour: int,
        *,
        in_30d: bool,
        is_today: bool,
        include_hourly: bool = True,
        project: str = "",
        project_path: str = "",
        session: str = "",
        timestamp: int | None = None,
    ) -> None:
        tokens, cost = split.tokens, split.cost
        if timestamp is not None:
            self.add_block_split(timestamp, split, model)
        if in_30d:
            self.month_tokens += tokens
            self.month_cost += cost
            type_split_add(self.split_month, split)
            slot = self.model_costs.setdefault(str(model), {"cost": 0.0, "tokens": 0})
            slot["cost"] += cost
            slot["tokens"] += tokens
            self._add_project(self.project_costs, project, project_path, tokens, cost)
            self._add_session(self.session_costs, session, project, project_path, tokens, cost)
        if day_key in self.daily:
            bucket_add(self.daily[day_key], tokens, cost, model)
            type_split_add(self.split_week, split)
            self._add_project(self.project_costs_7d, project, project_path, tokens, cost)
            self._add_session(self.session_costs_7d, session, project, project_path, tokens, cost)
        if day_key in self.monthly_buckets and self.monthly_buckets[day_key].get("inMonth"):
            bucket_add(self.monthly_buckets[day_key], tokens, cost, model)
        if is_today:
            self.today_tokens += tokens
            self.today_cost += cost
            type_split_add(self.split_today, split)
            self._add_project(self.project_costs_1d, project, project_path, tokens, cost)
            self._add_session(self.session_costs_1d, session, project, project_path, tokens, cost)
            if include_hourly:
                bucket_add(self.hourly[hour], tokens, cost, model)

    def add_archived_day(
        self,
        day: str,
        dday: dt.date,
        tokens: int,
        cost: float,
        day_split: dict[str, dict[str, Any]],
        models: dict[str, Any],
        default_model: str = "Grok Build",
    ) -> None:
        if dday >= self.first_day:
            self.month_tokens += tokens
            self.month_cost += cost
            type_split_merge(self.split_month, day_split)
            for mname, mrec in models.items():
                slot = self.model_costs.setdefault(str(mname), {"cost": 0.0, "tokens": 0})
                slot["cost"] += float(mrec.get("cost") or 0.0)
                slot["tokens"] += int(mrec.get("tokens") or 0)
        if day in self.daily:
            type_split_merge(self.split_week, day_split)
        if dday == self.today:
            self.today_tokens += tokens
            self.today_cost += cost
            type_split_merge(self.split_today, day_split)
        for bucket_map in (self.daily, self.monthly_buckets):
            if day not in bucket_map:
                continue
            if bucket_map is self.monthly_buckets and not bucket_map[day].get("inMonth"):
                continue
            for mname, mrec in (models or {default_model: {"cost": cost, "tokens": tokens}}).items():
                bucket_add(
                    bucket_map[day],
                    int(mrec.get("tokens") or 0),
                    float(mrec.get("cost") or 0.0),
                    str(mname),
                )

    def build(
        self,
        source: str,
        *,
        estimated_output_tokens: int = 0,
        unpriced_models: Any = None,
    ) -> dict[str, Any] | None:
        if self._quota_window is not None:
            active_block = build_active_block_summary(
                self._quota_window[0],
                self._quota_window[1],
                self.current,
                self._quota_block_tokens,
                self._quota_block_cost,
                self._quota_block_models,
                "quota",
            )
        else:
            active_block = active_block_from_samples(
                self._recent_block_minutes.values(),
                self._active_hours,
                self.current,
            )
        summary = token_summary(
            self.today_tokens,
            self.month_tokens,
            source,
            self.today_cost,
            self.month_cost,
            now=self.current,
            type_split={"today": self.split_today, "7d": self.split_week, "30d": self.split_month},
            daily=weekly_token_usage(self.daily),
            monthly=monthly_token_usage(self.monthly_buckets),
            hourly=hourly_token_usage(self.hourly),
            model_costs=self.model_costs,
            model_costs_7d=buckets_model_costs(self.daily),
            model_costs_1d=self.daily.get(self.today.isoformat(), {}).get("models"),
            project_costs=self.project_costs,
            project_costs_7d=self.project_costs_7d,
            project_costs_1d=self.project_costs_1d,
            session_costs=self.session_costs,
            session_costs_7d=self.session_costs_7d,
            session_costs_1d=self.session_costs_1d,
            estimated_output_tokens=estimated_output_tokens,
            active_block=active_block,
        )
        summary = _with_unpriced(summary, self.model_costs if unpriced_models is None else unpriced_models)
        if summary is not None and self._include_block_samples:
            summary["_activeBlockContext"] = {
                "samples": list(self._recent_block_minutes.values()),
                "hours": sorted(self._active_hours),
                "now": self.current.isoformat(timespec="seconds"),
                "hourGranularity": False,
            }
        return summary


def _fold_claude_states(
    states: Iterable[dict[str, Any] | tuple[dict[str, Any], str, str, str]],
    *,
    window_start: int | None = None,
    window_end_excl: int | None = None,
    estimate_since: int | None = None,
) -> tuple[list[list[Any]], int]:
    """Fold per-file Claude states across files, applying subagent visible_chars estimation.

    Each item in ``states`` may be either a plain state dict or a
    ``(state, project_name, project_path, session_id)`` tuple.
    Returns ``(records, estimated_output)`` where each record is
    ``[usage, model, epoch_second, output_tokens]`` (or with ``project_name, project_path, session_id``
    appended when attribution tuples are provided).
    """
    default_model = DEFAULT_MODEL_FOR_PROVIDER["claude"]
    # Each request kept as [usage, model, epoch second, output tokens[, project, project_path, session]].
    best: dict[str, list[Any]] = {}
    keyless: list[list[Any]] = []
    # Subagent output estimate (see _parse_claude_file): requests that have a final-usage
    # line, and the visible output of the others' non-final lines keyed by line uuid, so a
    # line seen twice is counted once — the same idempotence the max-output fold has.
    final_requests: set[str] = set()
    visible_chars: dict[str, dict[str, int]] = {}
    estimated_output = 0

    for item in states:
        if isinstance(item, tuple):
            state, project_name, project_path, session_id = item
            has_attr = True
        else:
            state = item
            project_name = project_path = session_id = ""
            has_attr = False
        state_hi = state.get("hi")
        state_lo = state.get("lo")
        if state_hi is None:
            continue
        if window_start is not None and state_hi < window_start:
            continue
        if window_end_excl is not None and state_lo is not None and state_lo >= window_end_excl:
            continue
        for request_key, (t, model, usage, g_lo, hi, final, visible) in state.get("g", {}).items():
            if window_start is not None and hi < window_start:
                continue
            if window_end_excl is not None and g_lo >= window_end_excl:
                continue
            if final:
                final_requests.add(request_key)
            if visible:
                visible_chars.setdefault(request_key, {}).update(visible)
            out = _out_tokens(usage)
            prev = best.get(request_key)
            if prev is None or out > prev[3]:
                if has_attr:
                    best[request_key] = [usage, model or default_model, t, out, project_name, project_path, session_id]
                else:
                    best[request_key] = [usage, model or default_model, t, out]
        for t, model, usage in state.get("k", []):
            if window_start is not None and t < window_start:
                continue
            if window_end_excl is not None and t >= window_end_excl:
                continue
            if has_attr:
                keyless.append([usage, model or default_model, t, _out_tokens(usage), project_name, project_path, session_id])
            else:
                keyless.append([usage, model or default_model, t, _out_tokens(usage)])

    # A subagent request with no final-usage line bills max(logged output, visible
    # characters // 4): a lower bound, since thinking tokens are not visible. Main-session
    # requests never reach here (they carry no "v"); a final request keeps its logged output.
    for request_key, chars in visible_chars.items():
        if request_key in final_requests or request_key not in best:
            continue
        entry = best[request_key]
        estimate = sum(chars.values()) // 4
        if estimate <= entry[3]:
            continue
        if estimate_since is not None and entry[2] >= estimate_since:
            estimated_output += estimate - entry[3]
        entry[0] = {**entry[0], "output_tokens": estimate}
        entry[3] = estimate

    return [*best.values(), *keyless], estimated_output


def _iter_claude_attributed_priced_parts(
    records: Iterable[list[Any]],
    *,
    start_iso: str | None = None,
    end_iso: str | None = None,
    tz: dt.tzinfo | None = None,
) -> Iterator[tuple[int, str, int, str, UsageSplit, str, str, str]]:
    """Yield ``(epoch_sec, day_key, hour, model, split, project, project_path, session)`` for folded Claude records."""
    # Local day and hour per epoch MINUTE: every zone's offset is a whole number of
    # minutes, so all seconds of a minute share them.
    local_slots: dict[int, tuple[str, int]] = {}
    for rec in records:
        if len(rec) >= 7:
            usage, model, t, _out, project_name, project_path, session_id = rec[:7]
        else:
            usage, model, t, _out = rec[:4]
            project_name = project_path = session_id = ""
        slot = local_slots.get(t // 60)
        if slot is None:
            local = dt.datetime.fromtimestamp(t // 60 * 60, tz=tz)
            slot = local_slots[t // 60] = (local.date().isoformat(), local.hour)
        day_key, hour = slot
        if start_iso is not None and day_key < start_iso:
            continue
        if end_iso is not None and day_key > end_iso:
            continue
        # The request itself, then each advisor sub-inference it carried: every part is
        # one inference, priced alone (its own prompt picks its own tier) under its own
        # model. → tests/test_claude_advisor.py
        parts = [(usage, model)]
        if type(usage) is dict and "advisor" in usage:
            parts += _advisor_parts(usage, model)
        for part_usage, part_model in parts:
            yield t, day_key, hour, part_model, usage_split(part_usage, part_model, day_key), project_name, project_path, session_id


class _LaneGroupAccumulator:
    """Shared lane-grouped pricing accumulator for local provider summaries.

    Resolves per-MTok model rates once per distinct ``(pricing_model, day_key)`` pair,
    classifies each record's prompt-length tier individually via ``_usage_counts``,
    and sums integer token lanes per bucket-and-rate group before pricing each group
    once with ``_split_from_lanes``."""

    __slots__ = (
        "_acc",
        "_skip_zero_tokens",
        "_today",
        "_month_window_start",
        "_recent_block_start",
        "_quota_window",
        "_active_hours_add",
        "_date_cache",
        "_local_slots",
        "_rate_cache",
        "_groups",
        "_fallbacks",
    )

    def __init__(self, acc: _SummaryAccumulator, *, skip_zero_tokens: bool = True) -> None:
        self._acc = acc
        self._skip_zero_tokens = skip_zero_tokens
        self._today = acc.today
        self._month_window_start = acc.month_window_start
        self._recent_block_start = acc.recent_block_start
        self._quota_window = acc._quota_window
        self._active_hours_add = acc._active_hours.add
        self._date_cache: dict[dt.date, tuple[str, bool]] = {}
        # Local day and hour per epoch MINUTE: every zone's offset is a whole number of
        # minutes, so all seconds of a minute share them.
        self._local_slots: dict[int, tuple[str, int, bool, int]] = {}
        self._rate_cache: dict[tuple[Any, str], _ResolvedRates] = {}
        self._groups: dict[
            tuple[str, bool, int, Any, Any, bool, bool, str, str, str, int, bool, bool],
            list[int],
        ] = {}
        self._fallbacks: list[
            tuple[UsageSplit, Any, Any, str, int, bool, bool, str, str, str, int, bool, bool]
        ] = []

    def add(
        self,
        usage: Any,
        pricing_model: Any,
        t: int,
        project_name: str = "",
        project_path: str = "",
        session_id: str = "",
        display_model: Any = None,
        in_billing_week: bool = False,
    ) -> None:
        if display_model is None:
            display_model = pricing_model
        minute = t // 60
        slot = self._local_slots.get(minute)
        if slot is None:
            local = dt.datetime.fromtimestamp(minute * 60)
            local_date = local.date()
            dinfo = self._date_cache.get(local_date)
            if dinfo is None:
                dinfo = self._date_cache[local_date] = (
                    local_date.isoformat(),
                    local_date == self._today,
                )
            day_key, is_today = dinfo
            hour = local.hour
            hour_key = hour if is_today else -1
            slot = self._local_slots[minute] = (day_key, hour, is_today, hour_key)
        else:
            day_key, hour, is_today, hour_key = slot
        in_30d = t >= self._month_window_start
        block_minute = minute if t >= self._recent_block_start else -1
        qw = self._quota_window
        in_quota = qw is not None and qw[0] <= t < qw[1]

        if type(usage) is not dict and not isinstance(usage, dict):
            split = usage_split(usage, pricing_model, day_key)
            if self._skip_zero_tokens and split.tokens <= 0:
                return
            self._active_hours_add(t // 3600)
            self._fallbacks.append((
                split, pricing_model, display_model, day_key, hour,
                in_30d, is_today, project_name, project_path, session_id,
                block_minute, in_quota, in_billing_week,
            ))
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
                if self._skip_zero_tokens and split.tokens <= 0:
                    return
                self._active_hours_add(t // 3600)
                self._fallbacks.append((
                    split, pricing_model, display_model, day_key, hour,
                    in_30d, is_today, project_name, project_path, session_id,
                    block_minute, in_quota, in_billing_week,
                ))
                return
            record_tokens = n.explicit_total
        else:
            unsplit = 0
            record_tokens = typed_total

        if self._skip_zero_tokens and record_tokens <= 0:
            return
        self._active_hours_add(t // 3600)

        rate_key = (pricing_model, day_key)
        rates = self._rate_cache.get(rate_key)
        if rates is None:
            rates = self._rate_cache[rate_key] = _resolve_rates(pricing_model, day_key)
        threshold = rates.threshold
        is_long = bool(threshold and (n.input + n.tool + n.cache_create + n.cache_read_separate) > threshold)
        is_fast = n.fast and rates.is_claude

        group_key = (
            day_key,
            in_30d,
            hour_key,
            pricing_model,
            display_model,
            is_long,
            is_fast,
            project_name,
            project_path,
            session_id,
            block_minute,
            in_quota,
            in_billing_week,
        )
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

    def iter_priced(
        self,
    ) -> Iterator[
        tuple[UsageSplit, Any, Any, str, int, bool, bool, str, str, str, int, bool, bool]
    ]:
        rate_cache = self._rate_cache
        for (
            day_key,
            in_30d,
            hour_key,
            pricing_model,
            display_model,
            is_long,
            is_fast,
            project_name,
            project_path,
            session_id,
            block_minute,
            in_quota,
            in_billing_week,
        ), lanes in self._groups.items():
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
            is_today = hour_key >= 0
            yield (
                split,
                pricing_model,
                display_model,
                day_key,
                hour_key if is_today else 0,
                in_30d,
                is_today,
                project_name,
                project_path,
                session_id,
                block_minute,
                in_quota,
                in_billing_week,
            )
        yield from self._fallbacks

    def flush(self) -> None:
        acc = self._acc
        for (
            split,
            _pricing_model,
            display_model,
            day_key,
            hour,
            in_30d,
            is_today,
            project_name,
            project_path,
            session_id,
            block_minute,
            in_quota,
            _in_billing_week,
        ) in self.iter_priced():
            acc.add_split(
                split,
                display_model,
                day_key,
                hour,
                in_30d=in_30d,
                is_today=is_today,
                project=project_name,
                project_path=project_path,
                session=session_id,
            )
            if block_minute >= 0 or in_quota:
                acc.add_block_split(
                    block_minute * 60 + 59 if block_minute >= 0 else 0,
                    split,
                    display_model,
                    in_quota_block=in_quota,
                    record_hour=False,
                )


def _accumulate_claude_records(
    acc: _SummaryAccumulator,
    records: Any,
) -> None:
    """Price and accumulate deduplicated Claude records ``(usage, model, t, _out[, project, project_path, session])``.

    Resolves per-MTok model rates once per distinct ``(model, day_key)`` pair for this
    refresh, classifies each request's (and advisor sub-inference's) prompt tier
    individually, and sums integer token lanes per bucket-and-rate group before pricing
    and calling ``acc.add_split``."""
    lane_acc = _LaneGroupAccumulator(acc, skip_zero_tokens=False)
    add_lanes = lane_acc.add
    today = acc.today
    month_window_start = acc.month_window_start
    recent_block_start = acc.recent_block_start
    active_hours_add = acc._active_hours.add
    quota_window = acc._quota_window
    if quota_window is not None:
        quota_start, quota_end = quota_window
        has_quota = True
    else:
        quota_start = quota_end = 0
        has_quota = False
    local_slots = lane_acc._local_slots
    local_slots_get = local_slots.get
    date_cache = lane_acc._date_cache
    date_cache_get = date_cache.get
    rate_cache = lane_acc._rate_cache
    rate_cache_get = rate_cache.get
    groups = lane_acc._groups
    groups_get = groups.get
    fromtimestamp = dt.datetime.fromtimestamp
    claude_lanes = _claude_usage_lanes
    resolve_rates = _resolve_rates

    for rec in records:
        usage = rec[0]
        model = rec[1]
        t = rec[2]
        if len(rec) >= 7:
            project_name = rec[4]
            project_path = rec[5]
            session_id = rec[6]
        else:
            project_name = project_path = session_id = ""
        # The request itself, then each advisor sub-inference it carried: every part is
        # one inference, priced alone (its own prompt picks its own tier) under its own
        # model. → tests/test_claude_advisor.py
        parsed = claude_lanes(usage)
        if parsed is not None:
            minute = t // 60
            slot = local_slots_get(minute)
            if slot is None:
                local = fromtimestamp(minute * 60)
                local_date = local.date()
                dinfo = date_cache_get(local_date)
                if dinfo is None:
                    dinfo = date_cache[local_date] = (
                        local_date.isoformat(),
                        local_date == today,
                    )
                day_key, is_today = dinfo
                hour = local.hour
                hour_key = hour if is_today else -1
                slot = local_slots[minute] = (day_key, hour, is_today, hour_key)
            else:
                day_key, hour, is_today, hour_key = slot
            in_30d = t >= month_window_start
            active_hours_add(t // 3600)
            block_minute = minute if t >= recent_block_start else -1
            in_quota = has_quota and quota_start <= t < quota_end
            in_tok, out_tok, cc_1h, cc_5m, cr_tok, cc_tok, fast = parsed
            rate_key = (model, day_key)
            rates = rate_cache_get(rate_key)
            if rates is None:
                rates = rate_cache[rate_key] = resolve_rates(model, day_key)
            threshold = rates.threshold
            is_long = threshold != 0.0 and (in_tok + cc_1h + cc_5m + cr_tok) > threshold
            is_fast = fast and rates.is_claude
            group_key = (
                day_key,
                in_30d,
                hour_key,
                model,
                model,
                is_long,
                is_fast,
                project_name,
                project_path,
                session_id,
                block_minute,
                in_quota,
                False,
            )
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
            add_lanes(usage, model, t, project_name, project_path, session_id)
        if type(usage) is dict and "advisor" in usage:
            for part_usage, part_model in _advisor_parts(usage, model):
                add_lanes(part_usage, part_model, t, project_name, project_path, session_id)
    lane_acc.flush()


def local_claude_token_summary(
    projects_dir: Path | None = None,
    now: dt.datetime | None = None,
    cache_dir: Any = _UNSET,
    deadline: float | None = None,
    quota_reset_at: dt.datetime | str | None = None,
    include_block_samples: bool = False,
) -> dict[str, Any] | None:
    root = projects_dir or (Path.home() / ".claude" / "projects")
    extra_roots = () if projects_dir is not None else _claude_extra_roots(root, deadline)
    if not root.is_dir() and not extra_roots:
        return None
    cache_path = _resolve_cache_path(cache_dir, projects_dir, "claude_logs.json")

    acc = _SummaryAccumulator(now, quota_reset_at=quota_reset_at, include_block_samples=include_block_samples)

    all_roots = (root, *extra_roots)

    def _windowed_states() -> Iterator[tuple[dict[str, Any], str, str, str]]:
        for path, off, state in _cached_claude_states(
            root, cache_path, deadline=deadline, extra_roots=extra_roots, window_start=acc.window_start
        ):
            if state["hi"] is None or state["hi"] < acc.window_start:
                continue
            if state["lo"] < acc.window_start:
                state = _claude_state_in_window(path, off, state, acc.window_start)
            project_name, project_path, session_id = _claude_path_attribution(path, all_roots)
            yield state, project_name, project_path, session_id

    records, estimated_output = _fold_claude_states(
        _windowed_states(),
        window_start=acc.window_start,
        estimate_since=acc.month_window_start,
    )
    _accumulate_claude_records(acc, records)

    return acc.build("local-claude-logs", estimated_output_tokens=estimated_output)


def local_codex_token_summary(
    sessions_dir: Path | None = None,
    now: dt.datetime | None = None,
    cache_dir: Any = _UNSET,
    deadline: float | None = None,
    quota_reset_at: dt.datetime | str | None = None,
    include_block_samples: bool = False,
) -> dict[str, Any] | None:
    root = sessions_dir or (Path.home() / ".codex" / "sessions")
    if not root.is_dir():
        return None
    cache_path = _resolve_cache_path(cache_dir, sessions_dir, "codex_logs.json")

    acc = _SummaryAccumulator(now, quota_reset_at=quota_reset_at, include_block_samples=include_block_samples)
    default_model = DEFAULT_MODEL_FOR_PROVIDER["codex"]
    store = _ShardedLogStore(
        cache_path, _CODEX_PARSE_VERSION, _RECORD_STATE_VERSION,
        _valid_record_state, _merge_list_state, _codex_state,
        valid_ps=_valid_codex_ps,
    )

    lane_acc = _LaneGroupAccumulator(acc, skip_zero_tokens=True)
    add_lanes = lane_acc.add
    window_start = acc.window_start

    for path, _off, state in _cached_sharded_states(
        root.rglob("*.jsonl"), store, _parse_codex_file,
        _codex_state, _merge_list_state, _EMPTY_RECORD_STATE,
        root_name=root.name or str(root),
        deadline=deadline, window_start=window_start,
        stateful=True, valid_ps=_valid_codex_ps, copy_ps=_copy_codex_ps,
    ):
        if state["hi"] is None or state["hi"] < window_start:
            continue
        fallback_sid = path.stem
        for row in state["r"]:
            t, raw_model, usage = row[0], row[1], row[2]
            if t < window_start:
                continue
            model = raw_model or default_model
            raw_proj = row[3] if len(row) > 3 else ""
            project_path = raw_proj if type(raw_proj) is str else str(raw_proj or "")
            project_name = _project_display_name(project_path)
            raw_sid = row[4] if len(row) > 4 else ""
            session_id = (raw_sid if type(raw_sid) is str else str(raw_sid or "")) or fallback_sid
            add_lanes(usage, model, t, project_name, project_path, session_id)

    lane_acc.flush()
    return acc.build("local-codex-logs")


# In-process mtime+size cache for Grok session summary.json lookups: path -> (mtime_ns, size, sid, model).
_GROK_SESSION_MODEL_CACHE: dict[str, tuple[int, int, str | None, str | None]] = {}


def _load_grok_session_projects(sessions_dir: Path | None = None) -> dict[str, str]:
    """Return ``projects_by_sid`` from ``~/.grok/sessions/<urlenc-cwd>/<sid>/summary.json`` without opening files."""
    root = sessions_dir or (Path.home() / ".grok" / "sessions")
    if not root.is_dir():
        return {}
    projects: dict[str, str] = {}
    try:
        paths = root.rglob("summary.json")
    except OSError:
        return {}
    for path in paths:
        try:
            st = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        sid = path.parent.name
        if not sid:
            continue
        proj_dir = path.parent.parent
        if proj_dir != root:
            decoded = urllib.parse.unquote(proj_dir.name).strip()
            if decoded:
                projects[sid] = decoded
    return projects


def _load_grok_session_models(sessions_dir: Path | None = None) -> dict[str, str]:
    root = sessions_dir or (Path.home() / ".grok" / "sessions")
    if not root.is_dir():
        return {}
    out: dict[str, str] = {}
    try:
        paths = root.rglob("summary.json")
    except OSError:
        return {}
    for path in paths:
        try:
            st = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        key = str(path)
        cached = _GROK_SESSION_MODEL_CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            sid, model = cached[2], cached[3]
        else:
            sid, model = None, None
            try:
                with path.open("r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                raw_model = data.get("current_model_id")
                if isinstance(raw_model, str) and raw_model.strip():
                    info = as_dict(data.get("info"))
                    raw_sid = info.get("id") if isinstance(info, dict) else None
                    if not isinstance(raw_sid, str) or not raw_sid:
                        raw_sid = path.parent.name
                    if isinstance(raw_sid, str) and raw_sid:
                        sid, model = raw_sid, raw_model.strip()
            _GROK_SESSION_MODEL_CACHE[key] = (st.st_mtime_ns, st.st_size, sid, model)
        if sid and model:
            out[sid] = model
    return out


def _load_grok_session_meta(sessions_dir: Path | None = None) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(models_by_sid, projects_by_sid)`` from ``~/.grok/sessions/<urlenc-cwd>/<sid>/summary.json``."""
    if sessions_dir is None:
        return _load_grok_session_models(), _load_grok_session_projects()
    return _load_grok_session_models(sessions_dir), _load_grok_session_projects(sessions_dir)


def local_grok_token_summary(
    logs_dir: Path | None = None,
    sessions_dir: Path | None = None,
    now: dt.datetime | None = None,
    cache_dir: Any = _UNSET,
    deadline: float | None = None,
    week_start: dt.datetime | None = None,
    week_end: dt.datetime | None = None,
    quota_reset_at: dt.datetime | str | None = None,
    include_block_samples: bool = False,
) -> dict[str, Any] | None:
    root = logs_dir or (Path.home() / ".grok" / "logs")
    if not root.is_dir():
        return None
    cache_path = _resolve_cache_path(cache_dir, logs_dir, "grok_logs.json")

    acc = _SummaryAccumulator(now, quota_reset_at=quota_reset_at, include_block_samples=include_block_samples)
    week_tokens_billing = 0
    week_cost_billing = 0.0
    week_start_ts = week_start.timestamp() if week_start is not None else None
    week_end_ts = week_end.timestamp() if week_end is not None else None
    grok_priced: set[str] = set()
    live_days: dict[str, dict[str, Any]] = {}

    seen: set[str] = set()
    if sessions_dir is not None:
        sessions_root = sessions_dir
    elif logs_dir is not None:
        sibling = logs_dir.parent / "sessions"
        sessions_root = sibling if sibling.is_dir() else Path.home() / ".grok" / "sessions"
    else:
        sessions_root = Path.home() / ".grok" / "sessions"
    session_models: dict[str, str] | None = None
    session_projects: dict[str, str] | None = None

    store = _ShardedLogStore(
        cache_path, _GROK_PARSE_VERSION, _RECORD_STATE_VERSION,
        _valid_record_state, _merge_list_state, _grok_state,
        valid_ps=_valid_grok_ps,
    )

    lane_acc = _LaneGroupAccumulator(acc, skip_zero_tokens=True)
    add_lanes = lane_acc.add
    window_start = acc.window_start
    live_week: dict[str, list[Any]] = {}
    for _path, _off, state in _cached_sharded_states(
        root.rglob("unified.jsonl*"), store, _parse_grok_file,
        _grok_state, _merge_list_state, _EMPTY_RECORD_STATE,
        root_name=root.name or str(root),
        deadline=deadline, window_start=window_start,
        stateful=True, valid_ps=_valid_grok_ps, copy_ps=_copy_grok_ps,
    ):
        if state["hi"] is None or state["hi"] < window_start:
            continue
        for t, raw_model, usage, request_key in state["r"]:
            if t < window_start:
                continue
            if request_key:
                if request_key in seen:
                    continue
                seen.add(request_key)
            sid = request_key.split(":", 1)[0] if request_key else ""
            if not raw_model and sid:
                if session_models is None:
                    session_models = _load_grok_session_models(sessions_root)
                raw_model = session_models.get(sid)
            if sid:
                if session_projects is None:
                    session_projects = _load_grok_session_projects(sessions_root)
                project_path = session_projects.get(sid, "")
            else:
                project_path = ""
            project_name = _project_display_name(project_path)
            display_model = _display_grok_model(raw_model)
            pricing_model = _grok_cli_pricing_model(raw_model or display_model)
            in_billing_week = (
                week_start_ts is not None
                and t >= week_start_ts
                and (week_end_ts is None or t < week_end_ts)
            )
            add_lanes(
                usage,
                pricing_model,
                t,
                project_name,
                project_path,
                sid,
                display_model,
                in_billing_week,
            )

    priced_groups = list(lane_acc.iter_priced())
    for (
        split,
        _pricing_model,
        display_model,
        day_key,
        _hour,
        _in_30d,
        _is_today,
        _project_name,
        _project_path,
        _sid,
        _block_minute,
        _in_quota,
        in_billing_week,
    ) in priced_groups:
        tokens, cost = split.tokens, split.cost
        lrec = live_days.get(day_key)
        if lrec is None:
            lrec = {"tokens": 0, "cost": 0.0, "in": 0, "out": 0,
                    "cached": 0, "types": empty_type_split(), "models": {}}
            live_days[day_key] = lrec
        lrec["tokens"] += tokens
        lrec["cost"] += cost
        lrec["in"] += split.type_tokens[0]
        lrec["out"] += split.type_tokens[1]
        lrec["cached"] += split.type_tokens[2] + split.type_tokens[3]
        type_split_add(lrec["types"], split)
        lmodels = lrec["models"]
        dm_key = display_model if type(display_model) is str else str(display_model)
        lslot = lmodels.get(dm_key)
        if lslot is None:
            lmodels[dm_key] = {"cost": 0.0 + cost, "tokens": tokens}
        else:
            lslot["cost"] += cost
            lslot["tokens"] += tokens
        if in_billing_week:
            week_tokens_billing += tokens
            week_cost_billing += cost
            wk = live_week.get(day_key)
            if wk is None:
                live_week[day_key] = [tokens, 0.0 + cost]
            else:
                wk[0] += tokens
                wk[1] += cost

    # unified.jsonl rotates, so a day can sit in both the log and the archive with the
    # log holding only its tail. Per day the larger figure wins, tokens and cost together
    # from ONE source; merge_grok_archive keeps the live record when it is the larger.
    # Archived days hold cost already priced per request, at the rates in force when they
    # were archived, while their lines were in unified.jsonl: only the per-day total
    # survives a rotation, and a total can't pick a tier.
    archived: dict[str, dict[str, Any]] = {}
    fixture_driven = logs_dir is not None or cache_dir is not _UNSET
    if not fixture_driven:
        try:
            for day, rec in merge_grok_archive(live_days, acc.today.isoformat()).items():
                if rec is not live_days.get(day):
                    archived[day] = rec
        except Exception:
            archived = {}
    archive_wins = {day for day in archived if day in live_days}

    for (
        split,
        pricing_model,
        display_model,
        day_key,
        hour,
        in_30d,
        is_today,
        project_name,
        project_path,
        sid,
        block_minute,
        in_quota,
        _in_billing_week,
    ) in priced_groups:
        if is_today:
            acc.add_hourly(hour, split, display_model)
        if day_key in archive_wins:
            if block_minute >= 0 or in_quota:
                acc.add_block_split(
                    block_minute * 60 + 59 if block_minute >= 0 else 0,
                    split,
                    display_model,
                    in_quota_block=in_quota,
                    record_hour=False,
                )
            continue
        if in_30d:
            grok_priced.add(pricing_model)
        acc.add_split(
            split,
            display_model,
            day_key,
            hour,
            in_30d=in_30d,
            is_today=is_today,
            include_hourly=False,
            project=project_name,
            project_path=project_path,
            session=sid,
        )
        if block_minute >= 0 or in_quota:
            acc.add_block_split(
                block_minute * 60 + 59 if block_minute >= 0 else 0,
                split,
                display_model,
                in_quota_block=in_quota,
                record_hour=False,
            )

    try:
        for day, rec in archived.items():
            try:
                dday = dt.date.fromisoformat(day)
            except ValueError:
                continue
            d_tokens = int(rec.get("tokens") or 0)
            d_cost = float(rec.get("cost") or 0.0)
            if d_tokens <= 0 and d_cost <= 0.0:
                continue
            models = as_dict(rec.get("models"))
            day_split = _grok_archive_split(rec, d_tokens, d_cost, day)
            acc.add_archived_day(day, dday, d_tokens, d_cost, day_split, models)
            if week_start is not None:
                # A whole local day inside the billing week is replaced by the archived
                # figure; a day the week starts or ends in can't be split from a total.
                day_start = dt.datetime.combine(dday, dt.time.min).astimezone()
                day_end = dt.datetime.combine(dday + dt.timedelta(days=1), dt.time.min).astimezone()
                if day_start >= week_start and (week_end is None or day_end <= week_end):
                    live_tokens, live_cost = live_week.get(day, (0, 0.0))
                    week_tokens_billing += d_tokens - live_tokens
                    week_cost_billing += d_cost - live_cost
    except Exception:
        pass

    # Priced by the CLI's pricing model, not the display name the breakdown groups under.
    summary = acc.build("local-grok-logs", unpriced_models=grok_priced)
    if summary is not None and week_start is not None:
        summary["billingWeekTokens"] = int(week_tokens_billing)
        summary["billingWeekCost"] = round(float(week_cost_billing), 6)
    return summary


def _grok_archive_split(rec: dict[str, Any], tokens: int, cost: float,
                        day: str | None = None) -> dict[str, dict[str, Any]]:
    """An archived Grok day's type split (empty_type_split shape), adding up to the
    day's archived ``tokens`` and ``cost``.

    A day archived since the split existed carries it under "types". An older day kept
    only its in/out/cached token counts and one cost. Its tokens split exactly (xAI
    reports no cache writes, so cached is all reads). Its cost can't be re-priced per
    request once the log has rotated, so it is shared out by each type's cost at
    grok-build's rates, the rates the CLI's models are priced at; the day's total stays
    exactly what was archived."""
    acc = empty_type_split()
    stored = rec.get("types")
    if isinstance(stored, dict):
        type_split_merge(acc, stored)
        return acc
    typed = {"input": int(rec.get("in") or 0), "output": int(rec.get("out") or 0),
             "cacheRead": int(rec.get("cached") or 0)}
    prices = _pricing.model_pricing(DEFAULT_MODEL_FOR_PROVIDER["grok"], day)
    rates = {"input": prices.get("input", 0.0), "output": prices.get("output", 0.0),
             "cacheRead": prices.get("cache_read", prices.get("input", 0.0))}
    weights = {key: typed[key] * rates[key] for key in typed}
    weight_sum = sum(weights.values()) or sum(typed.values())
    if weight_sum <= 0:
        weights = {}
    elif not sum(weights.values()):
        weights = dict(typed)
    for key, count in typed.items():
        acc[key]["tokens"] += count
        if weights:
            acc[key]["cost"] += cost * weights[key] / weight_sum
    extra = tokens - sum(typed.values())
    if extra > 0:
        acc["unsplit"]["tokens"] += extra
    if not weights:
        acc["unsplit"]["cost"] += cost
    return acc


GROK_ARCHIVE_PATH = Path.home() / ".tallybar" / "grok_archive.json"
_GROK_ARCHIVE_KEEP_DAYS = 120


def _get_grok_archive_path() -> Path:
    import sys
    acct = sys.modules.get("accounting")
    if acct is not None and hasattr(acct, "GROK_ARCHIVE_PATH"):
        return Path(acct.GROK_ARCHIVE_PATH)
    return GROK_ARCHIVE_PATH


def _load_grok_archive() -> dict[str, Any]:
    return load_json_with_backup(
        _get_grok_archive_path(),
        lambda data: isinstance(data, dict) and isinstance(data.get("days"), dict),
        {"version": 1, "days": {}},
    )


def _save_grok_archive(archive: dict[str, Any]) -> None:
    save_json_with_backup(_get_grok_archive_path(), archive)


def merge_grok_archive(live_days: dict[str, dict[str, Any]],
                       today_iso: str,
                       keep_days: int = _GROK_ARCHIVE_KEEP_DAYS) -> dict[str, dict[str, Any]]:
    archive = _load_grok_archive()
    days: dict[str, Any] = dict(archive.get("days") or {})
    before = json.dumps(days, sort_keys=True)

    for day, rec in (live_days or {}).items():
        prev = days.get(day)
        if not isinstance(prev, dict) or int(rec.get("tokens") or 0) >= int(prev.get("tokens") or 0):
            days[day] = rec

    if len(days) > keep_days:
        for stale in sorted(days)[:-keep_days]:
            days.pop(stale, None)

    if json.dumps(days, sort_keys=True) != before:
        archive["days"] = days
        archive["version"] = 1
        archive["updatedAt"] = today_iso
        _save_grok_archive(archive)
    return days


def _gemini_session_files(base: Path):
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if not d.startswith("antigravity")]
        for fn in filenames:
            if fn.startswith("session-") and fn.endswith((".json", ".jsonl")):
                yield Path(dirpath) / fn


def _gemini_session_messages(path: Path, start: int = 0,
                             end: int | None = None) -> list[Any] | None:
    """The messages of a Gemini CLI session: one JSON document (``.json``), or an
    append-only JSON-lines log (``.jsonl``) over byte range ``[start, end)`` that carries
    a header line, ``$set`` updates and each message again whenever it is amended."""
    if path.suffix == ".jsonl":
        try:
            handle = path.open("rb")
        except OSError:
            return None
        messages: list[Any] = []
        with handle:
            if start > 0:
                handle.seek(start)
            remaining = None if end is None else end - start
            for line in handle:
                if remaining is not None:
                    remaining -= len(line)
                    if remaining < 0:
                        break
                if b'"gemini"' not in line and b"\\u" not in line:
                    continue
                try:
                    messages.append(json.loads(line.decode("utf-8", "replace")))
                except json.JSONDecodeError:
                    continue
        return messages
    try:
        text_handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return None
    with text_handle:
        try:
            session = json.load(text_handle)
        except json.JSONDecodeError:
            return []
    if not isinstance(session, dict) or not isinstance(session.get("messages"), list):
        return []
    return session["messages"]


def _parse_gemini_file(path: Path, start: int = 0,
                       end: int | None = None) -> list[dict[str, Any]] | None:
    """Per-message usage records. A message re-logged under the same ``id`` (the CLI
    rewrites it as its tool calls land) keeps one record, the one with the most tokens;
    ``r`` carries the id so the summary can drop a copy held by another file."""
    messages = _gemini_session_messages(path, start, end)
    if messages is None:
        return None
    out: list[dict[str, Any]] = []
    by_id: dict[str, int] = {}
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("type") != "gemini":
            continue
        ts = msg.get("timestamp")
        tokens_data = msg.get("tokens")
        if not isinstance(ts, str) or not isinstance(tokens_data, dict):
            continue
        if usage_token_total(tokens_data) <= 0:
            continue
        rec: dict[str, Any] = {"t": ts, "m": msg.get("model"), "u": slim_usage(tokens_data)}
        msg_id = msg.get("id")
        if isinstance(msg_id, str) and msg_id:
            rec["r"] = msg_id
            at = by_id.get(msg_id)
            if at is not None:
                if usage_token_total(rec["u"]) > usage_token_total(out[at]["u"]):
                    out[at] = rec
                continue
            by_id[msg_id] = len(out)
        out.append(rec)
    return out


def local_gemini_token_summary(
    gemini_dir: Path | None = None,
    now: dt.datetime | None = None,
    cache_dir: Any = _UNSET,
    deadline: float | None = None,
    quota_reset_at: dt.datetime | str | None = None,
    include_block_samples: bool = False,
) -> dict[str, Any] | None:
    root = gemini_dir or (Path.home() / ".gemini")
    if not root.is_dir():
        return None
    cache_path = _resolve_cache_path(cache_dir, gemini_dir, "gemini_logs.json")

    acc = _SummaryAccumulator(now, quota_reset_at=quota_reset_at, include_block_samples=include_block_samples)
    default_model = DEFAULT_MODEL_FOR_PROVIDER["gemini"]
    store = _ShardedLogStore(
        cache_path, _GEMINI_PARSE_VERSION, _RECORD_STATE_VERSION,
        _valid_record_state, _merge_gemini_state, _gemini_state,
    )

    lane_acc = _LaneGroupAccumulator(acc, skip_zero_tokens=True)
    add_lanes = lane_acc.add
    window_start = acc.window_start
    seen_ids: set[str] = set()
    for path, _off, state in _cached_sharded_states(
        _gemini_session_files(root), store, _parse_gemini_file,
        _gemini_state, _merge_gemini_state, _EMPTY_RECORD_STATE,
        root_name=root.name or str(root),
        deadline=deadline, window_start=window_start,
        can_tail=lambda p: p.suffix == ".jsonl",
    ):
        if state["hi"] is None or state["hi"] < window_start:
            continue
        project_name, project_path, session_id = _gemini_path_attribution(path, root)
        for t, raw_model, tokens_data, msg_id in state["r"]:
            if t is None or t < window_start:
                continue
            if msg_id:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
            if not isinstance(tokens_data, dict):
                continue
            model = raw_model or default_model
            add_lanes(tokens_data, model, t, project_name, project_path, session_id)

    lane_acc.flush()
    return acc.build("local-gemini-logs")


def _opencode_data_root(opencode_dir: Path | None = None) -> Path:
    if opencode_dir is not None:
        return opencode_dir
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data:
        candidate = Path(xdg_data).expanduser() / "opencode" / "storage"
        if candidate.is_dir():
            return candidate
    return OPENCODE_STORAGE_DIR


def _opencode_session_files(base: Path):
    """Yield OpenCode session/message JSON and JSONL files under ``base`` without following symlinks."""
    msg_dir = base / "message"
    walk_roots = [msg_dir] if msg_dir.is_dir() else [base]
    seen: set[Path] = set()
    for walk_root in walk_roots:
        for dirpath, dirnames, filenames in os.walk(walk_root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            dp = Path(dirpath)
            for fname in sorted(filenames):
                if not (fname.endswith(".json") or fname.endswith(".jsonl")):
                    continue
                p = dp / fname
                if p not in seen:
                    seen.add(p)
                    yield p


def _opencode_path_attribution(path: Path, root: Path) -> tuple[str, str, str]:
    """Return ``(project_name, project_path, session_id)`` from an OpenCode message path."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = path
    parts = rel.parts
    session_id = ""
    if len(parts) >= 3 and parts[0] == "message":
        session_id = parts[1]
    elif len(parts) >= 2:
        session_id = parts[-2]
    else:
        session_id = path.stem
    return "", "", session_id


def _opencode_timestamp_iso(msg: dict[str, Any]) -> str | None:
    raw: Any = None
    time_obj = msg.get("time")
    if isinstance(time_obj, dict):
        raw = time_obj.get("completed") or time_obj.get("created")
    if raw is None:
        for key in ("timestamp", "completedAt", "createdAt", "time"):
            val = msg.get(key)
            if isinstance(val, (str, int, float)) and not isinstance(val, bool):
                raw = val
                break
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        sec = float(raw) / 1000.0 if raw > 1e11 else float(raw)
        if sec > 0:
            try:
                return dt.datetime.fromtimestamp(sec, tz=dt.UTC).isoformat()
            except (OverflowError, OSError, ValueError):
                return None
    return None


def _opencode_model_name(msg: dict[str, Any]) -> str | None:
    model_raw = msg.get("modelID") or msg.get("model")
    if isinstance(model_raw, dict):
        model_raw = model_raw.get("modelID") or model_raw.get("id")
    if not isinstance(model_raw, str) or not model_raw.strip():
        return None
    model = model_raw.strip()
    provider_raw = msg.get("providerID") or msg.get("provider")
    if isinstance(provider_raw, str):
        provider = provider_raw.strip().lower()
        if provider == "openrouter" and not model.lower().startswith("openrouter/"):
            return f"openrouter/{model}"
    return model


def _opencode_normalize_tokens(raw_tokens: dict[str, Any]) -> dict[str, Any]:
    norm: dict[str, Any] = {}
    for key in (
        "input_tokens", "inputTokens", "promptTokenCount", "input",
        "output_tokens", "outputTokens", "candidatesTokenCount", "output",
        "cache_read_input_tokens", "cacheReadInputTokens",
        "cache_creation_input_tokens", "cacheCreationInputTokens",
        "cached_input_tokens", "cachedInputTokens", "cached",
        "thoughtsTokenCount", "thoughts",
        "total_tokens", "totalTokens",
    ):
        val = raw_tokens.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            norm[key] = int(val)
    reasoning = raw_tokens.get("reasoning")
    if reasoning is None:
        reasoning = raw_tokens.get("reasoning_tokens")
    if isinstance(reasoning, (int, float)) and not isinstance(reasoning, bool) and reasoning > 0:
        norm.setdefault("thoughts", int(reasoning))
    cache = raw_tokens.get("cache")
    if isinstance(cache, dict):
        c_read = cache.get("read")
        if isinstance(c_read, (int, float)) and not isinstance(c_read, bool) and c_read > 0:
            norm.setdefault("cache_read_input_tokens", int(c_read))
        c_write = cache.get("write")
        if isinstance(c_write, (int, float)) and not isinstance(c_write, bool) and c_write > 0:
            norm.setdefault("cache_creation_input_tokens", int(c_write))
    return slim_usage(norm)


def _opencode_messages(path: Path, start: int = 0,
                       end: int | None = None) -> list[Any] | None:
    if path.suffix == ".jsonl":
        messages: list[Any] = []
        try:
            fh = path.open("rb")
        except OSError:
            return None
        with fh:
            if start:
                fh.seek(start)
            while True:
                if end is not None and fh.tell() >= end:
                    break
                line = fh.readline()
                if not line:
                    break
                if end is not None and fh.tell() > end:
                    line = line[:len(line) - (fh.tell() - end)]
                    if not line:
                        break
                try:
                    obj = json.loads(line.decode("utf-8", "replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    messages.append(obj)
        return messages
    try:
        text_handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return None
    with text_handle:
        try:
            doc = json.load(text_handle)
        except json.JSONDecodeError:
            return []
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict):
        if isinstance(doc.get("messages"), list):
            return doc["messages"]
        return [doc]
    return []


def _parse_opencode_file(path: Path, start: int = 0,
                         end: int | None = None) -> list[dict[str, Any]] | None:
    """Per-message usage records for OpenCode JSON/JSONL session files."""
    messages = _opencode_messages(path, start, end)
    if messages is None:
        return None
    out: list[dict[str, Any]] = []
    by_id: dict[str, int] = {}
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if isinstance(role, str) and role.lower() != "assistant":
            continue
        raw_tokens = msg.get("tokens")
        if not isinstance(raw_tokens, dict):
            raw_tokens = msg.get("usage")
        if not isinstance(raw_tokens, dict):
            continue
        usage = _opencode_normalize_tokens(raw_tokens)
        if usage_token_total(usage) <= 0:
            continue
        ts = _opencode_timestamp_iso(msg)
        if not ts:
            continue
        rec: dict[str, Any] = {"t": ts, "m": _opencode_model_name(msg), "u": usage}
        msg_id = msg.get("id")
        if isinstance(msg_id, str) and msg_id:
            rec["r"] = msg_id
            at = by_id.get(msg_id)
            if at is not None:
                if usage_token_total(rec["u"]) > usage_token_total(out[at]["u"]):
                    out[at] = rec
                continue
            by_id[msg_id] = len(out)
        out.append(rec)
    return out


def local_opencode_token_summary(
    opencode_dir: Path | None = None,
    now: dt.datetime | None = None,
    cache_dir: Any = _UNSET,
    deadline: float | None = None,
    quota_reset_at: dt.datetime | str | None = None,
    include_block_samples: bool = False,
) -> dict[str, Any] | None:
    root = _opencode_data_root(opencode_dir)
    if not root.is_dir():
        return None
    cache_path = _resolve_cache_path(cache_dir, opencode_dir, "opencode_logs.json")

    acc = _SummaryAccumulator(now, quota_reset_at=quota_reset_at, include_block_samples=include_block_samples)
    default_model = DEFAULT_MODEL_FOR_PROVIDER["opencode"]
    store = _ShardedLogStore(
        cache_path, _OPENCODE_PARSE_VERSION, _RECORD_STATE_VERSION,
        _valid_record_state, _merge_gemini_state, _gemini_state,
    )

    seen_ids: set[str] = set()
    for path, _off, state in _cached_sharded_states(
        _opencode_session_files(root), store, _parse_opencode_file,
        _gemini_state, _merge_gemini_state, _EMPTY_RECORD_STATE,
        root_name=root.name or str(root),
        deadline=deadline, window_start=acc.window_start,
        can_tail=lambda p: p.suffix == ".jsonl",
    ):
        if state["hi"] is None or state["hi"] < acc.window_start:
            continue
        project_name, project_path, session_id = _opencode_path_attribution(path, root)
        for t, raw_model, tokens_data, msg_id in state["r"]:
            if t is None or t < acc.window_start:
                continue
            if msg_id:
                if msg_id in seen_ids:
                    continue
                seen_ids.add(msg_id)
            if not isinstance(tokens_data, dict):
                continue
            model = raw_model or default_model
            day_key, hour, is_today = acc.local_slot(t)
            split = usage_split(tokens_data, model, day_key)
            if split.tokens <= 0:
                continue
            acc.add_split(
                split,
                model,
                day_key,
                hour,
                in_30d=t >= acc.month_window_start,
                is_today=is_today,
                project=project_name,
                project_path=project_path,
                session=session_id,
                timestamp=t,
            )

    return acc.build("local-opencode-logs")
