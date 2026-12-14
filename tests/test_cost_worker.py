"""The cost scan as a detached worker process: result file, lock, join, timeout carry.

These tests run REAL worker subprocesses against the per-test home. Where a test needs a
provider to be slow or fail it spawns a small wrapper script (``worker_stub``) that patches
one summarizer and then runs ``cost_worker.main``, so no test-only hook exists in the code
under test.
"""
import asyncio
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import MagicMock, patch

import pytest
import time_machine

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

import backend  # noqa: E402
import cost_worker  # noqa: E402

_STUB = textwrap.dedent('''
    import json, os, sys, time
    sys.path.insert(0, {code!r})
    import accounting
    gate = os.environ.get("STUB_GATE_CLAUDE")
    real_claude = accounting.local_claude_token_summary
    def claude(*a, **k):
        if os.environ.get("STUB_FAIL_CLAUDE"):
            raise ValueError("boom")
        give_up = time.time() + 25
        while gate and not os.path.exists(gate) and time.time() < give_up:
            time.sleep(0.02)
        return real_claude(*a, **k)
    accounting.local_claude_token_summary = claude
    canned = os.environ.get("STUB_CANNED_CODEX")
    if canned:
        accounting.local_codex_token_summary = lambda *a, **k: json.loads(canned)
    import cost_worker
    sys.exit(cost_worker.main())
''')


@pytest.fixture(autouse=True)
def worker_mode(monkeypatch):
    monkeypatch.setattr(backend, "COST_SCAN_IN_PROCESS", False)
    # _claude_extra_roots would otherwise read transcripts outside the test home.
    for name in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def spawned(monkeypatch):
    """Every worker the backend spawns, ended at teardown so no test leaks a process."""
    procs: list[subprocess.Popen] = []
    real_start = cost_worker.start_scan

    def start():
        handle = real_start()
        procs.append(handle.proc)
        return handle

    monkeypatch.setattr(cost_worker, "start_scan", start)
    yield procs
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


@pytest.fixture
def worker_stub(tmp_path, monkeypatch):
    """Point the spawned command at the wrapper script; returns the release gate path."""
    script = tmp_path / "stub_worker.py"
    script.write_text(_STUB.format(code=str(CODE_DIR)))
    gate = tmp_path / "gate"
    monkeypatch.setenv("STUB_GATE_CLAUDE", str(gate))
    monkeypatch.setattr(cost_worker, "worker_command", lambda: [sys.executable, str(script)])
    return gate


@pytest.fixture
def transcript():
    """One Claude message from today, so the claude summary exists."""
    path = Path.home() / ".claude" / "projects" / "p" / "s.jsonl"
    path.parent.mkdir(parents=True)
    stamp = dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")
    path.write_text(json.dumps({
        "type": "assistant", "timestamp": stamp, "uuid": "u1",
        "message": {"id": "m1", "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 1000, "output_tokens": 500}}}) + "\n")
    return path


def _env():
    return {**os.environ, "HOME": str(Path.home())}


def _run_worker(timeout=20):
    return subprocess.run([sys.executable, str(cost_worker.WORKER_PATH)], env=_env(),
                          capture_output=True, text=True, timeout=timeout)


def _wait_for(predicate, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _iso():
    return dt.datetime.now(dt.UTC).isoformat()


def _cached_with_cost():
    return {"timestamp": _iso(), "providers": {
        "claude": {"label": "Claude", "status": "ok", "limits": [], "costSummary": {"cost30d": 12.5}},
        "codex": {"label": "Codex", "status": "ok", "limits": [], "costSummary": {"cost30d": 4.0}},
    }}


async def _build(timeout=8.0, cached=None, cookies_delay=0.0):
    args = MagicMock()
    args.no_network = False
    args.timeout = timeout

    async def provider(func, *a, **k):
        return dict(k.get("fallback", {"label": "x"}), status="ok", limits=[])

    async def benign_rpc(*a, **k):
        return {"label": "Codex", "status": "not-running", "limits": []}

    async def collect(*a, **k):
        await asyncio.sleep(cookies_delay)
        return [], {}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached or {}), \
         patch("backend.collect_browser_sessions", side_effect=collect), \
         patch("backend.run_threaded_provider", side_effect=provider), \
         patch("backend.run_claude_api", side_effect=benign_rpc), \
         patch("backend.run_codex_rpc", side_effect=benign_rpc):
        return await backend.build_snapshot(args)


def _result():
    return json.loads(cost_worker.COST_SCAN_RESULT_PATH.read_text())


# --- the worker ---------------------------------------------------------------------------

def test_worker_publishes_the_result_file(transcript):
    proc = _run_worker()
    assert proc.returncode == 0, proc.stderr
    path = cost_worker.COST_SCAN_RESULT_PATH
    assert path.stat().st_mode & 0o777 == 0o600
    assert cost_worker.COST_SCAN_LOCK_PATH.stat().st_mode & 0o777 == 0o600
    doc = _result()
    assert set(doc) == {"runId", "startedAt", "finishedAt", "summaries", "pending", "errors", "incomplete"}
    assert len(doc["runId"]) == 32 and doc["finishedAt"] >= doc["startedAt"]
    assert doc["pending"] == [] and doc["errors"] == {} and doc["incomplete"] is False
    assert list(doc["summaries"]) == list(cost_worker.COST_SCAN_ORDER)
    assert doc["summaries"]["claude"]["title"] and doc["summaries"]["codex"] is None


def test_worker_writes_only_under_its_home(transcript):
    home = Path.home()
    assert _run_worker().returncode == 0
    probe = ("import cost_worker, providers.cost as c, accounting;"
             "print(cost_worker.COST_SCAN_RESULT_PATH, cost_worker.COST_SCAN_LOCK_PATH,"
             " c.COST_ARCHIVE_PATH, c.ANTIGRAVITY_LEDGER_PATH, sep='\\n')")
    out = subprocess.run([sys.executable, "-c", probe], cwd=CODE_DIR, env=_env(),
                         capture_output=True, text=True, check=True).stdout.split()
    assert out and all(Path(p).is_relative_to(home / ".tallybar") for p in out)
    assert (home / ".tallybar" / "cost_scan_result.json").is_file()


def test_second_worker_exits_at_once_while_the_lock_is_held():
    fd = cost_worker._try_lock()
    assert fd is not None
    try:
        started = time.monotonic()
        proc = _run_worker()
        assert proc.returncode == 0 and time.monotonic() - started < 5
        assert not cost_worker.COST_SCAN_RESULT_PATH.exists()
    finally:
        os.close(fd)


def test_lock_left_by_a_dead_worker_does_not_block(worker_stub, transcript):
    handle = cost_worker.start_scan()
    try:
        assert _wait_for(cost_worker.COST_SCAN_RESULT_PATH.exists)
        handle.proc.send_signal(signal.SIGKILL)
        handle.proc.wait()
    finally:
        if handle.proc.poll() is None:
            handle.proc.kill()
            handle.proc.wait()
    assert cost_worker.COST_SCAN_LOCK_PATH.exists()
    assert _result()["finishedAt"] is None
    worker_stub.touch()
    assert _run_worker().returncode == 0
    assert _result()["finishedAt"] is not None


def test_worker_stdio_is_not_inherited(worker_stub, transcript, spawned):
    handle = cost_worker.start_scan()
    assert _wait_for(cost_worker.COST_SCAN_RESULT_PATH.exists)
    for fd in (0, 1, 2):
        assert os.readlink(f"/proc/{handle.proc.pid}/fd/{fd}") == "/dev/null"
    assert os.getsid(handle.proc.pid) == handle.proc.pid
    worker_stub.touch()
    assert handle.proc.wait(timeout=10) == 0


def test_a_cut_scan_records_the_rest_as_pending(monkeypatch):
    monkeypatch.setattr(signal, "alarm", lambda seconds: 0)

    def cut(deadline, on_provider_done=None, order=None):
        on_provider_done("codex", {"cost30d": 1.0}, None)
        on_provider_done("gemini", None, "ValueError: bad")
        raise TimeoutError

    with patch("providers.cost.compute_local_cost_summaries", cut):
        assert cost_worker.main() == 0
    doc = _result()
    assert doc["incomplete"] is True and doc["finishedAt"] is not None
    assert doc["summaries"] == {"codex": {"cost30d": 1.0}, "gemini": None}
    assert doc["pending"] == ["grok", "opencode", "antigravity", "claude"]
    assert doc["errors"] == {"gemini": "ValueError: bad"}


def test_an_unexpected_exception_is_recorded_before_exiting_non_zero(monkeypatch):
    monkeypatch.setattr(signal, "alarm", lambda seconds: 0)

    def crash(deadline, on_provider_done=None, order=None):
        raise RuntimeError("scan blew up")

    with patch("providers.cost.compute_local_cost_summaries", crash):
        assert cost_worker.main() == 1
    doc = _result()
    assert doc["incomplete"] is True and doc["finishedAt"] is not None
    assert doc["errors"]["worker"] == "RuntimeError: scan blew up"


# --- the backend's side -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_parent_applies_the_result_that_lands_during_its_wait(transcript, spawned):
    res = await _build()
    cost = res["providers"]["claude"]["costSummary"]
    assert cost["title"] and not cost.get("stale")
    diag = res["diagnostics"]
    assert not any(k in diag for k in ("cost_scan_running", "cost_summary_timeout", "cost_scan_worker_error"))
    assert spawned and spawned[0].wait(timeout=5) == 0


@pytest.mark.asyncio
async def test_parent_joins_a_running_worker(worker_stub, transcript, spawned, monkeypatch):
    running = cost_worker.start_scan()
    assert _wait_for(cost_worker.COST_SCAN_RESULT_PATH.exists)
    started_id = _result()["runId"]
    # The refresh's own spawn must find the lock held and exit; the running worker's result
    # is the one it applies once the gate opens.
    loop = asyncio.get_running_loop()
    loop.call_later(0.6, worker_stub.touch)
    res = await _build()
    assert res["providers"]["claude"]["costSummary"]["title"]
    assert "cost_summary_timeout" not in res["diagnostics"]
    assert _result()["runId"] == started_id
    assert spawned[-1].wait(timeout=5) == 0 and running.proc.wait(timeout=10) == 0


@pytest.mark.asyncio
async def test_timeout_carries_the_stale_cost_and_leaves_the_worker_running(worker_stub, transcript, spawned):
    res = await _build(timeout=0.8, cached=_cached_with_cost())
    diag = res["diagnostics"]
    assert diag["cost_scan_running"] is True and diag["cost_summary_timeout"] is True
    claude = res["providers"]["claude"]["costSummary"]
    assert claude["cost30d"] == 12.5 and claude["stale"] is True
    worker = spawned[0]
    assert worker.poll() is None
    worker_stub.touch()
    assert worker.wait(timeout=10) == 0
    assert _result()["incomplete"] is False
    # With the scan finished, the next refresh's own scan is fresh and uncarried.
    nxt = await _build()
    assert not nxt["providers"]["claude"]["costSummary"].get("stale")
    assert "cost_summary_timeout" not in nxt["diagnostics"]


@pytest.mark.real_clock("the worker process stamps its result with the real clock")
@pytest.mark.asyncio
async def test_finished_providers_apply_while_another_is_pending(worker_stub, transcript, spawned, monkeypatch):
    monkeypatch.setenv("STUB_CANNED_CODEX", json.dumps({"cost30d": 7.0}))
    running = cost_worker.start_scan()
    # Codex is in the result before the refresh starts, so it joins a scan that is only
    # waiting on Claude.
    assert _wait_for(lambda: cost_worker.COST_SCAN_RESULT_PATH.exists()
                     and "codex" in _result()["summaries"])
    res = await _build(timeout=0.5, cached=_cached_with_cost())
    assert res["providers"]["codex"]["costSummary"] == {"cost30d": 7.0}
    assert res["providers"]["claude"]["costSummary"]["stale"] is True
    assert res["diagnostics"]["cost_scan_running"] is True
    worker_stub.touch()
    assert running.proc.wait(timeout=10) == 0


@pytest.mark.asyncio
async def test_a_failed_provider_is_reported_and_carried(worker_stub, transcript, spawned, monkeypatch):
    monkeypatch.setenv("STUB_FAIL_CLAUDE", "1")
    res = await _build(cached=_cached_with_cost())
    assert res["diagnostics"]["cost_summary_error"].startswith("claude: ValueError: boom")
    assert res["providers"]["claude"]["costSummary"]["stale"] is True
    assert "cost_scan_running" not in res["diagnostics"]


@pytest.mark.asyncio
async def test_a_finished_but_cut_scan_applies_what_completed(monkeypatch, spawned):
    monkeypatch.setattr(cost_worker, "worker_command", lambda: [sys.executable, "-c", "pass"])

    async def land():
        await asyncio.sleep(0.3)
        cost_worker.COST_SCAN_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
        cost_worker.COST_SCAN_RESULT_PATH.write_text(json.dumps({
            "runId": "r1", "startedAt": time.time(), "finishedAt": time.time(),
            "summaries": {"codex": {"cost30d": 9.0}}, "pending": ["claude"],
            "errors": {}, "incomplete": True}))

    landing = asyncio.ensure_future(land())
    res = await _build(timeout=3.0, cached=_cached_with_cost())
    await landing
    assert res["providers"]["codex"]["costSummary"] == {"cost30d": 9.0}
    assert res["providers"]["claude"]["costSummary"]["stale"] is True
    assert res["diagnostics"]["cost_scan_running"] is True


@pytest.mark.asyncio
async def test_a_crashed_worker_is_an_error_not_a_running_scan(monkeypatch, spawned):
    monkeypatch.setattr(cost_worker, "worker_command", lambda: [sys.executable, "-c", "pass"])

    async def land():
        await asyncio.sleep(0.3)
        cost_worker.COST_SCAN_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
        cost_worker.COST_SCAN_RESULT_PATH.write_text(json.dumps({
            "runId": "r2", "startedAt": time.time(), "finishedAt": time.time(),
            "summaries": {}, "pending": list(cost_worker.COST_SCAN_ORDER),
            "errors": {"worker": "RuntimeError: scan blew up"}, "incomplete": True}))

    landing = asyncio.ensure_future(land())
    res = await _build(timeout=3.0, cached=_cached_with_cost())
    await landing
    assert res["diagnostics"]["cost_summary_error"] == "worker: RuntimeError: scan blew up"
    assert "cost_scan_running" not in res["diagnostics"]
    assert res["providers"]["claude"]["costSummary"]["stale"] is True


@pytest.mark.asyncio
async def test_a_worker_that_dies_without_a_result_is_reported_at_once(monkeypatch, spawned):
    monkeypatch.setattr(cost_worker, "worker_command",
                        lambda: [sys.executable, "-c", "raise SystemExit(2)"])
    started = time.monotonic()
    res = await _build(timeout=8.0, cached=_cached_with_cost())
    assert time.monotonic() - started < 4
    assert "status 2" in res["diagnostics"]["cost_summary_error"]
    assert res["providers"]["claude"]["costSummary"]["stale"] is True
    assert "cost_scan_running" not in res["diagnostics"]


@pytest.mark.asyncio
async def test_spawn_failure_falls_back_to_the_in_process_scan(monkeypatch):
    monkeypatch.setattr(cost_worker, "worker_command", lambda: ["/nonexistent/tallybar-worker"])
    with patch("backend.compute_local_cost_summaries",
               side_effect=lambda deadline=None: {"claude": {"cost30d": 5.0}}):
        res = await _build()
    assert res["providers"]["claude"]["costSummary"] == {"cost30d": 5.0}
    assert res["diagnostics"]["cost_scan_worker_error"].startswith("FileNotFoundError")
    assert "cost_scan_running" not in res["diagnostics"]


@pytest.mark.asyncio
async def test_wait_is_bounded_by_the_refresh_timeout(worker_stub, transcript, spawned):
    # The wait starts with the refresh, so a cookie step that outlasts the timeout leaves
    # none of it to wait out at the merge.
    started = time.monotonic()
    res = await _build(timeout=1.0, cookies_delay=1.2)
    elapsed = time.monotonic() - started
    assert res["diagnostics"]["cost_scan_running"] is True
    # Waiting again at the merge would add the whole timeout to the 1.2 s cookie step.
    assert elapsed < 1.2 + 0.5, elapsed
    assert elapsed <= backend.refresh_worst_case_seconds(1.0) + 0.5
    worker_stub.touch()
    assert spawned[0].wait(timeout=10) == 0


# --- review fixes ---------------------------------------------------------------------------

def test_a_filesystem_that_cannot_lock_fails_the_worker(monkeypatch):
    import fcntl

    def enolck(fd, op):
        raise OSError(37, "No locks available")

    monkeypatch.setattr(fcntl, "flock", enolck)
    with pytest.raises(OSError):
        cost_worker._try_lock()
    assert cost_worker.main() == cost_worker.EXIT_CANNOT_LOCK


def test_a_worker_that_cannot_lock_exits_with_the_fallback_status(monkeypatch):
    import fcntl

    monkeypatch.setattr(fcntl, "flock", lambda fd, op: (_ for _ in ()).throw(OSError(37, "No locks")))
    assert cost_worker.main() == cost_worker.EXIT_CANNOT_LOCK


@pytest.mark.asyncio
async def test_a_filesystem_that_cannot_lock_scans_in_process(monkeypatch, spawned):
    monkeypatch.setattr(cost_worker, "worker_command", lambda: [
        sys.executable, "-c", f"raise SystemExit({cost_worker.EXIT_CANNOT_LOCK})"])
    with patch("backend.compute_local_cost_summaries",
               side_effect=lambda deadline=None: {"claude": {"cost30d": 5.0}}):
        res = await _build(timeout=8.0)
    assert res["providers"]["claude"]["costSummary"] == {"cost30d": 5.0}
    assert "lock" in res["diagnostics"]["cost_scan_worker_error"]
    assert "cost_summary_error" not in res["diagnostics"]


@pytest.mark.asyncio
async def test_a_run_finishing_as_the_refresh_starts_is_scanned_again(worker_stub, transcript, spawned):
    worker_stub.write_text("")
    # A holder is tearing down after writing a finished run; the spawned worker finds the lock held.
    baseline = {"runId": "old", "startedAt": time.time() - 5, "finishedAt": time.time() - 1,
                "summaries": {}, "pending": [], "errors": {}, "incomplete": False}
    cost_worker.COST_SCAN_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cost_worker.COST_SCAN_RESULT_PATH.write_text(json.dumps(baseline))
    fd = cost_worker._try_lock()
    assert fd is not None
    handle = cost_worker.start_scan()
    spawned.append(handle.proc)
    assert handle.proc.wait(timeout=20) == 0
    os.close(fd)
    outcome = await cost_worker.await_scan(handle, time.monotonic() + 20)
    spawned.append(handle.proc)
    assert outcome.finished and outcome.result["runId"] != "old"


# --- a finished run the refresh's own scan did not replace; a worker killed mid-scan ---------

def _finished_run(started_ago, claude=None):
    claude = {"cost30d": 3.25} if claude is None else claude
    started = time.time() - started_ago
    cost_worker.COST_SCAN_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cost_worker.COST_SCAN_RESULT_PATH.write_text(json.dumps({
        "runId": "finished-run", "startedAt": started, "finishedAt": started + 5,
        "summaries": {"claude": claude}, "pending": [], "errors": {}, "incomplete": False}))
    return started


@pytest.mark.real_clock("the worker process stamps its result with the real clock")
@pytest.mark.asyncio
async def test_a_finished_run_is_used_when_the_new_scan_outlasts_the_refresh(
        worker_stub, transcript, spawned):
    started = _finished_run(60)
    res = await _build(timeout=0.8)
    claude = res["providers"]["claude"]["costSummary"]
    assert claude["cost30d"] == 3.25 and claude["stale"] is True
    assert backend._parse_iso_utc(claude["staleAsOf"]).timestamp() == pytest.approx(started, abs=1)
    assert res["diagnostics"]["cost_scan_running"] is True
    worker_stub.touch()
    assert spawned[0].wait(timeout=10) == 0


@pytest.mark.real_clock("the worker process stamps its result with the real clock")
@pytest.mark.asyncio
async def test_a_newer_cached_cost_beats_the_finished_run(worker_stub, transcript, spawned):
    _finished_run(60)
    res = await _build(timeout=0.8, cached=_cached_with_cost())
    assert res["providers"]["claude"]["costSummary"]["cost30d"] == 12.5
    worker_stub.touch()
    assert spawned[0].wait(timeout=10) == 0


@pytest.mark.real_clock("the worker process stamps its result with the real clock")
@pytest.mark.asyncio
@pytest.mark.parametrize("age", ["yesterday", "seven-hours"])
async def test_an_old_finished_run_is_not_used(worker_stub, transcript, spawned, age):
    midnight = dt.datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    ago = (time.time() - midnight.timestamp() + 60) if age == "yesterday" else 7 * 3600
    _finished_run(ago)
    res = await _build(timeout=0.8)
    assert "costSummary" not in res["providers"]["claude"]
    worker_stub.touch()
    assert spawned[0].wait(timeout=10) == 0


@pytest.mark.real_clock("the worker process stamps its result with the real clock")
@pytest.mark.asyncio
async def test_a_worker_killed_mid_scan_still_applies_its_finished_providers(monkeypatch, spawned):
    code = textwrap.dedent('''
        import json, pathlib, time
        path = pathlib.Path.home() / ".tallybar" / "cost_scan_result.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "runId": "partial", "startedAt": time.time(), "finishedAt": None,
            "summaries": {"codex": {"cost30d": 7.0}},
            "pending": ["gemini", "grok", "antigravity", "claude"],
            "errors": {}, "incomplete": False}))
        raise SystemExit(2)
    ''')
    monkeypatch.setattr(cost_worker, "worker_command", lambda: [sys.executable, "-c", code])
    res = await _build(timeout=8.0, cached=_cached_with_cost())
    assert res["providers"]["codex"]["costSummary"] == {"cost30d": 7.0}
    assert "status 2" in res["diagnostics"]["cost_summary_error"]
    assert res["providers"]["claude"]["costSummary"]["stale"] is True
    assert "cost_scan_running" not in res["diagnostics"]
    assert "cost_summary_timeout" not in res["diagnostics"]


@pytest.mark.parametrize("started,filled", [((2026, 6, 9, 23, 30), False), ((2026, 6, 10, 0, 30), True)])
def test_a_finished_run_from_another_local_day_is_not_used(started, filled):
    zone = ZoneInfo("America/New_York")
    with time_machine.travel(dt.datetime(2026, 6, 10, 1, 0, tzinfo=zone), tick=False):
        doc = {"startedAt": dt.datetime(*started, tzinfo=zone).timestamp(),
               "summaries": {"claude": {"cost30d": 1.0}, "codex": {"cost30d": 2.0}, "gemini": {"cost30d": 3.0}},
               "errors": {"gemini": "OSError: boom"}}
        providers = {"claude": {"label": "Claude"}, "gemini": {"label": "Gemini"},
                     "codex": {"label": "Codex", "costSummary": {"cost30d": 9.0}}}
        filled_names = backend.fill_cost_from_finished_run(providers, doc, {"claude", "codex", "gemini"}, None)
    assert filled_names == ({"claude"} if filled else set())
    assert providers["codex"]["costSummary"] == {"cost30d": 9.0}
    assert "costSummary" not in providers["gemini"]


def test_worker_fsyncs_only_on_finish_while_publishing_partials(monkeypatch):
    monkeypatch.setattr(signal, "alarm", lambda seconds: 0)
    monkeypatch.setattr(cost_worker, "PARTIAL_FLUSH_INTERVAL", 0.08)
    real_fsync = os.fsync
    real_write = cost_worker.atomic_write_text
    fsync_calls = []
    write_calls = []

    def tracked_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    def tracked_write(path, text, mode=0o600, *, fsync=True):
        write_calls.append((fsync, json.loads(text)))
        return real_write(path, text, mode=mode, fsync=fsync)

    monkeypatch.setattr(os, "fsync", tracked_fsync)
    monkeypatch.setattr(cost_worker, "atomic_write_text", tracked_write)

    def fake_scan(deadline, on_provider_done=None, order=None):
        assert fsync_calls == []  # initial write skipped fsync
        assert len(write_calls) == 1
        # Complete five providers out of COST_SCAN_ORDER; they coalesce into one partial write.
        for name, cost in (("antigravity", 4.0), ("opencode", 3.5), ("grok", 3.0), ("gemini", 2.0), ("codex", 1.0)):
            on_provider_done(name, {"cost30d": cost}, None)
        # Immediately after rapid completions, no partial write has fired yet.
        assert len(write_calls) == 1
        assert fsync_calls == []
        # Wait for the trailing-edge partial flush while the slow provider is still pending.
        assert _wait_for(lambda: len(write_calls) == 2, seconds=2.0)
        partial_fsync, partial_doc = write_calls[1]
        assert partial_fsync is False
        assert fsync_calls == []
        assert list(partial_doc["summaries"]) == ["codex", "gemini", "grok", "opencode", "antigravity"]
        assert partial_doc["pending"] == ["claude"]
        assert partial_doc["finishedAt"] is None
        on_provider_done("claude", {"cost30d": 5.0}, None)

    with patch("providers.cost.compute_local_cost_summaries", fake_scan):
        assert cost_worker.main() == 0

    # Startup header + 1 coalesced partial flush + 1 final fsync'd write.
    assert len(write_calls) == 3
    assert [fsync for fsync, _ in write_calls] == [False, False, True]
    # Final finish() write syncs temp file + parent directory (2 os.fsync calls total).
    assert len(fsync_calls) == 2
    doc = _result()
    assert doc["finishedAt"] is not None
    assert doc["pending"] == []
    assert list(doc["summaries"]) == list(cost_worker.COST_SCAN_ORDER)


def test_fast_scan_under_flush_interval_performs_two_writes_and_at_most_two_reads(monkeypatch):
    import threading

    monkeypatch.setattr(signal, "alarm", lambda seconds: 0)
    monkeypatch.setattr(cost_worker, "PARTIAL_FLUSH_INTERVAL", 1.0)
    real_write = cost_worker.atomic_write_text
    real_read = cost_worker.read_result
    write_fsyncs = []
    read_count = 0

    def tracked_write(path, text, mode=0o600, *, fsync=True):
        write_fsyncs.append(fsync)
        return real_write(path, text, mode=mode, fsync=fsync)

    def tracked_read():
        nonlocal read_count
        read_count += 1
        return real_read()

    monkeypatch.setattr(cost_worker, "atomic_write_text", tracked_write)
    monkeypatch.setattr(cost_worker, "read_result", tracked_read)

    def fast_scan(deadline, on_provider_done=None, order=None):
        # Complete in reverse order well under PARTIAL_FLUSH_INTERVAL.
        for idx, name in enumerate(reversed(order)):
            time.sleep(0.01)
            on_provider_done(name, {"cost30d": float(idx + 1)}, None)

    done = threading.Event()
    worker_rc = []

    def run_worker():
        with patch("providers.cost.compute_local_cost_summaries", fast_scan):
            worker_rc.append(cost_worker.main())
        done.set()

    proc = MagicMock()
    proc.poll.side_effect = lambda: 0 if done.is_set() else None
    handle = cost_worker.ScanHandle(proc, baseline=None)

    worker_thread = threading.Thread(target=run_worker, daemon=True)
    worker_thread.start()
    outcome = asyncio.run(cost_worker.await_scan(handle, time.monotonic() + 5.0))
    worker_thread.join(timeout=5.0)

    assert worker_rc == [0]
    assert outcome.finished is True
    assert write_fsyncs == [False, True]
    assert read_count <= 2
    assert list(outcome.result["summaries"]) == list(cost_worker.COST_SCAN_ORDER)


def test_compute_local_cost_summaries_runs_providers_concurrently_and_preserves_order(monkeypatch, tmp_path):
    import threading
    import accounting
    from providers import cost as costmod
    from providers import grok as grokmod

    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    monkeypatch.setattr(grokmod, "grok_billing_period", lambda: None)

    caller_thread = threading.current_thread()
    callback_threads = []
    callback_names = []
    active = 0
    max_active = 0
    active_lock = threading.Lock()
    delays = {
        "codex": 0.06,
        "gemini": 0.09,
        "grok": 0.03,
        "opencode": 0.05,
        "antigravity": 0.18,
        "claude": 0.12,
    }

    def make_runner(name):
        def _run(**_k):
            nonlocal active, max_active
            with active_lock:
                active += 1
                max_active = max(max_active, active)
            try:
                time.sleep(delays[name])
                return {"source": name, "monthlyTokenUsage": []}
            finally:
                with active_lock:
                    active -= 1
        return _run

    for name in ("codex", "claude", "gemini", "grok", "opencode"):
        monkeypatch.setattr(accounting, f"local_{name}_token_summary", make_runner(name))
    monkeypatch.setattr(costmod, "antigravity_ledger_cost_summary", make_runner("antigravity"))

    def on_done(name, summary, error):
        callback_threads.append(threading.current_thread())
        callback_names.append(name)
        assert error is None and summary["source"] == name

    started = time.monotonic()
    summaries = costmod.compute_local_cost_summaries(
        deadline=time.time() + 10.0,
        on_provider_done=on_done,
        order=cost_worker.COST_SCAN_ORDER,
    )
    elapsed = time.monotonic() - started

    assert max_active >= 2
    # Serial sum is 0.48 s; concurrent wall time should track the slowest provider (~0.18 s).
    assert elapsed < 0.38, f"expected concurrent execution, took {elapsed:.3f}s"
    assert list(summaries) == list(cost_worker.COST_SCAN_ORDER)
    assert set(callback_names) == set(cost_worker.COST_SCAN_ORDER)
    assert all(t is caller_thread for t in callback_threads)


def test_compute_local_cost_summaries_timeout_aborts_without_waiting_or_archiving(monkeypatch, tmp_path):
    import threading
    import accounting
    from providers import cost as costmod
    from providers import grok as grokmod

    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    monkeypatch.setattr(grokmod, "grok_billing_period", lambda: None)

    release = threading.Event()
    archive_called = []
    monkeypatch.setattr(costmod, "update_cost_archive", lambda *a, **k: archive_called.append(1))

    def slow_runner(**_k):
        release.wait(timeout=5.0)
        return {"monthlyTokenUsage": []}

    def cut_runner(**_k):
        time.sleep(0.03)
        raise accounting.LogScanIncomplete("deadline passed")

    for name in ("codex", "gemini", "grok"):
        monkeypatch.setattr(accounting, f"local_{name}_token_summary", slow_runner)
    monkeypatch.setattr(accounting, "local_claude_token_summary", cut_runner)
    monkeypatch.setattr(costmod, "antigravity_ledger_cost_summary", slow_runner)

    started = time.monotonic()
    try:
        with pytest.raises(accounting.LogScanIncomplete):
            costmod.compute_local_cost_summaries(deadline=time.time() + 10.0)
        elapsed = time.monotonic() - started
    finally:
        release.set()

    assert elapsed < 0.5, f"abort blocked on sibling threads: {elapsed:.3f}s"
    assert archive_called == []


@pytest.mark.asyncio
async def test_await_scan_offloads_usable_to_daemon_thread_and_skips_idle_ticks(monkeypatch):
    import threading

    loop_thread = threading.current_thread()
    caller_threads = []
    real_usable = cost_worker._usable

    def tracked_usable(handle):
        caller_threads.append((threading.current_thread(), threading.current_thread().daemon))
        return real_usable(handle)

    monkeypatch.setattr(cost_worker, "_usable", tracked_usable)

    proc = MagicMock()
    proc.poll.return_value = None
    handle = cost_worker.ScanHandle(proc, baseline=None)

    cost_worker.COST_SCAN_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cost_worker.atomic_write_text(
        cost_worker.COST_SCAN_RESULT_PATH,
        json.dumps({
            "runId": "r-offload", "startedAt": time.time(), "finishedAt": None,
            "summaries": {"codex": {"cost30d": 1.0}},
            "pending": ["gemini", "grok", "antigravity", "claude"],
            "errors": {}, "incomplete": False,
        }),
        fsync=False,
    )

    async def finish_later():
        # Let several 50 ms idle poll ticks elapse without changing the file.
        await asyncio.sleep(0.22)
        cost_worker.atomic_write_text(
            cost_worker.COST_SCAN_RESULT_PATH,
            json.dumps({
                "runId": "r-offload", "startedAt": time.time(), "finishedAt": time.time(),
                "summaries": {"codex": {"cost30d": 1.0}},
                "pending": [], "errors": {}, "incomplete": False,
            }),
            fsync=False,
        )

    writer = asyncio.create_task(finish_later())
    outcome = await cost_worker.await_scan(handle, time.monotonic() + 3.0)
    await writer

    assert outcome.finished is True
    assert outcome.result["runId"] == "r-offload"
    # Called only on the two stat_key changes (partial + finished), not on idle 50 ms ticks.
    assert len(caller_threads) == 2
    assert all(t is not loop_thread and is_daemon for t, is_daemon in caller_threads)


@pytest.mark.asyncio
async def test_await_scan_honors_deadline_when_offloaded_read_blocks(monkeypatch):
    import threading

    release = threading.Event()
    entered = threading.Event()

    def slow_usable(handle):
        entered.set()
        release.wait(timeout=5.0)
        return None

    monkeypatch.setattr(cost_worker, "_usable", slow_usable)

    cost_worker.COST_SCAN_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    cost_worker.COST_SCAN_RESULT_PATH.write_text("{}")

    proc = MagicMock()
    proc.poll.return_value = None
    handle = cost_worker.ScanHandle(proc, baseline=None)

    started = time.monotonic()
    try:
        outcome = await cost_worker.await_scan(handle, started + 0.15)
        elapsed = time.monotonic() - started
    finally:
        release.set()

    assert entered.is_set()
    assert outcome.finished is False and outcome.result is None
    assert elapsed < 0.6, f"await_scan exceeded deadline: {elapsed:.2f}s"
