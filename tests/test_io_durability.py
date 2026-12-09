"""Tests for the shared fsync_dir helper,
the atomic 0600 OAuth-credential write (mkstemp), and the Gemini in-fetch
timeout classification."""

import json
import socket
import stat
import sys
import urllib.error
from pathlib import Path

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

import io_helpers  # noqa: E402
import providers.antigravity as agmod  # noqa: E402
import providers.gemini as gmod  # noqa: E402


def test_fsync_dir_is_best_effort(tmp_path):
    # Real dir: must not raise. Bogus path: must not raise (best-effort, swallows OSError).
    io_helpers.fsync_dir(tmp_path)
    io_helpers.fsync_dir(tmp_path / "does-not-exist")


def test_save_antigravity_credentials_atomic_0600(tmp_path):
    path = tmp_path / "nested" / "creds.json"
    agmod.save_antigravity_credentials(path, {"not_a_token": True}, {"access_token": "abc"})
    # File exists, is exactly 0600, holds valid JSON, and left no temp file behind.
    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert isinstance(json.loads(path.read_text()), dict)
    leftovers = [p.name for p in path.parent.iterdir() if p.name != "creds.json"]
    assert leftovers == []


def test_save_antigravity_credentials_merges_token(tmp_path):
    path = tmp_path / "creds.json"
    raw = {"token": {"access_token": "old", "token_type": "Bearer"}}
    agmod.save_antigravity_credentials(path, raw, {"access_token": "new", "refresh_token": "r"})
    data = json.loads(path.read_text())
    assert data["token"]["access_token"] == "new"
    assert data["token"]["refresh_token"] == "r"


def test_gemini_is_timeout_exc():
    assert gmod._is_timeout_exc(TimeoutError()) is True
    assert gmod._is_timeout_exc(socket.timeout()) is True
    assert gmod._is_timeout_exc(urllib.error.URLError(socket.timeout())) is True
    assert gmod._is_timeout_exc(urllib.error.URLError(TimeoutError())) is True
    # Non-timeouts must NOT be classified as timeouts.
    assert gmod._is_timeout_exc(ValueError("boom")) is False
    assert gmod._is_timeout_exc(urllib.error.URLError(ConnectionRefusedError())) is False


def test_no_duplicate_atomic_write_definitions():
    # backend's _atomic_write_text must BE the shared helper, not a fork.
    # (os.fsync / mkstemp outside io_helpers: tests/test_enforced_rules.py)
    import accounting
    import backend
    import pricing_data
    import providers.cost as costmod
    for mod in (backend, pricing_data, costmod, agmod, accounting):
        assert not hasattr(mod, "_fsync_dir"), f"{mod.__name__} reintroduced a local _fsync_dir"
        assert getattr(mod, "fsync_dir", io_helpers.fsync_dir) is io_helpers.fsync_dir
    assert backend._atomic_write_text is io_helpers.atomic_write_text
    for mod in (pricing_data, costmod, agmod, accounting):
        assert getattr(mod, "atomic_write_text", io_helpers.atomic_write_text) is io_helpers.atomic_write_text


def test_atomic_write_text_perms_and_no_leftovers(tmp_path):
    # The one shared recipe: 0600 target, 0700 parent, no orphaned temp files.
    target = tmp_path / "sub" / "file.json"
    io_helpers.atomic_write_text(target, "{}")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert [p.name for p in target.parent.iterdir()] == ["file.json"]


def test_atomic_write_text_fsync_flag(tmp_path, monkeypatch):
    import os

    fsync_calls = []
    dir_sync_calls = []
    real_fsync = os.fsync
    real_fsync_dir = io_helpers.fsync_dir

    def tracked_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    def tracked_fsync_dir(p):
        dir_sync_calls.append(Path(p))
        return real_fsync_dir(p)

    monkeypatch.setattr(os, "fsync", tracked_fsync)
    monkeypatch.setattr(io_helpers, "fsync_dir", tracked_fsync_dir)

    # Default fsync=True syncs both the temp file and parent dir.
    durable = tmp_path / "durable" / "a.json"
    io_helpers.atomic_write_text(durable, '{"durable":true}')
    assert len(dir_sync_calls) == 1
    assert len(fsync_calls) == 2  # temp file + dir_fd inside fsync_dir

    fsync_calls.clear()
    dir_sync_calls.clear()

    # fsync=False skips both syncs while keeping atomic 0600/0700 semantics and no leftovers.
    transient = tmp_path / "transient" / "b.json"
    io_helpers.atomic_write_text(transient, '{"durable":false}', fsync=False)
    assert fsync_calls == []
    assert dir_sync_calls == []
    assert transient.read_text() == '{"durable":false}'
    assert stat.S_IMODE(transient.stat().st_mode) == 0o600
    assert stat.S_IMODE(transient.parent.stat().st_mode) == 0o700
    assert [p.name for p in transient.parent.iterdir()] == ["b.json"]


@pytest.mark.asyncio
async def test_to_daemon_thread_burst_runs_concurrently():
    # A burst of 8 x 0.5s tasks must run concurrently (not serialize onto one worker), or
    # slow-but-healthy providers turn into spurious "timeouts".
    import asyncio
    import threading
    import time

    seen_daemon = []

    def task_fn(val):
        seen_daemon.append(threading.current_thread().daemon)
        time.sleep(0.2)
        return val * 2

    # Warm-up first: the bug only bit once a previous call had left a worker idle.
    assert await io_helpers.to_daemon_thread(task_fn, 21) == 42
    await asyncio.sleep(0.05)

    start = time.monotonic()
    results = await asyncio.gather(*[io_helpers.to_daemon_thread(task_fn, i) for i in range(8)])
    elapsed = time.monotonic() - start

    assert results == [i * 2 for i in range(8)]
    # Serialized would be 1.6s; concurrent is ~0.2s. 0.8s leaves slack for a loaded CI box.
    assert elapsed < 0.8, f"burst took {elapsed:.2f}s — to_daemon_thread is serializing calls"
    # Every worker must be a daemon so a stuck one can never gate interpreter exit.
    assert seen_daemon and all(seen_daemon)


@pytest.mark.asyncio
async def test_to_daemon_thread_cancelled_future_skips_loop_wakeup(monkeypatch):
    """A timed-out/cancelled to_daemon_thread worker must not call loop.call_soon_threadsafe
    when it finishes later — otherwise it can write to a closing loop's self-pipe and trigger
    SIGPIPE (exit 141) after backend.main() sets SIGPIPE to SIG_DFL."""
    import asyncio
    import threading

    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow():
        entered.set()
        release.wait(timeout=5.0)
        finished.set()
        return "late"

    loop = asyncio.get_running_loop()
    wakeups = []
    real_call_soon_threadsafe = loop.call_soon_threadsafe

    def tracked_call_soon_threadsafe(*args, **kwargs):
        wakeups.append(args)
        return real_call_soon_threadsafe(*args, **kwargs)

    monkeypatch.setattr(loop, "call_soon_threadsafe", tracked_call_soon_threadsafe)

    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(io_helpers.to_daemon_thread(slow), timeout=0.05)
        assert entered.wait(timeout=1.0)
    finally:
        release.set()

    assert finished.wait(timeout=1.0)
    # Give the worker thread a brief window to finish its post-func check.
    await asyncio.sleep(0.05)
    assert wakeups == []

