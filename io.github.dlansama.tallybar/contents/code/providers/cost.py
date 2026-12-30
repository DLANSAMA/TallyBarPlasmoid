"""Cost & token-ledger aggregation for the providers package.

Not a fetch path: this module folds local token usage into provider cost
summaries. It owns ``compute_local_cost_summaries`` / ``apply_cost_summaries``,
``update_cost_archive``, and the whole Antigravity token-capture pipeline —
``update_antigravity_token_ledger`` (persists new generations to
``~/.tallybar/antigravity_token_ledger.json``; its only network I/O is the
loopback RPC to the local language server) and ``antigravity_ledger_cost_summary``
(prices each ledger entry per model).
"""
from __future__ import annotations

import datetime as dt
import functools
import json
import os
import re
import sqlite3
import time
import urllib.parse
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, NamedTuple

from accounting import (
    ACTIVE_BLOCK_SECONDS,
    UsageSplit,
    active_block_from_samples,
    breakdown_from_split,
    compact_token_count,
    cost_breakdown_line,
    default_provider,
    bucket_add,
    buckets_model_costs,
    empty_hourly_token_buckets,
    empty_monthly_token_buckets,
    empty_type_split,
    empty_weekly_token_buckets,
    exact_usd,
    has_catalog_price,
    hourly_token_usage,
    model_breakdown_rows,
    model_pricing,
    monthly_token_usage,
    parse_timestamp,
    prompt_tier_prices,
    resolve_quota_block_window,
    trailing_week_days,
    type_breakdown,
    type_split_add,
    weekly_token_usage,
)
from io_helpers import (
    deadline_passed,
    flock_with_timeout,
    load_json_with_backup,
    save_json_with_backup,
)


ANTIGRAVITY_CONVERSATION_DIRS = (
    Path.home() / ".gemini" / "antigravity" / "conversations",
    Path.home() / ".gemini" / "antigravity-ide" / "conversations",
    # The Antigravity CLI (agy): plaintext trajectory DBs (its older .pb history is
    # encrypted and unrecoverable). A hybrid — see the antigravity-cli gate in the gen pass.
    Path.home() / ".gemini" / "antigravity-cli" / "conversations",
)
ANTIGRAVITY_LEDGER_PATH = Path.home() / ".tallybar" / "antigravity_token_ledger.json"
# Token usage logged by the Antigravity CLI (agy/gemini) via its statusLine push — written by
# integrations/antigravity_cli/cli_statusline_capture.py. Same {trackingStarted, entries} shape as
# the IDE ledger; keys namespaced "cli:<session>" so they never collide with the IDE's
# "<db_stem>:<idx>" keys when the two are merged for costing.
ANTIGRAVITY_CLI_USAGE_PATH = Path.home() / ".tallybar" / "antigravity_cli_usage.json"
# Append-only per-month per-provider cost/token rollup. Survives the Antigravity
# ledger's retention prune — only Antigravity is lossy; the other providers' parse caches
# are all-time. Past months freeze once written so the prune can't erode them.
COST_ARCHIVE_PATH = Path.home() / ".tallybar" / "cost_archive.json"
# Bump when the disk-scan dating logic changes in a way that needs existing entries rebuilt.
# On a version mismatch the per-DB scan memo (``dbScanned``) is cleared so every conversation
# is re-scanned once.
ANTIGRAVITY_DISK_DATING_VERSION = 3
# How long a ledger entry is kept; older ones are pruned, and DBs past it are not ingested.
ANTIGRAVITY_RETENTION_DAYS = 35
# Ledger-entry field on a '#' entry neither the RPC nor its conversation DB had a time for,
# dated from its cascade's lastModifiedTime: how many DB lookups it has had. At
# _DISK_TIME_ATTEMPTS it is final and never looked up again.
_DATED_FROM_MODIFIED = "dlm"
_DISK_TIME_ATTEMPTS = 3
# Ledger flag: stored '@' entries have been checked for marker-24 duplicates.
_AT_MARKERS_CHECKED = "atMarkersChecked"
# Ledger map {stem: failed reads} of stems still to be checked; a stem is given up (its '@'
# entries kept unverified) after _AT_MARKER_ATTEMPTS failed reads.
_AT_MARKERS_PENDING = "atMarkersPending"
_AT_MARKER_ATTEMPTS = 3
# Ledger map {stem: highest steps idx past the retention horizon}; the steps scan never
# ingests a row at or below it.
_STEPS_PRUNED = "stepsPruned"
# compute_local_cost_summaries' map entry naming each provider whose summary raised:
# {provider: "<ExceptionClass>: <message>"}. Present only when one did; not a provider.
COST_SUMMARY_ERRORS_KEY = "_errors"
# Dotted "<idx>.<gi>" suffix for dated/per-generation '@' keys in the Antigravity ledger.
_AT_DOTTED_SUFFIX_RE = re.compile(r"\d+\.\d+")


# ---------------------------------------------------------------------------
# Google AI subscription tier (shared by Gemini + Antigravity)
# ---------------------------------------------------------------------------

def apply_google_tier_to_gemini(providers: dict[str, dict[str, Any]]) -> None:
    """Gemini and Antigravity share one Google AI subscription; only Antigravity's userTier
    exposes the exact tier (Ultra/Pro/Free), so a healthy Gemini entry takes it from there."""
    google_tier = google_ai_subscription_tier(providers)
    if google_tier and (providers.get("gemini") or {}).get("status") == "ok":
        providers["gemini"]["tier"] = google_tier


def google_ai_subscription_tier(providers: dict[str, dict[str, Any]]) -> str | None:
    """The Google AI subscription tier (e.g. "Google AI Ultra") shared by Gemini
    and Antigravity. Only Antigravity's GetUserStatus exposes the exact name."""
    ag = providers.get("antigravity") or {}
    tier = str(ag.get("tier") or "").strip()
    return tier if tier.lower().startswith("google ai") else None



# ---------------------------------------------------------------------------
# Antigravity persistent token ledger
# ---------------------------------------------------------------------------

from proto_wire import (  # noqa: F401
    _dedupe_usage_records,
    _dominant_enum,
    _pb_fields,
    _pb_find_usage,
    _pb_generations,
    _pb_read_varint,
    _pb_step_secs,
    USAGE_CACHED,
    USAGE_INPUT,
    USAGE_MODEL,
    USAGE_OUTPUT,
    USAGE_RESPONSE,
    USAGE_THOUGHTS,
)


def _local_iso(secs: int) -> str | None:
    """Local-time ``YYYY-MM-DD`` for a unix timestamp (seconds), ``None`` when the value is
    no representable time (a corrupt or millisecond stamp). Used to date disk-scanned
    generations by their embedded protobuf timestamp."""
    try:
        return dt.datetime.fromtimestamp(secs).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _load_antigravity_ledger() -> dict[str, Any]:
    """Load the persistent token ledger, recovering from the last-good ``.bak`` on failure.

    ``_save_antigravity_ledger`` mirrors every good write to a ``.bak``; if the main file is
    missing or corrupt we recover from it — and quarantine the corrupt main as ``.corrupt``
    for forensics — rather than returning an empty ledger.
    """
    return load_json_with_backup(
        ANTIGRAVITY_LEDGER_PATH,
        lambda data: isinstance(data, dict) and isinstance(data.get("entries"), dict),
        {"trackingStarted": None, "entries": {}},
    )


def _load_usage_file(path: Path) -> dict[str, Any]:
    """Read a {trackingStarted, entries} token-usage file (the Antigravity CLI statusLine push).

    Read-only here: the writer process (CLI statusLine command) owns the writes; the backend only
    folds the entries into the cost summary, so there is no read-modify-write race.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"trackingStarted": None, "entries": {}}


def _save_antigravity_ledger(ledger: dict[str, Any]) -> None:
    save_json_with_backup(ANTIGRAVITY_LEDGER_PATH, ledger)


def _lock_budget(deadline: float | None) -> float:
    """Seconds a ledger/archive flock may wait: the time left to the cost-scan deadline
    (2s when there is none), capped at 5s."""
    return max(0.0, min((deadline - time.time()) if deadline is not None else 2.0, 5.0))


def _read_rows(db_path: Path, sql: str, params: Any = ()) -> list[Any]:
    """Run one read-only query and return every row, closing the connection BEFORE the caller
    parses anything (CLAUDE.md "SQLite scans": a held read lock blocks the live agent's WAL
    checkpoint with SQLITE_BUSY). Raises ``sqlite3.Error`` on any failure."""
    con = sqlite3.connect(f"file:{urllib.parse.quote(str(db_path))}?mode=ro", uri=True)
    try:
        con.execute("PRAGMA busy_timeout = 3000")
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def _db_signature(db_path: Path) -> str | None:
    """Content signature for the per-DB scan memo: main-file mtime_ns+size PLUS the
    ``-wal`` companion's (SQLite WAL appends land in the -wal without touching the
    main file until checkpoint — main-file stats alone would skip real new rows).
    ``None`` on any stat failure (caller then scans unconditionally — fail open)."""
    try:
        st = db_path.stat()
        sig = f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return None
    try:
        w = db_path.with_name(db_path.name + "-wal").stat()
        return f"{sig}:{w.st_mtime_ns}:{w.st_size}"
    except OSError:
        return f"{sig}:0:0"


def _db_last_write(db_path: Path) -> float:
    """Latest mtime of a trajectory DB and its ``-wal`` (WAL appends leave the main file
    alone); ``inf`` when the DB can't be stat'ed."""
    try:
        last = db_path.stat().st_mtime
    except OSError:
        return float("inf")
    try:
        return max(last, db_path.with_name(db_path.name + "-wal").stat().st_mtime)
    except OSError:
        return last


def _as_attempts(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _step_idx(text: str) -> int | None:
    """A ledger key's step index, ``None`` unless it is plain digits SQLite can bind
    (``str.isdigit`` alone accepts '²', and a longer number overflows an INTEGER)."""
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 18 else None


def _floor_slot(stem: str, step_key: str) -> tuple[str, int] | None:
    """``(stepsPruned key, index)`` for a '#' key's step part: the stem for a step idx,
    ``<stem>#g`` for a ``g<n>`` generation index (a generation the RPC gave no step for)."""
    idx = _step_idx(step_key)
    if idx is not None:
        return stem, idx
    gen = _step_idx(step_key[1:]) if step_key.startswith("g") else None
    return (f"{stem}#g", gen) if gen is not None else None


def _local_date_hour(secs: int) -> tuple[str, int] | None:
    """Local ``(YYYY-MM-DD, hour)`` of a unix timestamp, ``None`` if it is no representable time."""
    try:
        when = dt.datetime.fromtimestamp(secs)
    except (ValueError, OverflowError, OSError):
        return None
    return when.date().isoformat(), when.hour


def _conversation_db_index() -> dict[str, Path]:
    """``{conversation id: trajectory DB}`` across every scan root (first root wins)."""
    index: dict[str, Path] = {}
    for conv_dir in ANTIGRAVITY_CONVERSATION_DIRS:
        try:
            paths = list(conv_dir.glob("*.db"))
        except OSError:
            continue
        for p in paths:
            index.setdefault(p.stem, p)
    return index


def _step_times_from_disk(db_path: Path | None, idxs: list[int],
                          deadline: float | None) -> tuple[dict[int, int | None], set[int]]:
    """``{idx: createdAt seconds or None}`` for the ``steps`` rows of ``idxs`` the DB holds,
    and the idx values a read was attempted for (it stops at a sqlite error or the deadline,
    leaving the rest unasked). Rows are fetched in chunks and the connection closed before
    any parsing (``_read_rows``)."""
    out: dict[int, int | None] = {}
    asked: set[int] = set()
    if db_path is None:
        return out, asked
    for j in range(0, len(idxs), 400):
        if deadline_passed(deadline):
            break
        chunk = idxs[j:j + 400]
        asked.update(chunk)
        try:
            rows = _read_rows(
                db_path, f"SELECT idx, metadata FROM steps WHERE idx IN ({','.join('?' * len(chunk))})",
                chunk)
        except sqlite3.Error:
            break
        for idx, blob in rows:
            out[idx] = _pb_step_secs(bytes(blob)) if isinstance(blob, (bytes, bytearray)) else None
    return out, asked


def _drop_marker24_at_entries(entries: dict[str, Any], deadline: float | None,
                              only: set[str] | None = None) -> tuple[bool, set[str], set[str]]:
    """Delete stored ``<stem>@<idx>.<gi>`` entries whose generation is a marker-24 record.

    Those duplicate the stem's ``steps`` usage. Proof comes from the DB itself: the entry's
    row is re-read and only a dated generation (the path that took marker 24 too) whose
    record is not marker 26 is dropped. An undated-path entry, a row or DB that is gone, or
    a legacy ``@<idx>`` key is kept. ``only`` limits the check to those stems. Returns
    ``(removed_any, failed, unreached)``: stems whose DB could not be read, and stems the
    deadline left unchecked.
    """
    by_stem: dict[str, dict[int, list[tuple[str, int]]]] = {}
    for key in entries:
        if "@" not in key:
            continue
        stem, rest = key.rsplit("@", 1)
        m = re.fullmatch(r"(\d+)\.(\d+)", rest)
        if m and (only is None or stem in only):
            by_stem.setdefault(stem, {}).setdefault(int(m[1]), []).append((key, int(m[2])))
    removed = False
    failed: set[str] = set()
    unreached: set[str] = set()
    for stem, rows in by_stem.items():
        if deadline_passed(deadline):
            unreached.add(stem)
            continue
        db_path = next((d / f"{stem}.db" for d in ANTIGRAVITY_CONVERSATION_DIRS
                        if (d / f"{stem}.db").is_file()), None)
        if db_path is None:
            continue
        idxs = list(rows)
        fetched: list[Any] = []
        try:
            for j in range(0, len(idxs), 400):
                chunk = idxs[j:j + 400]
                fetched += _read_rows(
                    db_path, f"SELECT idx, data FROM gen_metadata WHERE idx IN ({','.join('?' * len(chunk))})",
                    chunk)
        except sqlite3.Error:
            failed.add(stem)
            continue
        for idx, blob in fetched:
            if not isinstance(blob, (bytes, bytearray)):
                continue
            dated = _pb_generations(bytes(blob))
            for key, gi in rows.get(idx, []):
                if gi < len(dated) and dated[gi]["mk"] != 26:
                    del entries[key]
                    removed = True
    return removed, failed, unreached


def _build_disk_scan_indexes(
    entries: dict[str, Any],
) -> tuple[dict[str, list[str]], set[str], set[str], dict[str, set[str]]]:
    """Snapshot per-stem key indexes needed when scanning trajectory DBs or flipping CLI stems."""
    hash_keys_by_stem: dict[str, list[str]] = {}
    colon_stems: set[str] = set()
    at_stems: set[str] = set()
    seen_gen_idx_by_stem: dict[str, set[str]] = {}
    for k in entries:
        if "#" in k:
            hash_keys_by_stem.setdefault(k.rsplit("#", 1)[0], []).append(k)
        if ":" in k:
            colon_stems.add(k.rsplit(":", 1)[0])
        if "@" in k:
            at_stem, at_suffix = k.rsplit("@", 1)
            at_stems.add(at_stem)
            seen_gen_idx_by_stem.setdefault(at_stem, set()).add(at_suffix.split(".", 1)[0])
    return hash_keys_by_stem, colon_stems, at_stems, seen_gen_idx_by_stem


def update_antigravity_token_ledger(now: dt.datetime | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Fold any newly-seen Antigravity generations into the persistent ledger.

    Two sources feed the ledger, the live language-server RPC taking precedence over the on-disk
    scan (Antigravity changes the trajectory-DB protobuf layout between releases, so the RPC is the
    stable source of truth):

    1. **Language-server RPC** (``collect_antigravity_rpc_usage``) — authoritative per-model usage for
       conversations currently loaded in LS memory. Keyed ``<cascadeId>#<stepIndex>`` and carries the
       real per-model pricing key. Because the RPC supersedes the DB for a conversation, any legacy
       on-disk-sourced entries for that conversation (``<cascadeId>:<int>``) are dropped in its favour.
    2. **Trajectory DBs** (``_pb_find_usage``) — on-disk fallback for conversations NOT in LS memory
       (history / LS not running); skipped for any conversation the RPC already covers.

    Each entry is keyed per generation (dedup-safe), so re-scanning never double-counts. RPC entries
    are dated by ``createdAt`` (or their first step's), else their cascade's lastModifiedTime. Both
    disk passes use embedded protobuf timestamps; a steps row without one gets today for a stem
    already holding ``:`` entries, else the DB mtime.

    An exclusive file lock (fcntl.flock) protects the read-modify-write cycle against concurrent
    executions (e.g. overlapping widget refreshes).
    """
    import fcntl

    from .antigravity import RpcHarvest, _rpc_local_date, collect_antigravity_rpc_usage

    current = now.astimezone() if now is not None else dt.datetime.now(dt.UTC).astimezone()
    today_iso = current.date().isoformat()
    # Entries dated before this are pruned; nothing older is ingested (it would be pruned
    # in the same run and re-ingested on the next).
    cutoff = (current.date() - dt.timedelta(days=ANTIGRAVITY_RETENTION_DAYS)).isoformat()

    ANTIGRAVITY_LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        ANTIGRAVITY_LEDGER_PATH.parent.chmod(0o700)
    except OSError:
        pass
    lock_path = ANTIGRAVITY_LEDGER_PATH.with_suffix(".lock")
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    # Acquire NON-blocking with a bounded retry. A plain blocking LOCK_EX is unsafe here:
    # this runs inside a to_daemon_thread worker, so if another process holds the lock the outer
    # asyncio.wait_for cancels the awaiting task but CANNOT unblock this thread. The daemon worker
    # is abandoned at interpreter exit (so it won't hang the --once process the way the old
    # asyncio.to_thread non-daemon pool would), but parking a thread on a held lock is still pure
    # waste and a never-released lock would stall every future refresh. Bound the wait to the
    # cost-scan deadline (short default if none); on contention timeout, skip the read-modify-write
    # and return the last-known ledger read-only (one slightly-stale refresh) instead of blocking.
    lock_budget = _lock_budget(deadline)
    if not flock_with_timeout(lock_fd, lock_budget):
        os.close(lock_fd)
        return _load_antigravity_ledger()
    try:
        ledger = _load_antigravity_ledger()
        if ledger.get("trackingStarted") is None:
            ledger["trackingStarted"] = today_iso
        entries = ledger["entries"]
        changed = False

        # A stale disk-dating version clears the scan memo (entries are kept). Only mark
        # changed when there was a memo to clear, so a fresh ledger doesn't force a write.
        stored_version = ledger.get("diskDatingVersion", 0)
        if stored_version < ANTIGRAVITY_DISK_DATING_VERSION:
            ledger["diskDatingVersion"] = ANTIGRAVITY_DISK_DATING_VERSION
            if ledger.pop("dbScanned", None) is not None:
                changed = True

        # The gen pass's dated path once took marker-24 records too, duplicating the steps
        # usage of the same stem. Checked once per ledger; a stem the deadline left unchecked
        # stays pending, and one whose DB can't be read is retried a few times and then kept
        # unverified, so one bad file neither blocks the others nor re-runs every refresh.
        # → tests/test_antigravity_ledger_integrity.py::test_stored_marker24_duplicates_are_dropped
        # → tests/test_antigravity_ledger_integrity.py::test_unreadable_db_does_not_block_the_marker_check
        if not ledger.get(_AT_MARKERS_CHECKED):
            pending_raw = ledger.get(_AT_MARKERS_PENDING)
            pending = ({k: v for k, v in pending_raw.items() if isinstance(v, int)}
                       if isinstance(pending_raw, dict) else None)
            removed, failed, unreached = _drop_marker24_at_entries(
                entries, deadline, None if pending is None else set(pending))
            changed = changed or removed
            new_pending = {s: (pending or {}).get(s, 0) for s in unreached}
            for s in failed:
                tries = (pending or {}).get(s, 0) + 1
                if tries < _AT_MARKER_ATTEMPTS:
                    new_pending[s] = tries
            if new_pending:
                if new_pending != pending:
                    ledger[_AT_MARKERS_PENDING] = new_pending
                    changed = True
            else:
                ledger[_AT_MARKERS_CHECKED] = True
                ledger.pop(_AT_MARKERS_PENDING, None)
                # A ledger with no '@' entries stores the flag with its next real write.
                changed = changed or pending is not None or any("@" in k for k in entries)

        # 1) Live RPC — authoritative for conversations loaded in the language server's memory.
        # Incremental harvest: load persisted lastModifiedTime watermarks so unchanged cascades
        # are skipped (see the ``rpcWatermarks`` contract in CLAUDE.md).
        marks = ledger.get("rpcWatermarks")
        if not isinstance(marks, dict):
            marks = {}
        # Per-stem highest step idx known to be past the retention horizon (pruned, or
        # skipped for age): '#' keys and steps rows share the conversation's step indices.
        # Additive ledger key, change-gated like dbScanned.
        old_pruned_raw = ledger.get(_STEPS_PRUNED)
        old_pruned: dict[str, int] = {
            k: v for k, v in (old_pruned_raw.items() if isinstance(old_pruned_raw, dict) else ())
            if isinstance(v, int)}
        new_pruned: dict[str, int] = dict(old_pruned)
        try:
            harvest = collect_antigravity_rpc_usage(4.0, known=marks, deadline=deadline)
        except Exception:
            harvest = RpcHarvest(listing_complete=False)
        rpc_usage, live_marks, learned_placeholders = harvest.usage, harvest.marks, harvest.learned_names

        # A generation the RPC sends no time for is dated from its first step's row in the
        # conversation DB: the '#' key IS that steps idx, and every usage-bearing steps row
        # carries its createdAt (_pb_step_secs). Asked for new RPC generations and for stored
        # hourless entries; a lookup that could not answer (row not written yet, read error)
        # is retried on later refreshes up to _DISK_TIME_ATTEMPTS times, counted in the
        # entry's "dlm"; one that answered "no time" (no DB, no timestamp, no step key) is
        # final at once. A row the deadline left unread counts nothing, and a new generation
        # in that state is not stored and its cascade not watermarked, so the next refresh
        # asks again rather than dating it today. Old generations of a resumed conversation
        # thus keep their real day instead of the new lastModifiedTime.
        # → tests/test_antigravity_ledger_integrity.py::test_resumed_conversation_keeps_old_generations_off_today
        # → tests/test_antigravity_ledger_integrity.py::test_a_refresh_cut_before_the_disk_lookup_uses_up_no_attempt
        # → tests/test_antigravity_ledger_integrity.py::test_rows_the_deadline_left_unread_use_up_no_attempt
        # → tests/test_antigravity_ledger_integrity.py::test_new_generation_waits_for_its_disk_lookup
        # Single pre-merge scan over entries: normalize legacy model strings (under the lock),
        # detect expired entries, collect hourless/retry '#' keys and stem sets, and index DB keys
        # only for stems the RPC actually harvested this run.
        legacy_models = _LEGACY_MODEL_STRINGS
        has_rpc_usage = bool(rpc_usage)
        at_dotted_match = _AT_DOTTED_SUFFIX_RE.fullmatch
        retry_keys: list[str] = []
        hourless_hash_keys: list[str] = []
        hash_stems: set[str] = set()
        colon_keyed_stems: set[str] = set()
        has_colon_and_hash = False
        has_expired = False
        entries_mutated = False
        db_keys_by_stem: dict[str, list[str]] = {}
        for k, e in entries.items():
            legacy = legacy_models.get(e.get("model"))
            if legacy is not None:
                e["model"] = legacy
                changed = True
            if not has_expired and e.get("d", "") < cutoff:
                has_expired = True
            has_colon = ":" in k
            if has_colon:
                c_stem, c_suffix = k.rsplit(":", 1)
                colon_keyed_stems.add(c_stem)
                if has_rpc_usage and c_stem in rpc_usage and c_suffix.isdigit():
                    db_keys_by_stem.setdefault(c_stem, []).append(k)
            if "#" in k:
                hash_stems.add(k.rsplit("#", 1)[0])
                if has_colon:
                    has_colon_and_hash = True
                if e.get("h") is None:
                    hourless_hash_keys.append(k)
                    if _as_attempts(e.get(_DATED_FROM_MODIFIED)) < _DISK_TIME_ATTEMPTS:
                        retry_keys.append(k)
            if has_rpc_usage and "@" in k:
                a_stem, a_suffix = k.rsplit("@", 1)
                if a_stem in rpc_usage and (a_suffix.isdigit() or at_dotted_match(a_suffix)):
                    db_keys_by_stem.setdefault(a_stem, []).append(k)

        wanted: dict[str, set[int]] = {}
        for cascade_id, records in rpc_usage.items():
            for rec in records:
                sk = str(rec.get("stepKey"))
                step = _step_idx(sk)
                if (rec.get("hour") is None and step is not None
                        and f"{cascade_id}#{sk}" not in entries
                        and step > new_pruned.get(cascade_id, -1)):
                    wanted.setdefault(cascade_id, set()).add(step)
        for k in retry_keys:
            stem, sk = k.rsplit("#", 1)
            step = _step_idx(sk)
            if step is not None:
                wanted.setdefault(stem, set()).add(step)
        disk_times: dict[str, tuple[dict[int, int | None], set[int], bool]] = {}
        db_index: dict[str, Path] | None = None
        for stem, idxs in wanted.items():
            if deadline_passed(deadline):
                break
            if db_index is None:
                db_index = _conversation_db_index()
            db_path = db_index.get(stem)
            times, asked = _step_times_from_disk(db_path, sorted(idxs), deadline)
            disk_times[stem] = (times, asked, db_path is not None)

        def disk_time(stem: str, sk: str) -> tuple[str, int] | str:
            """(local date, hour) from the DB, else "final" (no time can come), "retry" (the
            lookup could not answer) or "unasked" (the deadline came before the row's read)."""
            step = _step_idx(sk)
            if step is None:
                return "final"
            looked = disk_times.get(stem)
            if looked is None:
                return "unasked"
            times, asked, found_db = looked
            if not found_db:
                return "final"
            if step in times:
                secs = times[step]
                return (_local_date_hour(secs) if secs else None) or "final"
            return "retry" if step in asked else "unasked"

        for k in retry_keys:
            e = entries.get(k)
            if e is None or e.get("h") is not None:
                continue
            got = disk_time(*k.rsplit("#", 1))
            if got == "unasked":
                continue  # not an attempt: a loaded machine must not use the retries up
            if isinstance(got, tuple):
                e["d"], e["h"] = got
                e.pop(_DATED_FROM_MODIFIED, None)
            else:
                e[_DATED_FROM_MODIFIED] = (_DISK_TIME_ATTEMPTS if got == "final"
                                           else _as_attempts(e.get(_DATED_FROM_MODIFIED)) + 1)
            changed = True
            entries_mutated = True

        # A generation can't postdate its cascade's lastModifiedTime: an hourless '#' entry
        # whose date is later than its cascade's watermark was stamped with a harvest day,
        # so it moves back to the watermark's local date.
        # → tests/test_antigravity_ledger_integrity.py::test_harvest_day_entries_move_to_their_watermark_day
        for k in hourless_hash_keys:
            e = entries.get(k)
            if e is None or e.get("h") is not None:
                continue
            mark_date = _rpc_local_date(str(marks.get(k.rsplit("#", 1)[0]) or ""))
            if mark_date and e.get("d", "") > mark_date:
                e["d"] = mark_date
                changed = True
                entries_mutated = True

        rpc_covered: set[str] = set()
        deferred: set[str] = set()
        for cascade_id, records in rpc_usage.items():
            rpc_covered.add(cascade_id)
            # With neither an RPC nor a disk time, a generation is dated from the cascade's
            # lastModifiedTime: its latest possible day.
            # → tests/test_antigravity_ledger_integrity.py::test_undated_generation_takes_its_cascade_day
            mark_date = _rpc_local_date(str(live_marks.get(cascade_id) or ""))
            mark_date = min(mark_date, today_iso) if mark_date else ""
            # The RPC supersedes the disk scan for this conversation: drop its DB-sourced keys so
            # nothing double-counts. RPC counts per generation, disk per step, so never gate
            # this on a record-count comparison.
            # → tests/test_cli_usage.py::test_rpc_supersedes_legacy_db_entries
            for key in db_keys_by_stem.pop(cascade_id, ()):
                del entries[key]
                changed = True
                entries_mutated = True
            for rec in records:
                key = f"{cascade_id}#{rec['stepKey']}"
                rec_hour = rec.get("hour")
                if key in entries:
                    stored = entries[key]
                    # No hour means the stored date was a stand-in, not the generation's.
                    if rec_hour is not None and stored.get("h") is None:
                        stored["h"] = rec_hour
                        if rec["date"]:
                            stored["d"] = rec["date"]
                        stored.pop(_DATED_FROM_MODIFIED, None)
                        changed = True
                        entries_mutated = True
                    # Re-resolve the model when the mapping has improved: a placeholder unknown
                    # at capture time fell back to a family default. Heal it in place (keeps
                    # date/hour/tokens — only the pricing/breakdown name changes).
                    # Upgrade-only: with no live display name (GetAvailableModels failed, or the
                    # id left the picker) never replace a stored name with the family fallback.
                    # → tests/test_cli_usage.py::test_heal_never_downgrades_stored_name_when_lookup_fails
                    fixed = rec.get("model_display") or ""
                    if not fixed and not entries[key].get("model"):
                        fixed = _rpc_model_pricing_key(rec["model_placeholder"], rec["api_provider"])
                    if fixed and entries[key].get("model") != fixed:
                        entries[key]["model"] = fixed
                        changed = True
                        entries_mutated = True
                    enum = _placeholder_enum(rec["model_placeholder"])
                    if enum is not None and entries[key].get("me") != enum:
                        entries[key]["me"] = enum
                        changed = True
                        entries_mutated = True
                    continue
                sk = str(rec["stepKey"])
                slot = _floor_slot(cascade_id, sk)
                if slot and slot[1] <= new_pruned.get(slot[0], -1):
                    continue  # no newer than one already past the horizon
                date = rec["date"] or mark_date or today_iso
                on_disk = disk_time(cascade_id, sk) if rec_hour is None else None
                if on_disk == "unasked":
                    deferred.add(cascade_id)
                    continue
                if isinstance(on_disk, tuple):
                    date, rec_hour = on_disk
                if date < cutoff:
                    if slot:
                        new_pruned[slot[0]] = max(new_pruned.get(slot[0], -1), slot[1])
                    continue
                entry = {
                    "d": date,
                    "u": rec["u"],          # uncached input
                    "c": rec["c"],          # cached input (read)
                    "o": rec["o"],          # total output (thinking + response)
                    # Exact picker name when the live GetAvailableModels lookup had it;
                    # enum-map / family-fallback pricing key otherwise.
                    "model": (rec.get("model_display")
                              or _rpc_model_pricing_key(rec["model_placeholder"], rec["api_provider"])),
                }
                # Keep the RAW enum too: when "model" is a family fallback (placeholder
                # unknown at capture), a later _MODEL_ENUM_NAMES addition re-attributes
                # this entry at summary time — no re-query needed (enum map wins there).
                enum = _placeholder_enum(rec["model_placeholder"])
                if enum is not None:
                    entry["me"] = enum
                if rec_hour is not None:
                    entry["h"] = rec_hour
                else:
                    entry[_DATED_FROM_MODIFIED] = _DISK_TIME_ATTEMPTS if on_disk == "final" else 1
                entries[key] = entry
                changed = True
                entries_mutated = True

        # 2) On-disk trajectory DBs — fallback for conversations the RPC didn't cover. Skip any
        # conversation the RPC owns now or owned on a prior run (its ``<id>#…`` entries persist).
        # rsplit, not split: keys are "<cascadeId>#<stepKey>" and stepKey never contains
        # '#', so the LAST '#' is always the real separator — rsplit recovers the full cascade id
        # even in the (pathological) case where a cascade id itself contains a '#'.
        # First-scan backdating gates (colon_stems, at_stems) are snapshotted once per run: a
        # stem with NO prior entries of a shape is a backlog ingest, dated to the DB file mtime
        # (stamping ``today`` would inflate "Today"); once it has some, new records are genuinely
        # new. Built lazily on the first DB that misses the scan memo or triggers a CLI flip so
        # warm zero-change refreshes skip indexing ``entries`` entirely.
        rpc_stems = rpc_covered | hash_stems
        disk_indexes: tuple[
            dict[str, list[str]], set[str], set[str], dict[str, set[str]]
        ] | None = None

        def _ensure_disk_indexes() -> tuple[
            dict[str, list[str]], set[str], set[str], dict[str, set[str]]
        ]:
            nonlocal disk_indexes
            if disk_indexes is None:
                disk_indexes = _build_disk_scan_indexes(entries)
            return disk_indexes
        # Per-DB scan memo (additive ledger key, rides the .bak mirror): skip BOTH passes
        # for a DB whose content signature (_db_signature: main + -wal mtime_ns/size)
        # matches its last COMPLETE scan (rows that never create entries can't be skipped
        # by the key-in-entries dedup). Fail-open by design: stat/sqlite errors, deadline expiry, and ownership flips
        # all leave the DB un-memoized, so the failure direction is always "rescan".
        old_memo = ledger.get("dbScanned")
        old_memo = old_memo if isinstance(old_memo, dict) else {}
        seen_memo: dict[str, str] = {}
        visited_stems: set[str] = set()
        for conv_dir in ANTIGRAVITY_CONVERSATION_DIRS:
            if deadline_passed(deadline):
                break
            if not conv_dir.is_dir():
                continue
            for db_path in conv_dir.glob("*.db"):
                if deadline_passed(deadline):
                    break
                stem = db_path.stem
                visited_stems.add(stem)
                force_scan = False
                if stem in rpc_stems:
                    # A server that could not be listed this run may be serving this very
                    # cascade if its DB was written since that server started; with no start
                    # time (or a deadline-cut listing) nothing proves the session is gone.
                    # → tests/test_antigravity_ledger_integrity.py::test_cli_stem_does_not_flip_on_a_failed_listing
                    # → tests/test_antigravity_ledger_integrity.py::test_finished_cli_session_flips_past_an_unlistable_agy
                    if (conv_dir.parent.name != "antigravity-cli"
                            or stem in live_marks or stem in rpc_covered
                            or stem in harvest.listed or not harvest.listing_complete
                            or (harvest.unlisted_since is not None
                                and _db_last_write(db_path) >= harvest.unlisted_since)):
                        continue  # RPC is authoritative for this conversation
                    # ...but a CLI cascade NOT listed by any live language server can
                    # never be re-harvested: agy's RPC server is in-process and died
                    # with the session, while the session's tail generations (anything
                    # after the last in-session refresh) kept landing in this DB's
                    # steps rows — which for CLI DBs carry COMPLETE usage, unlike
                    # desktop 2.0. Flip ownership back to disk: purge the '#' entries
                    # and rescan fresh below ('#' and ':' must never coexist for a stem
                    # — double-count). The stale watermark drops in the merge below
                    # (stem no longer '#'-entry-bearing). If agy later resumes this
                    # exact conversation, the RPC re-harvest purges ':' and takes the
                    # stem back — ownership follows liveness. The rescan dates each row by
                    # its own step timestamp, so the session keeps its real days.
                    hash_keys_by_stem = _ensure_disk_indexes()[0]
                    for key in hash_keys_by_stem.pop(stem, ()):
                        del entries[key]
                        changed = True
                        entries_mutated = True
                    # The ledger's ':' keys were purged when the RPC took over, so a
                    # scan memo from the disk-owned era may still match the unchanged
                    # file — honoring it would skip the rescan and lose the stem.
                    force_scan = True
                sig = _db_signature(db_path)
                if sig and not force_scan and old_memo.get(stem) == sig:
                    seen_memo[stem] = sig
                    continue
                _, colon_stems, at_stems, seen_gen_idx_by_stem = _ensure_disk_indexes()
                db_ok = True   # any sqlite failure below blocks this run's memo
                # A row carries its own step timestamp (_pb_step_secs) and is dated by it.
                # Without one: today for a stem already holding ':' entries, else the DB
                # mtime (a first-scan backlog, mirroring the gen pass below).
                if stem in colon_stems:
                    steps_date = today_iso
                else:
                    try:
                        steps_date = dt.date.fromtimestamp(db_path.stat().st_mtime).isoformat()
                    except OSError:
                        steps_date = today_iso
                    if steps_date < cutoff:
                        continue  # whole-DB backlog already past the prune horizon (see above)
                # Read indices only, drop seen keys, fetch ONLY unseen blobs (see _read_rows).
                # Rows at or below the stem's highest pruned index were pruned for age (or
                # are older still): they never come back as new.
                # → tests/test_antigravity_ledger_integrity.py::test_pruned_steps_rows_are_not_reingested
                pruned_floor = old_pruned.get(stem, -1)
                new_idx = []
                try:
                    new_idx = [i for (i,) in _read_rows(
                        db_path, "SELECT idx FROM steps WHERE metadata IS NOT NULL")
                        if f"{stem}:{i}" not in entries
                        and not (isinstance(i, int) and i <= pruned_floor)]
                except sqlite3.Error:
                    db_ok = False

                for j in range(0, len(new_idx), 400):  # chunk to stay under SQLite's variable limit
                    if deadline_passed(deadline):
                        break
                    chunk = new_idx[j:j + 400]
                    placeholders = ",".join("?" * len(chunk))
                    chunk_rows = []
                    try:
                        chunk_rows = _read_rows(
                            db_path, f"SELECT idx, metadata FROM steps WHERE idx IN ({placeholders})", chunk)
                    except sqlite3.Error:
                        db_ok = False  # couldn't read -> never memo a possibly-partial scan

                    for idx, blob in chunk_rows:
                        if not isinstance(blob, (bytes, bytearray)):
                            continue
                        raw = bytes(blob)
                        # A steps row can repeat one request's usage record (field 9 plus an
                        # exact copy at 28.2); dedupe first so it counts once and stays one call.
                        found = _dedupe_usage_records(_pb_find_usage(raw))
                        if not found:
                            continue
                        step_secs = _pb_step_secs(raw)
                        row_date = (_local_iso(step_secs) if step_secs else None) or steps_date
                        if row_date < cutoff:
                            if isinstance(idx, int):
                                new_pruned[stem] = max(new_pruned.get(stem, -1), idx)
                            continue
                        entries[f"{stem}:{idx}"] = {
                            "d": row_date,
                            "u": sum(vd.get(USAGE_INPUT, 0) for vd in found),
                            "c": sum(vd.get(USAGE_CACHED, 0) for vd in found),
                            "o": sum(vd.get(USAGE_OUTPUT, 0) for vd in found),
                            "t": sum(vd.get(USAGE_THOUGHTS, 0) for vd in found),
                            "x": sum(vd.get(USAGE_RESPONSE, 0) for vd in found),  # o = t + x
                            "me": _dominant_enum(found),  # model enum (for per-model pricing)
                        }
                        if len(found) > 1:
                            # Several distinct records summed into one entry: no single call's
                            # size is known, so the cost summary bills it at the base rates.
                            entries[f"{stem}:{idx}"]["n"] = len(found)
                        changed = True
                        entries_mutated = True

                # CLI DBs: STOP after the steps pass (their gen_metadata rows are exact 2x
                # duplicates of the steps usage — see CLAUDE.md "Antigravity CLI (agy) capture").
                if conv_dir.parent.name == "antigravity-cli":
                    if db_ok and sig and not deadline_passed(deadline):
                        seen_memo[stem] = sig  # steps pass IS the complete scan here
                    continue

                # Post-2.0 ``gen_metadata`` pass for the SAME DB. Marker-26 usage records
                # live ONLY here (after 2.0 the steps rows carry no usage); the 24-marked records
                # that also appear here duplicate the steps scan above, so we gate strictly on
                # marker 26. Keys "<stem>@<idx>.<gi>" (idx.generation-index) are disjoint from steps
                # "<stem>:<idx>" and RPC "<stem>#…". Same discipline: indices first, then only unseen blobs.
                # Dating: uses EMBEDDED protobuf timestamps (via _pb_generations) so re-scanning a
                # file never re-stamps old generations as "today". Generations missing a timestamp
                # fall back to DB file mtime (old pre-2.0 blobs, expected to be rare).
                gnew_idx = []
                seen_gen_idx = seen_gen_idx_by_stem.get(stem, set())
                try:
                    gnew_idx = [i for (i,) in _read_rows(
                        db_path, "SELECT idx FROM gen_metadata WHERE data IS NOT NULL")
                        if str(i) not in seen_gen_idx]
                except sqlite3.Error as err:
                    # Table absent on pre-2.0 DBs -> nothing to ingest here (a stable
                    # fact about the content, safe to memo). Any OTHER failure (e.g.
                    # SQLITE_BUSY) means a possibly-partial read -> block the memo.
                    if "no such table" not in str(err):
                        db_ok = False

                try:
                    mtime_fallback_date = dt.date.fromtimestamp(db_path.stat().st_mtime).isoformat()
                except OSError:
                    mtime_fallback_date = today_iso

                for j in range(0, len(gnew_idx), 400):
                    if deadline_passed(deadline):
                        break
                    chunk = gnew_idx[j:j + 400]
                    placeholders = ",".join("?" * len(chunk))
                    chunk_rows = []
                    try:
                        chunk_rows = _read_rows(
                            db_path, f"SELECT idx, data FROM gen_metadata WHERE idx IN ({placeholders})", chunk)
                    except sqlite3.Error:
                        db_ok = False

                    for idx, blob in chunk_rows:
                        if not isinstance(blob, (bytes, bytearray)):
                            continue
                        raw = bytes(blob)
                        all_gens = _pb_generations(raw, require_timestamp=False)
                        gens = [g for g in all_gens if g["secs"] is not None]
                        if not gens:
                            # Undated blob. Reuse the structural read without the
                            # timestamp requirement (field-4 records only, marker 26 — the
                            # 24-records here duplicate the steps scan). Only an unknown layout
                            # falls to the recursive scan, which sees every record TWICE (field 4
                            # + its field-17.2 copy), so exact duplicates are dropped first.
                            undated = [g for g in all_gens if g.get("mk") == 26]
                            if undated:
                                found = [{1: g["me"], 2: g["u"], 3: g["o"], 5: g["c"]} for g in undated]
                            else:
                                found = _dedupe_usage_records(_pb_find_usage(raw, marker=26))
                            if not found:
                                continue
                            # today_iso for a stem that already has "@" entries (genuinely new
                            # blob); the DB mtime for a first-scan backlog ingest.
                            gen_date = today_iso if stem in at_stems else mtime_fallback_date
                            if gen_date >= cutoff:
                                # One entry per record (same key shape as the dated path) so
                                # each is one call that can pick its own prompt-length tier.
                                for gi, vd in enumerate(found):
                                    key = f"{stem}@{idx}.{gi}"
                                    if key in entries:
                                        continue
                                    entries[key] = {
                                        "d": gen_date,
                                        "u": vd.get(USAGE_INPUT, 0),
                                        "c": vd.get(USAGE_CACHED, 0),
                                        "o": vd.get(USAGE_OUTPUT, 0),
                                        "me": vd.get(USAGE_MODEL, 0),
                                    }
                                    seen_gen_idx_by_stem.setdefault(stem, set()).add(str(idx))
                                    changed = True
                                    entries_mutated = True
                            continue
                        # gi counts every dated generation, so keys stay stable; only
                        # marker 26 is ingested (a 24-record duplicates a steps row).
                        # → tests/test_antigravity_ledger_integrity.py::test_dated_marker24_generation_is_not_ingested
                        for gi, gen in enumerate(gens):
                            if gen["mk"] != 26:
                                continue
                            stamped = _local_iso(gen["secs"])
                            if stamped is None or stamped < cutoff:
                                continue
                            key = f"{stem}@{idx}.{gi}"
                            if key in entries:
                                continue
                            entries[key] = {
                                "d": stamped,
                                "u": gen["u"],
                                "c": gen["c"],
                                "o": gen["o"],
                                "me": gen["me"],
                            }
                            seen_gen_idx_by_stem.setdefault(stem, set()).add(str(idx))
                            changed = True
                            entries_mutated = True

                # Both passes completed cleanly within budget -> memo this content state.
                if db_ok and sig and not deadline_passed(deadline):
                    seen_memo[stem] = sig

        # Persist the scan memo (change-gated like rpcWatermarks). After a COMPLETE scan,
        # seen_memo is authoritative (memos of deleted DBs and RPC-owned stems drop out);
        # after a deadline-cut partial scan, carry unvisited DBs' old memos forward — their
        # signatures still describe their last complete scan, and dropping them would force
        # a pointless rescan AND churn a ledger write on every partial run.
        scan_complete = not deadline_passed(deadline)
        new_memo = seen_memo if scan_complete else {**old_memo, **seen_memo}
        if new_memo != old_memo:
            ledger["dbScanned"] = new_memo
            changed = True

        # Prune entries past the retention horizon (``cutoff``, computed before the scan) and
        # collect post-prune stem sets in one pass; zero-mutation runs with nothing expired
        # reuse the stem sets from the pre-merge scan.
        keyed_stems: set[str] = set()
        if entries_mutated or has_expired:
            expired_keys: list[str] = []
            stems_with_entries: set[str] = set()
            for key, e in entries.items():
                if e.get("d", "") < cutoff:
                    expired_keys.append(key)
                    sep = ":" if ":" in key else "#" if "#" in key else None
                    if sep:
                        stem, idx_str = key.rsplit(sep, 1)
                        slot = _floor_slot(stem, idx_str)
                        if slot and (sep == "#" or slot[0] == stem):
                            new_pruned[slot[0]] = max(new_pruned.get(slot[0], -1), slot[1])
                    continue
                has_colon = ":" in key
                if "#" in key:
                    h_stem = key.rsplit("#", 1)[0]
                    stems_with_entries.add(h_stem)
                    if scan_complete and not has_colon:
                        keyed_stems.add(h_stem)
                if scan_complete and has_colon:
                    keyed_stems.add(key.rsplit(":", 1)[0])
            if expired_keys:
                for key in expired_keys:
                    del entries[key]
                changed = True
        else:
            stems_with_entries = hash_stems
            if scan_complete:
                if has_colon_and_hash:
                    keyed_stems = {k.rsplit(":" if ":" in k else "#", 1)[0]
                                   for k in entries if ":" in k or "#" in k}
                else:
                    keyed_stems = colon_keyed_stems | hash_stems
        # A complete scan drops the floors of conversations that are gone; a cut one keeps
        # them all.
        if scan_complete:
            alive = visited_stems | keyed_stems | harvest.listed
            new_pruned = {k: v for k, v in new_pruned.items() if k.removesuffix("#g") in alive}
        if new_pruned != old_pruned:
            ledger[_STEPS_PRUNED] = new_pruned
            changed = True

        # Merge + prune watermarks AFTER the entry prune: keep marks only for cascades live
        # this run or with persisted ``#`` entries. The ``new_marks != marks`` gate is
        # load-bearing (tests/test_rpc_watermarks.py::test_no_write_churn_when_marks_identical).
        new_marks = {k: v for k, v in marks.items() if k in stems_with_entries}
        new_marks.update((k, v) for k, v in live_marks.items() if k not in deferred)
        if new_marks != marks:
            ledger["rpcWatermarks"] = new_marks
            changed = True

        # Learned model display names (additive, change-gated like rpcWatermarks/dbScanned):
        # GetAvailableModels' displayName is the exact picker wording for a model enum this
        # codebase hasn't been hand-taught yet (_MODEL_ENUM_NAMES) — remembering it here means
        # a disk-scan entry with that enum heals from "Model M<N>" to the real name on the very
        # next refresh after Antigravity was open, with no code update required. Once learned,
        # a name is never pruned (unlike watermarks/scan-memos, there's no staleness concern for
        # a handful of small strings); a later run CAN overwrite one if the picker's wording
        # itself changes. Placeholder-string keys are converted to the same enum space
        # _MODEL_ENUM_NAMES uses (1000 + N) so both sources are looked up identically.
        old_learned = ledger.get("learnedModelNames")
        if not isinstance(old_learned, dict):
            old_learned = {}
        new_learned = dict(old_learned)
        for placeholder, display_name in learned_placeholders.items():
            enum = _placeholder_enum(placeholder)
            if enum is not None and display_name:
                new_learned[str(enum)] = display_name
        if new_learned != old_learned:
            ledger["learnedModelNames"] = new_learned
            changed = True

        if changed:
            _save_antigravity_ledger(ledger)

        return ledger
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


# Per-MTok prices for models neither the LiteLLM catalog nor pricing_data's embedded
# _FALLBACK_PRICING carries. gpt-oss is an open-weights model whose hosted rates are
# far below the Pro fallback, so without this it would be badly overstated. Keys are normalised (lowercase, hyphenated) pricing keys. A published rate
# belongs in _FALLBACK_PRICING instead: its rows are always merged into the active
# pricing, so the same key here would never be read.
_EXTRA_MODEL_PRICES: dict[str, dict[str, float]] = {
    "gpt-oss-120b": {"input": 0.15, "cache_read": 0.075, "output": 0.60},
    "gpt-oss-20b": {"input": 0.05, "cache_read": 0.025, "output": 0.20},
    "gpt-oss": {"input": 0.15, "cache_read": 0.075, "output": 0.60},
}

# The RPC reports a model as MODEL_PLACEHOLDER_M<N>, where the protobuf model enum == 1000 + N
# (M133->1133, M26->1026, M16->1016).
def _placeholder_enum(placeholder: str) -> int | None:
    """``MODEL_PLACEHOLDER_M<N>`` -> protobuf model enum ``1000 + N`` (None if unparseable)."""
    if "_M" in str(placeholder):
        try:
            return 1000 + int(str(placeholder).rsplit("_M", 1)[1])
        except ValueError:
            return None
    return None


# Legacy ledger model strings -> exact picker names ("gemini-3-pro" mislabels M16 =
# Gemini 3.1 Pro (High); the picker has no "Gemini 3 Pro"). Applied on every ledger update
# so old ledgers / .bak restores converge; me-bearing entries resolve via the enum map anyway.
# NOT here: "gemini-3.1-pro" — it is the CURRENT unknown-Gemini fallback string
# (_rpc_model_pricing_key), so migrating it would morph honest unknowns into a
# specific effort claim; its old enum-1036 entries resolve via "me" regardless.
# ("claude-opus-4-6" doubles as the unknown-Anthropic fallback, but every variant
# groups/prices as Claude either way, and the mapping has real pre-06-09 targets.)
_LEGACY_MODEL_STRINGS: dict[str, str] = {
    "gemini-3-pro": "Gemini 3.1 Pro (High)",
    "gemini-3.5-flash": "Gemini 3.5 Flash",
    "gemini-3-flash": "Gemini 3 Flash",
    "claude-opus-4-6": "Claude Opus 4.6 (Thinking)",
}

# EXACT Antigravity model-picker display names keyed by protobuf model enum. The breakdown
# shows these verbatim; pricing strips the effort parenthetical (_normalize_model_name), so
# "Gemini 3.5 Flash (High)" still prices as gemini-3.5-flash.
_MODEL_ENUM_NAMES: dict[int, str] = {
    # Sub-1000 enums: raw protobuf model ids from older / utility API paths (not the
    # 1000+N MODEL_PLACEHOLDER_M<N> convention). 330 is observed as a flash-lite-tier
    # utility model (lighter than Flash, no effort variants); named to mirror the
    # flash-lite naming used for 1050 so the breakdown groups them consistently.
    330:  "Gemini Flash Lite",
    1016: "Gemini 3.1 Pro (High)",
    1018: "Gemini 3 Flash",
    1020: "Gemini 3.5 Flash (Medium)",
    1021: "Gemini 3.1 Flash Image",
    1026: "Claude Opus 4.6 (Thinking)",
    1035: "Claude Sonnet 4.6 (Thinking)",
    1036: "Gemini 3.1 Pro (Low)",
    1037: "Gemini 3.1 Pro (High)",
    1050: "Gemini 3.1 Flash Lite",
    1071: "Gemini 3.6 Flash (High)",
    1072: "Gemini 3.6 Flash (Medium)",
    1073: "Gemini 3.6 Flash (Low)",
    1132: "Gemini 3.5 Flash (High)",
    1133: "Gemini 3.5 Flash",  # retired pre-effort-split 3.5 Flash id; effort unknowable
    1187: "Gemini 3.5 Flash (Low)",
    1198: "Gemini 3.5 Flash Lite",
    # Gemini 3.6 Flash effort trio (M264/M265/M266).
    1264: "Gemini 3.6 Flash (High)",
    1265: "Gemini 3.6 Flash (Medium)",
    1266: "Gemini 3.6 Flash (Low)",
    1277: "Gemini 3.5 Flash Lite",
    # Gemini 3.7 Flash (M298-M300) and 3.8 Flash (M318-M320) effort trios.
    1298: "Gemini 3.7 Flash (High)",
    1299: "Gemini 3.7 Flash (Medium)",
    1300: "Gemini 3.7 Flash (Low)",
    1318: "Gemini 3.8 Flash (High)",
    1319: "Gemini 3.8 Flash (Medium)",
    1320: "Gemini 3.8 Flash (Low)",
    1322: "Gemini 3.8 Flash",  # TieredModelConfig MODEL_TIER_FLASH subagent model (M322 -> gemini-3.8-flash-tiered)
    1400: "Claude Opus 5.5 (Low)",
    1401: "Claude Opus 5.5 (Medium)",
    1402: "Claude Opus 5.5 (High)",
    1403: "Claude Sonnet 5.5 (Low)",
    1404: "Claude Sonnet 5.5 (Medium)",
    1405: "Claude Sonnet 5.5 (High)",
    1417: "Gemini 4 Argon (High)",
    1418: "Gemini 4 Argon (Medium)",
    1419: "Gemini 4 Argon (Low)",
    # Gemini Carbon (M427/M437/M438; live picker omits the generation number).
    1427: "Gemini Carbon (High)",
    1437: "Gemini Carbon (Medium)",
    1438: "Gemini Carbon (Low)",
    1461: "Gemini 4 Hydrogen (High)",
    1462: "Gemini 4 Hydrogen (Medium)",
    1463: "Gemini 4 Hydrogen (Low)",
    1464: "Gemini 4 Hydrogen (XHigh)",
    1465: "Gemini 4 Neon (Low)",
    1466: "Gemini 4 Neon (Medium)",
    1467: "Gemini 4 Neon (High)",
    1468: "Gemini 4 Neon (XHigh)",
    1470: "Nano Banana 3",
    1525: "Gemini Hydrogen (High)",
    1526: "Gemini Hydrogen (Medium)",
    1527: "Gemini Hydrogen (Low)",
    1528: "Gemini Hydrogen (XHigh)",
    1530: "Gemini Hydrogen (High)",
    1531: "Gemini Hydrogen (XHigh)",
    1532: "Gemini Neon (High)",
    1533: "Gemini Neon (Medium)",
    1534: "Gemini Neon (Low)",
    1535: "Gemini Neon (XHigh)",
    1537: "Orchestrator (Neon)",
    1556: "Gemini Helium (High)",
    1557: "Gemini Helium (Medium)",
    1558: "Gemini Helium (Low)",
    1559: "Gemini Helium (XHigh)",
    1561: "Gemini Helium (High)",
    1562: "Gemini Helium (XHigh)",
    1667: "Orchestrator (Carbon)",
    1669: "Gemini Helium (Orchestrator)",
    1681: "Orchestrator (Argon)",
}


def _resolve_model_key(e: dict[str, Any], learned: dict[int, str] | None = None) -> str | None:
    """The model name a ledger entry resolves to, shared by display and pricing so the
    breakdown never names one model while the cost is computed for another.

    Order: the static, hand-curated ``_MODEL_ENUM_NAMES`` (freshest knowledge: an RPC entry
    whose placeholder was unknown at capture stores a family-fallback ``model`` plus the raw
    ``me``, and heals once the enum is mapped); then ``learned`` (names captured live from
    GetAvailableModels, persisted as the ledger's ``learnedModelNames``); then the entry's
    own ``model`` string (CLI/RPC entries carry one). ``None`` when none resolve. Both tables
    are int-keyed, so a non-int ``me`` simply misses them.
    """
    me = e.get("me")
    name = None
    if isinstance(me, int):
        name = _MODEL_ENUM_NAMES.get(me) or (learned or {}).get(me)
    return name or e.get("model") or None


def _resolve_model_display(e: dict[str, Any], learned: dict[int, str] | None = None) -> str:
    """DISPLAY name for a ledger entry: ``_resolve_model_key``, else a self-documenting
    "Model M<N>" when ``me`` fits the MODEL_PLACEHOLDER_M<N> convention (enum = 1000 + N) —
    a model used ahead of both the static table and a live-learned name stays identifiable
    instead of vanishing into a generic bucket — else "Unknown" (no ``me``, or one outside
    that convention, e.g. a legacy pre-2026-06 raw protobuf enum)."""
    name = _resolve_model_key(e, learned)
    if name:
        return name
    me = e.get("me")
    if isinstance(me, int) and me >= 1000:
        return f"Model M{me - 1000}"
    return "Unknown"


def _rpc_model_pricing_key(placeholder: str, api_provider: str) -> str:
    """Resolve a language-server RPC generation's pricing key from its
    ``MODEL_PLACEHOLDER_M<N>`` id and ``apiProvider``.

    The placeholder number maps to the protobuf model enum as ``enum = 1000 + N``,
    so a known placeholder resolves through ``_MODEL_ENUM_NAMES``. When the
    placeholder is new/unknown, fall back by provider family so the model is still
    priced in the right ballpark (and is never silently treated as Gemini Pro when
    it is actually Claude/GPT). Extend ``_MODEL_ENUM_NAMES`` as new ids appear.
    """
    enum = _placeholder_enum(placeholder)
    if enum is not None and enum in _MODEL_ENUM_NAMES:
        return _MODEL_ENUM_NAMES[enum]
    ap = str(api_provider).upper()
    if "ANTHROPIC" in ap:
        return "claude-opus-4-6"
    if "OPENAI" in ap or "GPT" in ap:
        return "gpt-oss"
    # "Gemini 3 Pro" never existed in the picker — the honest unknown-Gemini ballpark
    # is the Pro family key (prices as Pro, displays as "Gemini 3.1 Pro").
    return "gemini-3.1-pro"


# Antigravity lists orchestrator aliases as "Orchestrator (<Model>)", where the
# parenthetical names the underlying model rather than reasoning effort.
_ORCHESTRATOR_MODEL_RE = re.compile(r"^orchestrator\s*\(([^)]+)\)$", re.IGNORECASE)
_ORCHESTRATOR_PRICING_KEYS = {
    "argon": "gemini-4-argon",
    "carbon": "gemini-carbon",
    "helium": "gemini-helium",
    "hydrogen": "gemini-hydrogen",
    "neon": "gemini-neon",
}


@functools.lru_cache(maxsize=128)
def _normalize_model_name(name: str) -> str:
    """Map a model *display* name to a pricing-catalog key.

    "Gemini 3.5 Flash (High)" -> "gemini-3.5-flash"; "Gemini 3.1 Pro (High)" -> "gemini-3.1-pro".
    Drops the reasoning-effort parenthetical, lowercases, and hyphenates spaces.
    Orchestrator aliases unwrap to their underlying Gemini model key so pricing stays exact.
    """
    raw = str(name).strip()
    m = _ORCHESTRATOR_MODEL_RE.match(raw)
    if m:
        inner = m.group(1).strip().lower()
        if inner in _ORCHESTRATOR_PRICING_KEYS:
            return _ORCHESTRATOR_PRICING_KEYS[inner]
    s = re.sub(r"\(.*?\)", "", raw).strip().lower()
    return re.sub(r"\s+", "-", s)


def _model_family(name: Any) -> str:
    """Collapse a resolved model name to its breakdown DISPLAY family.

    The cost breakdown and per-bucket tooltips group effort/thinking variants
    together: "Gemini 3.1 Pro (High)" and "(Low)" both read "Gemini 3.1 Pro",
    every Claude variant reads "Claude", every GPT/OpenAI variant reads "GPT".
    Pricing is unaffected — cost_of/_prices_for resolve the exact per-entry
    name BEFORE this grouping, so Opus vs Sonnet (etc.) still bill correctly.
    """
    raw = str(name or "").strip()
    orch = _ORCHESTRATOR_MODEL_RE.match(raw)
    if orch:
        inner = orch.group(1).strip()
        if inner.lower() in _ORCHESTRATOR_PRICING_KEYS:
            return f"Orchestrator ({inner.capitalize()})"
    s = re.sub(r"\(.*?\)", "", raw).strip()
    low = s.lower()
    if not s or low == "unknown":
        return "Unknown"
    if "claude" in low:
        return "Claude"
    if "gpt" in low or "openai" in low:
        return "GPT"
    if "gemini" in low:
        # Hyphenated pricing-key fallbacks read like the picker: "gemini-3.1-pro"
        # -> "Gemini 3.1 Pro" (version dots survive, words title-case).
        words = low.replace("-", " ").split()
        return " ".join(w if w[0].isdigit() else w.capitalize() for w in words)
    return s


def _merge_antigravity_entries(
    ledger: dict[str, Any],
) -> tuple[dict[str, Any], dict[int, str]]:
    """Extract learned model names and merge ledger entries with non-overlapping CLI entries."""
    # Live-learned model names (see update_antigravity_token_ledger) — keys are the enum-as-str
    # form persisted to JSON; convert back to int to match _MODEL_ENUM_NAMES / entry["me"].
    # Malformed keys (should never happen — we write them ourselves) are skipped, not fatal.
    learned_raw = ledger.get("learnedModelNames")
    learned_names: dict[int, str] = {}
    if isinstance(learned_raw, dict):
        for k, v in learned_raw.items():
            try:
                learned_names[int(k)] = str(v)
            except (TypeError, ValueError):
                continue
    # Merge the trajectory ledger with the agy statusLine push; key namespaces are disjoint
    # ("<db_stem>:<idx>" vs "cli:<session>"). A statusLine entry is the session's CUMULATIVE
    # total, so ledger coverage of the same stem supersedes it (else the session counts twice);
    # it stays the only record for the encrypted .pb era and sessions whose DB never appears.
    raw_ledger_entries = ledger.get("entries")
    ledger_entries: dict[str, Any] = raw_ledger_entries if isinstance(raw_ledger_entries, dict) else {}
    cli = _load_usage_file(ANTIGRAVITY_CLI_USAGE_PATH)
    raw_cli_entries = cli.get("entries")
    cli_raw: dict[str, Any] = raw_cli_entries if isinstance(raw_cli_entries, dict) else {}
    if not cli_raw:
        return ledger_entries, learned_names
    if ledger_entries and any(k.startswith("cli:") for k in cli_raw):
        covered_stems = {
            k.rsplit(sep, 1)[0]
            for k in ledger_entries
            for sep in ("#", "@", ":")
            if sep in k
        }
        cli_entries = {
            k: v
            for k, v in cli_raw.items()
            if not (k.startswith("cli:") and k[4:] in covered_stems)
        }
    else:
        cli_entries = cli_raw
    if not cli_entries:
        return ledger_entries, learned_names
    if not ledger_entries:
        return cli_entries, learned_names
    return {**ledger_entries, **cli_entries}, learned_names


_AntigravityRateTriple = tuple[float, float, float]


class _AntigravityResolvedRates(NamedTuple):
    """Per-MTok ``(input, cache_read, output)`` rates resolved once per ``(norm_key, day)``."""

    base: _AntigravityRateTriple
    long: _AntigravityRateTriple | None
    threshold: float
    is_estimated: bool


class _AntigravityAggregatedGroup(NamedTuple):
    """One priced token-lane group summed across entries sharing day, hour, model, and tier."""

    day: str
    hour: int | None
    norm_key: str | None
    family: str
    u: int
    c: int
    o: int
    cost: float
    u_cost: float
    o_cost: float
    c_cost: float
    is_estimated: bool


def _extract_antigravity_rates(p: dict[str, Any]) -> _AntigravityRateTriple:
    return (
        float(p.get("input", 0.0) or 0.0),
        float(p.get("cache_read", 0.0) or 0.0),
        float(p.get("output", 0.0) or 0.0),
    )


class _AntigravityEntryPricer:
    """Call-local rate resolver for Antigravity ledger and CLI entries.

    Instantiate fresh per summary/query so ``learned_names`` and catalog lookups
    never leak stale values across refreshes.
    """

    def __init__(self, learned_names: dict[int, str], *, track_estimated: bool = False) -> None:
        self._learned_names = learned_names
        self._track_estimated = track_estimated
        self._default_cache: dict[str | None, dict[str, Any]] = {}
        self._rate_cache: dict[tuple[str | None, str | None], _AntigravityResolvedRates] = {}

    def rates_for(self, norm_key: str | None, day: str | None) -> _AntigravityResolvedRates:
        cache_key = (norm_key, day)
        cached = self._rate_cache.get(cache_key)
        if cached is not None:
            return cached
        default_prices = self._default_cache.get(day)
        if default_prices is None:
            default_prices = self._default_cache[day] = model_pricing("gemini-3.1-pro", day)
        if not norm_key:
            chosen = default_prices
            is_estimated = False
        else:
            # Try the family's own version spelling first: Gemini keeps the dot
            # ("gemini-3.5-flash") while Claude uses hyphens ("claude-opus-5-5"). The catalog
            # also matches substrings, so the other spelling would land on an older row
            # ("claude-opus-5.5" contains "claude-opus-5") before the exact one is tried.
            # First candidate with a real input rate wins; else default.
            # → tests/test_antigravity_ledger_integrity.py::test_claude_5_5_prices_from_its_own_row
            spellings = [norm_key, norm_key.replace(".", "-")]
            if "claude" in norm_key:
                spellings.reverse()
            chosen = default_prices
            is_estimated = self._track_estimated
            for cand in spellings:
                p = model_pricing(cand, day)
                if p.get("input"):
                    chosen = p
                    if self._track_estimated:
                        is_estimated = not has_catalog_price(cand)
                    break
                if cand in _EXTRA_MODEL_PRICES:  # catalog miss -> our estimate (e.g. gpt-oss)
                    chosen = _EXTRA_MODEL_PRICES[cand]
                    break
        base = _extract_antigravity_rates(chosen)
        threshold = float(chosen.get("long_context_threshold") or 0.0)
        if threshold > 0.0:
            long_rates: _AntigravityRateTriple | None = _extract_antigravity_rates(
                prompt_tier_prices(chosen, threshold + 1.0)
            )
        else:
            long_rates = None
        resolved = _AntigravityResolvedRates(base, long_rates, threshold, is_estimated)
        self._rate_cache[cache_key] = resolved
        return resolved


def _aggregate_antigravity_entries(
    entries: dict[str, Any],
    learned_names: dict[int, str],
    *,
    start_iso: str | None = None,
    end_iso: str | None = None,
    require_iso_day: bool = False,
    skip_zero_tokens: bool = False,
    hour_day: str | None = None,
    hour_since: str | None = None,
    track_estimated: bool = False,
) -> list[_AntigravityAggregatedGroup]:
    """Aggregate Antigravity entries into rate-cached token-lane groups and price each once.

    Each distinct ``(me, model)`` pair resolves its display family and normalized pricing key
    once per call; each distinct ``(norm_key, day)`` resolves its base/long rate tuple once.
    Every entry classifies its own prompt-length tier individually (``per_call`` entries with
    ``u + c > threshold``; cumulative ``cli:`` entries and multi-record ``n != 1`` rows bill
    at base rates) before integer token lanes ``(u, c, o)`` are summed per group.

    ``o`` is TOTAL output (thinking + response; ``t``/``x`` are subsets of ``o``) and ``c``
    is billed per entry across every key namespace — see
    ``tests/test_cli_usage.py::test_cache_read_billed_per_call_*``.
    """
    pricer = _AntigravityEntryPricer(learned_names, track_estimated=track_estimated)
    rates_for = pricer.rates_for
    # Display-name + normalized-key memo keyed on the only two fields resolution reads.
    # LOCAL to this call: learned_names changes between refreshes.
    model_cache: dict[tuple[Any, Any], tuple[str | None, str]] = {}
    # (d, norm_key, family) -> (rates, need_hour, base_target, long_target)
    # When need_hour is False, targets are [u, c, o, seen] lists; when True, 25-element
    # arrays indexed by hour 0..23 (and 24 for hourless entries).
    bucket_targets: dict[tuple[str, str | None, str], tuple[_AntigravityResolvedRates, bool, Any, Any]] = {}
    # Hot-loop cache: (me, model_raw, d_raw) -> (threshold, need_hour, base_target, long_target) | None
    slot_cache: dict[tuple[Any, Any, Any], tuple[float, bool, Any, Any] | None] = {}
    check_all_hours = hour_day is None and hour_since is None

    for key, e in entries.items():
        try:
            d_raw = e["d"]
            u = e["u"]
            c_tok = e["c"]
            o = e["o"]
        except (KeyError, TypeError):
            if not isinstance(e, dict):
                continue
            d_raw = e.get("d")
            u = e.get("u") or 0
            c_tok = e.get("c") or 0
            o = e.get("o") or 0

        me = e["me"] if "me" in e else None
        model_raw = e["model"] if "model" in e else None
        ck = (me, model_raw, d_raw)
        try:
            slot = slot_cache[ck]
        except KeyError:
            if d_raw is None:
                d_str = ""
            elif type(d_raw) is str:
                d_str = d_raw
            else:
                d_str = str(d_raw)
            if (
                (require_iso_day and len(d_str) != 10)
                or (start_iso is not None and d_str < start_iso)
                or (end_iso is not None and d_str > end_iso)
            ):
                slot_cache[ck] = None
                continue
            fk = (me, model_raw)
            try:
                norm_key, family = model_cache[fk]
            except KeyError:
                display = _resolve_model_display(e, learned=learned_names)
                has_resolved = (
                    (
                        display != "Unknown"
                        and not (isinstance(me, int) and me >= 1000 and display == f"Model M{me - 1000}")
                    )
                    or bool(isinstance(me, int) and (_MODEL_ENUM_NAMES.get(me) or learned_names.get(me)))
                    or bool(model_raw)
                )
                norm_key = _normalize_model_name(display) if has_resolved else None
                fam = _model_family(display)
                family = fam if type(fam) is str else str(fam)
                model_cache[fk] = (norm_key, family)
            bk = (d_str, norm_key, family)
            try:
                rates, need_hour, base_target, long_target = bucket_targets[bk]
            except KeyError:
                rates = rates_for(norm_key, d_str or None)
                need_hour = (
                    check_all_hours
                    or (hour_day is not None and d_str == hour_day)
                    or (hour_since is not None and d_str >= hour_since)
                )
                if need_hour:
                    base_target = [None] * 25
                    long_target = [None] * 25 if rates.threshold > 0.0 else None
                else:
                    base_target = [0, 0, 0, 0]
                    long_target = [0, 0, 0, 0] if rates.threshold > 0.0 else None
                bucket_targets[bk] = (rates, need_hour, base_target, long_target)
            slot = (rates.threshold, need_hour, base_target, long_target)
            slot_cache[ck] = slot
        if slot is None:
            continue

        threshold, need_hour, base_target, long_target = slot
        if u.__class__ is not int or c_tok.__class__ is not int or o.__class__ is not int:
            u = int(u or 0)
            c_tok = int(c_tok or 0)
            o = int(o or 0)
        if skip_zero_tokens and (u + c_tok + o) <= 0:
            continue
        # A ':' / '@' / '#' entry is one API call so it picks its own prompt-length tier.
        # Multi-record steps rows (n != 1) and cumulative 'cli:' session totals bill at base.
        if (
            threshold > 0.0
            and (u + c_tok) > threshold
            and (e["n"] if "n" in e else 1) == 1
            and not key.startswith("cli:")
        ):
            target = long_target
        else:
            target = base_target

        if need_hour:
            h = e["h"] if "h" in e else None
            h_idx = h if (h.__class__ is int and 0 <= h <= 23) else 24
            lanes = target[h_idx]
            if lanes is None:
                target[h_idx] = [u, c_tok, o]
            else:
                lanes[0] += u
                lanes[1] += c_tok
                lanes[2] += o
        else:
            target[0] += u
            target[1] += c_tok
            target[2] += o
            target[3] = 1

    out: list[_AntigravityAggregatedGroup] = []
    for (d, norm_key, family), (rates, need_hour, base_target, long_target) in bucket_targets.items():
        tiers = (
            ((base_target, rates.base),)
            if long_target is None
            else (
                (base_target, rates.base),
                (long_target, rates.long if rates.long is not None else rates.base),
            )
        )
        for target, (in_rate, cache_rate, out_rate) in tiers:
            if need_hour:
                hour_lanes = [
                    (h_idx if h_idx < 24 else None, lanes[0], lanes[1], lanes[2])
                    for h_idx, lanes in enumerate(target)
                    if lanes is not None
                ]
            elif target[3]:
                hour_lanes = [(None, target[0], target[1], target[2])]
            else:
                continue
            for hour, u_sum, c_sum, o_sum in hour_lanes:
                if skip_zero_tokens and (u_sum + c_sum + o_sum) <= 0:
                    continue
                u_scaled = u_sum * in_rate
                c_scaled = c_sum * cache_rate
                o_scaled = o_sum * out_rate
                out.append(
                    _AntigravityAggregatedGroup(
                        d,
                        hour,
                        norm_key,
                        family,
                        int(u_sum),
                        int(c_sum),
                        int(o_sum),
                        (u_scaled + c_scaled + o_scaled) / 1_000_000.0,
                        u_scaled / 1_000_000.0,
                        o_scaled / 1_000_000.0,
                        c_scaled / 1_000_000.0,
                        rates.is_estimated,
                    )
                )
    return out


def antigravity_ledger_cost_summary(
    now: dt.datetime | None = None,
    deadline: float | None = None,
    quota_reset_at: dt.datetime | str | None = None,
    include_block_samples: bool = False,
) -> dict[str, Any] | None:
    ledger = update_antigravity_token_ledger(now, deadline)
    entries, learned_names = _merge_antigravity_entries(ledger)
    if not entries:
        return None
    current = now.astimezone() if now is not None else dt.datetime.now(dt.UTC).astimezone()
    today_iso = current.date().isoformat()
    # "Last 30 days" = 30 local calendar dates including today, counted on dates (not a
    # timedelta from now, which spans 31 dates and shifts an hour across DST).
    # → tests/test_antigravity_ledger_integrity.py::test_last_30_days_is_thirty_calendar_dates
    m30_iso = (current.date() - dt.timedelta(days=29)).isoformat()
    unpriced: set[str] = set()

    today_cost = month_cost = 0.0
    today_tok = month_tok = 0
    split_today, split_week, split_month = empty_type_split(), empty_type_split(), empty_type_split()
    model_costs: dict[str, dict[str, Any]] = {}  # per-model 30-day cost/tokens for the breakdown
    daily = empty_weekly_token_buckets(current)
    monthly_buckets = empty_monthly_token_buckets(current)
    hourly = empty_hourly_token_buckets(current)
    now_ts = int(current.timestamp())
    recent_block_start = now_ts - ACTIVE_BLOCK_SECONDS - 3600
    active_hours: set[int] = set()
    recent_hour_buckets: dict[int, dict[str, Any]] = {}
    hour_ts_cache: dict[tuple[str, int], int | None] = {}

    def _local_hour_epoch(day_str: str, hour_val: int) -> int | None:
        ckey = (day_str, hour_val)
        if ckey in hour_ts_cache:
            return hour_ts_cache[ckey]
        try:
            day_date = dt.date.fromisoformat(day_str)
            local_dt = dt.datetime(day_date.year, day_date.month, day_date.day, hour_val, 0, 0).astimezone(current.tzinfo)
            ts = int(local_dt.timestamp())
        except (ValueError, OSError):
            ts = None
        hour_ts_cache[ckey] = ts
        return ts

    def _record_block_hour(day_str: str, hour_val: int, tokens_v: int, cost_v: float, model_name: str) -> None:
        if tokens_v <= 0 and cost_v <= 0.0:
            return
        ts = _local_hour_epoch(day_str, hour_val)
        if ts is None:
            return
        ep_hour = ts // 3600
        active_hours.add(ep_hour)
        if ts >= recent_block_start:
            bucket = recent_hour_buckets.get(ep_hour)
            if bucket is None:
                bucket = {"ts": ep_hour * 3600, "tokens": 0, "cost": 0.0, "models": {}}
                recent_hour_buckets[ep_hour] = bucket
            bucket_add(bucket, tokens_v, cost_v, model_name)
    # Today's tokens/cost whose entry carries no local hour (disk first-seen / CLI / a
    # generation captured before hour-tracking and not yet re-seen by the RPC). Folded
    # into the current hour after the loop so the Day bars still sum to "Today".
    hourless_tok = 0
    hourless_cost = 0.0
    hourless_models: dict[str, dict[str, Any]] = {}

    groups = _aggregate_antigravity_entries(
        entries,
        learned_names,
        hour_since=m30_iso,
        track_estimated=True,
    )
    for g in groups:
        d = g.day
        c = g.cost
        tok = g.u + g.c + g.o
        mname = g.family
        # By type: input lane = uncached input; output lane = total output; cache reads.
        split = UsageSplit(tok, c, (g.u, g.o, g.c, 0), (g.u_cost, g.o_cost, g.c_cost, 0.0))
        if d >= m30_iso:
            if g.norm_key and g.is_estimated:
                unpriced.add(g.norm_key)
            month_cost += c
            month_tok += tok
            type_split_add(split_month, split)
            slot = model_costs.get(mname)
            if slot is None:
                model_costs[mname] = {"cost": 0.0 + c, "tokens": tok}
            else:
                slot["cost"] += c
                slot["tokens"] += tok
            if g.hour is not None:
                _record_block_hour(d, g.hour, tok, c, mname)
            elif d == today_iso:
                _record_block_hour(d, current.hour, tok, c, mname)
        if d in daily:
            bucket_add(daily[d], tok, c, mname)
            type_split_add(split_week, split)
        if d in monthly_buckets and monthly_buckets[d].get("inMonth"):
            bucket_add(monthly_buckets[d], tok, c, mname)
        if d == today_iso:
            today_cost += c
            today_tok += tok
            type_split_add(split_today, split)
            if g.hour is not None:
                bucket_add(hourly[g.hour], tok, c, mname)
            else:
                hourless_tok += tok
                hourless_cost += c
                slot = hourless_models.get(mname)
                if slot is None:
                    hourless_models[mname] = {"cost": 0.0 + c, "tokens": tok}
                else:
                    slot["cost"] += c
                    slot["tokens"] += tok
    if hourless_tok or hourless_cost:
        hnow = current.hour
        hourly[hnow]["tokens"] += hourless_tok
        hourly[hnow]["cost"] += hourless_cost
        hmodels = hourly[hnow]["models"]
        for name, v in hourless_models.items():
            slot = hmodels.get(name)
            if slot is None:
                hmodels[name] = {"cost": 0.0 + v["cost"], "tokens": v["tokens"]}
            else:
                slot["cost"] += v["cost"]
                slot["tokens"] += v["tokens"]
    # "Last 7 days" = the daily buckets summed, so it matches the Week graph's bars exactly.
    week_tok = sum(b["tokens"] for b in daily.values())
    week_cost = sum(b["cost"] for b in daily.values())
    monthly_usage = monthly_token_usage(monthly_buckets)
    month_to_date_cost = sum(
        float(b.get("cost", 0.0))
        for b in monthly_usage
        if isinstance(b, dict) and b.get("inMonth")
    )
    active_block = active_block_from_samples(
        recent_hour_buckets.values(),
        active_hours,
        current,
        quota_reset_at=quota_reset_at,
        hour_granularity=True,
    )
    burn_rate = week_cost / trailing_week_days(current)  # trailing-7-day average $/day (unbiased)
    result: dict[str, Any] = {
        "title": "Cost (if pay-per-use)",
        "today": f"Today: {exact_usd(today_cost)} · {compact_token_count(today_tok)} tok",
        "last7Days": f"Last 7 days: {exact_usd(week_cost)} · {compact_token_count(week_tok)} tok",
        "last30Days": f"Last 30 days: {exact_usd(month_cost)} · {compact_token_count(month_tok)} tok",
        "source": "antigravity-token-ledger",
        "weeklyTokenUsage": weekly_token_usage(daily),
        "monthlyTokenUsage": monthly_usage,
        "hourlyTokenUsage": hourly_token_usage(hourly),
        # Raw numeric fields (mirror accounting.token_summary) for the panel display
        # modes, burn-rate line, and `--cost` export.
        "costToday": round(today_cost, 6),
        "cost7d": round(week_cost, 6),
        "cost30d": round(month_cost, 6),
        "costMonthToDate": round(month_to_date_cost, 6),
        "tokensToday": int(today_tok),
        "tokens7d": int(week_tok),
        "tokens30d": int(month_tok),
        "burnRatePerDay": round(burn_rate, 6),
        "projectedMonthlyCost": round(burn_rate * 30.0, 6),
        "modelBreakdown": model_breakdown_rows(model_costs),
        "modelBreakdown7d": model_breakdown_rows(buckets_model_costs(daily)),
        "modelBreakdown1d": model_breakdown_rows(daily.get(today_iso, {}).get("models")),
        "typeBreakdown": type_breakdown(split_today, split_week, split_month),
    }
    if active_block is not None:
        result["activeBlock"] = active_block
    if include_block_samples:
        result["_activeBlockContext"] = {
            "samples": list(recent_hour_buckets.values()),
            "hours": sorted(active_hours),
            "now": current.isoformat(timespec="seconds"),
            "hourGranularity": True,
        }
    line = cost_breakdown_line(*breakdown_from_split(split_month))
    if line:
        result["breakdown"] = line
    if unpriced:
        result["unpricedModels"] = sorted(unpriced)
    return result


# ---------------------------------------------------------------------------
# Monthly cost-rollup archive
# ---------------------------------------------------------------------------

COST_ARCHIVE_VERSION = 2


def _load_cost_archive() -> dict[str, Any]:
    """Load the append-only cost archive, recovering from ``.bak`` on failure and
    quarantining a corrupt main as ``.corrupt`` — the same never-load-into-empty discipline
    as the Antigravity ledger. A transient failure must not silently drop frozen history."""
    return load_json_with_backup(
        COST_ARCHIVE_PATH,
        lambda data: isinstance(data, dict) and isinstance(data.get("months"), dict),
        {"version": COST_ARCHIVE_VERSION, "months": {}},
    )


def _save_cost_archive(archive: dict[str, Any]) -> None:
    """Atomic 0600 write + ``.bak`` mirror (see ``save_json_with_backup``)."""
    save_json_with_backup(COST_ARCHIVE_PATH, archive)


def _clean_model_rows(rows: Any, limit: int = 4) -> list[dict[str, Any]]:
    """Normalize a list of ``{model, cost, tokens}`` dicts for compact archive storage."""
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = str(item.get("model") or "").strip()
        if not name:
            continue
        try:
            m_cost = float(item.get("cost") or 0.0)
        except (TypeError, ValueError):
            m_cost = 0.0
        try:
            m_tokens = int(item.get("tokens") or 0)
        except (TypeError, ValueError):
            m_tokens = 0
        if m_cost > 0.0 or m_tokens > 0:
            out.append({"model": name, "cost": round(m_cost, 6), "tokens": m_tokens})
    out.sort(key=lambda r: (r["cost"], r["tokens"]), reverse=True)
    return out[:limit]


def _summary_month_totals(summary: Any) -> dict[str, Any] | None:
    """Sum a provider cost summary's in-month buckets to ``{cost, tokens}`` plus frozen
    per-day totals (``days``) and top models (``models``); ``None`` when the provider has
    no summary this run (so it isn't recorded as a zero)."""
    if not isinstance(summary, dict):
        return None
    cost = 0.0
    tokens = 0
    days: dict[str, dict[str, Any]] = {}
    month_models: dict[str, dict[str, Any]] = {}
    for b in summary.get("monthlyTokenUsage") or []:
        if not (isinstance(b, dict) and b.get("inMonth")):
            continue
        try:
            b_cost = float(b.get("cost") or 0.0)
        except (TypeError, ValueError):
            b_cost = 0.0
        try:
            b_tokens = int(b.get("tokens") or 0)
        except (TypeError, ValueError):
            b_tokens = 0
        cost += b_cost
        tokens += b_tokens
        day_models = _clean_model_rows(b.get("models"), limit=4)
        for m in day_models:
            slot = month_models.get(m["model"])
            if slot is None:
                month_models[m["model"]] = {"cost": m["cost"], "tokens": m["tokens"]}
            else:
                slot["cost"] += m["cost"]
                slot["tokens"] += m["tokens"]
        day_iso = b.get("date")
        if isinstance(day_iso, str) and len(day_iso) == 10 and (b_cost > 0.0 or b_tokens > 0):
            day_entry: dict[str, Any] = {"cost": round(b_cost, 6), "tokens": int(b_tokens)}
            if day_models:
                day_entry["models"] = day_models
            days[day_iso] = day_entry

    entry: dict[str, Any] = {"cost": round(cost, 6), "tokens": int(tokens)}
    if days:
        entry["days"] = days
    top_models = model_breakdown_rows(month_models, limit=6) if month_models else _clean_model_rows(
        summary.get("modelBreakdown"), limit=6
    )
    if top_models:
        entry["models"] = top_models
    return entry


_UTC_OFFSETS_KEY = "utcOffsets"


def _merge_archived_month(old: dict[str, Any], new: dict[str, Any], same_zone: bool) -> dict[str, Any]:
    """A provider's month entry from this scan (``new``) and the recorded one (``old``).

    A scan sees only the logs still on disk, and the AI tools delete old ones, so a day the
    scan has fewer tokens for (or lacks) keeps its recorded figures. Days are local dates: after
    a time zone change the same usage falls on other days, and mixing the two would count it
    twice, so then the entry with more tokens is taken whole."""
    old_days, new_days = old.get("days"), new.get("days")
    if not same_zone or not isinstance(old_days, dict) or not isinstance(new_days, dict):
        return old if int(old.get("tokens") or 0) > int(new.get("tokens") or 0) else new
    kept = {day: rec for day, rec in old_days.items()
            if isinstance(rec, dict)
            and (day not in new_days or int(rec.get("tokens") or 0) > new_days[day]["tokens"])}
    if not kept:
        return new
    days = dict(sorted({**new_days, **kept}.items()))
    month_models: dict[str, dict[str, Any]] = {}
    for rec in days.values():
        for row in _clean_model_rows(rec.get("models")):
            slot = month_models.setdefault(row["model"], {"cost": 0.0, "tokens": 0})
            slot["cost"] += row["cost"]
            slot["tokens"] += row["tokens"]
    entry: dict[str, Any] = {
        "cost": round(sum(float(rec.get("cost") or 0.0) for rec in days.values()), 6),
        "tokens": sum(int(rec.get("tokens") or 0) for rec in days.values()),
        "days": days,
    }
    models = model_breakdown_rows(month_models, limit=6) or old.get("models") or new.get("models")
    if models:
        entry["models"] = models
    return entry


def update_cost_archive(summaries: dict[str, Any] | None,
                        now: dt.datetime | None = None,
                        deadline: float | None = None) -> None:
    """Upsert the CURRENT month's per-provider totals into the append-only archive.

    Past months freeze once present (we only ever rewrite ``months[<current>]``), so the
    35-day Antigravity prune can't erode them. Within the current month a recorded day never
    shrinks and a provider never drops out when its logs disappear (``_merge_archived_month``).
    ``utcOffsets`` records the zone each provider's days were bucketed in. Change-gated exactly like the ledger's
    ``new_marks != marks`` gate — when the recomputed current-month dict equals what's
    stored, we skip the write entirely (no double atomic write per refresh). The first
    month the archive ever records is flagged ``"partial": true`` (a mid-month install has
    incomplete data for that month). Best-effort: enrichment must never break the snapshot,
    so callers wrap this in try/except; here we also bound the flock by the cost-scan deadline.
    """
    import fcntl

    current = now.astimezone() if now is not None else dt.datetime.now(dt.UTC).astimezone()
    month_key = current.strftime("%Y-%m")
    cur: dict[str, Any] = {}
    for prov, summary in (summaries or {}).items():
        if prov == COST_SUMMARY_ERRORS_KEY:
            continue
        tot = _summary_month_totals(summary)
        if tot is not None:
            cur[prov] = tot

    try:
        COST_ARCHIVE_PATH.parent.mkdir(parents=True, exist_ok=True)
        COST_ARCHIVE_PATH.parent.chmod(0o700)
    except OSError:
        return
    lock_path = COST_ARCHIVE_PATH.with_suffix(".lock")
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    lock_budget = _lock_budget(deadline)
    if not flock_with_timeout(lock_fd, lock_budget):
        os.close(lock_fd)
        return
    try:
        archive = _load_cost_archive()
        months = archive.setdefault("months", {})
        existing = months.get(month_key)
        target: dict[str, Any] = dict(cur)
        # The month's own offset, not today's: a DST change does not move past days.
        month_offset = current.replace(day=1, tzinfo=None).astimezone().utcoffset() or dt.timedelta()
        offset = int(month_offset.total_seconds() // 60)
        offsets = dict.fromkeys(cur, offset)
        # A provider whose summary raised, or found no logs, keeps its recorded month, not a gap.
        if isinstance(existing, dict):
            saved_offsets = existing.get(_UTC_OFFSETS_KEY)
            if not isinstance(saved_offsets, dict):
                saved_offsets = {}
            for prov, old in existing.items():
                if prov == _UTC_OFFSETS_KEY or not isinstance(old, dict):
                    continue
                old_offset = saved_offsets.get(prov, offset)
                if prov in cur:
                    target[prov] = _merge_archived_month(old, cur[prov], old_offset == offset)
                if prov not in cur or target[prov] is old:
                    target[prov] = old
                    offsets[prov] = old_offset
        if offsets:
            target[_UTC_OFFSETS_KEY] = offsets
        # Partial-month flag: set on the very first month the archive records, and preserved
        # thereafter for that month (a mid-month install never becomes "complete").
        if not months or (isinstance(existing, dict) and existing.get("partial")):
            target["partial"] = True
        # Seal completed, non-partial past months once recorded after month rollover so
        # read-only historical queries can trust them without re-scanning parse caches.
        sealed_changed = False
        for past_key, past_rec in months.items():
            if (isinstance(past_key, str) and len(past_key) == 7 and past_key < month_key
                    and isinstance(past_rec, dict) and not past_rec.get("partial")
                    and not past_rec.get("sealed")):
                past_rec["sealed"] = True
                sealed_changed = True
        if existing == target and archive.get("version") == COST_ARCHIVE_VERSION and not sealed_changed:
            return
        archive["version"] = COST_ARCHIVE_VERSION
        months[month_key] = target
        _save_cost_archive(archive)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _run_cost_provider(run: Any) -> tuple[Any, str | None]:
    """Run one provider's local cost summarizer with non-timeout exception isolation.

    TimeoutError (including LogScanIncomplete) propagates so the caller aborts the scan
    without publishing or archiving partial totals.
    """
    try:
        return run(), None
    except TimeoutError:
        raise
    except Exception as err:
        return None, f"{type(err).__name__}: {err}"


def compute_local_cost_summaries(
    deadline: float | None = None,
    on_provider_done: Any = None,
    order: Sequence[str] | None = None,
) -> dict[str, dict[str, Any] | None]:
    """Compute every provider's local cost summary from disk — the slow half of the cost
    scan, deliberately split out so ``build_snapshot`` can run it CONCURRENTLY with the
    network provider fetches (it reads only ~/.claude, ~/.codex, ~/.gemini and the
    Antigravity ledger — never the live ``providers`` dict, so it needs no provider results
    and can start before they exist). All providers run concurrently in a bounded thread
    pool so a slow Antigravity RPC or SQLite scan does not block sibling log parsers;
    ``on_provider_done(name, summary, error)`` is called sequentially on the caller thread
    as each future completes (``error`` is ``"<ExcClass>: <message>"`` when its summary
    raised, else None). The returned ``{provider: summary|None}`` map preserves ``order``
    (default: codex, claude, gemini, grok, antigravity) for ``apply_cost_summaries`` to
    merge once the fetches finish — keeping the summaries OUT of ``providers`` until then
    is what makes a scan timeout a clean no-op (no torn write to roll back). The
    ``deadline`` is threaded into the Antigravity ledger's per-DB scan loop AND into each
    local-log summarizer's file walk (accounting._cached_log_records). A walk the deadline
    cuts checkpoints its parse cache and raises LogScanIncomplete (a TimeoutError), so a
    slow cold parse finishes over several refreshes instead of restarting each time, and no
    summary — nor the cost archive below — is ever built from partial records."""
    from accounting import (local_claude_token_summary, local_codex_token_summary,
                            local_gemini_token_summary, local_grok_token_summary,
                            local_opencode_token_summary)
    from .grok import grok_billing_period
    # Best-effort: a failure here must never block the rest of the scan.
    grok_week_start = grok_week_end = None
    try:
        bp = grok_billing_period()
        if bp is not None:
            grok_week_start, grok_week_end = bp
    except Exception:
        pass
    runners: list[tuple[str, Any]] = [
        ("codex", lambda: local_codex_token_summary(deadline=deadline, include_block_samples=True)),
        ("claude", lambda: local_claude_token_summary(deadline=deadline, include_block_samples=True)),
        ("gemini", lambda: local_gemini_token_summary(deadline=deadline, include_block_samples=True)),
        # None when there's no local data, so the tab stays hidden.
        ("grok", lambda: local_grok_token_summary(
            deadline=deadline,
            week_start=grok_week_start,
            week_end=grok_week_end,
            include_block_samples=True,
        )),
        ("opencode", lambda: local_opencode_token_summary(deadline=deadline, include_block_samples=True)),
        ("antigravity", lambda: antigravity_ledger_cost_summary(deadline=deadline, include_block_samples=True)),
    ]
    if order is not None:
        by_name = dict(runners)
        runners = [(name, by_name[name]) for name in order]
    raw_summaries: dict[str, Any] = {}
    raw_errors: dict[str, str] = {}
    if runners:
        # One provider's unreadable data must not take every cost section down with it.
        # A deadline cut (TimeoutError, LogScanIncomplete) aborts the whole scan without
        # waiting on sibling threads: partial totals must never be shown or archived.
        # → tests/test_antigravity_ledger_integrity.py::test_one_failing_provider_keeps_the_others
        executor = ThreadPoolExecutor(max_workers=len(runners), thread_name_prefix="cost-provider")
        aborted = False
        try:
            future_to_provider: dict[Future[tuple[Any, str | None]], str] = {
                executor.submit(_run_cost_provider, run): provider
                for provider, run in runners
            }
            for fut in as_completed(future_to_provider):
                provider = future_to_provider[fut]
                summary, error = fut.result()
                raw_summaries[provider] = summary
                if error is not None:
                    raw_errors[provider] = error
                # Outside provider error handling: a failing callback is the caller's fault.
                if on_provider_done is not None:
                    on_provider_done(provider, summary, error)
        except BaseException:
            aborted = True
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        finally:
            if not aborted:
                executor.shutdown(wait=True)
    summaries: dict[str, Any] = {
        provider: raw_summaries[provider]
        for provider, _ in runners
    }
    if raw_errors:
        summaries[COST_SUMMARY_ERRORS_KEY] = {
            provider: raw_errors[provider]
            for provider, _ in runners
            if provider in raw_errors
        }
    # Best-effort: enrichment must never break the snapshot.
    try:
        update_cost_archive(summaries, deadline=deadline)
    except Exception:
        pass
    return summaries


def extract_five_hour_reset_at(
    provider_data: Any,
    now: dt.datetime | None = None,
) -> dt.datetime | None:
    """Return the active remote 5-hour session ``resetAt`` datetime from a provider's limits, if any."""
    if not isinstance(provider_data, dict):
        return None
    limits = provider_data.get("limits")
    if not isinstance(limits, list):
        return None
    ref_now = now.astimezone() if now is not None else dt.datetime.now(dt.UTC).astimezone()
    for limit in limits:
        if not isinstance(limit, dict) or limit.get("isExtraUsage"):
            continue
        reset_raw = limit.get("resetAt")
        if not isinstance(reset_raw, str) or not reset_raw.strip():
            continue
        wm = limit.get("windowMinutes")
        is_five_hour = isinstance(wm, (int, float)) and not isinstance(wm, bool) and 240 <= wm <= 360
        label = str(limit.get("labelKey") or limit.get("label") or "").strip().lower()
        if not is_five_hour and not (label == "session" and (wm is None or wm == 0)):
            continue
        if resolve_quota_block_window(reset_raw, ref_now) is not None:
            return parse_timestamp(reset_raw)
    return None


def _finalize_summary_for_provider(
    summary: dict[str, Any],
    provider_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Strip internal block-sample scratch data and re-anchor ``activeBlock`` to live 5h ``resetAt``."""
    ctx = summary.get("_activeBlockContext")
    if not isinstance(ctx, dict):
        return summary
    cleaned = {k: v for k, v in summary.items() if k != "_activeBlockContext"}
    ctx_now = parse_timestamp(ctx.get("now")) or dt.datetime.now(dt.UTC).astimezone()
    reset_at = extract_five_hour_reset_at(provider_data, ctx_now)
    if reset_at is not None:
        raw_samples = ctx.get("samples")
        samples: list[dict[str, Any]] = [s for s in raw_samples if isinstance(s, dict)] if isinstance(raw_samples, list) else []
        raw_hours = ctx.get("hours")
        hours: list[int] = [int(h) for h in raw_hours if isinstance(h, int)] if isinstance(raw_hours, list) else []
        hour_gran = bool(ctx.get("hourGranularity"))
        anchored = active_block_from_samples(
            samples,
            hours,
            ctx_now,
            quota_reset_at=reset_at,
            hour_granularity=hour_gran,
        )
        if anchored is not None:
            cleaned["activeBlock"] = anchored
        else:
            cleaned.pop("activeBlock", None)
    return cleaned


def _attach_summary(providers: dict[str, dict[str, Any]], provider: str,
                    summaries: dict[str, dict[str, Any] | None] | None,
                    label: str | None = None, source: str | None = None) -> None:
    """ASSIGN this run's summary (never setdefault): the scan is the only source of a cost
    summary, so any costSummary already on the provider is stale — e.g. one riding a
    carried-forward last-good entry. A scan that reported no data for the provider (None)
    clears a stale one; a provider absent from ``summaries`` is left untouched."""
    if not summaries or provider not in summaries:
        return
    summary = summaries[provider]
    if summary is not None:
        target = providers.get(provider)
        if target is None:
            if label is None or source is None:
                return
            target = providers[provider] = default_provider(label, source)
        target["costSummary"] = _finalize_summary_for_provider(summary, target)
    elif isinstance(providers.get(provider), dict):
        providers[provider].pop("costSummary", None)


def apply_cost_summaries(providers: dict[str, dict[str, Any]],
                         summaries: dict[str, dict[str, Any] | None]) -> None:
    """Merge precomputed cost summaries into ``providers`` — the fast, provider-DEPENDENT
    half of the cost scan. Runs only AFTER the provider fetches finish (it reads the
    Antigravity tier) and AFTER a clean await of the concurrent scan (so a timeout skips
    it entirely, leaving the snapshot untouched)."""
    apply_google_tier_to_gemini(providers)

    for provider, label, source in (
        ("codex", "Codex", "json-rpc"),
        ("claude", "Claude", "browser-api"),
        ("gemini", "Gemini", "gemini-web"),
        # _attach_summary creates the provider entry from its costSummary, so the tab
        # appears whenever ~/.grok logs exist.
        ("grok", "Grok", "local-grok-logs"),
        ("opencode", "OpenCode", "local-opencode-logs"),
    ):
        _attach_summary(providers, provider, summaries, label, source)

    opencode_entry = providers.get("opencode")
    if isinstance(opencode_entry, dict):
        if isinstance(opencode_entry.get("costSummary"), dict) and opencode_entry["costSummary"]:
            opencode_entry["status"] = "ok"
            opencode_entry["message"] = ""
        elif opencode_entry.get("status") in ("loading", "ok", ""):
            opencode_entry["status"] = "not-running"
            opencode_entry["message"] = "No OpenCode session logs found — run OpenCode to track local token usage."

    # CLI token data can exist while the IDE is closed (status != ok).
    if providers.get("antigravity") is not None:
        _attach_summary(providers, "antigravity", summaries)
