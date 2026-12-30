"""Shared low-level filesystem durability helpers.

Imported flat (``from io_helpers import fsync_dir``): contents/code/ is on sys.path both
at runtime (Plasma runs the script from that dir) and in tests. Stdlib only.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncio
    import re

# Orphaned atomic-write temps take two shapes: a bare ``mkstemp`` leftover (``tmp`` + 8
# random chars, from a crashed default-prefix mkstemp) and the current atomic_write_text
# recipe's ``<name>.<random>.tmp`` (prefix=name+'.', suffix='.tmp'). Match ONLY these — never
# .bak/.corrupt/.json or any other file.
_MKSTEMP_ORPHAN_RE: re.Pattern[str] | None = None


def sweep_stale_temp_files(dirs, max_age_seconds: int = 86400, only_prefix: str | None = None) -> int:
    """Best-effort deletion of orphaned atomic-write temp files across ``dirs``.

    Removes only REGULAR files (via os.lstat — symlinks and dirs are skipped) whose name is
    either a bare ``mkstemp`` orphan (``tmp`` + 8 word chars, full match) OR ends with
    ``.tmp`` (the atomic_write_text recipe), and whose mtime is strictly older than
    ``max_age_seconds``. Never recurses, never raises (per-file and per-dir guards), and
    touches nothing else (.bak/.corrupt/.json etc. are left alone). Returns the count removed.

    ``only_prefix`` NARROWS eligibility for third-party dirs the widget only lightly touches
    (e.g. ~/.gemini): when set, a file is eligible ONLY if its name starts with ``only_prefix``
    AND ends with ``.tmp`` — the generic ``tmp`` + 8-word-char rule does NOT apply, so unrelated
    tmpXXXXXXXX / *.tmp files another tool left there are spared. All other gates (lstat
    regular-file, strict 24h age, non-recursive, never-raise) are unchanged.

    A crashed atomic write (interpreter kill between mkstemp and os.replace) leaves these temps
    behind. Called early in the --once refresh to keep ~/.tallybar tidy."""
    global _MKSTEMP_ORPHAN_RE
    import stat

    if only_prefix is None and _MKSTEMP_ORPHAN_RE is None:
        import re
        _MKSTEMP_ORPHAN_RE = re.compile(r"tmp\w{8}")
    orphan_re = _MKSTEMP_ORPHAN_RE
    removed = 0
    cutoff = time.time() - max_age_seconds
    for d in dirs:
        try:
            entries = os.scandir(str(d))
        except OSError:
            continue
        try:
            for entry in entries:
                try:
                    name = entry.name
                    if only_prefix is not None:
                        if not (name.startswith(only_prefix) and name.endswith(".tmp")):
                            continue
                    elif not ((orphan_re is not None and orphan_re.fullmatch(name)) or name.endswith(".tmp")):
                        continue
                    st = os.lstat(entry.path)
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    if st.st_mtime >= cutoff:
                        continue  # too fresh — may be an in-flight write
                    os.unlink(entry.path)
                    removed += 1
                except OSError:
                    continue
        finally:
            entries.close()
    return removed


def deadline_passed(deadline: float | None, inclusive: bool = False) -> bool:
    """True once the wall-clock ``time.time()`` ``deadline`` has passed; ``None`` never expires.
    ``inclusive`` also counts the exact deadline instant as passed."""
    if deadline is None:
        return False
    now = time.time()
    return now >= deadline if inclusive else now > deadline


def clamp_to_deadline(seconds: float, deadline: float | None, floor: float = 0.1) -> float:
    """``seconds`` shortened to what is left before ``deadline`` (never below ``floor``)."""
    if deadline is None:
        return seconds
    return max(floor, min(seconds, deadline - time.time()))


def flock_with_timeout(lock_fd: int, timeout: float, poll: float = 0.05) -> bool:
    """Acquire an exclusive flock on ``lock_fd`` NON-blocking, retrying until ``timeout``
    seconds elapse. Returns True if the lock was taken, False on contention timeout.

    A plain blocking ``fcntl.flock(fd, LOCK_EX)`` is unsafe when the caller may be
    cancelled (e.g. inside an asyncio.to_thread worker under an outer wait_for): the
    cancellation can't unblock a thread parked in the kernel on the lock, hanging the
    process. Callers bound the wait and degrade gracefully on False instead. Always
    makes at least one attempt even when ``timeout <= 0``."""
    end = time.time() + max(0.0, timeout)
    while True:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.time() >= end:
                return False
            time.sleep(poll)


def fsync_dir(path: Path | str) -> None:
    """Best-effort fsync of a directory so a just-completed os.replace() rename is
    durable across a crash (on POSIX the dir entry isn't durable until the dir is
    fsynced). Silently ignores platforms/filesystems that don't support it."""
    try:
        dir_fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def atomic_write_text(
    path: Path | str,
    text: str,
    mode: int = 0o600,
    *,
    fsync: bool = True,
    lock_parent: bool = True,
) -> None:
    """Atomically write ``text`` to ``path`` at ``mode`` perms — the project's standard
    ~/.tallybar write recipe: a unique 0600 temp file (``mkstemp``, so no shared-.tmp
    corruption race) in the same dir, fsync'd when ``fsync`` is True, then ``os.replace``'d
    over the target, with the parent dir fsync'd when ``fsync`` is True so the rename is
    crash-durable on POSIX. When ``lock_parent`` is True (default for ~/.tallybar state),
    the parent dir is chmodded 0700; pass ``lock_parent=False`` for user-chosen output dirs
    whose permissions must stay untouched. Raises on an unrecoverable error (after cleaning
    up the temp file); callers that treat the write as best-effort should catch OSError."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if lock_parent:
        # Lock down the immediate parent — and the ~/.tallybar root if we write into a subdir of it
        # (e.g. ~/.tallybar/cache/…): mkdir(parents=True) creates intermediates at umask, so the root
        # could be left group/world-traversable if this helper is the first writer to create it.
        # chmod(0700) matches every other ~/.tallybar writer.
        dirs_to_lock = {path.parent}
        tallybar_root = Path.home() / ".tallybar"
        if tallybar_root == path.parent or tallybar_root in path.parents:
            dirs_to_lock.add(tallybar_root)
        for d in dirs_to_lock:
            try:
                d.chmod(0o700)
            except OSError:
                pass
    import tempfile

    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        os.chmod(tmp, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        os.replace(tmp, path)
        if fsync:
            fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_json_with_backup(path: Path | str, data: Any, *, indent: int | None = None,
                          sort_keys: bool = False, strict: bool = False) -> None:
    """Atomic 0600 write of ``data`` as JSON to ``path``, mirrored to ``<path>.bak`` so a later
    corruption of the main file is recoverable (see ``load_json_with_backup``). Best-effort:
    a failed main write skips the mirror (the last good pair stays intact); a failed mirror
    is ignored. ``strict`` re-raises a failed main write for callers that must not report a
    save that did not happen."""
    path = Path(path)
    payload = json.dumps(data, indent=indent, sort_keys=sort_keys)
    if indent is not None:
        payload += "\n"
    try:
        atomic_write_text(path, payload)
    except OSError:
        if strict:
            raise
        return
    try:
        atomic_write_text(path.with_name(path.name + ".bak"), payload)
    except OSError:
        pass


def _restore_from_backup(main: Path, damaged: os.stat_result, text: str) -> None:
    """Set the damaged ``main`` aside as ``<main>.corrupt`` and put ``text`` in its place.

    The damaged file stays at ``main`` until the atomic replace, so no crash or failed write
    leaves the path missing (a missing config reads as "no settings", and the next save would
    then overwrite the backup too). Skipped when another process replaced ``main`` meanwhile."""
    corrupt = main.with_name(main.name + ".corrupt")
    try:
        corrupt.unlink(missing_ok=True)
        os.link(main, corrupt)
    except OSError:
        pass  # evidence only (some filesystems have no hard links)
    try:
        now = main.stat()
        if (now.st_ino, now.st_mtime_ns) == (damaged.st_ino, damaged.st_mtime_ns):
            atomic_write_text(main, text)
    except OSError:
        pass


def load_json_with_backup(path: Path | str, valid: Any, empty: Any) -> Any:
    """Load the JSON at ``path`` if ``valid(data)``, else the ``.bak`` mirror, else ``empty``.

    A main file that fails to parse/validate is kept as ``<path>.corrupt`` (best-effort, for
    forensics) and, when the backup is good, replaced by it, so every later load sees the
    recovered data and not a missing file. One that cannot be read at all (permissions, I/O
    error) is left alone: it may be fine. Never falls through to an empty result while a good
    backup exists: a transient failure that reset the data would re-stamp history from scratch.
    → tests/test_backup_recovery.py"""
    main = Path(path)
    damaged: os.stat_result | None = None
    try:
        stat = main.stat()
        raw = main.read_bytes()
        try:
            data = json.loads(raw.decode("utf-8"))
            if valid(data):
                return data
        except ValueError:
            pass
        damaged = stat
    except OSError:
        pass
    try:
        text = main.with_name(main.name + ".bak").read_text(encoding="utf-8")
        data = json.loads(text)
        if valid(data):
            if damaged is not None:
                _restore_from_backup(main, damaged, text)
            return data
    except (OSError, ValueError):
        pass
    if damaged is not None:
        try:
            main.replace(main.with_name(main.name + ".corrupt"))
        except OSError:
            pass
    return empty


def to_daemon_thread(func: Any, *args: Any) -> asyncio.Future[Any]:
    """Run blocking ``func(*args)`` in a DAEMON thread; return an awaitable Future.

    A drop-in for ``asyncio.to_thread`` with one load-bearing difference: the worker thread
    is a DAEMON, so if the awaiter is cancelled — e.g. an outer ``asyncio.wait_for`` times
    out — the orphaned thread can NOT gate interpreter exit. ``asyncio.to_thread`` runs on the
    loop's default ThreadPoolExecutor, whose threads are non-daemon and are JOINED at exit; a
    provider stuck on slow I/O (notably DNS resolution, which urllib's timeout does NOT bound)
    therefore stalls the one-shot backend's exit — and pytest's — until the OS resolver gives
    up. With a daemon worker the process exits promptly and the stuck thread is abandoned.

    Result and exception propagate to the awaiter exactly like ``asyncio.to_thread``. If the
    awaiter has already gone (cancelled, or the loop closed), the late result is dropped.
    Same family as the non-blocking-flock guard in ``flock_with_timeout`` (CLAUDE.md): never
    let a thread blocked in the kernel gate the interpreter.

    Deliberately ONE THREAD PER CALL, not a pool. The backend is a one-shot process with a
    handful of call sites, so there is no thread storm to bound — and a shared pool makes
    every call's latency depend on every other call's. A bounded pool was tried and
    serialized whole bursts onto a single worker (8 x 0.5s tasks took 4.0s instead of 0.5s),
    which turns slow providers into spurious ``timeout`` statuses.
    -> tests/test_io_durability.py::test_to_daemon_thread_burst_runs_concurrently
    """
    import asyncio
    import threading

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Any] = loop.create_future()

    def _deliver(result: Any, exc: BaseException | None) -> None:
        # Runs on the loop thread. The future may already be cancelled/resolved (the awaiter
        # timed out) — in which case the late result/exception is simply discarded.
        if fut.cancelled() or fut.done():
            return
        if exc is not None:
            fut.set_exception(exc)
        else:
            fut.set_result(result)

    def _runner() -> None:
        result: Any
        exc: BaseException | None
        try:
            result, exc = func(*args), None
        except BaseException as err:
            result, exc = None, err
        # Skip waking the loop when the awaiter is already gone: under SIG_DFL SIGPIPE, writing
        # to a closing loop's self-pipe kills the process → tests/test_io_durability.py::test_to_daemon_thread_cancelled_future_skips_loop_wakeup
        if fut.cancelled() or fut.done() or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(_deliver, result, exc)
        except RuntimeError:
            pass  # loop already closed — the awaiter is gone; drop the late result

    threading.Thread(target=_runner, name="tallybar-worker", daemon=True).start()
    return fut
