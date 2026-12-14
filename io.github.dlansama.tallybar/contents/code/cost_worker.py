"""The local cost scan as a detached worker process.

The scan is pure-Python CPU work over gigabytes of transcripts. Run in a thread of the
backend it holds the GIL against the cookie decryption that every provider fetch waits on
(each ctypes call releases and re-takes it), stretching a 2.5 s step to 10 s or more. In its
own process the scan competes only for a core.

``python3 cost_worker.py`` runs one scan under ``cost_scan.lock`` and publishes each
provider's summary to ``cost_scan_result.json`` as it completes. ``start_scan`` /
``await_scan`` / ``settle_scan`` are the backend's side: spawn (or join the running
worker), poll the result file, and read what it holds when the refresh's budget ends. The
worker is never killed by a refresh: it runs up to ``COST_SCAN_HARD_SECONDS`` and the next
refresh uses its result.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from io_helpers import atomic_write_text, to_daemon_thread

COST_SCAN_HARD_SECONDS = 240
# Past the cooperative deadline a scan stuck in a syscall is ended by SIGALRM.
_ALARM_GRACE_SECONDS = 30
# Exit status of a worker whose filesystem cannot flock: the backend scans in-process instead.
EXIT_CANNOT_LOCK = 3
# Small histories first, so a cold scan publishes most providers before the large Claude walk.
COST_SCAN_ORDER = ("codex", "gemini", "grok", "opencode", "antigravity", "claude")
COST_SCAN_LOCK_PATH = Path.home() / ".tallybar" / "cost_scan.lock"
COST_SCAN_RESULT_PATH = Path.home() / ".tallybar" / "cost_scan_result.json"
WORKER_PATH = Path(__file__).resolve()
_POLL_SECONDS = 0.05
# Coalesce intermediate partial-result writes on a trailing-edge timer so normal scans
# write only the startup header and the final fsync'd result.
PARTIAL_FLUSH_INTERVAL = 1.0
# An in-progress result older than a worker can live was left by one that died.
_PARTIAL_MAX_AGE_SECONDS = COST_SCAN_HARD_SECONDS + _ALARM_GRACE_SECONDS + 30


# ---------------------------------------------------------------------------
# Worker side
# ---------------------------------------------------------------------------

def _try_lock() -> int | None:
    """The scan lock held, or None when another worker holds it. flock dies with its
    holder, so a lock file left by a killed worker never blocks."""
    COST_SCAN_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        COST_SCAN_LOCK_PATH.parent.chmod(0o700)
    except OSError:
        pass
    fd = os.open(str(COST_SCAN_LOCK_PATH), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError:
        # A filesystem that cannot lock is a failed worker, not a held lock.
        os.close(fd)
        raise
    return fd


def _lock_is_free() -> bool:
    try:
        fd = _try_lock()
    except OSError:
        return False
    if fd is None:
        return False
    os.close(fd)
    return True


class _ScanResult:
    """The result document, with startup header, coalesced partial flushes, and final fsync."""

    def __init__(self, flush_interval: float | None = None) -> None:
        self.run_id = uuid.uuid4().hex
        self.started_at = time.time()
        self.finished_at: float | None = None
        self.summaries: dict[str, Any] = {}
        self.errors: dict[str, str] = {}
        self.incomplete = False
        self._lock = threading.Lock()
        self._flush_interval = PARTIAL_FLUSH_INTERVAL if flush_interval is None else flush_interval
        self._flush_timer: threading.Timer | None = None
        self._dirty = False
        self._finished = False

    def _ordered_summaries_locked(self) -> dict[str, Any]:
        ordered = {
            name: self.summaries[name]
            for name in COST_SCAN_ORDER
            if name in self.summaries
        }
        for name, value in self.summaries.items():
            if name not in ordered:
                ordered[name] = value
        return ordered

    def _write_locked(self, *, fsync: bool = False) -> None:
        doc = {
            "runId": self.run_id,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "summaries": self._ordered_summaries_locked(),
            "pending": [name for name in COST_SCAN_ORDER if name not in self.summaries],
            "errors": dict(self.errors),
            "incomplete": self.incomplete,
        }
        atomic_write_text(COST_SCAN_RESULT_PATH, json.dumps(doc, separators=(",", ":")), fsync=fsync)

    def write(self, *, fsync: bool = False) -> None:
        with self._lock:
            self._write_locked(fsync=fsync)

    def _flush_partial(self) -> None:
        with self._lock:
            self._flush_timer = None
            if self._finished or not self._dirty:
                return
            self._dirty = False
            try:
                self._write_locked(fsync=False)
            except OSError:
                self._dirty = True

    def provider_done(self, name: str, summary: Any, error: str | None) -> None:
        with self._lock:
            self.summaries[name] = summary
            if error is not None:
                self.errors[name] = error
            if self._finished:
                return
            if self._flush_interval <= 0:
                self._write_locked(fsync=False)
                return
            self._dirty = True
            if self._flush_timer is None:
                timer = threading.Timer(self._flush_interval, self._flush_partial)
                timer.daemon = True
                self._flush_timer = timer
                timer.start()

    def finish(self, incomplete: bool) -> None:
        with self._lock:
            self._finished = True
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
            self._dirty = False
            self.incomplete = incomplete
            self.finished_at = time.time()
            self._write_locked(fsync=True)


def main() -> int:
    try:
        lock_fd = _try_lock()
    except OSError:
        return EXIT_CANNOT_LOCK
    if lock_fd is None:
        return 0
    signal.alarm(COST_SCAN_HARD_SECONDS + _ALARM_GRACE_SECONDS)
    result = _ScanResult()
    # Written before any work: the file then always belongs to the holder of the lock.
    result.write()
    code = 0
    try:
        from providers.cost import compute_local_cost_summaries
        compute_local_cost_summaries(time.time() + COST_SCAN_HARD_SECONDS,
                                     on_provider_done=result.provider_done,
                                     order=COST_SCAN_ORDER)
        incomplete = False
    except TimeoutError:
        incomplete = True
    except BaseException as exc:
        with result._lock:
            result.errors["worker"] = f"{type(exc).__name__}: {exc}"[:300]
        incomplete = True
        code = 1
    try:
        result.finish(incomplete)
    except OSError:
        code = code or 1
    return code


# ---------------------------------------------------------------------------
# Backend side
# ---------------------------------------------------------------------------

def worker_command() -> list[str]:
    return [sys.executable, str(WORKER_PATH)]


def read_result() -> dict[str, Any] | None:
    """The parsed result file, or None when it is missing, unreadable or not a result."""
    try:
        doc = json.loads(COST_SCAN_RESULT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(doc, dict) or not isinstance(doc.get("runId"), str)
            or not isinstance(doc.get("summaries"), dict)
            or not isinstance(doc.get("pending"), list)
            or not isinstance(doc.get("errors"), dict)):
        return None
    return doc


class ScanHandle:
    """One refresh's claim on a scan: the worker it spawned and the finished run it started
    from (``baseline`` its id, ``baseline_doc`` the whole document, kept because the new
    worker overwrites the file). A run counts as this refresh's only when it is finished and
    not that one; the backend falls back to ``baseline_doc`` when the new scan outlasts it."""

    def __init__(self, proc: subprocess.Popen[bytes], baseline: str | None,
                 baseline_doc: dict[str, Any] | None = None) -> None:
        self.proc = proc
        self.baseline = baseline
        self.baseline_doc = baseline_doc


class ScanOutcome:
    """What a refresh got from the worker: ``result`` is the newest usable result document
    (None when there is none), ``finished`` that it is a finished run, ``worker_error`` a
    worker that died without finishing."""

    def __init__(self, result: dict[str, Any] | None, finished: bool = False,
                 worker_error: str | None = None, cannot_lock: bool = False) -> None:
        self.result = result
        self.cannot_lock = cannot_lock
        self.finished = finished
        self.worker_error = worker_error

    @property
    def complete(self) -> bool:
        return bool(self.finished and self.result and not self.result.get("incomplete"))


def start_scan() -> ScanHandle:
    """Spawn a worker — it exits at once when one already runs, which joins that one.
    Raises OSError when the spawn fails.

    stdout is not inherited: the Plasma data source reads the backend's stdout until EOF,
    and a worker holding the pipe would keep it open. HOME is passed explicitly because the
    test harness redirects ``Path.home()`` in-process only."""
    current = read_result()
    finished = current if current and current.get("finishedAt") is not None else None
    baseline = finished["runId"] if finished else None
    proc = subprocess.Popen(
        worker_command(),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
        env={**os.environ, "HOME": str(Path.home())},
    )
    return ScanHandle(proc, baseline, finished)


def _usable(handle: ScanHandle) -> ScanOutcome | None:
    doc = read_result()
    if doc is None:
        return None
    if doc.get("finishedAt") is not None:
        return ScanOutcome(doc, True) if doc["runId"] != handle.baseline else None
    started = doc.get("startedAt")
    if isinstance(started, (int, float)) and time.time() - started <= _PARTIAL_MAX_AGE_SECONDS:
        return ScanOutcome(doc, False)
    return None


async def await_scan(handle: ScanHandle, deadline: float) -> ScanOutcome:
    """Poll until the scan finishes, the worker this refresh spawned dies, or the monotonic
    ``deadline`` passes. Never blocks the event loop and never stops the worker."""
    last_stat: tuple[int, int, int] | None = None
    seen: ScanOutcome | None = None
    respawned = False

    async def _run_bounded(func: Any, *args: Any) -> Any:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return await asyncio.wait_for(to_daemon_thread(func, *args), timeout=remaining)

    try:
        while True:
            try:
                st = COST_SCAN_RESULT_PATH.stat()
                stat_key: tuple[int, int, int] | None = (st.st_ino, st.st_mtime_ns, st.st_size)
            except OSError:
                stat_key = None
            if stat_key != last_stat:
                last_stat = stat_key
                seen = await _run_bounded(_usable, handle)
                if seen is not None and seen.finished:
                    return seen
            code = handle.proc.poll()
            if code not in (None, 0):
                seen = await _run_bounded(_usable, handle)
                if seen is not None and seen.finished:
                    return seen
                if code == EXIT_CANNOT_LOCK:
                    return ScanOutcome(None, worker_error="cost scan lock unavailable on this filesystem",
                                       cannot_lock=True)
                return ScanOutcome(seen.result if seen else None,
                                   worker_error=f"cost scan worker exited with status {code}")
            if code == 0 and not respawned:
                # The worker found the lock held and left. If the holder has since gone without
                # a newer run (it was finishing when this refresh started), scan again once.
                if await _run_bounded(_lock_is_free):
                    seen = await _run_bounded(_usable, handle) or seen
                    if seen is not None and seen.finished:
                        return seen
                    respawned = True
                    try:
                        handle.proc = (await _run_bounded(start_scan)).proc
                    except OSError as exc:
                        return ScanOutcome(seen.result if seen else None,
                                           worker_error=f"cost scan worker respawn failed: {exc}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return seen if seen is not None else ScanOutcome(None)
            await asyncio.sleep(min(_POLL_SECONDS, remaining))
    except TimeoutError:
        return seen if seen is not None else ScanOutcome(None)


def settle_scan(handle: ScanHandle, outcome: ScanOutcome) -> ScanOutcome:
    """Re-read the result once more for a scan still unfinished when the budget ended: it
    may have moved on while the provider fetches ran."""
    if outcome.finished or outcome.worker_error:
        return outcome
    return _usable(handle) or outcome


if __name__ == "__main__":
    sys.exit(main())
