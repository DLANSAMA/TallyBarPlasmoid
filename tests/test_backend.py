import argparse
import asyncio
import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch, mock_open, MagicMock

import pytest

# Adjust sys.path to find backend modules
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"))

import backend
import http_helpers
import providers
import cookies

@pytest.mark.asyncio
async def test_run_threaded_provider_success():
    def dummy_func(x):
        return {"status": "ok", "value": x}

    res = await http_helpers.run_threaded_provider(
        dummy_func,
        42,
        timeout=1.0,
        fallback={"status": "fallback"}
    )
    assert res == {"status": "ok", "value": 42}

@pytest.mark.asyncio
async def test_run_threaded_provider_exception(capsys):
    def dummy_func():
        raise ValueError("Oops Bearer ya29.SECRET999")

    res = await http_helpers.run_threaded_provider(
        dummy_func,
        timeout=1.0,
        fallback={"label": "Test", "status": "fallback"}
    )
    assert res["status"] == "api-error"
    assert "Oops" not in res["message"]
    assert "ya29." not in res["message"]
    assert "Test" in res["message"]
    err = capsys.readouterr().err
    assert "ya29.SECRET999" not in err
    assert "[REDACTED]" in err


@pytest.mark.asyncio
async def test_run_threaded_provider_timeout_orphans_a_daemon_thread():
    """A provider whose blocking work outlives the timeout returns status='timeout', AND the
    orphaned worker is a DAEMON thread, so it can never gate the one-shot backend's (or
    pytest's) exit — the teardown-hang an external audit flagged. Reverting run_threaded_provider
    to a non-daemon asyncio.to_thread would fail the daemon assertion below."""
    import threading

    started = threading.Event()
    release = threading.Event()

    def slow():
        started.set()
        release.wait(5)          # outlives the 0.05s timeout; released at the end of the test
        return {"status": "ok"}

    try:
        res = await http_helpers.run_threaded_provider(slow, timeout=0.05, fallback={"label": "X"})
        assert res["status"] == "timeout"
        assert started.wait(1.0)     # the worker really started
        workers = [t for t in threading.enumerate() if t.name == "tallybar-worker" and t.is_alive()]
        assert workers, "the orphaned worker should still be running (tallybar-worker)"
        assert all(t.daemon for t in workers), "orphaned worker MUST be a daemon so it can't gate exit"
    finally:
        release.set()            # let the orphan finish instead of sleeping the full 5s

def test_sqlite_copy(tmp_path):
    src_path = tmp_path / "dummy.sqlite"
    src_path.write_text("dummy db")

    try:
        # sqlite_copy is a context manager: it yields a secure 0600 copy in a
        # 0700 temp dir and tears the whole dir down on exit.
        with cookies.sqlite_copy(src_path) as tmp_path:
            assert tmp_path is not None
            assert tmp_path.exists()
            assert tmp_path.read_text() == "dummy db"

            stat = tmp_path.stat()
            assert stat.st_mode & 0o777 == 0o600

            copied = tmp_path
            tmp_dir = tmp_path.parent

        assert not copied.exists()
        assert not tmp_dir.exists()
    finally:
        if src_path.exists():
            src_path.unlink()

@pytest.mark.asyncio
async def test_find_antigravity_process_local():
    # Force the stdlib /proc fallback (the path that runs in the stdlib-only
    # Plasma runtime) by making the optional psutil import fail.
    cmdline = "language_server\0--app_data_dir=antigravity\0--csrf_token\0mytoken\0--https_server_port\0"
    real_open = open

    def scoped_open(path, *args, **kwargs):
        # Only mock the /proc/<pid>/cmdline reads — fall through to the real open
        # for everything else, so this patch can't silently break unrelated file
        # I/O during the test (the bug a bare patch("builtins.open") invites).
        if str(path).startswith("/proc/"):
            return mock_open(read_data=cmdline)()
        return real_open(path, *args, **kwargs)

    with patch.dict(sys.modules, {"psutil": None}), \
            patch("os.listdir", return_value=["1234"]), \
            patch("builtins.open", side_effect=scoped_open), \
            patch.object(providers.antigravity, "_owned_by_current_user", return_value=True):
        # find_antigravity_processes memoizes its scan for the life of the process; drop
        # that memo so this test observes a fresh /proc scan regardless of test ordering.
        providers.antigravity._reset_process_scan_cache()
        res = providers.antigravity.find_antigravity_process()
        assert res == (1234, "mytoken", "https")


def test_find_antigravity_processes_scans_once_per_process():
    # The backend is one-shot; find_antigravity_processes must scan /proc at most once
    # per process (it's called for both the account-status and RPC-harvest paths).
    agmod = providers.antigravity
    fake = [(42, "tok", "https")]
    calls = []

    def fake_scan():
        calls.append(1)
        return fake

    agmod._reset_process_scan_cache()
    with patch.object(agmod, "_scan_antigravity_processes", side_effect=fake_scan):
        first = agmod.find_antigravity_processes()
        second = agmod.find_antigravity_processes()
        assert first == fake and second == fake
        assert len(calls) == 1          # scanned once, second call served from memo
        agmod._reset_process_scan_cache()
        agmod.find_antigravity_processes()
        assert len(calls) == 2          # reset -> re-scan
    agmod._reset_process_scan_cache()   # don't leak the memo into other tests

@pytest.mark.asyncio
async def test_taskgroup_timeout():
    # build_snapshot must surface a provider that timed out as status="timeout" (and not crash
    # the TaskGroup). The real run_threaded_provider timeout path + daemon-orphan guarantee is
    # covered in isolation by test_run_threaded_provider_timeout_orphans_a_daemon_thread; here
    # we mock it to return the timeout fallback directly, so the test is deterministic and
    # leaves NO orphaned worker thread. Codex RPC + cost scan are mocked: no subprocess/disk I/O.
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.05

    async def timed_out(func, *a, **k):
        if func.__name__.startswith("run_antigravity"):
            fb = dict(k.get("fallback", {"label": "Antigravity"}))
            fb.update(status="timeout", message="Antigravity telemetry timed out")
            return fb
        return {"status": "ok", "limits": []}

    async def benign_rpc(*a, **k):
        return {"label": "Codex", "status": "not-running", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=timed_out), \
         patch("backend.run_codex_rpc", side_effect=benign_rpc), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        res = await backend.build_snapshot(args)
        assert res["ok"] is True
        assert res["providers"]["antigravity"]["status"] == "timeout"

@pytest.mark.asyncio
async def test_build_snapshot_resilience_on_timeout():
    """A timed-out provider transitions to status='timeout' in the snapshot. Deterministic
    mock of the timeout fallback (the real timeout path + daemon-orphan guarantee is tested
    in isolation above), so no real sleeping thread is left behind."""
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.05

    async def side_effect(func, *a, **k):
        if func.__name__ == "run_gemini_web":
            fb = dict(k.get("fallback", {"label": "Gemini"}))
            fb.update(status="timeout", message="Gemini telemetry timed out")
            return fb
        return {"status": "ok", "limits": []}

    async def benign_rpc(*a, **k):
        return {"label": "Codex", "status": "not-running", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=side_effect), \
         patch("backend.run_codex_rpc", side_effect=benign_rpc), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        res = await backend.build_snapshot(args)
        assert res["ok"] is True
        # The timed-out Gemini provider must have status "timeout" instead of "idle"
        # (no cached snapshot, so the transient carry-forward is a no-op here).
        assert res["providers"]["gemini"]["status"] == "timeout"
        assert "timed out" in res["providers"]["gemini"]["message"]


def test_read_firefox_cookies_quoting(tmp_path):
    import urllib.parse
    special_path = tmp_path / "path with spaces and # hashes" / "cookies.sqlite"
    special_path.parent.mkdir(parents=True, exist_ok=True)
    special_path.write_bytes(b"")

    with patch("cookies.sqlite_copy") as mock_sqlite_copy, \
         patch("sqlite3.connect") as mock_connect:

        mock_con = MagicMock()
        mock_con.execute.return_value = []
        mock_connect.return_value = mock_con

        cookies.read_firefox_cookies(special_path, ())

        expected_uri = f"file:{urllib.parse.quote(str(special_path.absolute()))}?mode=ro"
        mock_connect.assert_any_call(expected_uri, uri=True, timeout=1.0)
        mock_sqlite_copy.assert_not_called()


def test_post_local_json_ssl_relaxed():
    import ssl
    import urllib.request
    import http_helpers
    with patch.object(providers.antigravity, "_loopback_https_post", return_value=(200, {"status": "ok"})) as pinned, \
         patch("urllib.request.build_opener") as mock_build_opener:
        status, data = providers.antigravity.post_local_json(
            "https://localhost:12345/api",
            "token123",
            timeout=1.0
        )
        assert status == 200
        assert data == {"status": "ok"}
        pinned.assert_called_once()
        mock_build_opener.assert_not_called()

    with patch("urllib.request.build_opener") as mock_build_opener:
        mock_response = MagicMock()
        mock_response.read.return_value = b'{"status": "ok"}'
        mock_response.status = 200
        mock_opener = MagicMock()
        mock_opener.open.return_value.__enter__.return_value = mock_response
        mock_build_opener.return_value = mock_opener

        status, data = providers.antigravity.post_local_json(
            "https://example.com/api",
            "token123",
            timeout=1.0
        )
        assert status == 200
        assert data == {"status": "ok"}
        assert mock_opener.open.call_args.kwargs["timeout"] == 1.0
        handlers = mock_build_opener.call_args.args
        assert any(isinstance(h, http_helpers._RefuseRedirects) for h in handlers)
        https_handler = next(h for h in handlers if isinstance(h, urllib.request.HTTPSHandler))
        context = https_handler._context
        assert context.check_hostname is True
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert mock_opener.open.call_args.kwargs["timeout"] == 1.0


# --- Orchestrator provider-selection logic (CLAUDE.md "provider quirks") ---

def test_choose_antigravity_result_prefers_ok_local():
    local = {"status": "ok", "label": "Antigravity", "limits": [{"percent": 10}]}
    remote = {"status": "ok", "limits": [{"percent": 99}]}
    assert providers.antigravity.choose_antigravity_result(local, remote) is local


def test_choose_antigravity_result_remote_none_returns_local():
    local = {"status": "api-error", "limits": []}
    assert providers.antigravity.choose_antigravity_result(local, None) is local


def test_choose_antigravity_result_falls_back_to_ok_remote():
    local = {"status": "not-running", "limits": []}
    remote = {"status": "ok", "limits": [{"percent": 42}]}
    assert providers.antigravity.choose_antigravity_result(local, remote) is remote


def test_choose_antigravity_result_merges_when_both_not_ok():
    local = {"status": "not-running", "message": "LS down", "limits": [{"percent": 1}]}
    remote = {"status": "api-error", "message": "cloud err", "limits": [{"percent": 2}]}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert out["status"] == "api-error"          # remote preferred (not missing-oauth)
    assert out["limits"] == []                   # merged result clears limits
    assert out["source"] == "antigravity-only"
    assert out["message"] == "cloud err"
    assert "; " not in out["message"]


def test_choose_antigravity_result_missing_oauth_prefers_local():
    # remote missing-oauth + local not 'not-running' -> keep local's status/message
    local = {"status": "wallet-locked", "message": "wallet", "limits": []}
    remote = {"status": "missing-oauth", "message": "no oauth", "limits": []}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert out["status"] == "wallet-locked"


def test_choose_antigravity_result_prefers_quota_summary_over_local():
    # The cloud retrieveUserQuotaSummary (5h+weekly, matches agy /usage) wins even when the local
    # LS is OK — local GetUserStatus only has a single-window view. Local tier/credits are merged in.
    local = {"status": "ok", "tier": "Google AI Ultra",
             "creditBalance": {"source": "google-one", "remaining": 5},
             "limits": [{"label": "Gemini", "percent": 20}]}
    remote = {"status": "ok", "limitsSource": "quota-summary", "tier": "Antigravity",
              "limits": [{"label": "Gemini", "sublabel": "5-hour", "percent": 18.7},
                         {"label": "Claude · GPT", "sublabel": "5-hour", "percent": 93.35}]}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert out["limitsSource"] == "quota-summary"
    assert len(out["limits"]) == 2                       # the windowed cloud lanes, not local's
    assert out["tier"] == "Google AI Ultra"              # authoritative LS tier wins over "Antigravity"
    assert out["creditBalance"] == {"source": "google-one", "remaining": 5}  # LS credits merged


def test_choose_antigravity_result_quota_summary_when_local_down():
    # LS closed -> still use the cloud summary lanes (no local tier to merge).
    local = {"status": "not-running", "limits": []}
    remote = {"status": "ok", "limitsSource": "quota-summary", "tier": "Antigravity",
              "limits": [{"label": "Gemini", "sublabel": "Weekly", "percent": 9.07}]}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert out["limitsSource"] == "quota-summary" and out["tier"] == "Antigravity"


def test_antigravity_cloudcode_host_detects_daily_from_log(tmp_path, monkeypatch):
    """The host is detected from agy's own request logs (prod vs daily return different quota
    numbers). A log mentioning the daily host -> daily; no log -> prod default."""
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    (log_dir / "cli-1.log").write_text(
        "blah\nURL: https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist\nmore\n")
    monkeypatch.setattr(providers.antigravity, "ANTIGRAVITY_CLOUDCODE_LOG_DIR", log_dir)
    assert providers.antigravity.antigravity_cloudcode_host() == "daily-cloudcode-pa.googleapis.com"

    # Empty dir -> prod default.
    monkeypatch.setattr(providers.antigravity, "ANTIGRAVITY_CLOUDCODE_LOG_DIR", tmp_path / "absent")
    assert providers.antigravity.antigravity_cloudcode_host() == "cloudcode-pa.googleapis.com"


@pytest.mark.asyncio
async def test_cost_summary_timeout_leaves_providers_intact():
    """On a cost-scan timeout the apply (merge) step must be skipped, so no half-written
    costSummary lands in the snapshot. The scan now runs CONCURRENTLY and returns its
    summaries separately (it never touches `providers`), so the rollback is simply 'don't
    apply on timeout' — a slow compute must therefore leave every provider costSummary-free."""
    import time as _time
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.05

    def slow_compute(deadline=None):
        _time.sleep(0.3)  # exceed wait_for(timeout=args.timeout)
        return {p: {"_SENTINEL_": True} for p in ("codex", "claude", "gemini", "antigravity")}

    async def fast_ok(func, *a, **k):
        return {"status": "ok", "limits": []}

    async def noop_pricing(*a, **k):
        return

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=fast_ok), \
         patch("pricing_data.refresh_pricing", noop_pricing), \
         patch("backend.compute_local_cost_summaries", side_effect=slow_compute):
        res = await backend.build_snapshot(args)

    assert res["ok"] is True
    assert res["diagnostics"].get("cost_summary_timeout") is True
    for prov in res["providers"].values():
        assert "_SENTINEL_" not in (prov.get("costSummary") or {})  # apply was skipped on timeout


@pytest.mark.asyncio
async def test_cut_log_scan_reports_a_cost_timeout_not_partial_totals():
    """A parse-cache walk the deadline cuts raises LogScanIncomplete (after checkpointing).
    It lands in the same branch as the outer timeout: the banner flag is set and no summary
    is applied, so understated totals never show as if complete."""
    from accounting import LogScanIncomplete
    args = MagicMock()
    args.no_network = False
    args.timeout = 1.0

    def cut_compute(deadline=None):
        raise LogScanIncomplete("log scan of projects ran out of time; progress saved")

    async def fast_ok(func, *a, **k):
        return {"status": "ok", "limits": []}

    async def benign_rpc(*a, **k):
        return {"label": "Codex", "status": "not-running", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=fast_ok), \
         patch("backend.run_codex_rpc", side_effect=benign_rpc), \
         patch("backend.compute_local_cost_summaries", side_effect=cut_compute):
        res = await backend.build_snapshot(args)

    assert res["diagnostics"].get("cost_summary_timeout") is True
    assert "cost_summary_error" not in res["diagnostics"]
    assert all("costSummary" not in p for p in res["providers"].values())


# --- Codex RPC -> cookie fallback selection in build_snapshot ---

async def _build_snapshot_codex(codex_rpc_result, codex_cookie_result):
    """Drive build_snapshot with controllable codex RPC / cookie results.

    run_codex_rpc and run_openai_cookie_api are coroutines wrapped in
    bounded_provider, so we patch them on the backend module to return our
    canned dicts. Everything else (antigravity/gemini/google_one via
    run_threaded_provider, claude via run_claude_api, the cost scan, and
    pricing refresh) is stubbed to a fast no-op so only the codex selection
    branch is exercised.
    """
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.5

    async def fast_threaded(func, *a, **k):
        return {"status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return codex_rpc_result

    async def fake_codex_cookie(cookies, timeout):
        return codex_cookie_result

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": "ok", "limits": []}

    def noop_compute(deadline=None):
        return {}

    async def noop_pricing(*a, **k):
        return

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=noop_compute), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        return await backend.build_snapshot(args)


@pytest.mark.asyncio
async def test_codex_falls_back_to_cookie_when_rpc_not_ok():
    """RPC non-ok + cookie ok => providers['codex'] becomes the cookie result."""
    rpc = {"status": "not-running", "label": "Codex", "limits": [], "source": "json-rpc"}
    cookie = {"status": "ok", "label": "Codex", "limits": [{"percent": 7}], "source": "browser-api"}
    res = await _build_snapshot_codex(rpc, cookie)
    assert res["providers"]["codex"]["status"] == "ok"
    assert res["providers"]["codex"]["source"] == "browser-api"
    # enrich_ui_formatting decorates limits, so compare on the load-bearing percent.
    assert res["providers"]["codex"]["limits"][0]["percent"] == 7


@pytest.mark.asyncio
async def test_codex_keeps_rpc_result_when_rpc_ok():
    """Mirror: RPC ok => the cookie result is ignored, codex stays the RPC result."""
    rpc = {"status": "ok", "label": "Codex", "limits": [{"percent": 3}], "source": "json-rpc"}
    cookie = {"status": "ok", "label": "Codex", "limits": [{"percent": 99}], "source": "browser-api"}
    res = await _build_snapshot_codex(rpc, cookie)
    assert res["providers"]["codex"]["status"] == "ok"
    assert res["providers"]["codex"]["source"] == "json-rpc"
    # RPC's percent (3) survives, not the ignored cookie's (99).
    assert res["providers"]["codex"]["limits"][0]["percent"] == 3


# --- Lazy OpenAI cookie fallback: only fired when codex RPC is not ok ---

async def _build_snapshot_codex_counting(codex_rpc_result, codex_cookie_result):
    """Like _build_snapshot_codex but records how many times the OpenAI cookie
    fallback was invoked (in ``calls['cookie']``), to assert laziness."""
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.5
    calls = {"cookie": 0}

    async def fast_threaded(func, *a, **k):
        return {"status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return codex_rpc_result

    async def fake_codex_cookie(cookies, timeout):
        calls["cookie"] += 1
        return codex_cookie_result

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": "ok", "limits": []}

    def noop_compute(deadline=None):
        return {}

    async def noop_pricing(*a, **k):
        return

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=noop_compute), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        res = await backend.build_snapshot(args)
    return res, calls


@pytest.mark.asyncio
async def test_codex_cookie_not_called_when_rpc_ok():
    """Laziness (a): a healthy codex RPC => the OpenAI cookie GET is NOT invoked at all."""
    rpc = {"status": "ok", "label": "Codex", "limits": [{"percent": 3}], "source": "json-rpc"}
    cookie = {"status": "ok", "label": "Codex", "limits": [{"percent": 99}], "source": "browser-api"}
    res, calls = await _build_snapshot_codex_counting(rpc, cookie)
    assert calls["cookie"] == 0
    assert res["providers"]["codex"]["source"] == "json-rpc"
    assert res["providers"]["codex"]["limits"][0]["percent"] == 3


@pytest.mark.asyncio
async def test_codex_cookie_called_and_adopted_when_rpc_not_ok():
    """Laziness (b): RPC not-ok => the cookie GET IS invoked (once) and adopted when ok."""
    rpc = {"status": "not-running", "label": "Codex", "limits": [], "source": "json-rpc"}
    cookie = {"status": "ok", "label": "Codex", "limits": [{"percent": 7}], "source": "browser-api"}
    res, calls = await _build_snapshot_codex_counting(rpc, cookie)
    assert calls["cookie"] == 1
    assert res["providers"]["codex"]["source"] == "browser-api"
    assert res["providers"]["codex"]["limits"][0]["percent"] == 7


# --- KWallet-locked propagation to gemini/claude in build_snapshot ---

async def _build_snapshot_walletlocked(gemini_status, claude_status, wallet_status="wallet-locked",
                                       browser_stats=None, no_network=False):
    """Drive build_snapshot with a given kwallet status in browser_stats and
    controllable gemini/claude statuses (gemini via run_threaded_provider,
    claude via run_claude_api). Codex paths and the cost scan are stubbed."""
    args = MagicMock()
    args.no_network = no_network
    args.timeout = 0.5

    browser_stats = browser_stats or {"kwallet": {"status": wallet_status}}

    async def fast_threaded(func, *a, **k):
        if getattr(func, "__name__", "") == "run_gemini_web":
            return {"status": gemini_status, "label": "Gemini", "limits": []}
        return {"status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return {"status": "ok", "label": "Codex", "limits": []}

    async def fake_codex_cookie(cookies, timeout):
        return {"status": "missing-cookies", "label": "Codex", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": claude_status, "label": "Claude", "limits": []}

    def noop_compute(deadline=None):
        return {}

    async def noop_pricing(*a, **k):
        return

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], browser_stats)), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=noop_compute), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        return await backend.build_snapshot(args)


@pytest.mark.asyncio
async def test_wallet_locked_flips_missing_cookies_to_wallet_locked():
    """kwallet wallet-locked => gemini & claude 'missing-cookies' both flip to 'wallet-locked'."""
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies")
    assert res["providers"]["gemini"]["status"] == "wallet-locked"
    assert res["providers"]["claude"]["status"] == "wallet-locked"
    assert "KWallet is locked" in res["providers"]["gemini"]["message"]
    assert "KWallet is locked" in res["providers"]["claude"]["message"]


@pytest.mark.asyncio
async def test_wallet_locked_does_not_overwrite_ok_provider():
    """Guard: a provider already 'ok' is NOT clobbered to 'wallet-locked'."""
    res = await _build_snapshot_walletlocked("ok", "missing-cookies")
    assert res["providers"]["gemini"]["status"] == "ok"        # ok untouched
    assert res["providers"]["claude"]["status"] == "wallet-locked"  # missing-cookies flipped


@pytest.mark.asyncio
async def test_wallet_state_unknown_relabels_like_wallet_locked():
    """Error-UX: an unreadable wallet (wallet-state-unknown, e.g. isOpen couldn't be checked
    during a background refresh) must relabel gemini/claude 'missing-cookies' too — so the UI
    offers the KWallet remedy, not a misleading 'sign in again' — while keeping the distinct
    status (and an honest 'could not be checked' message) rather than claiming it's locked."""
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies",
                                             wallet_status="wallet-state-unknown")
    assert res["providers"]["gemini"]["status"] == "wallet-state-unknown"
    assert res["providers"]["claude"]["status"] == "wallet-state-unknown"
    assert "could not be checked" in res["providers"]["claude"]["message"]
    # Guard: an 'ok' provider is still not clobbered.
    res2 = await _build_snapshot_walletlocked("ok", "missing-cookies",
                                              wallet_status="wallet-state-unknown")
    assert res2["providers"]["gemini"]["status"] == "ok"
    assert res2["providers"]["claude"]["status"] == "wallet-state-unknown"


def _pygobject_missing_browser(host=".claude.ai", missing=True):
    return {
        "kwallet": {"status": "unavailable", "missingDependency": "PyGObject" if missing else ""},
        "stores": [{"browser": "Chrome", "profile": "Default", "matched": 157, "decrypted": 0,
                    "undecryptedHosts": [host]}],
    }


@pytest.mark.asyncio
async def test_missing_pygobject_relabels_and_stays_quiet(tmp_path, monkeypatch):
    """Signed-in Chromium cookies left encrypted by a missing gi module read as an install
    problem for the provider whose domain was affected, and raise no sign-in notification."""
    browser = _pygobject_missing_browser()
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser)
    assert res["providers"]["claude"]["status"] == "missing-dependency"
    for name in ("python-gobject", "python3-gi", "python3-gobject"):
        assert name in res["providers"]["claude"]["message"]
    # Gemini's cookies were not among the undecryptable hosts, so it stays a sign-in problem.
    assert res["providers"]["gemini"]["status"] == "missing-cookies"

    # Control: the same provider before the relabel does raise a sign-in notification once it
    # has worked before (a never-worked provider is quiet for its own reason).
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "control.json")
    (tmp_path / "control.json").write_text(json.dumps({"fired": [], "everOk": ["claude"]}))
    control = backend.compute_notifications(
        {"claude": {"status": "missing-cookies", "label": "Claude", "limits": []}},
        {"notificationsEnabled": True})
    assert control and "sign-in needed" in str(control)

    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    (tmp_path / "n.json").write_text(json.dumps({"fired": [], "everOk": ["claude"]}))
    out = backend.compute_notifications({"claude": res["providers"]["claude"]},
                                        {"notificationsEnabled": True})
    assert out == []


@pytest.mark.asyncio
@pytest.mark.parametrize("no_network", [False, True])
async def test_missing_pygobject_relabels_gemini_only_for_google_hosts(no_network):
    browser = _pygobject_missing_browser(".google.com")
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies",
                                             browser_stats=browser, no_network=no_network)
    assert res["providers"]["gemini"]["status"] == "missing-dependency"
    assert "python3-gi" in res["providers"]["gemini"]["message"]
    assert res["providers"]["claude"]["status"] == "missing-cookies"


@pytest.mark.asyncio
async def test_missing_pygobject_needs_the_dependency_to_be_missing(tmp_path, monkeypatch):
    """Undecryptable hosts with gi present relabel to cookie-decrypt-failed (not missing-dependency
    or missing-cookies) and stay quiet in desktop notifications."""
    browser = _pygobject_missing_browser(missing=False)
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser)
    assert res["providers"]["claude"]["status"] == "cookie-decrypt-failed"
    assert "decrypted" in res["providers"]["claude"]["message"].lower()
    # Gemini had no undecrypted hosts, so it stays missing-cookies.
    assert res["providers"]["gemini"]["status"] == "missing-cookies"

    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    (tmp_path / "n.json").write_text(json.dumps({"fired": [], "everOk": ["claude"]}))
    out = backend.compute_notifications({"claude": res["providers"]["claude"]},
                                        {"notificationsEnabled": True})
    assert out == []


def test_pygobject_blocks_cookies_is_per_domain():
    from cookies import has_undecrypted_cookies, pygobject_blocks_cookies
    browser = _pygobject_missing_browser(".claude.ai")
    assert pygobject_blocks_cookies(browser, ("claude.ai",))
    assert not pygobject_blocks_cookies(browser, ("gemini.google.com", "google.com"))
    assert not pygobject_blocks_cookies(None, ("claude.ai",))
    browser_no_missing = _pygobject_missing_browser(".claude.ai", missing=False)
    assert not pygobject_blocks_cookies(browser_no_missing, ("claude.ai",))
    assert has_undecrypted_cookies(browser_no_missing, ("claude.ai",))
    assert not has_undecrypted_cookies(browser_no_missing, ("gemini.google.com", "google.com"))
    assert not has_undecrypted_cookies(None, ("claude.ai",))


@pytest.mark.asyncio
@pytest.mark.parametrize("backend_name", ["secret-service", "secret-service-cli"])
@pytest.mark.parametrize("wallet_status,expected_phrase", [
    ("wallet-locked", "Desktop keyring is locked"),
    ("wallet-state-unknown", "Desktop keyring lock state could not be checked"),
])
async def test_secret_service_locked_and_unknown_relabel_missing_cookies(backend_name, wallet_status, expected_phrase):
    browser = {
        "kwallet": {"status": wallet_status, "backend": backend_name},
        "keyring": {"status": wallet_status, "backend": backend_name},
    }
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser)
    assert res["providers"]["gemini"]["status"] == wallet_status
    assert res["providers"]["claude"]["status"] == wallet_status
    assert expected_phrase in res["providers"]["gemini"]["message"]
    assert expected_phrase in res["providers"]["claude"]["message"]


@pytest.mark.asyncio
async def test_secret_service_missing_dependency_and_decrypt_failed_relabeling():
    browser_missing = {
        "kwallet": {"status": "unavailable", "missingDependency": "PyGObject", "backend": ""},
        "keyring": {"status": "unavailable", "missingDependency": "PyGObject", "backend": ""},
        "stores": [{"undecryptedHosts": [".claude.ai"]}],
    }
    res_missing = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser_missing)
    assert res_missing["providers"]["claude"]["status"] == "missing-dependency"
    assert res_missing["providers"]["gemini"]["status"] == "missing-cookies"

    browser_decrypt_err = {
        "kwallet": {"status": "ok", "missingDependency": "", "backend": "secret-service"},
        "keyring": {"status": "ok", "missingDependency": "", "backend": "secret-service"},
        "stores": [{"undecryptedHosts": [".claude.ai"]}],
    }
    res_err = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser_decrypt_err)
    assert res_err["providers"]["claude"]["status"] == "cookie-decrypt-failed"
    assert res_err["providers"]["gemini"]["status"] == "missing-cookies"


@pytest.mark.asyncio
async def test_secret_service_locked_relabels_when_kwallet_unavailable():
    browser = {
        "kwallet": {"status": "unavailable", "message": "No enabled KWallet service responded"},
        "secretService": {
            "status": "wallet-locked",
            "message": "Secret Service locked Bearer sk-ant-secret1234567890",
        },
        "activeKeyring": "Secret Service",
    }
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser)
    assert res["providers"]["gemini"]["status"] == "wallet-locked"
    assert res["providers"]["claude"]["status"] == "wallet-locked"
    assert "Secret Service" in res["providers"]["claude"]["message"]
    # Diagnostics message was scrubbed in-place.
    ss_msg = res["diagnostics"]["browser"]["secretService"]["message"]
    assert "sk-ant-secret1234567890" not in ss_msg
    assert "[REDACTED]" in ss_msg


@pytest.mark.asyncio
async def test_secret_service_locked_does_not_relabel_when_kwallet_is_unlocked():
    browser = {
        "kwallet": {"status": "ok", "message": "KWallet opened"},
        "secretService": {"status": "wallet-locked", "message": "Secret Service locked"},
        "activeKeyring": "KWallet",
    }
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser)
    assert res["providers"]["gemini"]["status"] == "missing-cookies"
    assert res["providers"]["claude"]["status"] == "missing-cookies"


@pytest.mark.asyncio
async def test_cookie_decrypt_failed_names_active_keyring_and_scrubs_diagnostics():
    browser = {
        "kwallet": {"status": "unavailable", "missingDependency": "", "message": "No KWallet"},
        "secretService": {
            "status": "ok",
            "missingDependency": "",
            "message": "Secret Service error sessionKey=sk-ant-sid01-abcdef123456",
        },
        "activeKeyring": "Secret Service",
        "stores": [{
            "browser": "Chromium (Flatpak)",
            "profile": "Default",
            "matched": 5,
            "decrypted": 0,
            "undecryptedHosts": [".claude.ai"],
        }],
    }
    res = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", browser_stats=browser)
    assert res["providers"]["claude"]["status"] == "cookie-decrypt-failed"
    assert "Secret Service" in res["providers"]["claude"]["message"]
    assert "Flatpak" in res["providers"]["claude"]["message"]
    assert "sk-ant-sid01-abcdef123456" not in res["diagnostics"]["browser"]["secretService"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cookie_status", ["missing-cookies", "unauthorized"])
async def test_codex_missing_cli_surfaces_browser_sign_in_from_cookie_fallback(cookie_status):
    """When codex CLI is absent and the browser cookie check finds no valid session, surface
    the browser sign-in status instead of stranding the user on missing-cli."""
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.5

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "missing-cli", "source": "json-rpc",
                "message": "Codex CLI not installed", "limits": []}

    async def fake_codex_cookie(cookies, timeout):
        return {"label": "Codex", "status": cookie_status, "source": "browser-api",
                "message": "Sign in to chatgpt.com", "limits": []}

    async def fast_threaded(func, *a, **k):
        return {"label": "X", "status": "ok", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=None), \
         patch("backend.collect_browser_sessions", return_value=([], {"kwallet": {"status": "ok"}})), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_claude_api", return_value={"label": "Claude", "status": "ok", "limits": []}), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        res = await backend.build_snapshot(args)

    assert res["providers"]["codex"]["status"] == cookie_status
    assert res["providers"]["codex"]["source"] == "browser-api"


# --- D1/D2: carry-forward wired end-to-end through build_snapshot + persistence ---

async def _build_snapshot_carry_forward(claude_status, cached_snapshot):
    """Drive build_snapshot with claude returning `claude_status` (no limits) and
    backend.load_snapshot returning `cached_snapshot`. Gemini/Codex return ok, the
    cost scan is stubbed (patch compute_local_cost_summaries per CLAUDE.md)."""
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.5

    browser_stats = {"kwallet": {"status": "ok"}}

    async def fast_threaded(func, *a, **k):
        if getattr(func, "__name__", "") == "run_gemini_web":
            return {"status": "ok", "label": "Gemini", "limits": []}
        return {"status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return {"status": "ok", "label": "Codex", "limits": []}

    async def fake_codex_cookie(cookies, timeout):
        return {"status": "missing-cookies", "label": "Codex", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": claude_status, "label": "Claude", "limits": [], "message": "boom"}

    def noop_compute(deadline=None):
        return {}

    async def noop_pricing(*a, **k):
        return

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.collect_browser_sessions", return_value=([], browser_stats)), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=noop_compute), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        return await backend.build_snapshot(args)


@pytest.mark.asyncio
async def test_build_snapshot_carries_forward_transient_claude_failure():
    """Pins the carry-forward LOOP in build_snapshot, not just the unit function. A transient claude 'api-error' with a fresh good cache => the resulting
    snapshot's claude entry is 'ok', carries the cached limits, and is marked stale."""
    good_limits = [{"label": "Session", "percent": 40}]
    cached = _cached_provider("Claude", good_limits, ts_offset=60.0)
    res = await _build_snapshot_carry_forward("api-error", cached)
    claude = res["providers"]["claude"]
    assert claude["status"] == "ok"
    # The cached limit is carried forward (build_snapshot's later enrich_ui_formatting
    # adds display fields, so match on identity, not exact dict equality).
    assert len(claude["limits"]) == 1
    assert claude["limits"][0]["label"] == "Session"
    assert claude["limits"][0]["percent"] == 40
    assert claude["stale"] is True
    assert claude["staleAsOf"] == cached["timestamp"]


@pytest.mark.asyncio
async def test_build_snapshot_carries_forward_transient_error_status():
    """Defensive backstop: a transient provider 'error' status is also carried forward."""
    good_limits = [{"label": "Session", "percent": 40}]
    cached = _cached_provider("Claude", good_limits, ts_offset=60.0)
    res = await _build_snapshot_carry_forward("error", cached)
    claude = res["providers"]["claude"]
    assert claude["status"] == "ok"
    assert len(claude["limits"]) == 1
    assert claude["limits"][0]["label"] == "Session"
    assert claude["stale"] is True


# --- Google One AI credit-pool throttle (mirrors the Claude CREDIT_REFRESH_SECONDS carry) ---

def _g1_cb(*, source="google-one-ai", ts_offset=0.0, fetched=None):
    """A Google One creditBalance dict for the previous-snapshot antigravity provider."""
    if fetched is None:
        fetched = _iso(ts_offset)
    return {"label": "Credits", "amount": 12000, "currency": "credits",
            "source": source, "fetchedAt": fetched}


def test_google_one_credit_fresh_returns_dict_when_fresh():
    prev = {"creditBalance": _g1_cb(ts_offset=60.0)}
    out = backend.google_one_credit_fresh(prev)
    assert isinstance(out, dict) and out["source"] == "google-one-ai" and out["amount"] == 12000


def test_google_one_credit_fresh_none_when_stale():
    prev = {"creditBalance": _g1_cb(ts_offset=400.0)}   # > 300s
    assert backend.google_one_credit_fresh(prev) is None


def test_google_one_credit_fresh_none_on_wrong_source():
    prev = {"creditBalance": _g1_cb(source="antigravity-plan-status", ts_offset=10.0)}
    assert backend.google_one_credit_fresh(prev) is None


def test_google_one_credit_fresh_none_on_bad_fetchedat():
    assert backend.google_one_credit_fresh({"creditBalance": _g1_cb(fetched="not-a-date")}) is None
    assert backend.google_one_credit_fresh({"creditBalance": _g1_cb(fetched="")}) is None
    # missing fetchedAt key
    cb = _g1_cb(ts_offset=10.0)
    cb.pop("fetchedAt")
    assert backend.google_one_credit_fresh({"creditBalance": cb}) is None


def test_google_one_credit_fresh_none_on_negative_age():
    # A future fetchedAt (clock jump) yields a negative age and must be rejected.
    prev = {"creditBalance": _g1_cb(ts_offset=-120.0)}
    assert backend.google_one_credit_fresh(prev) is None


def test_google_one_credit_fresh_none_on_missing_prev():
    assert backend.google_one_credit_fresh(None) is None
    assert backend.google_one_credit_fresh({}) is None
    assert backend.google_one_credit_fresh({"creditBalance": "garbage"}) is None


async def _build_snapshot_google_one(cached_snapshot):
    """Drive build_snapshot with backend.load_snapshot returning `cached_snapshot`,
    recording how many times run_google_one_credits was scheduled via
    run_threaded_provider (calls['g1']). All providers return ok; the RPC path is
    patched (run_google_one_credits itself never executes)."""
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.5
    calls = {"g1": 0}

    async def fast_threaded(func, *a, **k):
        name = getattr(func, "__name__", "")
        if name == "run_google_one_credits":
            calls["g1"] += 1
            return {"status": "ok", "creditBalance": _g1_cb(ts_offset=0.0)}
        if name == "run_gemini_web":
            return {"status": "ok", "label": "Gemini", "limits": []}
        return {"status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return {"status": "ok", "label": "Codex", "limits": []}

    async def fake_codex_cookie(cookies, timeout):
        return {"status": "missing-cookies", "label": "Codex", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": "ok", "label": "Claude", "limits": []}

    def noop_compute(deadline=None):
        return {}

    async def noop_pricing(*a, **k):
        return

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.collect_browser_sessions", return_value=([], {"kwallet": {"status": "ok"}})), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=noop_compute), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        res = await backend.build_snapshot(args)
    return res, calls


@pytest.mark.asyncio
async def test_build_snapshot_google_one_carried_when_fresh():
    """A fresh cached google-one-ai balance => the RPC is NOT scheduled and the carried
    balance is what renders on the antigravity provider."""
    carried = _g1_cb(ts_offset=60.0)
    cached = {"timestamp": _iso(60.0), "providers": {"antigravity": {"creditBalance": carried}}}
    res, calls = await _build_snapshot_google_one(cached)
    assert calls["g1"] == 0
    cb = res["providers"]["antigravity"].get("creditBalance")
    assert isinstance(cb, dict)
    assert cb["source"] == "google-one-ai"
    assert cb["fetchedAt"] == carried["fetchedAt"]   # NOT re-stamped


@pytest.mark.asyncio
async def test_build_snapshot_google_one_refetched_when_stale():
    """A stale cached balance => the RPC IS scheduled (once)."""
    cached = {"timestamp": _iso(400.0),
              "providers": {"antigravity": {"creditBalance": _g1_cb(ts_offset=400.0)}}}
    res, calls = await _build_snapshot_google_one(cached)
    assert calls["g1"] == 1


@pytest.mark.asyncio
async def test_build_snapshot_no_carry_forward_when_cache_too_old():
    """A cache older than the 900s grace window must let the real error
    surface (the loop's max_stale_seconds bound is live in build_snapshot)."""
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=1000.0)
    res = await _build_snapshot_carry_forward("api-error", cached)
    claude = res["providers"]["claude"]
    assert claude["status"] == "api-error"
    assert claude.get("stale") is not True


def test_carry_forward_staleAsOf_survives_save_load_roundtrip(tmp_path, monkeypatch):
    """A carried-forward entry's stale/staleAsOf flags must survive the JSON
    serialization seam (save_snapshot -> load_snapshot), so the widget can read them
    on a cold-start cache paint."""
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "last_snapshot.json")
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=60.0)
    failing = {"label": "Claude", "status": "api-error", "limits": []}
    carried = backend.carry_forward_provider_last_good(failing, cached, "claude")
    assert carried["stale"] is True

    snapshot = {"timestamp": _iso(0.0), "ok": True, "providers": {"claude": carried}}
    backend.save_snapshot(snapshot)
    reloaded = backend.load_snapshot()

    rl_claude = reloaded["providers"]["claude"]
    assert rl_claude["stale"] is True
    assert rl_claude["staleAsOf"] == cached["timestamp"]
    assert rl_claude["status"] == "ok"
    assert rl_claude["limits"] == [{"label": "Session", "percent": 40}]


# --- _snapshot_has_live_data helper ---

def test_snapshot_has_live_data_true_for_ok_status():
    """Any provider with status 'ok' marks the snapshot as live."""
    snap = {"providers": {"codex": {"status": "timeout"}, "gemini": {"status": "ok"}}}
    assert backend._snapshot_has_live_data(snap) is True


def test_snapshot_has_live_data_true_for_cookies_ready_status():
    """'cookies-ready' (the --no-network healthy status) also counts as live."""
    snap = {"providers": {"claude": {"status": "cookies-ready"}}}
    assert backend._snapshot_has_live_data(snap) is True


def test_snapshot_has_live_data_false_for_all_degraded():
    """An all-timeout/error snapshot is NOT live (don't clobber the good cache)."""
    snap = {"providers": {
        "codex": {"status": "timeout"},
        "gemini": {"status": "api-error"},
        "claude": {"status": "missing-cookies"},
    }}
    assert backend._snapshot_has_live_data(snap) is False


def test_snapshot_has_live_data_false_for_non_dict_and_missing_providers():
    """Non-dict input, missing 'providers', or non-dict providers => False (no crash)."""
    assert backend._snapshot_has_live_data(None) is False
    assert backend._snapshot_has_live_data("not a dict") is False
    assert backend._snapshot_has_live_data({}) is False              # missing providers
    assert backend._snapshot_has_live_data({"providers": []}) is False  # providers not a dict
    assert backend._snapshot_has_live_data({"providers": {"x": "notdict"}}) is False



# --- Screen-lock refresh gate ---------------------------------------

def test_screen_locked_parses_busctl_boolean(monkeypatch):
    class _P:
        def __init__(self, rc, out):
            self.returncode, self.stdout = rc, out
    monkeypatch.setattr(backend.subprocess, "run", lambda *a, **k: _P(0, b"b true\n"))
    assert backend._screen_locked() is True
    monkeypatch.setattr(backend.subprocess, "run", lambda *a, **k: _P(0, b"b false\n"))
    assert backend._screen_locked() is False
    # Non-zero return code => fail-open (treat as unlocked).
    monkeypatch.setattr(backend.subprocess, "run", lambda *a, **k: _P(1, b""))
    assert backend._screen_locked() is False


def test_screen_locked_fail_open_when_busctl_missing(monkeypatch):
    def _boom(*a, **k):
        raise FileNotFoundError("no busctl on this box")
    monkeypatch.setattr(backend.subprocess, "run", _boom)
    assert backend._screen_locked() is False


def test_screenlock_skips_background_refresh(monkeypatch, capsys):
    import json as _json
    monkeypatch.setattr(backend, "_screen_locked", lambda: True)
    monkeypatch.setattr(backend, "load_snapshot",
                        lambda: {"ok": True, "providers": {"codex": {"status": "ok"}}})
    saved, built = [], []
    monkeypatch.setattr(backend, "save_snapshot", lambda s: saved.append(s))

    async def _fake_build(args):
        built.append(1)
        return {}
    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--background"])
    assert backend.main() == 0
    out = _json.loads(capsys.readouterr().out)
    assert out["diagnostics"]["refresh_skipped"] == "screen-locked"
    assert out["notifications"] == []
    assert out["providers"]["codex"]["status"] == "ok"  # cached snapshot re-painted
    assert saved == []   # last-known-good cache never clobbered
    assert built == []   # build_snapshot skipped entirely


def test_screenlock_ignored_for_foreground_refresh(monkeypatch, capsys):
    # A foreground run (no --background, e.g. the KWallet-unlock path) ALWAYS refreshes,
    # even while locked.
    monkeypatch.setattr(backend, "_screen_locked", lambda: True)
    built = []

    async def _fake_build(args):
        built.append(1)
        return {"providers": {}, "config": {}}
    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(backend, "load_snapshot", lambda: {})
    monkeypatch.setattr(backend, "save_snapshot", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    assert built == [1]

# ---------------------------------------------------------------------------
# main() ALWAYS-prints-JSON contract (the headline CLAUDE.md invariant)
# ---------------------------------------------------------------------------

def test_fatal_build_snapshot_still_prints_cached_json(monkeypatch, capsys):
    import json as _json
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)

    async def _boom(args):
        raise RuntimeError("orchestrator died")
    monkeypatch.setattr(backend, "build_snapshot", _boom)
    monkeypatch.setattr(backend, "load_snapshot",
                        lambda: {"ok": True, "providers": {"codex": {"status": "ok"}}})
    saved = []
    monkeypatch.setattr(backend, "save_snapshot", lambda s: saved.append(s))
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    out = _json.loads(capsys.readouterr().out)
    assert "RuntimeError" in out["diagnostics"]["fatal"]
    assert out["notifications"] == []
    assert out["providers"]["codex"]["status"] == "ok"  # last-known-good re-painted
    assert saved == []  # a fatal must never clobber the cold-start cache


def test_notifications_failure_degrades_not_empty_stdout(monkeypatch, capsys):
    # The post-snapshot tail (cache write + compute_notifications) is enrichment: a crash
    # there must still print the freshly built snapshot, minus notifications.
    import json as _json
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)

    async def _ok(args):
        return {"ok": True, "providers": {"codex": {"status": "ok"}}, "config": {}}
    monkeypatch.setattr(backend, "build_snapshot", _ok)
    monkeypatch.setattr(backend, "save_snapshot", lambda s: None)
    monkeypatch.setattr(backend, "load_snapshot", lambda: {})

    def _boom(providers, config):
        raise TypeError("'int' object is not iterable")
    monkeypatch.setattr(backend, "compute_notifications", _boom)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    out = _json.loads(capsys.readouterr().out)
    assert out["notifications"] == []
    assert "TypeError" in out["diagnostics"]["post_snapshot_error"]
    assert out["providers"]["codex"]["status"] == "ok"  # fresh snapshot still shipped


def test_unserializable_snapshot_falls_back_to_cached_json(monkeypatch, capsys):
    import json as _json
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)

    async def _bad(args):
        # A set is not JSON-serializable — simulates a bug leaking a raw object in.
        return {"ok": True, "providers": {"codex": {"status": "ok", "blob": {1, 2}}}, "config": {}}
    monkeypatch.setattr(backend, "build_snapshot", _bad)
    monkeypatch.setattr(backend, "save_snapshot", lambda s: None)
    monkeypatch.setattr(backend, "load_snapshot",
                        lambda: {"ok": True, "providers": {"claude": {"status": "ok"}}})
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    out = _json.loads(capsys.readouterr().out)
    assert out["diagnostics"]["fatal"].startswith("snapshot-serialize:")
    assert out["providers"]["claude"]["status"] == "ok"  # disk cache, JSON by construction


def test_notification_thresholds_scalar_config_tolerated(monkeypatch, tmp_path):
    # A hand-edited config.json holding a scalar instead of a list must fall back to the
    # default thresholds instead of raising out of compute_notifications.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    providers = {"codex": {"label": "Codex", "limits": [{"label": "Session", "percent": 99.0}]}}
    out = backend.compute_notifications(providers, {"notificationThresholds": 90})
    assert [n["threshold"] for n in out] == [90]  # defaults (80/90/100 set) applied instead


# ---------------------------------------------------------------------------
# --cost CLI wiring: exit code 3 on a degraded (timed-out) cost scan
# ---------------------------------------------------------------------------

def test_cost_flag_exit_codes(monkeypatch, capsys):
    import json as _json

    async def _degraded(args):
        return {"ok": True, "timestamp": "t", "providers": {},
                "diagnostics": {"cost_summary_timeout": True}}
    monkeypatch.setattr(backend, "build_snapshot", _degraded)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost"])
    assert backend.main() == 3
    out = _json.loads(capsys.readouterr().out)
    assert out["degraded"] is True and out["degradedReason"] == "cost_summary_timeout"

    async def _healthy(args):
        return {"ok": True, "timestamp": "t",
                "providers": {"codex": {"costSummary": {"cost30d": 1.0}}}, "diagnostics": {}}
    monkeypatch.setattr(backend, "build_snapshot", _healthy)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost"])
    assert backend.main() == 0
    assert "degraded" not in _json.loads(capsys.readouterr().out)


def test_cost_flag_survives_fatal_build_snapshot(monkeypatch, capsys):
    # Mirrors test_fatal_build_snapshot_still_prints_cached_json for the --cost branch:
    # a BaseException escaping build_snapshot (e.g. a re-raised BaseExceptionGroup leaf)
    # must degrade to the cached snapshot's cost export, not crash with a bare traceback
    # and empty stdout.
    import json as _json

    async def _boom(args):
        raise RuntimeError("orchestrator died")
    monkeypatch.setattr(backend, "build_snapshot", _boom)
    monkeypatch.setattr(backend, "load_snapshot",
                        lambda: {"ok": True, "timestamp": "t",
                                 "providers": {"codex": {"costSummary": {"cost30d": 1.0}}}})
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost"])
    assert backend.main() == 3  # fatal fallback -> non-zero, like a degraded scan
    out = _json.loads(capsys.readouterr().out)
    assert out["providers"]["codex"]["cost30d"] == 1.0  # cached snapshot still projected


def test_cost_flag_reraises_keyboard_interrupt(monkeypatch):
    async def _interrupt(args):
        raise KeyboardInterrupt()
    monkeypatch.setattr(backend, "build_snapshot", _interrupt)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost"])
    with pytest.raises(KeyboardInterrupt):
        backend.main()


@pytest.mark.asyncio
async def test_build_snapshot_cost_only_skips_non_cost_fetches(monkeypatch):
    """--cost runs only the bounded local cost scan: no KWallet/cookies, no local/remote
    provider fetchers, no pricing refresh, no UI formatting, and no grokbot entry."""
    import argparse
    import pricing_data

    def _forbid(name):
        def _boom(*a, **k):
            raise AssertionError(f"{name} must not run for --cost")
        return _boom

    async def _forbid_async(name):
        raise AssertionError(f"{name} must not run for --cost")

    for attr in (
        "run_antigravity_local",
        "run_antigravity_remote",
        "run_gemini_web",
        "run_grok_local",
        "run_grok_bot",
        "run_copilot_api",
        "run_cursor_api",
        "run_google_one_credits",
        "load_claude_statusline",
        "enrich_ui_formatting",
    ):
        monkeypatch.setattr(backend, attr, _forbid(attr))
    for attr in (
        "collect_browser_sessions",
        "run_codex_rpc",
        "run_openai_cookie_api",
        "run_claude_api",
        "run_claude_oauth",
    ):
        monkeypatch.setattr(backend, attr, lambda *a, _n=attr, **k: _forbid_async(_n))
    monkeypatch.setattr(pricing_data, "refresh_pricing", lambda *a, **k: _forbid_async("refresh_pricing"))

    summaries = {
        "antigravity": {"cost30d": 1.25, "burnRatePerDay": 0.1},
        "gemini": {"cost30d": 2.5, "burnRatePerDay": 0.2},
        "codex": {"cost30d": 3.75, "burnRatePerDay": 0.3},
        "claude": {"cost30d": 4.0, "burnRatePerDay": 0.4},
        "grok": {"cost30d": 0.5, "burnRatePerDay": 0.05},
    }
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda deadline=None: summaries)

    args = argparse.Namespace(cost=True, timeout=2.0, no_network=False, background=False)
    snap = await backend.build_snapshot(args)

    assert set(snap["providers"]) == set(backend.PROVIDER_ORDER)
    assert "grokbot" not in snap["providers"]
    for name, expected in summaries.items():
        assert snap["providers"][name]["costSummary"] == expected

    timings = snap["diagnostics"]["timings"]
    assert "cost_scan" in timings and "total" in timings
    assert "cookies" not in timings and "providers" not in timings

    exported = backend.cost_export(snap)
    assert set(exported["providers"]) == set(summaries)
    assert exported["providers"]["antigravity"]["cost30d"] == 1.25
    assert exported["totals"]["cost30d"] == 12.0


@pytest.mark.asyncio
async def test_build_snapshot_cost_only_honors_cost_worker_and_cannot_lock_fallback(monkeypatch):
    """With COST_SCAN_IN_PROCESS=False, --cost still uses cost_worker (and falls back to
    in-process scan on cannot_lock) while skipping all non-cost fetches."""
    import argparse
    import cost_worker

    async def _no_cookies(*a, **k):
        raise AssertionError("collect_browser_sessions must not run for --cost")

    monkeypatch.setattr(backend, "COST_SCAN_IN_PROCESS", False)
    monkeypatch.setattr(backend, "collect_browser_sessions", _no_cookies)

    fake_handle = cost_worker.ScanHandle(MagicMock(), None, None)
    worker_summaries = {
        "antigravity": {"cost30d": 2.0, "burnRatePerDay": 0.1},
        "claude": {"cost30d": 5.0, "burnRatePerDay": 0.2},
    }
    worker_outcome = cost_worker.ScanOutcome(
        {"runId": "r1", "finishedAt": 1.0, "summaries": worker_summaries},
        finished=True,
    )

    started = []
    settled = []

    def _start_scan():
        started.append(True)
        return fake_handle

    async def _await_scan(handle, deadline):
        assert handle is fake_handle
        return worker_outcome

    def _settle_scan(handle, outcome):
        settled.append(True)
        return outcome

    monkeypatch.setattr(cost_worker, "start_scan", _start_scan)
    monkeypatch.setattr(cost_worker, "await_scan", _await_scan)
    monkeypatch.setattr(cost_worker, "settle_scan", _settle_scan)

    args = argparse.Namespace(cost=True, timeout=2.0, no_network=False, background=True)
    snap = await backend.build_snapshot(args)
    assert started == [True] and settled == [True]
    assert snap["providers"]["antigravity"]["costSummary"] == worker_summaries["antigravity"]
    assert snap["providers"]["claude"]["costSummary"] == worker_summaries["claude"]

    # cannot_lock fallback: runs compute_local_cost_summaries in-process.
    cannot_lock_outcome = cost_worker.ScanOutcome(
        None, worker_error="cost scan lock unavailable on this filesystem", cannot_lock=True
    )

    async def _await_cannot_lock(handle, deadline):
        return cannot_lock_outcome

    fallback_summaries = {"antigravity": {"cost30d": 0.75, "burnRatePerDay": 0.05}}
    monkeypatch.setattr(cost_worker, "await_scan", _await_cannot_lock)
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda deadline=None: fallback_summaries)

    snap_fb = await backend.build_snapshot(args)
    assert snap_fb["diagnostics"]["cost_scan_worker_error"] == "cost scan lock unavailable on this filesystem"
    assert snap_fb["providers"]["antigravity"]["costSummary"] == fallback_summaries["antigravity"]


@pytest.mark.asyncio
async def test_build_snapshot_cost_only_timeout_preserves_stale_carry_forward(monkeypatch):
    """A timed-out cost scan under --cost carries forward cached costSummary with stale=True
    and surfaces degraded/cost_summary_timeout via cost_export."""
    import argparse
    import threading

    release = threading.Event()
    finished = threading.Event()

    def _slow_scan(deadline=None):
        try:
            release.wait(2.0)
            return {}
        finally:
            finished.set()

    async def _no_cookies(*a, **k):
        raise AssertionError("collect_browser_sessions must not run for --cost")

    cached_ts = _iso(60.0)
    cached = {
        "ok": True,
        "timestamp": cached_ts,
        "providers": {
            "antigravity": {"costSummary": {"cost30d": 3.5, "burnRatePerDay": 0.2}},
            "claude": {"costSummary": {"cost30d": 9.0, "burnRatePerDay": 0.5}},
        },
    }
    monkeypatch.setattr(backend, "collect_browser_sessions", _no_cookies)
    monkeypatch.setattr(backend, "load_snapshot", lambda: cached)
    monkeypatch.setattr(backend, "compute_local_cost_summaries", _slow_scan)

    args = argparse.Namespace(cost=True, timeout=0.05, no_network=False, background=False)
    try:
        snap = await backend.build_snapshot(args)
    finally:
        release.set()
        finished.wait(2.0)

    assert snap["diagnostics"]["cost_summary_timeout"] is True
    assert snap["providers"]["antigravity"]["costSummary"]["stale"] is True
    assert snap["providers"]["antigravity"]["costSummary"]["staleAsOf"] == cached_ts
    assert snap["providers"]["claude"]["costSummary"]["stale"] is True

    exported = backend.cost_export(snap)
    assert exported["degraded"] is True
    assert exported["degradedReason"] == "cost_summary_timeout"
    assert exported["providers"]["antigravity"]["stale"] is True
    assert exported["providers"]["claude"]["cost30d"] == 9.0


def test_cost_cli_fast_path_never_writes_last_snapshot(monkeypatch, capsys):
    """End-to-end --cost runs build_snapshot's fast path, never writes last_snapshot.json,
    and prints strict JSON with exit code 0."""
    async def _no_cookies(*a, **k):
        raise AssertionError("collect_browser_sessions must not run for --cost")

    def _no_save(*a, **k):
        raise AssertionError("save_snapshot must not run for --cost")

    monkeypatch.setattr(backend, "collect_browser_sessions", _no_cookies)
    monkeypatch.setattr(backend, "save_snapshot", _no_save)
    monkeypatch.setattr(
        backend,
        "compute_local_cost_summaries",
        lambda deadline=None: {"antigravity": {"cost30d": 4.2, "burnRatePerDay": 0.14}},
    )
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost"])

    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["providers"]["antigravity"]["cost30d"] == 4.2
    assert "degraded" not in out
    assert not backend.SNAPSHOT_PATH.exists()


# ---------------------------------------------------------------------------
# update_refresh_interval: success + config-lock contention (TimeoutError)
# ---------------------------------------------------------------------------

def test_update_refresh_interval_success_and_lock_timeout(tmp_path, monkeypatch):
    cfg_path = tmp_path / ".tallybar" / "config.json"
    monkeypatch.setattr(backend, "CONFIG_PATH", cfg_path)

    out = backend.update_refresh_interval(5)
    assert out["refreshIntervalMinutes"] == 5

    with pytest.raises(ValueError):
        backend.update_refresh_interval(7)  # not in the allowed set (1/2/5/15/30)

    # Lock contention (another --set-refresh-interval/--set-config writer holds
    # .config.lock) must raise TimeoutError, not hang or silently corrupt config.json.
    monkeypatch.setattr(backend, "flock_with_timeout", lambda fd, budget: False)
    with pytest.raises(TimeoutError):
        backend.update_refresh_interval(2)
    # The failed write must not have touched the config (still the earlier successful value).
    assert backend.load_config()["refreshIntervalMinutes"] == 5


def test_set_refresh_interval_cli_maps_lock_timeout_to_exit_2(monkeypatch, capsys):
    def _boom(minutes):
        raise TimeoutError("could not acquire config lock (another write in progress)")
    monkeypatch.setattr(backend, "update_refresh_interval", _boom)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--set-refresh-interval", "5"])
    assert backend.main() == 2
    assert "config lock" in capsys.readouterr().err


def test_set_config_cli_maps_lock_timeout_to_exit_2(monkeypatch, capsys):
    def _boom(updates):
        raise TimeoutError("could not acquire config lock (another write in progress)")
    monkeypatch.setattr(backend, "update_config_values", _boom)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--set-config", '{"notificationsEnabled": true}'])
    assert backend.main() == 2
    assert "config lock" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# compute_notifications: flock-guarded read-modify-write of notify_state.json
# ---------------------------------------------------------------------------

def test_compute_notifications_lock_contention_raises_timeout(tmp_path, monkeypatch):
    # Two concurrent --once invocations must not lost-update the armed-set: on contention
    # for the (new) .notify.lock, compute_notifications raises rather than silently racing
    # the other writer. main()'s post-snapshot tail guard (test_notifications_failure_
    # degrades_not_empty_stdout) already covers the graceful-degrade side of this.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    monkeypatch.setattr(backend, "flock_with_timeout", lambda fd, budget: False)
    providers = {"codex": {"label": "Codex", "limits": [{"label": "Session", "percent": 99.0}]}}
    with pytest.raises(TimeoutError):
        backend.compute_notifications(providers, {"notificationThresholds": [90]})


def test_update_config_values_lock_contention_raises_timeout_and_passes_int_fd(tmp_path, monkeypatch):
    cfg_path = tmp_path / ".tallybar" / "config.json"
    monkeypatch.setattr(backend, "CONFIG_PATH", cfg_path)
    backend.update_config_values({"notificationsEnabled": False})

    seen: list[tuple[object, float]] = []

    def _contended(fd, budget):
        seen.append((fd, budget))
        return False

    monkeypatch.setattr(backend, "flock_with_timeout", _contended)
    with pytest.raises(TimeoutError, match="could not acquire config lock"):
        backend.update_config_values({"notificationsEnabled": True})
    assert len(seen) == 1
    assert isinstance(seen[0][0], int)
    assert seen[0][1] == 5.0
    assert backend.load_config()["notificationsEnabled"] is False


def test_compute_notifications_tightens_parent_dir_and_passes_int_fd(tmp_path, monkeypatch):
    import os
    import stat

    notify_dir = tmp_path / "notify_dir"
    notify_dir.mkdir(mode=0o755)
    os.chmod(notify_dir, 0o755)
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", notify_dir / "notify_state.json")

    real_flock = backend.flock_with_timeout
    seen: list[tuple[object, float]] = []

    def _spy(fd, budget):
        seen.append((fd, budget))
        return real_flock(fd, budget)

    monkeypatch.setattr(backend, "flock_with_timeout", _spy)
    providers = {"codex": {"label": "Codex", "limits": [{"label": "Session", "percent": 95.0}]}}
    backend.compute_notifications(providers, {"notificationThresholds": [90]})
    assert len(seen) == 1
    assert isinstance(seen[0][0], int)
    assert seen[0][1] == 5.0
    assert stat.S_IMODE(notify_dir.stat().st_mode) == 0o700


# ---------------------------------------------------------------------------
# carry_forward_partial_antigravity_lanes (main-tree unique)
# ---------------------------------------------------------------------------

def _cached_with_lanes(lanes):
    return {"timestamp": _iso(60.0), "providers": {"antigravity": {"status": "ok", "limits": lanes}}}


def test_partial_carry_forward_grafts_last_known_lanes():
    """A "partial" Antigravity result (authenticated, no lanes) gets the last-known lanes from the
    cached snapshot grafted in and tagged stale, and updates message to mention cached limits."""
    lanes = [{"label": "Session (Gemini)", "percent": 42}, {"label": "Session (Claude)", "percent": 10}]
    neutral = providers.antigravity.ANTIGRAVITY_PARTIAL_UNAVAILABLE_MESSAGE
    prov = {"status": "partial", "limits": [], "message": neutral}
    out = backend.carry_forward_partial_antigravity_lanes(prov, _cached_with_lanes(lanes))
    assert out["limits"] == lanes
    assert out["stale"] is True
    assert out["status"] == "partial"  # status is NOT upgraded to ok
    assert "cached" in out["message"].lower()


def test_partial_carry_forward_noop_without_cached_lanes():
    """No cached lanes (cold start / cache absent / expired) => nothing grafted, no stale tag,
    neutral non-cached message preserved."""
    prov = {"status": "partial", "limits": []}
    assert backend.carry_forward_partial_antigravity_lanes(prov, None) == {"status": "partial", "limits": []}
    assert backend.carry_forward_partial_antigravity_lanes(dict(prov), {"providers": {}}) == prov
    assert backend.carry_forward_partial_antigravity_lanes(dict(prov), _cached_with_lanes([])) == prov

    neutral = providers.antigravity.ANTIGRAVITY_PARTIAL_UNAVAILABLE_MESSAGE
    expired_cache = {"timestamp": _iso(901.0), "providers": {"antigravity": {"status": "ok", "limits": [{"percent": 42}]}}}
    out_missing = backend.carry_forward_partial_antigravity_lanes(
        {"status": "partial", "limits": [], "message": neutral}, None)
    assert out_missing["message"] == neutral
    assert "cached" not in out_missing["message"].lower()

    out_expired = backend.carry_forward_partial_antigravity_lanes(
        {"status": "partial", "limits": [], "message": neutral}, expired_cache)
    assert out_expired["limits"] == []
    assert "stale" not in out_expired
    assert out_expired["message"] == neutral
    assert "cached" not in out_expired["message"].lower()


def test_partial_carry_forward_leaves_other_statuses_untouched():
    """Only "partial" with empty limits triggers the graft; an "ok" read or one that already
    has lanes is returned unchanged."""
    fresh = {"status": "ok", "limits": [{"label": "Session", "percent": 5}]}
    assert backend.carry_forward_partial_antigravity_lanes(dict(fresh), _cached_with_lanes([{"percent": 99}])) == fresh
    has_lanes = {"status": "partial", "limits": [{"percent": 7}]}
    assert backend.carry_forward_partial_antigravity_lanes(dict(has_lanes), _cached_with_lanes([{"percent": 99}])) == has_lanes


# ---------------------------------------------------------------------------
# carry_forward_provider_last_good (transient failure grace window)
# ---------------------------------------------------------------------------

def _iso(offset_seconds: float = 0.0) -> str:
    ts = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=offset_seconds)
    return ts.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _cached_provider(label, limits, *, status="ok", ts_offset=0.0, extra=None, key=None):
    entry = {"label": label, "status": status, "limits": limits}
    if extra:
        entry.update(extra)
    return {"timestamp": _iso(ts_offset), "providers": {key or label.lower(): entry}}


def test_carry_forward_transient_within_window_freezes_last_good():
    """A transient Claude failure (unauthorized, no limits) with a fresh healthy cache =>
    the cached limits are frozen, status forced to ok, stale flag + staleAsOf set."""
    good_limits = [{"label": "Session", "percent": 40}]
    cached = _cached_provider("Claude", good_limits, ts_offset=60.0)
    failing = {"label": "Claude", "status": "unauthorized", "limits": [], "message": "403"}
    out = backend.carry_forward_provider_last_good(failing, cached, "claude")
    assert out["status"] == "ok"
    assert out["limits"] == good_limits
    assert out["stale"] is True
    assert out["staleAsOf"] == cached["timestamp"]


def test_carry_forward_keeps_this_runs_rate_limit_back_off():
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=60.0,
                              extra={"rateLimitedUntil": "2000-01-01T00:00:00+00:00"})
    failing = {"label": "Claude", "status": "api-error", "limits": [],
               "rateLimitedUntil": "2099-01-01T00:00:00+00:00"}
    out = backend.carry_forward_provider_last_good(failing, cached, "claude")
    assert out["stale"] is True and out["rateLimitedUntil"] == "2099-01-01T00:00:00+00:00"
    failing.pop("rateLimitedUntil")
    assert "rateLimitedUntil" not in backend.carry_forward_provider_last_good(failing, cached, "claude")


def test_carry_forward_preserves_creditBalance_and_tier():
    cached = _cached_provider(
        "Claude", [{"label": "Session", "percent": 40}], ts_offset=30.0,
        extra={"tier": "Pro", "creditBalance": {"amount": 5.0}})
    failing = {"label": "Claude", "status": "api-error", "limits": []}
    out = backend.carry_forward_provider_last_good(failing, cached, "claude")
    assert out["tier"] == "Pro"
    assert out["creditBalance"] == {"amount": 5.0}


def test_carry_forward_beyond_window_surfaces_original_error():
    """Cache older than max_stale_seconds => the real error is preserved (expired cookie
    must surface after the grace window)."""
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=1000.0)
    failing = {"label": "Claude", "status": "unauthorized", "limits": []}
    out = backend.carry_forward_provider_last_good(failing, cached, "claude", max_stale_seconds=900)
    assert out is failing
    assert out["status"] == "unauthorized"


def test_carry_forward_noop_for_non_transient_status():
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=10.0)
    for status in ("ok", "missing-cookies", "cookies-ready", "api-empty"):
        prov = {"label": "Claude", "status": status, "limits": []}
        assert backend.carry_forward_provider_last_good(prov, cached, "claude") is prov


def test_carry_forward_noop_when_provider_already_has_limits():
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=10.0)
    prov = {"label": "Claude", "status": "timeout", "limits": [{"label": "Session", "percent": 1}]}
    assert backend.carry_forward_provider_last_good(prov, cached, "claude") is prov


def test_carry_forward_noop_when_cache_missing_or_degraded():
    failing = {"label": "Claude", "status": "unauthorized", "limits": []}
    # No cache at all.
    assert backend.carry_forward_provider_last_good(dict(failing), None, "claude")["status"] == "unauthorized"
    # Cache present but the matching entry is itself degraded (no live status).
    degraded = _cached_provider("Claude", [], status="api-error", ts_offset=10.0)
    assert backend.carry_forward_provider_last_good(dict(failing), degraded, "claude")["status"] == "unauthorized"
    # Cache present but has no entry for this provider.
    other = _cached_provider("Gemini", [{"label": "Session", "percent": 5}], ts_offset=10.0)
    assert backend.carry_forward_provider_last_good(dict(failing), other, "claude")["status"] == "unauthorized"


def test_carry_forward_staleAsOf_does_not_ratchet():
    """Repeated carry-forwards must keep staleAsOf pinned to the ORIGINAL good fetch time so
    the window truly expires. Simulate: run 1 carries forward (stamps staleAsOf); feed that
    carried-forward entry back as the cache for run 2 with a NEWER top-level timestamp — the
    staleAsOf must stay the original, and age is measured from it (so a stale-enough original
    stops being carried forward even though the cache timestamp is fresh)."""
    original_ts = _iso(120.0)
    # Run 1: cache is healthy, fetched 120s ago.
    cached1 = {
        "timestamp": original_ts,
        "providers": {"claude": {"label": "Claude", "status": "ok",
                                 "limits": [{"label": "Session", "percent": 40}]}},
    }
    failing = {"label": "Claude", "status": "unauthorized", "limits": []}
    carried1 = backend.carry_forward_provider_last_good(dict(failing), cached1, "claude")
    assert carried1["staleAsOf"] == original_ts

    # Run 2: the carried-forward entry becomes the cache, but with a FRESH top-level timestamp
    # (as save_snapshot would stamp). staleAsOf must ride through unchanged.
    cached2 = {"timestamp": _iso(0.0), "providers": {"claude": carried1}}
    carried2 = backend.carry_forward_provider_last_good(dict(failing), cached2, "claude")
    assert carried2["staleAsOf"] == original_ts  # NOT reset to the fresh cache timestamp

    # Now push the original past the window: even with a brand-new cache timestamp, age is
    # measured from the original staleAsOf, so it must NO LONGER carry forward.
    expired_origin = _iso(1000.0)
    carried_expired = dict(carried1)
    carried_expired["staleAsOf"] = expired_origin
    cached3 = {"timestamp": _iso(0.0), "providers": {"claude": carried_expired}}
    out = backend.carry_forward_provider_last_good(dict(failing), cached3, "claude", max_stale_seconds=900)
    assert out["status"] == "unauthorized"  # window expired off the original fetch time


# --- diagnostics.timings -----------------------------------------------------------
# The refresh is a one-shot on a 5-minute timer; a phase that quietly grows costs battery
# and disk on every tick with nothing in the snapshot to show it.

@pytest.mark.asyncio
async def test_build_snapshot_reports_phase_timings():
    args = MagicMock()
    args.no_network = False
    args.timeout = 5.0

    async def ok(func, *a, **k):
        return {"status": "ok", "limits": []}

    async def benign_rpc(*a, **k):
        return {"label": "Codex", "status": "not-running", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=ok), \
         patch("backend.run_codex_rpc", side_effect=benign_rpc), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        res = await backend.build_snapshot(args)

    timings = res["diagnostics"]["timings"]
    assert set(timings) == {"cookies", "providers", "cost_scan", "total"}
    for phase, value in timings.items():
        # Monotonic clock: never negative, even across a wall-clock step.
        assert isinstance(value, int) and value >= 0, f"{phase}={value!r}"
    # The phases are bounded by the whole run. They deliberately do NOT sum to total —
    # the cost scan overlaps the provider fetches — so assert containment, not a sum.
    for phase in ("cookies", "providers", "cost_scan"):
        assert timings[phase] <= timings["total"] + 50, (
            f"{phase} ({timings[phase]}ms) exceeds total ({timings['total']}ms)"
        )


# --- Carried-forward providers get THIS run's local cost summary ---

def test_carry_forward_drops_cached_cost_summary():
    """The cost summary is local data, not part of the frozen network reading."""
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=60.0,
                              extra={"costSummary": {"cost30d": 1.0}, "creditBalance": {"amount": 5}})
    failing = {"label": "Claude", "status": "unauthorized", "limits": [], "message": "403"}
    out = backend.carry_forward_provider_last_good(failing, cached, "claude")
    assert out["stale"] is True
    assert "costSummary" not in out
    assert out["creditBalance"] == {"amount": 5}   # network data IS carried


@pytest.mark.asyncio
async def test_build_snapshot_carried_provider_gets_fresh_cost_summary():
    """End to end: a transient Claude failure carries the cached limits forward, but the
    costSummary must be this run's fresh scan, not the cached one (which used to win
    through apply_cost_summaries' setdefault for the whole 15-minute grace window)."""
    cached = _cached_provider("Claude", [{"label": "Session", "percent": 40}], ts_offset=60.0,
                              extra={"costSummary": {"cost30d": 1.0, "today": "stale"}})
    fresh = {"cost30d": 99.0, "today": "Today: $1.00 · 1K tok"}
    with patch("backend.compute_local_cost_summaries",
               side_effect=lambda deadline=None: {"claude": fresh}):
        res = await _build_snapshot_carry_forward_nocost("api-error", cached)
    claude = res["providers"]["claude"]
    assert claude["stale"] is True
    assert claude["costSummary"]["cost30d"] == 99.0


async def _build_snapshot_carry_forward_nocost(claude_status, cached_snapshot):
    """_build_snapshot_carry_forward without its compute_local_cost_summaries patch, so the
    caller can supply the scan result."""
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.5

    async def fast_threaded(func, *a, **k):
        return {"status": "ok", "label": "Gemini", "limits": []}

    async def fake_codex_rpc(timeout):
        return {"status": "ok", "label": "Codex", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": claude_status, "label": "Claude", "limits": [], "message": "boom"}

    async def noop_pricing(*a, **k):
        return

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.collect_browser_sessions", return_value=([], {"kwallet": {"status": "ok"}})), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        return await backend.build_snapshot(args)


# --- The widget's refresh watchdog must outlast the backend's worst case ---

def test_refresh_watchdog_covers_backend_worst_case():
    """main.qml abandons a refresh after refreshWatchdogMs and DROPS its result, so the
    watchdog must exceed the backend's bounded worst case plus interpreter startup."""
    import re as _re
    qml = (Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "ui" / "main.qml").read_text()
    timeout = int(_re.search(r"readonly property int backendTimeoutSeconds: (\d+)", qml).group(1))
    watchdog_ms = int(_re.search(r"readonly property int refreshWatchdogMs: (\d+)", qml).group(1))
    assert '--once --timeout " + root.backendTimeoutSeconds' in qml   # one source for the flag
    assert "interval: root.refreshWatchdogMs" in qml
    startup_margin_s = 5
    assert watchdog_ms >= (backend.refresh_worst_case_seconds(timeout) + startup_margin_s) * 1000


@pytest.mark.asyncio
async def test_build_snapshot_respects_worst_case_bound():
    """Every phase stalls far past its timeout: the refresh still returns within
    refresh_worst_case_seconds — the guarantee the widget's watchdog is sized against."""
    import asyncio as _asyncio
    import time as _time
    args = MagicMock()
    args.no_network = False
    args.timeout = 0.3

    async def slow_cookies(timeout, background=False):
        await _asyncio.sleep(30)

    async def slow_threaded(func, *a, **k):
        await _asyncio.sleep(30)

    async def failed_codex(timeout):
        return {"status": "api-error", "label": "Codex", "limits": []}

    async def slow_openai(cookies, timeout):
        await _asyncio.sleep(30)

    async def slow_claude(cookies, timeout, prev=None):
        await _asyncio.sleep(30)

    async def noop_pricing(*a, **k):
        return

    started = _time.monotonic()
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=slow_cookies), \
         patch("backend.run_threaded_provider", side_effect=slow_threaded), \
         patch("backend.run_codex_rpc", side_effect=failed_codex), \
         patch("backend.run_openai_cookie_api", side_effect=slow_openai), \
         patch("backend.run_claude_api", side_effect=slow_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        snap = await backend.build_snapshot(args)
    elapsed = _time.monotonic() - started
    assert snap["ok"] is True
    assert elapsed <= backend.refresh_worst_case_seconds(args.timeout) + 0.5, elapsed



# --- The process scan only considers the current user's processes ---

def test_process_scan_skips_other_users_language_servers():
    """/proc/<pid>/cmdline is world-readable: another user's language server (and its CSRF
    token) must not be picked up on a shared machine."""
    mine = "language_server\0--app_data_dir=antigravity\0--csrf_token\0MINE\0"
    theirs = "language_server\0--app_data_dir=antigravity\0--csrf_token\0THEIRS\0"
    cmdlines = {"/proc/100/cmdline": mine, "/proc/200/cmdline": theirs}
    real_open = open

    def scoped_open(path, *args, **kwargs):
        if str(path) in cmdlines:
            return mock_open(read_data=cmdlines[str(path)])()
        return real_open(path, *args, **kwargs)

    with patch.dict(sys.modules, {"psutil": None}), \
            patch("os.listdir", return_value=["100", "200"]), \
            patch("builtins.open", side_effect=scoped_open), \
            patch.object(providers.antigravity, "_owned_by_current_user", side_effect=lambda pid: pid == 100):
        providers.antigravity._reset_process_scan_cache()
        found = providers.antigravity.find_antigravity_processes()
    providers.antigravity._reset_process_scan_cache()
    assert found == [(100, "MINE", "http")]


def test_owned_by_current_user_real_proc():
    import os as _os
    assert providers.antigravity._owned_by_current_user(_os.getpid()) is True
    assert providers.antigravity._owned_by_current_user(1) is (_os.getuid() == 0)   # init: root's
    assert providers.antigravity._owned_by_current_user(2**22 + 12345) is False     # no such pid


# --- Grok Bot: network-only, wired through run_threaded_provider ---------------------

async def _grokbot_snapshot(no_network, grok_bot_result=None, cached=None):
    """build_snapshot with every provider mocked. run_threaded_provider really calls the
    Grok Bot adapter (so the wiring is exercised) and stubs everything else."""
    args = MagicMock()
    args.no_network = no_network
    args.background = True
    args.timeout = 1.0
    scheduled = []

    async def threaded(func, *a, **k):
        scheduled.append(func.__name__)
        if func.__name__ == "_run_grok_bot":
            return func(*a)
        return {"status": "ok", "limits": []}

    async def benign_rpc(*a, **k):
        return {"label": "Codex", "status": "not-running", "limits": []}

    grok_bot = MagicMock(return_value=grok_bot_result)
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached or {}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=threaded), \
         patch("backend.run_codex_rpc", side_effect=benign_rpc), \
         patch("backend.run_grok_bot", grok_bot), \
         patch("providers.grok_bot._default_http_text", side_effect=AssertionError("network used")), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        res = await backend.build_snapshot(args)
    return res, grok_bot, scheduled


@pytest.mark.asyncio
async def test_grok_bot_is_not_scheduled_with_no_network():
    res, grok_bot, scheduled = await _grokbot_snapshot(no_network=True)
    grok_bot.assert_not_called()
    assert "_run_grok_bot" not in scheduled
    assert "grokbot" not in res["providers"]


@pytest.mark.asyncio
async def test_grok_bot_runs_with_the_background_flag_and_stands_in_for_a_missing_cli_bar():
    live = {"label": "Grok Bot", "status": "ok", "source": "grok-bot",
            "limits": [{"label": "Weekly", "percent": 42.0, "windowMinutes": 10080}]}
    res, grok_bot, scheduled = await _grokbot_snapshot(no_network=False, grok_bot_result=live)
    grok_bot.assert_called_once_with(1.0, background=True)
    assert "grokbot" not in res["providers"]
    grok = res["providers"]["grok"]
    assert grok["status"] == "ok" and grok["limits"][0]["percent"] == 42.0
    assert grok["grokBotReading"]["limits"][0]["percent"] == 42.0


@pytest.mark.asyncio
async def test_grok_bot_transient_failure_carries_the_last_good_reading():
    good = [{"label": "Weekly", "percent": 30.0}]
    cached = _cached_provider("Grok Bot", good, ts_offset=60.0, key="grokbot")
    cached["providers"] = {"grok": {"label": "Grok", "grokBotReading": cached["providers"]["grokbot"]}}
    failing = {"label": "Grok Bot", "status": "api-error", "limits": [], "message": "HTTP 503"}
    res, _, _ = await _grokbot_snapshot(no_network=False, grok_bot_result=failing, cached=cached)
    grok = res["providers"]["grok"]
    assert grok["status"] == "ok" and grok["limits"][0]["percent"] == 30.0
    assert grok["grokBotReading"]["stale"] is True


async def _grok_snapshot(no_network):
    """build_snapshot with every provider mocked; run_threaded_provider really calls the
    Grok adapter (so the network flag's wiring is exercised) and stubs everything else."""
    args = MagicMock()
    args.no_network = no_network
    args.background = True
    args.timeout = 1.0

    async def threaded(func, *a, **k):
        if func.__name__ == "_run_grok":
            return func(*a)
        return {"status": "ok", "limits": []}

    async def benign_rpc(*a, **k):
        return {"label": "Codex", "status": "not-running", "limits": []}

    grok_local = MagicMock(return_value={"label": "Grok", "status": "ok", "source": "grok-billing-api",
                                         "limits": [{"label": "Weekly", "percent": 8.0}]})
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=threaded), \
         patch("backend.run_codex_rpc", side_effect=benign_rpc), \
         patch("backend.run_grok_local", grok_local), \
         patch("providers.grok._default_http_text", side_effect=AssertionError("network used")), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        res = await backend.build_snapshot(args)
    return res, grok_local


@pytest.mark.asyncio
async def test_grok_asks_the_live_endpoint_when_the_network_is_allowed():
    res, grok_local = await _grok_snapshot(no_network=False)
    grok_local.assert_called_once_with(1.0, network=True)
    assert res["providers"]["grok"]["limits"][0]["percent"] == 8.0


@pytest.mark.asyncio
async def test_grok_reads_only_its_log_with_no_network():
    res, grok_local = await _grok_snapshot(no_network=True)
    grok_local.assert_called_once_with(1.0, network=False)
    assert res["providers"]["grok"]["limits"][0]["percent"] == 8.0


# --- Enabled-tab migration: a provider added in a release is new, not "turned off" ----

def test_public_config_without_a_saved_list_enables_every_provider_but_the_opt_in_ones():
    assert backend.public_config({})["providers"] == ["codex", "claude", "gemini", "antigravity", "grok", "openrouter", "opencode"]
    assert "grokbot" not in backend.PROVIDER_ORDER


def test_public_config_auto_detects_active_providers_in_canonical_order():
    providers = {
        "codex": {"status": "ok", "limits": [{"label": "Session", "percent": 12}]},
        "claude": {"status": "missing-cookies", "limits": []},
        "gemini": {"status": "not-running", "limits": [], "costSummary": {"cost30d": 4.2}},
        "antigravity": {"status": "ok", "stale": True, "limits": [{"label": "Session", "percent": 5}]},
        "grok": {"status": "not-running", "limits": []},
    }
    assert backend.public_config({}, providers)["providers"] == ["codex", "gemini"]


def test_public_config_auto_detect_falls_back_to_the_defaults_when_zero_active():
    providers = {
        "codex": {"status": "missing-cli", "limits": []},
        "claude": {"status": "missing-cookies", "limits": []},
        "gemini": {"status": "missing-cookies", "limits": []},
        "antigravity": {"status": "not-running", "limits": []},
        "grok": {"status": "not-running", "limits": []},
    }
    assert backend.public_config({}, providers)["providers"] == [
        p for p in backend.PROVIDER_ORDER if p not in backend.OPT_IN_PROVIDERS
    ]


def test_public_config_auto_detect_respects_saved_list_and_keeps_config_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    providers_day1 = {
        "codex": {"status": "ok", "limits": [{"label": "Session", "percent": 10}]},
        "claude": {"status": "missing-cookies", "limits": []},
        "gemini": {"status": "missing-cookies", "limits": []},
    }
    # Auto-detection never writes config.json.
    assert backend.public_config(backend.load_config(), providers_day1)["providers"] == ["codex"]
    assert not backend.CONFIG_PATH.exists()

    # An unrelated settings write does not freeze providers into config.json.
    out = backend.update_config_values({"notificationsEnabled": False})
    assert "providers" not in out
    assert "providers" not in backend.load_config()

    # Adopting Gemini later surfaces it automatically on the next refresh.
    providers_day2 = {
        **providers_day1,
        "gemini": {"status": "ok", "limits": [{"label": "Daily", "percent": 5}]},
    }
    assert backend.public_config(backend.load_config(), providers_day2)["providers"] == ["codex", "gemini"]

    # Once the user explicitly saves a providers list, auto-detection yields to it.
    saved = backend.update_config_values({"providers": ["codex", "claude"]})
    assert backend.public_config(saved, providers_day2)["providers"] == ["codex", "claude"]


def test_public_config_pre_catalog_list_gains_a_provider_added_since_but_keeps_removals(monkeypatch):
    monkeypatch.setattr(backend, "PROVIDER_ORDER", (*backend.PROVIDER_ORDER, "newprov"))
    # Saved before the catalog existed, with Grok switched off by the user.
    old = {"providers": ["codex", "claude", "gemini", "antigravity"]}
    assert backend.public_config(old)["providers"] == [
        "codex", "claude", "gemini", "antigravity", "openrouter", "opencode", "newprov",
    ]


def test_public_config_respects_a_provider_turned_off_after_the_catalog_knew_it():
    cfg = {"providers": ["codex", "claude"], "providerCatalog": list(backend.PROVIDER_ORDER)}
    assert backend.public_config(cfg)["providers"] == ["codex", "claude"]


def test_public_config_keeps_grok_on_for_a_saved_grok_bot_tab():
    """Grok Bot was its own tab; leaving it on leaves the merged Grok tab on, and turning
    both off leaves Grok off."""
    old_catalog = [*backend.PROVIDER_ORDER, "grokbot"]
    on = {"providers": ["codex", "grokbot"], "providerCatalog": old_catalog}
    assert backend.public_config(on)["providers"] == ["codex", "grok"]
    off = {"providers": ["codex"], "providerCatalog": old_catalog}
    assert backend.public_config(off)["providers"] == ["codex"]


def test_update_config_values_settles_the_old_list_before_stamping_the_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "PROVIDER_ORDER", (*backend.PROVIDER_ORDER, "newprov"))
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    backend.CONFIG_PATH.parent.mkdir(parents=True)
    backend.CONFIG_PATH.write_text(json.dumps({"providers": ["codex", "claude", "gemini", "antigravity"]}))
    # An unrelated save must not turn a provider added since (absent from the old list) into "off".
    out = backend.update_config_values({"notificationsEnabled": False})
    assert out["providerCatalog"] == list(backend.PROVIDER_ORDER)
    assert out["providers"] == [
        "codex", "claude", "gemini", "antigravity", "openrouter", "opencode", "newprov",
    ]
    # Now the user turns it off: it stays off.
    out = backend.update_config_values({"providers": ["codex", "claude", "gemini", "antigravity"]})
    assert backend.public_config(out)["providers"] == ["codex", "claude", "gemini", "antigravity"]
    assert backend.public_config(backend.load_config())["providers"] == ["codex", "claude", "gemini", "antigravity"]


def test_update_config_values_rewrites_a_saved_grok_bot_tab_as_grok(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    backend.CONFIG_PATH.parent.mkdir(parents=True)
    backend.CONFIG_PATH.write_text(json.dumps({
        "providers": ["codex", "grokbot"],
        "providerCatalog": [*backend.PROVIDER_ORDER, "grokbot"],
    }))
    out = backend.update_config_values({"notificationsEnabled": False})
    assert out["providers"] == ["codex", "grok"]


def test_custom_provider_order_survives_enabled_providers_and_config_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    custom = ["claude", "codex", "grok", "gemini", "antigravity"]
    out = backend.update_config_values({"providers": custom})
    assert out["providers"] == custom
    assert backend.public_config(out)["providers"] == custom
    # Unrelated config save keeps the custom order intact.
    out2 = backend.update_config_values({"notificationsEnabled": False})
    assert out2["providers"] == custom
    assert backend.public_config(out2)["providers"] == custom
    # Deduplication and unknown filtering preserve order of valid keys.
    out3 = backend.update_config_values({"providers": ["grok", "bogus", "claude", "grok", "codex"]})
    assert out3["providers"] == ["grok", "claude", "codex"]


def test_custom_provider_order_appends_new_catalog_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    backend.CONFIG_PATH.parent.mkdir(parents=True)
    backend.CONFIG_PATH.write_text(json.dumps({
        "providers": ["claude", "codex"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
    }))
    monkeypatch.setattr(backend, "PROVIDER_ORDER", (*backend.PROVIDER_ORDER, "newprov"))
    assert backend.public_config(backend.load_config())["providers"] == ["claude", "codex", "newprov"]
    out = backend.update_config_values({"notificationsEnabled": False})
    assert out["providers"] == ["claude", "codex", "newprov"]
    assert out["providerCatalog"] == list(backend.PROVIDER_ORDER)


def test_default_provider_accepts_all_and_falls_back_for_single_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    out = backend.update_config_values({"providers": ["claude", "codex"], "defaultProvider": "all"})
    assert out["defaultProvider"] == "all"
    assert backend.public_config(out)["defaultProvider"] == "all"
    # With only one enabled provider, public_config falls back to that provider without erasing saved "all".
    out_one = backend.update_config_values({"providers": ["claude"]})
    assert out_one["defaultProvider"] == "all"
    assert backend.public_config(out_one)["defaultProvider"] == "claude"
    # Re-enabling a second provider restores "all".
    out_two = backend.update_config_values({"providers": ["claude", "grok"]})
    assert backend.public_config(out_two)["defaultProvider"] == "all"


def test_panel_provider_persistence_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    # Default tracks "all" when 2+ providers are enabled.
    assert backend.public_config({})["panelProvider"] == "all"

    out = backend.update_config_values({"providers": ["claude", "codex"], "panelProvider": "claude"})
    assert out["panelProvider"] == "claude"
    assert backend.public_config(out)["panelProvider"] == "claude"

    # Invalid values are ignored without clobbering the saved pin.
    assert backend.update_config_values({"panelProvider": "bogus"})["panelProvider"] == "claude"
    assert backend.update_config_values({"panelProvider": 123})["panelProvider"] == "claude"
    assert backend.public_config({"panelProvider": "bogus"})["panelProvider"] == "all"

    # Hiding the pinned provider falls back to the default without erasing the stored key.
    out_hidden = backend.update_config_values({"providers": ["codex"]})
    assert out_hidden["panelProvider"] == "claude"
    assert backend.public_config(out_hidden)["panelProvider"] == "codex"

    # With 2+ enabled providers and a hidden pinned provider, falls back to "all".
    out_hidden_multi = backend.update_config_values({"providers": ["codex", "gemini"]})
    assert out_hidden_multi["panelProvider"] == "claude"
    assert backend.public_config(out_hidden_multi)["panelProvider"] == "all"

    # Re-enabling the pinned provider restores the pin.
    out_restored = backend.update_config_values({"providers": ["codex", "claude"]})
    assert backend.public_config(out_restored)["panelProvider"] == "claude"

    # Pinning "all" works with 2+ providers, falls back to enabled[0] with 1 provider, and restores on re-enable.
    out_all = backend.update_config_values({"providers": ["claude", "codex"], "panelProvider": "all"})
    assert out_all["panelProvider"] == "all"
    assert backend.public_config(out_all)["panelProvider"] == "all"

    out_single = backend.update_config_values({"providers": ["claude"]})
    assert out_single["panelProvider"] == "all"
    assert backend.public_config(out_single)["panelProvider"] == "claude"

    out_two = backend.update_config_values({"providers": ["claude", "grok"]})
    assert backend.public_config(out_two)["panelProvider"] == "all"

    # Clearing to "" resolves to "all" when 2+ providers are enabled.
    out_cleared = backend.update_config_values({"panelProvider": ""})
    assert out_cleared["panelProvider"] == ""
    assert backend.public_config(out_cleared)["panelProvider"] == "all"


@pytest.mark.asyncio
async def test_pre_upgrade_price_cache_is_refetched_at_once():
    """A pricing cache saved before prompt tiers (no "version") is refused by get_pricing,
    so build_snapshot refetches the catalog on this refresh instead of waiting for the
    file to age past the 24h TTL. A fresh current-version cache is left alone."""
    import time as _time
    import pricing_data
    args = MagicMock()
    args.no_network = False
    args.timeout = 1.0
    refreshed = []

    async def fast_ok(func, *a, **k):
        return {"status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return {"status": "ok", "limits": []}

    async def fake_codex_cookie(cookies, timeout):
        return {"status": "ok", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": "ok", "limits": []}

    async def record_refresh(*a, **k):
        refreshed.append(True)

    cache = pricing_data.PRICING_CACHE_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    for version, expect_refresh in ((None, True), (pricing_data.PRICING_CACHE_VERSION, False)):
        payload = {"fetchedAt": _time.time(), "pricing": [["m", {"input": 1.0}]]}
        if version is not None:
            payload["version"] = version
        cache.write_text(json.dumps(payload), encoding="utf-8")
        refreshed.clear()
        with patch("backend.load_config", return_value={}), \
             patch("backend.collect_browser_sessions", return_value=([], {})), \
             patch("backend.run_threaded_provider", side_effect=fast_ok), \
             patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
             patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
             patch("backend.run_claude_api", side_effect=fake_claude), \
             patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
             patch("pricing_data.refresh_pricing", record_refresh):
            await backend.build_snapshot(args)
        assert bool(refreshed) is expect_refresh, version


@pytest.mark.asyncio
async def test_build_snapshot_starts_the_cost_scan_before_the_provider_fetches():
    """The overlap contract: the cost scan is launched at the top of build_snapshot, so it is
    already running when the first provider fetch begins (a scan launched after the provider
    group, or only after the awaits, would serialize the two)."""
    import threading
    cost_started = threading.Event()
    seen = {}

    def spy_compute(deadline=None):
        cost_started.set()
        return {}

    async def fast_threaded(func, *a, **k):
        return {"status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        # First provider fetch: the scan must get going without waiting for this to finish.
        for _ in range(100):
            if cost_started.is_set():
                break
            await asyncio.sleep(0.01)
        seen["started_before_provider_done"] = cost_started.is_set()
        return {"status": "ok", "label": "Codex", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        return {"status": "ok", "limits": []}

    async def noop_pricing(*a, **k):
        return

    args = MagicMock()
    args.no_network = False
    args.timeout = 0.5
    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=fast_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=spy_compute), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        await backend.build_snapshot(args)
    assert seen.get("started_before_provider_done") is True


async def _pricing_diagnostics(fetched_ago_days, refresh, no_network=False, timeout=1.0):
    """build_snapshot's pricing diagnostics for a price cache fetched N days ago (None = no cache)."""
    import time as _time
    import pricing_data
    args = MagicMock()
    args.no_network = no_network
    args.timeout = timeout
    cache = pricing_data.PRICING_CACHE_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    if fetched_ago_days is not None:
        cache.write_text(json.dumps({
            "version": pricing_data.PRICING_CACHE_VERSION,
            "fetchedAt": _time.time() - fetched_ago_days * 86400,
            "pricing": [["m", {"input": 1.0}]]}), encoding="utf-8")

    async def ok(*a, **k):
        return {"status": "ok", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=ok), \
         patch("backend.run_codex_rpc", side_effect=ok), \
         patch("backend.run_openai_cookie_api", side_effect=ok), \
         patch("backend.run_claude_api", side_effect=ok), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", refresh):
        snap = await backend.build_snapshot(args)
    return snap["diagnostics"]


@pytest.mark.asyncio
async def test_failed_price_refresh_is_recorded_with_its_reason(monkeypatch):
    import pricing_data

    async def failing(*a, **k):
        monkeypatch.setattr(pricing_data, "last_fetch_error",
                            "URLError: <urlopen error offline> access_token=abc123def456ghi789")
        return False

    diag = await _pricing_diagnostics(3, failing)
    assert "URLError" in diag["pricing_refresh_error"]
    assert "abc123def456ghi789" not in diag["pricing_refresh_error"]
    assert diag["pricing_catalog_age_days"] == 3 and "pricing_catalog_old" not in diag


@pytest.mark.asyncio
async def test_timed_out_price_refresh_is_reported():
    async def hangs(*a, **k):
        await asyncio.sleep(30)
        return True

    diag = await _pricing_diagnostics(3, hangs, timeout=0.1)
    assert "timed out" in diag["pricing_refresh_error"]


@pytest.mark.asyncio
async def test_failed_price_refresh_writes_one_scrubbed_log_line(monkeypatch, capsys):
    import pricing_data

    async def failing(*a, **k):
        monkeypatch.setattr(pricing_data, "last_fetch_error",
                            "URLError: offline access_token=abc123def456ghi789")
        return False

    await _pricing_diagnostics(3, failing)
    lines = [ln for ln in capsys.readouterr().err.splitlines() if "price list" in ln]
    assert len(lines) == 1 and "URLError" in lines[0]
    assert "abc123def456ghi789" not in lines[0]


@pytest.mark.asyncio
async def test_successful_price_refresh_logs_nothing(capsys):
    async def fine(*a, **k):
        return True

    await _pricing_diagnostics(2, fine)
    assert "price list" not in capsys.readouterr().err


@pytest.mark.asyncio
async def test_failed_price_refresh_without_a_reason_still_reports(monkeypatch):
    import pricing_data

    async def failing(*a, **k):
        monkeypatch.setattr(pricing_data, "last_fetch_error", None)
        return False

    assert (await _pricing_diagnostics(2, failing))["pricing_refresh_error"]


@pytest.mark.asyncio
async def test_successful_price_refresh_reports_nothing_wrong():
    ran = []

    async def fine(*a, **k):
        ran.append(True)
        return True

    diag = await _pricing_diagnostics(2, fine)
    assert ran
    assert "pricing_refresh_error" not in diag and "pricing_catalog_old" not in diag


@pytest.mark.asyncio
async def test_old_price_catalog_is_reported_with_its_age():
    async def failing(*a, **k):
        return False

    diag = await _pricing_diagnostics(30, failing)
    assert diag["pricing_catalog_old"] is True and diag["pricing_catalog_age_days"] == 30


@pytest.mark.asyncio
async def test_no_price_cache_reports_the_built_in_table():
    async def failing(*a, **k):
        return False

    diag = await _pricing_diagnostics(None, failing)
    assert diag["pricing_catalog"] == "built-in" and "pricing_catalog_age_days" not in diag


@pytest.mark.asyncio
async def test_no_network_claims_no_failed_refresh_but_reports_an_old_catalog():
    async def must_not_run(*a, **k):
        raise AssertionError("refresh ran under --no-network")

    diag = await _pricing_diagnostics(30, must_not_run, no_network=True)
    assert "pricing_refresh_error" not in diag
    assert diag["pricing_catalog_old"] is True


def test_fetch_failure_leaves_its_reason(monkeypatch):
    import urllib.request
    import pricing_data

    class _FailingOpener:
        def open(self, *a, **k):
            raise OSError("network is unreachable")

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **k: _FailingOpener())
    monkeypatch.setattr(pricing_data, "last_fetch_error", None)
    assert pricing_data._fetch_litellm_pricing(0.1) is None
    assert "network is unreachable" in pricing_data.last_fetch_error


def test_catalog_age_days_ignores_the_ttl_and_a_foreign_version():
    import time as _time
    import pricing_data
    pricing_data.invalidate_cache()
    assert pricing_data.catalog_age_days() is None
    cache = pricing_data.PRICING_CACHE_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    body = {"fetchedAt": _time.time() - 10 * 86400, "pricing": []}
    cache.write_text(json.dumps({**body, "version": pricing_data.PRICING_CACHE_VERSION}))
    assert 9.9 < pricing_data.catalog_age_days() < 10.1
    cache.write_text(json.dumps({**body, "version": -1}))
    assert pricing_data.catalog_age_days() is None


def test_future_catalog_stamp_is_not_a_fresh_catalog():
    import time as _time
    import pricing_data
    pricing_data.invalidate_cache()
    cache = pricing_data.PRICING_CACHE_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    entry = [["claude-test-model", {"input": 1.0, "output": 2.0}]]
    for ahead_days, usable in ((30, False), (0.5, True)):
        cache.write_text(json.dumps({"version": pricing_data.PRICING_CACHE_VERSION,
                                     "fetchedAt": _time.time() + ahead_days * 86400,
                                     "pricing": entry}))
        assert (pricing_data._load_cache() is not None) is usable
        assert (pricing_data.catalog_age_days() is not None) is usable


@pytest.mark.asyncio
async def test_raising_price_refresh_is_recorded_scrubbed_and_siblings_survive():
    async def boom(*a, **k):
        raise RuntimeError("boom access_token=abc123def456ghi789")

    diag = await _pricing_diagnostics(30, boom)
    assert diag["pricing_refresh_error"].startswith("RuntimeError")
    assert "abc123def456ghi789" not in diag["pricing_refresh_error"]
    assert "orchestrator_error" not in diag


@pytest.mark.parametrize("fetched_at", [
    "-Infinity", "Infinity", "NaN", "-1e308", '"yesterday"', "null", "true"])
@pytest.mark.asyncio
async def test_corrupt_price_cache_timestamp_degrades_to_built_in(fetched_at):
    import pricing_data
    pricing_data.invalidate_cache()
    cache = pricing_data.PRICING_CACHE_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        f'{{"version": {pricing_data.PRICING_CACHE_VERSION:d}, "fetchedAt": {fetched_at}, "pricing": [["m", {{"input": 1.0}}]]}}',
        encoding="utf-8",
    )
    assert pricing_data.catalog_age_days() is None

    async def failing(*a, **k):
        return False

    args = MagicMock()
    args.no_network = True
    args.timeout = 1.0

    async def ok(*a, **k):
        return {"status": "ok", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=ok), \
         patch("backend.run_codex_rpc", side_effect=ok), \
         patch("backend.run_openai_cookie_api", side_effect=ok), \
         patch("backend.run_claude_api", side_effect=ok), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        snap = await backend.build_snapshot(args)
    assert snap["diagnostics"]["pricing_catalog"] == "built-in"


def test_catalog_age_prefers_a_fetch_whose_disk_write_failed():
    import time as _time
    import pricing_data
    cache = pricing_data.PRICING_CACHE_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({
        "version": pricing_data.PRICING_CACHE_VERSION,
        "fetchedAt": _time.time() - 40 * 86400, "pricing": []}))
    with pricing_data._pricing_lock:
        pricing_data._install_catalog([("m", {"input": 1.0})], _time.time())
    assert pricing_data.catalog_age_days() < 0.01
    pricing_data.PRICING_CACHE_PATH.unlink()
    assert pricing_data.catalog_age_days() < 0.01
    pricing_data.invalidate_cache()


def _write_price_cache(fetched_at_json):
    import pricing_data
    pricing_data.invalidate_cache()
    cache = pricing_data.PRICING_CACHE_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        f'{{"version": {pricing_data.PRICING_CACHE_VERSION:d}, "fetchedAt": {fetched_at_json}, "pricing": [["m", {{"input": 1.0}}]]}}',
        encoding="utf-8",
    )


def test_old_cache_age_survives_the_cost_scan_loading_it():
    import pricing_data
    _write_price_cache("1000000000")
    pricing_data.get_pricing("m")
    assert pricing_data.catalog_age_days() > 9000
    pricing_data.invalidate_cache()


def test_touched_cache_file_does_not_hide_its_age():
    import os
    import time as _time
    import pricing_data
    _write_price_cache(repr(_time.time() - 40 * 86400))
    os.utime(pricing_data.PRICING_CACHE_PATH, None)
    pricing_data.get_pricing("m")
    assert 39.9 < pricing_data.catalog_age_days() < 40.1
    pricing_data.invalidate_cache()


@pytest.mark.parametrize("fetched_at", ["-Infinity", "Infinity", "NaN", '"yesterday"', "null"])
def test_unreadable_cache_timestamp_bills_from_the_built_in_table(fetched_at):
    import pricing_data
    _write_price_cache(fetched_at)
    assert pricing_data._load_cache() is None and pricing_data._load_cache_stale() is None
    assert pricing_data.get_pricing("m").get("input") != 1.0
    assert pricing_data.catalog_age_days() is None
    pricing_data.invalidate_cache()


@pytest.mark.asyncio
async def test_snapshot_reports_old_cache_after_the_cost_scan_loaded_it():
    import pricing_data
    _write_price_cache("1000000000")
    args = MagicMock()
    args.no_network = True
    args.timeout = 1.0

    async def ok(*a, **k):
        return {"status": "ok", "limits": []}

    def scan(deadline=None):
        pricing_data.get_pricing("m")
        return {}

    with patch("backend.load_config", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=ok), \
         patch("backend.run_codex_rpc", side_effect=ok), \
         patch("backend.run_openai_cookie_api", side_effect=ok), \
         patch("backend.run_claude_api", side_effect=ok), \
         patch("backend.compute_local_cost_summaries", side_effect=scan):
        snap = await backend.build_snapshot(args)
    diag = snap["diagnostics"]
    assert diag["pricing_catalog_old"] is True and diag["pricing_catalog_age_days"] > 9000
    pricing_data.invalidate_cache()


def test_cookie_sources_round_trip_and_ignores_invalid_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / "config.json")
    assert backend.public_config({})["cookieSources"] == {
        "claude": "auto",
        "gemini": "auto",
        "codex": "auto",
    }

    saved = backend.update_config_values({
        "cookieSources": {
            "claude": {"browser": "Chrome", "profile": "Profile 1"},
            "gemini": {"browser": "Zen", "profile": "abc.default"},
            "antigravity": {"browser": "Chrome", "profile": "Default"},  # invalid provider key
            "codex": {"browser": "", "profile": "Default"},              # empty browser ignored
        }
    })
    pub = backend.public_config(saved)
    assert pub["cookieSources"] == {
        "claude": {"browser": "Chrome", "profile": "Profile 1"},
        "gemini": {"browser": "Zen", "profile": "abc.default"},
        "codex": "auto",
    }

    # Partial update preserves other providers and can reset one back to "auto".
    saved2 = backend.update_config_values({
        "cookieSources": {
            "claude": "auto",
            "codex": {"browser": "Vivaldi", "profile": "Default"},
        }
    })
    pub2 = backend.public_config(saved2)
    assert pub2["cookieSources"] == {
        "claude": "auto",
        "gemini": {"browser": "Zen", "profile": "abc.default"},
        "codex": {"browser": "Vivaldi", "profile": "Default"},
    }


@pytest.mark.asyncio
async def test_build_snapshot_routes_google_one_via_gemini_pin_and_skips_unpinned():
    args = MagicMock()
    args.no_network = False
    args.background = True
    args.timeout = 1.0
    args.cost = False
    args.provider = None

    cfg = {
        "providers": ["claude", "gemini", "codex", "antigravity"],
        "cookieSources": {
            "claude": {"browser": "Chrome", "profile": "Profile 1"},
            "gemini": {"browser": "Zen", "profile": "zen.default"},
            "codex": {"browser": "Vivaldi", "profile": "Default"},
        },
    }

    seen_only_stores = []
    seen_pins = {}

    async def fake_collect(timeout, background=False, only_stores=None):
        seen_only_stores.append(only_stores)
        return [], {"kwallet": {"status": "ok"}, "stores": [], "availableStores": []}

    async def fake_claude(cookies, timeout, prev=None, pinned_store=None):
        seen_pins["claude"] = pinned_store
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": []}

    def fake_gemini(cookies, timeout, pinned_store=None):
        seen_pins["gemini"] = pinned_store
        return {"label": "Gemini", "status": "ok", "source": "gemini-web", "limits": []}

    def fake_google_one(cookies, timeout, pinned_store=None):
        seen_pins["google_one"] = pinned_store
        return {"status": "ok", "creditBalance": None}

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "not-running", "source": "json-rpc", "limits": []}

    async def fake_codex_cookie(cookies, timeout, pinned_store=None):
        seen_pins["codex"] = pinned_store
        return {"label": "Codex", "status": "ok", "source": "browser-api", "limits": []}

    with patch("backend.load_config", return_value=cfg), \
         patch("backend.load_snapshot", return_value=None), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.run_gemini_web", side_effect=fake_gemini), \
         patch("backend.run_google_one_credits", side_effect=fake_google_one), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.run_antigravity_local", return_value={"label": "Antigravity", "status": "ok", "limits": []}), \
         patch("backend.run_antigravity_remote", return_value={"label": "Antigravity", "status": "ok", "limits": []}), \
         patch("backend.run_grok_local", return_value={"label": "Grok", "status": "ok", "limits": []}), \
         patch("backend.run_grok_bot", return_value={"label": "Grok Bot", "status": "ok", "limits": []}), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap = await backend.build_snapshot(args)

    assert seen_only_stores == [{
        ("Chrome", "Profile 1"),
        ("Zen", "zen.default"),
        ("Vivaldi", "Default"),
    }]
    assert seen_pins == {
        "claude": ("Chrome", "Profile 1"),
        "gemini": ("Zen", "zen.default"),
        "google_one": ("Zen", "zen.default"),
        "codex": ("Vivaldi", "Default"),
    }
    assert snap["config"]["cookieSources"] == cfg["cookieSources"]


# ---------------------------------------------------------------------------
# Per-provider refresh (--provider) and hidden-provider skipping
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_build_snapshot_single_provider_skips_other_providers_and_cost_scan():
    """--provider claude only runs Claude, skips cost scans, merges untouched providers
    and Claude's cached costSummary, stamps fetchedAt on Claude, and keeps the cached
    snapshot timestamp so untouched tabs keep their original age."""
    cached_ts = "2026-03-15T10:00:00+00:00"
    cached_cost = {"title": "Cost (if pay-per-use)", "today": "Today: $1.20 · 1M tok"}
    cached_snapshot = {
        "ok": True,
        "timestamp": cached_ts,
        "diagnostics": {"unpriced_models": {"claude": ["claude-new-model"]}},
        "providers": {
            "codex": {"label": "Codex", "status": "ok", "source": "json-rpc", "limits": [{"label": "Session", "percent": 40}], "fetchedAt": cached_ts},
            "claude": {"label": "Claude", "status": "ok", "source": "browser-api", "limits": [{"label": "Session", "percent": 10}], "costSummary": cached_cost},
            "gemini": {"label": "Gemini", "status": "ok", "source": "gemini-web", "limits": []},
            "antigravity": {"label": "Antigravity", "status": "ok", "source": "local-antigravity", "limits": []},
            "grok": {"label": "Grok", "status": "ok", "source": "local-grok-logs", "limits": []},
        },
    }
    called: list[str] = []

    async def fake_threaded(func, *a, **k):
        called.append(func.__name__)
        return {"status": "ok", "limits": []}

    async def fake_codex(*a, **k):
        called.append("run_codex_rpc")
        return {"status": "ok", "limits": []}

    async def fake_claude(*a, **k):
        called.append("run_claude_api")
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": [{"label": "Session", "percent": 55}]}

    cost_worker_called = []
    cost_inproc_called = []

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider="claude")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.collect_browser_sessions", return_value=([], {"status": "ok"})), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.cost_worker.start_scan", side_effect=lambda: cost_worker_called.append(1)), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: cost_inproc_called.append(1) or {}):
        snap = await backend.build_snapshot(args)

    assert called == ["run_claude_api"]
    assert cost_worker_called == []
    assert cost_inproc_called == []
    assert snap["timestamp"] == cached_ts
    assert set(snap["providers"].keys()) == set(backend.PROVIDER_ORDER)
    # Refreshed provider has new limits, stamped fetchedAt, and preserved costSummary
    claude = snap["providers"]["claude"]
    assert claude["limits"][0]["percent"] == 55
    assert claude["limits"][0]["formattedUsedText"] == "55% used"
    assert isinstance(claude.get("fetchedAt"), str) and claude["fetchedAt"] != cached_ts
    assert claude["costSummary"] == cached_cost
    assert snap["diagnostics"]["unpriced_models"] == {"claude": ["claude-new-model"]}
    # Untouched provider preserved verbatim from cache
    assert snap["providers"]["codex"]["limits"][0]["percent"] == 40
    assert snap["providers"]["codex"]["fetchedAt"] == cached_ts


@pytest.mark.asyncio
async def test_build_snapshot_single_provider_grok_skips_browser_cookies():
    """Refreshing grok alone never reads browser cookies or runs the cost scan."""
    cookie_called = []
    called: list[str] = []

    async def fake_threaded(func, *a, **k):
        called.append(func.__name__)
        return {"label": "Grok", "status": "ok", "source": "local-grok-logs", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider="grok")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=lambda *a, **k: cookie_called.append(1) or ([], {})), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.cost_worker.start_scan", side_effect=AssertionError("cost scan must not run")), \
         patch("backend.compute_local_cost_summaries", side_effect=AssertionError("in-proc cost scan must not run")):
        snap = await backend.build_snapshot(args)

    assert cookie_called == []
    assert set(called) == {"_run_grok", "_run_grok_bot"}
    assert set(snap["providers"].keys()) == set(backend.PROVIDER_ORDER)
    assert "grokbot" not in snap["providers"]


@pytest.mark.asyncio
async def test_build_snapshot_single_provider_without_cache_emits_idle_defaults():
    """Single-provider refresh with no last_snapshot.json emits all PROVIDER_ORDER keys
    with idle defaults for untouched providers."""
    async def fake_claude(*a, **k):
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider="claude")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {"status": "ok"})), \
         patch("backend.run_claude_api", side_effect=fake_claude):
        snap = await backend.build_snapshot(args)

    assert snap["ok"] is True
    assert isinstance(snap["timestamp"], str) and snap["timestamp"]
    assert set(snap["providers"].keys()) == set(backend.PROVIDER_ORDER)
    assert snap["providers"]["claude"]["status"] == "ok"
    for untouched in ("codex", "gemini", "antigravity", "grok"):
        assert snap["providers"][untouched]["status"] == "idle"


@pytest.mark.asyncio
async def test_build_snapshot_full_refresh_skips_hidden_providers():
    """Full refresh skips providers hidden in config.providers and preserves their cached entries."""
    cached_snapshot = {
        "ok": True,
        "timestamp": "2026-03-15T10:00:00+00:00",
        "providers": {
            "gemini": {"label": "Gemini", "status": "ok", "source": "gemini-web", "limits": [{"label": "Daily", "percent": 22}]},
        },
    }
    called: list[str] = []

    async def fake_threaded(func, *a, **k):
        called.append(func.__name__)
        return {"status": "ok", "limits": []}

    async def fake_codex(*a, **k):
        called.append("run_codex_rpc")
        return {"label": "Codex", "status": "ok", "source": "json-rpc", "limits": []}

    async def fake_claude(*a, **k):
        called.append("run_claude_api")
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider=None)
    cfg = {"providers": ["claude", "codex"], "providerCatalog": list(backend.PROVIDER_ORDER)}
    with patch("backend.load_config", return_value=cfg), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.collect_browser_sessions", return_value=([], {"status": "ok"})), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        snap = await backend.build_snapshot(args)

    assert set(called) == {"run_codex_rpc", "run_claude_api"}
    assert snap["providers"]["gemini"]["limits"][0]["percent"] == 22
    assert snap["providers"]["antigravity"]["status"] == "idle"
    assert snap["providers"]["grok"]["status"] == "idle"


def test_main_single_provider_saves_only_when_target_is_live_or_cache_lacked_live_data(monkeypatch, capsys):
    """--once --provider <p> writes last_snapshot.json only when <p> returned a live status
    or the prior cache had no live data at all."""
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    prior_live = {
        "ok": True,
        "timestamp": "2026-03-15T10:00:00+00:00",
        "providers": {
            "codex": {"status": "ok", "limits": []},
            "claude": {"status": "ok", "limits": []},
        },
    }
    saved: list[dict] = []
    monkeypatch.setattr(backend, "save_snapshot", lambda s: saved.append(s))

    # Case 1: prior cache has live codex, targeted claude failed -> do NOT overwrite cache
    async def _failed_claude(args):
        return {
            "ok": True,
            "timestamp": prior_live["timestamp"],
            "providers": {
                "codex": {"status": "ok", "limits": []},
                "claude": {"status": "api-error", "limits": []},
            },
            "config": {},
        }

    monkeypatch.setattr(backend, "load_snapshot", lambda: prior_live)
    monkeypatch.setattr(backend, "build_snapshot", _failed_claude)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--provider", "claude"])
    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["providers"]["claude"]["status"] == "api-error"
    assert saved == []

    # Case 2: targeted claude returns ok -> save merged snapshot
    async def _live_claude(args):
        return {
            "ok": True,
            "timestamp": prior_live["timestamp"],
            "providers": {
                "codex": {"status": "ok", "limits": []},
                "claude": {"status": "ok", "limits": []},
            },
            "config": {},
        }

    monkeypatch.setattr(backend, "build_snapshot", _live_claude)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--provider", "claude"])
    assert backend.main() == 0
    capsys.readouterr()
    assert len(saved) == 1

    # Case 3: prior cache lacks live data -> save even if targeted provider is degraded
    saved.clear()
    monkeypatch.setattr(backend, "load_snapshot", lambda: {})
    monkeypatch.setattr(backend, "build_snapshot", _failed_claude)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--provider", "claude"])
    assert backend.main() == 0
    capsys.readouterr()
    assert len(saved) == 1


def test_main_single_provider_rejects_invalid_provider(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--provider", "not-a-provider"])
    with pytest.raises(SystemExit) as exc:
        backend.main()
    assert exc.value.code == 2


def test_main_single_provider_fatal_still_prints_cached_json(monkeypatch, capsys):
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)

    async def _boom(args):
        raise RuntimeError("single-provider boom")

    monkeypatch.setattr(backend, "build_snapshot", _boom)
    monkeypatch.setattr(backend, "load_snapshot",
                        lambda: {"ok": True, "providers": {"codex": {"status": "ok"}}})
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--provider", "claude"])
    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert "RuntimeError" in out["diagnostics"]["fatal"]
    assert out["providers"]["codex"]["status"] == "ok"


def test_structured_notification_payloads_preserve_fallbacks(tmp_path, monkeypatch):
    import time as _time
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [80, 100], "monthlyBudget": 100}

    # Seed ever_ok for claude so status alerts fire on outage.
    seed_ok = {"claude": {"label": "Claude", "status": "ok", "limits": []}}
    assert backend.compute_notifications(seed_ok, cfg) == []

    # 1. Status notification
    status_notif = backend._status_notification(
        "claude", "Claude", "unauthorized", {"message": "Session expired"}
    )
    assert status_notif["kind"] == "status"
    assert status_notif["status"] == "unauthorized"
    assert status_notif["message"] == "Session expired"
    assert status_notif["title"] == "Claude: sign-in needed"
    assert status_notif["body"] == "Session expired"

    # 2. Usage threshold (session + weekly) + budget + budget projected notifications
    day15 = _time.strptime("2026-06-15", "%Y-%m-%d")
    providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "limits": [
                {"label": "Session", "window": "session", "percent": 100.0},
                {"label": "Weekly", "window": "weekly", "percent": 85.0},
            ],
            "costSummary": {
                "monthlyTokenUsage": [{"inMonth": True, "cost": 85.0}],
            },
        },
    }
    notifs = backend.compute_notifications(providers, cfg, now=day15)
    by_kind = {n["kind"]: n for n in notifs}
    assert set(by_kind) == {"usage-threshold", "budget-threshold", "budget-projected"}

    usage_by_label = {n["label"]: n for n in notifs if n["kind"] == "usage-threshold"}
    assert usage_by_label["Session"]["threshold"] == 100
    assert usage_by_label["Session"]["urgency"] == "critical"
    assert "limit reached" in usage_by_label["Session"]["title"]
    assert usage_by_label["Weekly"]["threshold"] == 80
    assert usage_by_label["Weekly"]["urgency"] == "normal"
    assert "80% used" in usage_by_label["Weekly"]["title"]

    budget = by_kind["budget-threshold"]
    assert budget["mtd"] == 85.0 and budget["budget"] == 100.0 and budget["threshold"] == 80
    assert "$85.00 of $100" in budget["body"]

    projected = by_kind["budget-projected"]
    assert projected["budget"] == 100.0 and projected["projected"] >= 100.0
    assert projected["elapsedPct"] == 50.0
    assert "on pace" in projected["title"]


# --- Two-branch concurrent orchestration -------------------------------------------

@pytest.mark.asyncio
async def test_non_cookie_providers_start_before_cookies_resolve():
    """All six non-cookie tasks must start without waiting for collect_browser_sessions;
    cookie-dependent tasks start only after cookies resolve."""
    args = MagicMock()
    args.no_network = False
    args.background = False
    args.timeout = 1.0

    cookies_released = asyncio.Event()
    started_before_cookies: set[str] = set()
    cookie_tasks_after_release: set[str] = set()
    expected_non_cookie = {
        "run_antigravity_local",
        "run_codex_rpc",
        "_run_grok",
        "run_antigravity_remote",
        "_run_grok_bot",
        "run_copilot_api",
        "run_cursor_api",
        "refresh_pricing",
    }

    def _record_non_cookie(name: str) -> None:
        if not cookies_released.is_set():
            started_before_cookies.add(name)
            if started_before_cookies == expected_non_cookie:
                cookies_released.set()

    async def gated_cookies(timeout, background=False):
        await asyncio.wait_for(cookies_released.wait(), timeout=2.0)
        return [], {"kwallet": {"status": "ok"}}

    async def fake_threaded(func, *a, **k):
        name = func.__name__
        if name in expected_non_cookie:
            _record_non_cookie(name)
            return {"label": name, "status": "ok", "limits": []}
        assert cookies_released.is_set(), f"{name} started before cookies resolved"
        cookie_tasks_after_release.add(name)
        if name == "run_google_one_credits":
            return {"label": "Google One", "status": "ok", "creditBalance": {"remaining": 100}}
        return {"label": name, "status": "ok", "limits": []}

    async def fake_codex(timeout):
        _record_non_cookie("run_codex_rpc")
        return {"label": "Codex", "status": "ok", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        assert cookies_released.is_set(), "run_claude_api started before cookies resolved"
        cookie_tasks_after_release.add("run_claude_api")
        return {"label": "Claude", "status": "ok", "limits": []}

    async def fake_pricing(timeout):
        _record_non_cookie("refresh_pricing")
        return True

    with patch("backend.load_config", return_value={"providers": list(backend.PROVIDER_ORDER), "providerCatalog": list(backend.PROVIDER_ORDER)}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=gated_cookies), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.cache_is_current", return_value=False), \
         patch("pricing_data.refresh_pricing", side_effect=fake_pricing):
        snap = await backend.build_snapshot(args)

    assert snap["ok"] is True
    assert started_before_cookies == expected_non_cookie
    assert cookie_tasks_after_release == {"run_gemini_web", "run_claude_api", "run_google_one_credits"}


@pytest.mark.asyncio
async def test_cookie_timeout_isolates_non_cookie_providers():
    """A stalled cookie collection must not delay non-cookie providers; cookie providers
    still run with an empty cookie list and relabel missing-cookies to timeout."""
    import time as _time

    args = MagicMock()
    args.no_network = False
    args.background = True
    args.timeout = 0.25

    t0 = _time.monotonic()
    non_cookie_done_at: dict[str, float] = {}
    received_cookies: dict[str, list] = {}

    async def stalled_cookies(timeout, background=False):
        await asyncio.sleep(30)

    async def fake_threaded(func, *a, **k):
        name = func.__name__
        if name == "run_gemini_web":
            received_cookies["gemini"] = list(a[0])
            return {"label": "Gemini", "status": "missing-cookies", "limits": []}
        if name == "run_google_one_credits":
            received_cookies["google_one"] = list(a[0])
            return {"label": "Google One", "status": "error", "creditBalance": None}
        non_cookie_done_at[name] = _time.monotonic() - t0
        return {"label": name, "status": "ok", "limits": [{"label": "Session", "percent": 10}]}

    async def fake_codex(timeout):
        non_cookie_done_at["run_codex_rpc"] = _time.monotonic() - t0
        return {"label": "Codex", "status": "ok", "limits": [{"label": "5h", "percent": 5}]}

    async def fake_claude(cookies, timeout, prev=None):
        received_cookies["claude"] = list(cookies)
        return {"label": "Claude", "status": "missing-cookies", "limits": []}

    async def noop_pricing(*a, **k):
        return True

    with patch("backend.load_config", return_value={"providers": list(backend.PROVIDER_ORDER), "providerCatalog": list(backend.PROVIDER_ORDER)}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=stalled_cookies), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", side_effect=noop_pricing):
        snap = await backend.build_snapshot(args)

    assert snap["diagnostics"]["browser"]["status"] == "timeout"
    assert set(non_cookie_done_at) == {
        "run_antigravity_local",
        "run_antigravity_remote",
        "_run_grok",
        "_run_grok_bot",
        "run_copilot_api",
        "run_cursor_api",
        "run_openrouter_api",
        "run_codex_rpc",
    }
    for name, elapsed in non_cookie_done_at.items():
        assert elapsed < args.timeout, f"{name} waited {elapsed:.3f}s (expected < {args.timeout}s)"
    assert snap["providers"]["antigravity"]["status"] == "ok"
    assert snap["providers"]["codex"]["status"] == "ok"
    assert snap["providers"]["grok"]["status"] == "ok"
    assert snap["providers"]["copilot"]["status"] == "ok"
    assert snap["providers"]["cursor"]["status"] == "ok"
    assert received_cookies == {"gemini": [], "claude": [], "google_one": []}
    assert snap["providers"]["gemini"]["status"] == "timeout"
    assert snap["providers"]["claude"]["status"] == "timeout"


@pytest.mark.asyncio
async def test_cookie_providers_retain_full_timeout_budget_after_slow_cookies():
    """After a slow-but-successful cookie extraction, cookie-dependent providers still get
    their own full args.timeout budget in the cookie branch TaskGroup."""
    args = MagicMock()
    args.no_network = False
    args.background = False
    args.timeout = 0.35

    async def slow_but_ok_cookies(timeout, background=False):
        await asyncio.sleep(0.25)
        return [], {"kwallet": {"status": "ok"}}

    async def fake_threaded(func, *a, **k):
        name = func.__name__
        if name == "run_gemini_web":
            await asyncio.sleep(0.25)
            return {"label": "Gemini", "status": "ok", "limits": [{"label": "Pro", "percent": 20}]}
        if name == "run_google_one_credits":
            await asyncio.sleep(0.25)
            return {"label": "Google One", "status": "ok", "creditBalance": {"remaining": 420, "source": "google-one"}}
        return {"label": name, "status": "ok", "limits": []}

    async def fake_codex(timeout):
        return {"label": "Codex", "status": "ok", "limits": []}

    async def fake_claude(cookies, timeout, prev=None):
        await asyncio.sleep(0.25)
        return {"label": "Claude", "status": "ok", "limits": [{"label": "Session", "percent": 15}]}

    async def noop_pricing(*a, **k):
        return True

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=slow_but_ok_cookies), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", side_effect=noop_pricing):
        snap = await backend.build_snapshot(args)

    assert snap["providers"]["gemini"]["status"] == "ok"
    assert snap["providers"]["claude"]["status"] == "ok"
    assert snap["providers"]["antigravity"]["creditBalance"]["remaining"] == 420


@pytest.mark.asyncio
async def test_no_network_overlaps_local_providers_with_cookie_extraction():
    """In --no-network mode, local providers start before cookies resolve, and Gemini/Claude
    still report accurate offline cookie counts afterward."""
    from cookies import BrowserCookie

    args = MagicMock()
    args.no_network = True
    args.background = False
    args.timeout = 1.0

    cookies_released = asyncio.Event()
    started_before_cookies: set[str] = set()
    expected_local = {"run_antigravity_local", "run_codex_rpc", "_run_grok"}

    def _mark_local(name: str) -> None:
        if not cookies_released.is_set():
            started_before_cookies.add(name)
            if started_before_cookies == expected_local:
                cookies_released.set()

    sample_cookies = [
        BrowserCookie(
            browser="chromium",
            profile="Default",
            host=".gemini.google.com",
            name="SID",
            value="tok",
            path="/",
            secure=True,
            expires_unix=None,
            last_used_unix=100.0,
        ),
    ]

    async def gated_cookies(timeout, background=False):
        await asyncio.wait_for(cookies_released.wait(), timeout=2.0)
        return sample_cookies, {"kwallet": {"status": "ok"}}

    async def fake_threaded(func, *a, **k):
        _mark_local(func.__name__)
        return {"label": func.__name__, "status": "ok", "limits": []}

    async def fake_codex(timeout):
        _mark_local("run_codex_rpc")
        return {"label": "Codex", "status": "ok", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=gated_cookies), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.run_codex_rpc", side_effect=fake_codex), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        snap = await backend.build_snapshot(args)

    assert started_before_cookies == expected_local
    assert snap["providers"]["gemini"]["status"] == "cookies-ready"
    assert "1 matching cookies decrypted" in snap["providers"]["gemini"]["message"]
    assert snap["providers"]["claude"]["status"] == "missing-cookies"
    assert snap["providers"]["grok"]["grokBotReading"]["status"] == "idle"


@pytest.mark.asyncio
async def test_branch_base_exception_propagates_while_exception_leaves_record():
    """BaseException leaves raised inside a branch TaskGroup must re-raise rather than
    being swallowed into orchestrator_error."""
    class _StopSignal(BaseException):
        pass

    args = MagicMock()
    args.no_network = False
    args.background = False
    args.timeout = 1.0

    async def boom_threaded(func, *a, **k):
        if func.__name__ == "run_gemini_web":
            raise _StopSignal("stop")
        return {"label": func.__name__, "status": "ok", "limits": []}

    async def ok_codex(timeout):
        return {"label": "Codex", "status": "ok", "limits": []}

    async def ok_claude(cookies, timeout, prev=None):
        return {"label": "Claude", "status": "ok", "limits": []}

    async def noop_pricing(*a, **k):
        return True

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=boom_threaded), \
         patch("backend.run_codex_rpc", side_effect=ok_codex), \
         patch("backend.run_claude_api", side_effect=ok_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", side_effect=noop_pricing):
        with pytest.raises((_StopSignal, BaseExceptionGroup)) as exc_info:
            await backend.build_snapshot(args)

    if isinstance(exc_info.value, BaseExceptionGroup):
        _, rest = exc_info.value.split(_StopSignal)
        assert rest is None

# --- Ageing from the entry's own fetchedAt, and the save gate over fetched providers ---

def test_carry_forward_ages_from_entry_fetched_at():
    now = dt.datetime.now(dt.UTC)
    week_old = (now - dt.timedelta(days=7)).isoformat()
    cached = {
        "timestamp": now.isoformat(),
        "providers": {
            "claude": {"status": "ok", "limits": [{"label": "Session", "percent": 10}],
                       "fetchedAt": week_old},
            "antigravity": {"status": "ok", "limits": [{"label": "Pro", "percent": 5}],
                            "fetchedAt": week_old},
        },
    }
    failing = {"status": "api-error", "limits": []}
    assert backend.carry_forward_provider_last_good(dict(failing), cached, "claude") == failing
    partial = backend.carry_forward_partial_antigravity_lanes({"status": "partial", "limits": []}, cached)
    assert partial["limits"] == [] and "stale" not in partial

    # A recent fetchedAt under an old snapshot timestamp (a --provider save) still carries.
    recent = (now - dt.timedelta(minutes=2)).isoformat()
    cached["timestamp"] = week_old
    cached["providers"]["claude"]["fetchedAt"] = recent
    out = backend.carry_forward_provider_last_good(dict(failing), cached, "claude")
    assert out["status"] == "ok" and out["stale"] is True and out["staleAsOf"] == recent


def test_save_gate_ignores_providers_not_fetched_this_run(monkeypatch, capsys):
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    prior = {"ok": True, "timestamp": "2026-03-15T10:00:00+00:00",
             "providers": {"claude": {"status": "ok", "limits": []}}}
    saved: list[dict] = []
    monkeypatch.setattr(backend, "save_snapshot", lambda s: saved.append(s))
    monkeypatch.setattr(backend, "load_snapshot", lambda: prior)

    async def _degraded(args):
        return {"ok": True, "timestamp": "2026-03-16T10:00:00+00:00",
                "providers": {"claude": {"status": "timeout", "limits": []},
                              "gemini": {"status": "ok", "limits": []}},
                "diagnostics": {"refreshedProviders": ["claude"]}, "config": {}}

    monkeypatch.setattr(backend, "build_snapshot", _degraded)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    capsys.readouterr()
    assert saved == []
    assert backend._snapshot_has_live_data(
        {"providers": {"gemini": {"status": "ok"}}}, ["claude"]) is False


@pytest.mark.asyncio
async def test_build_snapshot_full_refresh_reports_refreshed_providers_and_stamps_fetched_at():
    async def fake_claude(*a, **k):
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider=None)
    cfg = {"providers": ["claude"], "providerCatalog": list(backend.PROVIDER_ORDER)}
    with patch("backend.load_config", return_value=cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {"status": "ok"})), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        snap = await backend.build_snapshot(args)
    assert snap["diagnostics"]["refreshedProviders"] == ["claude"]
    assert isinstance(snap["providers"]["claude"].get("fetchedAt"), str)


@pytest.mark.asyncio
async def test_single_provider_refresh_copies_google_tier_onto_gemini():
    async def fake_threaded(func, *a, **k):
        if func.__name__ == "_run_antigravity":
            return {"label": "Antigravity", "status": "ok", "source": "local-antigravity",
                    "limits": [], "tier": "Google AI Ultra"}
        return {"label": "Gemini", "status": "ok", "source": "gemini-web", "limits": []}

    cached = {"ok": True, "timestamp": "2026-03-15T10:00:00+00:00", "providers": {
        "gemini": {"label": "Gemini", "status": "ok", "source": "gemini-web", "limits": []},
        "antigravity": {"label": "Antigravity", "status": "ok", "source": "local-antigravity",
                        "limits": [], "tier": "Google AI Ultra"}}}
    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider="gemini")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached), \
         patch("backend.collect_browser_sessions", return_value=([], {"status": "ok"})), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.cost_worker.start_scan", side_effect=AssertionError("no cost scan")), \
         patch("backend.compute_local_cost_summaries", side_effect=AssertionError("no cost scan")):
        snap = await backend.build_snapshot(args)
    assert snap["providers"]["gemini"]["tier"] == "Google AI Ultra"


def test_browser_profile_config_persists_and_validates(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(backend, "CONFIG_PATH", cfg_path)

    assert backend.public_config({})["browserProfile"] == ""

    saved = backend.update_config_values({"browserProfile": "Chrome:Profile 1"})
    assert saved["browserProfile"] == "Chrome:Profile 1"
    assert backend.public_config(backend.load_config())["browserProfile"] == "Chrome:Profile 1"

    # Malformed values (no colon, non-string, newline) are ignored without clobbering.
    backend.update_config_values({"browserProfile": "Chrome"})
    assert backend.load_config()["browserProfile"] == "Chrome:Profile 1"
    backend.update_config_values({"browserProfile": "Chrome:Bad\nProfile"})
    assert backend.load_config()["browserProfile"] == "Chrome:Profile 1"
    backend.update_config_values({"browserProfile": 123})
    assert backend.load_config()["browserProfile"] == "Chrome:Profile 1"

    # Empty string resets to Auto.
    saved_auto = backend.update_config_values({"browserProfile": ""})
    assert saved_auto["browserProfile"] == ""
    assert backend.public_config(backend.load_config())["browserProfile"] == ""


@pytest.mark.asyncio
async def test_build_snapshot_forwards_pinned_browser_profile_to_cookies_and_providers():
    seen: dict[str, object] = {}

    async def fake_collect(timeout, background=False, preferred_profile=None):
        seen["collect"] = preferred_profile
        return [], {"status": "ok", "availableProfiles": [{"id": "Chrome:Work", "browser": "Chrome", "profile": "Work"}]}

    async def fake_claude(cookies, timeout, prev=None, preferred_profile=None):
        seen["claude"] = preferred_profile
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": []}

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "missing-cli", "source": "json-rpc", "limits": []}

    async def fake_codex_cookie(cookies, timeout, preferred_profile=None):
        seen["codex"] = preferred_profile
        return {"label": "Codex", "status": "missing-cookies", "source": "browser-api", "limits": []}

    async def fake_threaded(func, *a, **k):
        name = func.__name__
        if name in ("run_gemini_web", "run_google_one_credits"):
            seen[name] = a[2] if len(a) >= 3 else None
        return {"label": name, "status": "ok", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider=None)
    cfg = {
        "providers": ["codex", "claude", "gemini", "antigravity"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "browserProfile": "Chrome:Work",
    }
    with patch("backend.load_config", return_value=cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_codex_cookie), \
         patch("backend.run_threaded_provider", side_effect=fake_threaded), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        snap = await backend.build_snapshot(args)

    assert snap["config"]["browserProfile"] == "Chrome:Work"
    assert seen == {
        "collect": "Chrome:Work",
        "claude": "Chrome:Work",
        "codex": "Chrome:Work",
        "run_gemini_web": "Chrome:Work",
        "run_google_one_credits": "Chrome:Work",
    }


def test_pinned_cookie_stores_unions_global_default_and_per_provider_pins():
    cfg = {
        "providers": ["claude", "gemini"],
        "browserProfile": "Chrome:Work",
        "cookieSources": {
            "claude": {"browser": "Firefox", "profile": "Personal"},
            "gemini": "auto",
        },
    }
    assert backend._pinned_cookie_stores_for_snapshot(cfg, {"claude", "gemini"}) == {
        ("Chrome", "Work"),
        ("Firefox", "Personal"),
    }

    # Global Auto + one pinned + one Auto still scans all stores (None).
    cfg_auto = {**cfg, "browserProfile": ""}
    assert backend._pinned_cookie_stores_for_snapshot(cfg_auto, {"claude", "gemini"}) is None

    # All targeted providers on manual skips browser scan even when global browserProfile is set.
    cfg_manual = {
        "providers": ["claude"],
        "browserProfile": "Chrome:Work",
        "cookieSources": {"claude": "manual"},
    }
    assert backend._pinned_cookie_stores_for_snapshot(cfg_manual, {"claude"}) == set()


@pytest.mark.asyncio
async def test_build_snapshot_collects_unioned_stores_for_mixed_global_and_provider_pins():
    import time
    from cookies import BrowserCookie, select_session_cookies

    seen_only_stores: list[object] = []
    received: dict[str, list[str]] = {}
    now_ts = time.time()

    work_gemini = BrowserCookie(
        browser="Chrome", profile="Work", host=".google.com", name="SID",
        path="/", value="chrome-work-sid", secure=True,
        expires_unix=now_ts + 3600, last_used_unix=now_ts - 10,
    )
    ff_claude = BrowserCookie(
        browser="Firefox", profile="Personal", host=".claude.ai", name="sessionKey",
        path="/", value="ff-personal-key", secure=True,
        expires_unix=now_ts + 3600, last_used_unix=now_ts - 20,
    )

    async def fake_collect(timeout, background=False, only_stores=None, preferred_profile=None):
        seen_only_stores.append((only_stores, preferred_profile))
        all_cookies = [work_gemini, ff_claude]
        if only_stores is not None:
            filtered = [c for c in all_cookies if (c.browser, c.profile) in only_stores]
        else:
            filtered = all_cookies
        return filtered, {"status": "ok", "stores": [], "availableStores": []}

    async def fake_claude(cookies, timeout, prev=None, pinned_store=None, preferred_profile=None):
        picked = select_session_cookies(
            cookies, ("claude.ai",), pinned_store=pinned_store, preferred_profile=preferred_profile
        )
        received["claude"] = [c.value for c in picked]
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": []}

    def fake_gemini(cookies, timeout, preferred_or_pin=None):
        kw = {"pinned_store": preferred_or_pin} if isinstance(preferred_or_pin, tuple) else {"preferred_profile": preferred_or_pin}
        picked = select_session_cookies(cookies, ("google.com",), **kw)
        received["gemini"] = [c.value for c in picked]
        return {"label": "Gemini", "status": "ok", "source": "gemini-web", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider=None, cost=False)
    cfg = {
        "providers": ["claude", "gemini"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "browserProfile": "Chrome:Work",
        "cookieSources": {
            "claude": {"browser": "Firefox", "profile": "Personal"},
            "gemini": "auto",
        },
    }
    with patch("backend.load_config", return_value=cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.run_gemini_web", side_effect=fake_gemini), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        snap = await backend.build_snapshot(args)

    assert seen_only_stores == [({("Chrome", "Work"), ("Firefox", "Personal")}, None)]
    assert received == {
        "claude": ["ff-personal-key"],
        "gemini": ["chrome-work-sid"],
    }
    assert snap["providers"]["claude"]["status"] == "ok"
    assert snap["providers"]["gemini"]["status"] == "ok"


# --- Slim periodic IPC (--omit-charts, --chart-history, _dump_json) ---------------

def _sample_snapshot_with_charts():
    return {
        "ok": True,
        "timestamp": "2026-04-16T12:00:00Z",
        "config": backend.public_config({}),
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "source": "browser",
                "limits": [{"label": "Session", "percent": 25}],
                "costSummary": {
                    "title": "Cost (if pay-per-use)",
                    "costToday": 3.5,
                    "cost7d": 15.0,
                    "cost30d": 42.0,
                    "costMonthToDate": 28.75,
                    "weeklyTokenUsage": [{"date": "2026-04-16", "day": "Thu", "tokens": 1000, "cost": 3.5, "models": []}],
                    "monthlyTokenUsage": [
                        {"date": "2026-03-31", "inMonth": False, "tokens": 2000, "cost": 13.25, "models": []},
                        {"date": "2026-04-16", "inMonth": True, "tokens": 5000, "cost": 28.75, "models": []},
                    ],
                    "hourlyTokenUsage": [{"hour": 12, "label": "12:00", "tokens": 1000, "cost": 3.5, "models": []}],
                },
            },
            "gemini": {
                "label": "Gemini",
                "status": "ok",
                "source": "gemini-web",
                "limits": [],
            },
        },
        "diagnostics": {},
    }


def test_once_omit_charts_strips_stdout_but_saves_full_snapshot_to_disk(tmp_path, monkeypatch, capsys):
    snap_path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify.json")

    async def fake_build(args):
        return _sample_snapshot_with_charts()

    monkeypatch.setattr(backend, "build_snapshot", fake_build)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--background", "--omit-charts"])

    rc = backend.main()
    assert rc == 0

    stdout_doc = json.loads(capsys.readouterr().out)
    stdout_cost = stdout_doc["providers"]["claude"]["costSummary"]
    assert stdout_cost["costMonthToDate"] == 28.75
    for key in ("weeklyTokenUsage", "monthlyTokenUsage", "hourlyTokenUsage"):
        assert key not in stdout_cost

    # Disk snapshot must still hold the complete chart arrays.
    disk_doc = json.loads(snap_path.read_text(encoding="utf-8"))
    disk_cost = disk_doc["providers"]["claude"]["costSummary"]
    assert disk_cost["costMonthToDate"] == 28.75
    assert len(disk_cost["weeklyTokenUsage"]) == 1
    assert len(disk_cost["monthlyTokenUsage"]) == 2
    assert len(disk_cost["hourlyTokenUsage"]) == 1


def test_last_snapshot_omit_charts_vs_default_full(tmp_path, monkeypatch, capsys):
    snap_path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)
    backend.save_snapshot(_sample_snapshot_with_charts())

    # Default --last-snapshot preserves full chart arrays for CLI backward compatibility.
    monkeypatch.setattr(sys, "argv", ["backend.py", "--last-snapshot"])
    assert backend.main() == 0
    full_doc = json.loads(capsys.readouterr().out)
    full_cost = full_doc["providers"]["claude"]["costSummary"]
    assert len(full_cost["weeklyTokenUsage"]) == 1
    assert len(full_cost["monthlyTokenUsage"]) == 2
    assert len(full_cost["hourlyTokenUsage"]) == 1

    # --last-snapshot --omit-charts strips chart arrays while keeping costMonthToDate.
    monkeypatch.setattr(sys, "argv", ["backend.py", "--last-snapshot", "--omit-charts"])
    assert backend.main() == 0
    slim_doc = json.loads(capsys.readouterr().out)
    slim_cost = slim_doc["providers"]["claude"]["costSummary"]
    assert slim_cost["costMonthToDate"] == 28.75
    for key in ("weeklyTokenUsage", "monthlyTokenUsage", "hourlyTokenUsage"):
        assert key not in slim_cost


def test_screen_locked_omit_charts_strips_chart_arrays(tmp_path, monkeypatch, capsys):
    snap_path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)
    backend.save_snapshot(_sample_snapshot_with_charts())
    monkeypatch.setattr(backend, "_screen_locked", lambda: True)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--background", "--omit-charts"])

    assert backend.main() == 0
    out_doc = json.loads(capsys.readouterr().out)
    assert out_doc["diagnostics"]["refresh_skipped"] == "screen-locked"
    cost = out_doc["providers"]["claude"]["costSummary"]
    assert cost["costMonthToDate"] == 28.75
    for key in ("weeklyTokenUsage", "monthlyTokenUsage", "hourlyTokenUsage"):
        assert key not in cost


def test_chart_history_reads_exact_arrays_from_snapshot_path(tmp_path, monkeypatch, capsys):
    snap_path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)
    snap = _sample_snapshot_with_charts()
    backend.save_snapshot(snap)

    monkeypatch.setattr(sys, "argv", ["backend.py", "--chart-history"])
    assert backend.main() == 0
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] is True
    assert res["snapshotState"] == "ok"
    assert res["timestamp"] == snap["timestamp"]
    assert set(res["charts"].keys()) == {"claude"}
    expected_cost = snap["providers"]["claude"]["costSummary"]
    assert res["charts"]["claude"]["weeklyTokenUsage"] == expected_cost["weeklyTokenUsage"]
    assert res["charts"]["claude"]["monthlyTokenUsage"] == expected_cost["monthlyTokenUsage"]
    assert res["charts"]["claude"]["hourlyTokenUsage"] == expected_cost["hourlyTokenUsage"]

    # Missing snapshot still returns valid empty JSON with snapshotState="missing".
    snap_path.unlink()
    assert backend.main() == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty == {"ok": True, "timestamp": "", "charts": {}, "snapshotState": "missing"}


def test_load_snapshot_with_status_and_corrupt_chart_history(tmp_path, monkeypatch, capsys):
    snap_path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)

    # Missing snapshot file on cold start.
    assert backend.load_snapshot_with_status() == ({}, "missing")

    # Valid snapshot dict.
    snap = _sample_snapshot_with_charts()
    backend.save_snapshot(snap)
    loaded, state = backend.load_snapshot_with_status()
    assert state == "ok"
    assert loaded["timestamp"] == snap["timestamp"]

    # Corrupt (invalid JSON) snapshot file.
    snap_path.write_text("{truncated json", encoding="utf-8")
    assert backend.load_snapshot_with_status() == ({}, "corrupt")

    for argv in (["backend.py", "--chart-history"], ["backend.py", "--chart-history", "--pretty"]):
        monkeypatch.setattr(sys, "argv", argv)
        assert backend.main() == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is False
        assert out["snapshotState"] == "corrupt"
        assert out["charts"] == {}
        assert out["timestamp"] == ""
        assert isinstance(out["error"], str) and len(out["error"]) > 0
        assert str(tmp_path) not in out["error"]
        assert "Traceback" not in out["error"]

    # Non-dict JSON is also treated as corrupt.
    snap_path.write_text("[]", encoding="utf-8")
    assert backend.load_snapshot_with_status() == ({}, "corrupt")
    monkeypatch.setattr(sys, "argv", ["backend.py", "--chart-history"])
    assert backend.main() == 0
    out_list = json.loads(capsys.readouterr().out)
    assert out_list["ok"] is False
    assert out_list["snapshotState"] == "corrupt"


def test_dump_json_fast_path_and_non_finite_fallback(monkeypatch):
    # Finite payload should succeed without invoking _finite.
    def fail_if_called(_obj):
        raise AssertionError("_finite should not be called for finite trees")

    monkeypatch.setattr(backend, "_finite", fail_if_called)
    out = backend._dump_json({"a": 1.25, "b": [2, 3.5]}, False)
    assert json.loads(out) == {"a": 1.25, "b": [2, 3.5]}

    # Non-finite payload falls back to _finite and converts NaN/Infinity to null.
    monkeypatch.undo()
    non_finite = {"nan": float("nan"), "inf": float("inf"), "ninf": float("-inf"), "ok": 4.2}
    parsed = json.loads(backend._dump_json(non_finite, False))
    assert parsed == {"nan": None, "inf": None, "ninf": None, "ok": 4.2}


# --- Lazy browser cookie collection for Codex RPC fallback ---

@pytest.mark.asyncio
async def test_build_snapshot_single_provider_codex_healthy_skips_browser_cookies():
    """Healthy --provider codex refresh never invokes collect_browser_sessions or run_openai_cookie_api."""
    cookie_calls = 0
    openai_calls = 0

    async def fake_collect(*a, **k):
        nonlocal cookie_calls
        cookie_calls += 1
        return [], {"status": "ok"}

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "ok", "source": "json-rpc", "limits": [{"label": "5h", "percent": 12}]}

    async def fake_openai(cookies, timeout):
        nonlocal openai_calls
        openai_calls += 1
        return {"label": "Codex", "status": "ok", "source": "browser-api", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider="codex")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_openai), \
         patch("backend.cost_worker.start_scan", side_effect=AssertionError("cost scan must not run")), \
         patch("backend.compute_local_cost_summaries", side_effect=AssertionError("in-proc cost scan must not run")):
        snap = await backend.build_snapshot(args)

    assert cookie_calls == 0
    assert openai_calls == 0
    assert snap["providers"]["codex"]["status"] == "ok"
    assert snap["providers"]["codex"]["source"] == "json-rpc"
    assert snap["providers"]["codex"]["limits"][0]["percent"] == 12
    assert "browser" not in snap["diagnostics"]
    assert "cookies" not in snap["diagnostics"]["timings"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc_status", ["missing-cli", "api-error"])
async def test_build_snapshot_single_provider_codex_rpc_failure_collects_cookies_lazily(rpc_status):
    """Failing --provider codex RPC collects cookies lazily once and adopts the OpenAI cookie fallback."""
    cookie_calls = 0
    openai_calls = 0
    received_cookies: list = []
    sentinel_cookie = object()
    browser_stats = {"status": "ok", "kwallet": {"status": "ok"}}

    async def fake_collect(timeout, background=False):
        nonlocal cookie_calls
        cookie_calls += 1
        return [sentinel_cookie], browser_stats

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": rpc_status, "source": "json-rpc", "limits": []}

    async def fake_openai(cookies, timeout):
        nonlocal openai_calls
        openai_calls += 1
        received_cookies.extend(cookies)
        return {"label": "Codex", "status": "ok", "source": "browser-api", "limits": [{"label": "5h", "percent": 34}]}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider="codex")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_openai):
        snap = await backend.build_snapshot(args)

    assert cookie_calls == 1
    assert openai_calls == 1
    assert received_cookies == [sentinel_cookie]
    assert snap["diagnostics"]["browser"] == browser_stats
    assert "cookies" in snap["diagnostics"]["timings"]
    assert snap["providers"]["codex"]["status"] == "ok"
    assert snap["providers"]["codex"]["source"] == "browser-api"
    assert snap["providers"]["codex"]["limits"][0]["percent"] == 34


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected_status", [
    ("wallet-locked", "wallet-locked"),
    ("timeout", "timeout"),
])
async def test_build_snapshot_single_provider_codex_lazy_cookie_relabels_diagnostics(mode, expected_status):
    """Lazy cookie collection for Codex preserves downstream wallet-locked and timeout relabeling."""
    cookie_calls = 0
    openai_calls = 0

    async def fake_collect(timeout, background=False):
        nonlocal cookie_calls
        cookie_calls += 1
        if mode == "timeout":
            raise TimeoutError
        return [], {"kwallet": {"status": "wallet-locked"}}

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "missing-cli", "source": "json-rpc", "limits": []}

    async def fake_openai(cookies, timeout):
        nonlocal openai_calls
        openai_calls += 1
        return {"label": "Codex", "status": "missing-cookies", "source": "browser-api", "limits": []}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider="codex")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_openai):
        snap = await backend.build_snapshot(args)

    assert cookie_calls == 1
    assert openai_calls == 1
    assert snap["providers"]["codex"]["status"] == expected_status
    assert "browser" in snap["diagnostics"]
    if mode == "timeout":
        assert snap["diagnostics"]["browser"]["status"] == "timeout"
    else:
        assert snap["diagnostics"]["browser"]["kwallet"]["status"] == "wallet-locked"


@pytest.mark.asyncio
async def test_build_snapshot_codex_no_network_never_collects_cookies_lazily():
    """In --no-network mode, a failing Codex RPC never triggers lazy cookie collection."""
    cookie_calls = 0

    async def fake_collect(*a, **k):
        nonlocal cookie_calls
        cookie_calls += 1
        return [], {"status": "ok"}

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "missing-cli", "source": "json-rpc", "limits": []}

    args = argparse.Namespace(no_network=True, timeout=2.0, background=True, provider="codex")
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=AssertionError("must not run in --no-network")):
        snap = await backend.build_snapshot(args)

    assert cookie_calls == 0
    assert snap["providers"]["codex"]["status"] == "missing-cli"
    assert "browser" not in snap["diagnostics"]


@pytest.mark.asyncio
async def test_build_snapshot_multi_provider_claude_and_codex_reuses_cookies_on_fallback():
    """Multi-provider refresh targeting claude + codex collects cookies once and reuses them for Codex fallback."""
    cookie_calls = 0
    openai_received: list = []
    claude_received: list = []
    sentinel_cookie = object()

    async def fake_collect(timeout, background=False):
        nonlocal cookie_calls
        cookie_calls += 1
        return [sentinel_cookie], {"status": "ok", "kwallet": {"status": "ok"}}

    async def fake_claude(cookies, timeout, prev=None):
        claude_received.extend(cookies)
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": []}

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "not-running", "source": "json-rpc", "limits": []}

    async def fake_openai(cookies, timeout):
        openai_received.extend(cookies)
        return {"label": "Codex", "status": "ok", "source": "browser-api", "limits": [{"label": "5h", "percent": 19}]}

    args = argparse.Namespace(no_network=False, timeout=2.0, background=True, provider=None)
    cfg = {"providers": ["claude", "codex"], "providerCatalog": list(backend.PROVIDER_ORDER)}
    with patch("backend.load_config", return_value=cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fake_collect), \
         patch("backend.run_claude_api", side_effect=fake_claude), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_openai_cookie_api", side_effect=fake_openai), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}):
        snap = await backend.build_snapshot(args)

    assert cookie_calls == 1
    assert claude_received == [sentinel_cookie]
    assert openai_received == [sentinel_cookie]
    assert snap["providers"]["claude"]["status"] == "ok"
    assert snap["providers"]["codex"]["status"] == "ok"
    assert snap["providers"]["codex"]["source"] == "browser-api"
    assert snap["providers"]["codex"]["limits"][0]["percent"] == 19


@pytest.mark.asyncio
async def test_build_snapshot_single_provider_codex_worst_case_respects_bound():
    """Worst-case --provider codex (stalled RPC, stalled lazy cookies, stalled OpenAI API)
    still finishes within refresh_worst_case_seconds(args.timeout)."""
    import time as _time

    args = argparse.Namespace(no_network=False, timeout=0.3, background=True, provider="codex")

    async def slow_codex_rpc(timeout):
        await asyncio.sleep(30)

    async def slow_cookies(timeout, background=False):
        await asyncio.sleep(30)

    async def slow_openai(cookies, timeout):
        await asyncio.sleep(30)

    started = _time.monotonic()
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_codex_rpc", side_effect=slow_codex_rpc), \
         patch("backend.collect_browser_sessions", side_effect=slow_cookies), \
         patch("backend.run_openai_cookie_api", side_effect=slow_openai):
        snap = await backend.build_snapshot(args)
    elapsed = _time.monotonic() - started

    assert snap["ok"] is True
    assert snap["diagnostics"]["browser"]["status"] == "timeout"
    assert elapsed <= backend.refresh_worst_case_seconds(args.timeout) + 0.5, elapsed


def test_offline_pricing_config_default_and_persistence(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(backend, "CONFIG_PATH", cfg_path)

    assert backend.public_config({})["offlinePricing"] is False

    saved = backend.update_config_values({"offlinePricing": True})
    assert saved["offlinePricing"] is True
    assert backend.public_config(backend.load_config())["offlinePricing"] is True

    # Non-boolean truthy value must not enable offlinePricing
    saved = backend.update_config_values({"offlinePricing": "yes"})
    assert saved["offlinePricing"] is False
    assert backend.public_config(backend.load_config())["offlinePricing"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("via_flag", [True, False])
async def test_build_snapshot_offline_pricing_skips_refresh_without_disabling_providers(via_flag):
    import pricing_data

    refresh_calls = 0
    codex_calls = 0

    async def fake_refresh_pricing(timeout=10.0):
        nonlocal refresh_calls
        refresh_calls += 1
        return True

    async def ok_provider(*a, **k):
        return {"status": "ok", "limits": []}

    async def fake_codex(*a, **k):
        nonlocal codex_calls
        codex_calls += 1
        return {"status": "ok", "limits": []}

    args = argparse.Namespace(no_network=False, offline=via_flag, timeout=1.0, background=True, provider=None)
    cfg = {"offlinePricing": not via_flag, "providers": ["codex"]}

    with patch("backend.load_config", return_value=cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_threaded_provider", side_effect=ok_provider), \
         patch("backend.run_codex_rpc", side_effect=fake_codex), \
         patch("backend.compute_local_cost_summaries", return_value={}), \
         patch.object(pricing_data, "cache_is_current", return_value=False), \
         patch.object(pricing_data, "refresh_pricing", side_effect=fake_refresh_pricing):
        snap = await backend.build_snapshot(args)

    assert refresh_calls == 0
    assert codex_calls == 1
    assert snap["diagnostics"].get("pricing_offline") is True
    assert "pricing_refresh_error" not in snap["diagnostics"]


def test_cli_cost_offline_flag_parses_and_skips_refresh(monkeypatch, capsys):
    import pricing_data

    refresh_calls = 0

    async def fake_refresh_pricing(timeout=10.0):
        nonlocal refresh_calls
        refresh_calls += 1
        return True

    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost", "--offline"])
    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.compute_local_cost_summaries", return_value={}), \
         patch.object(pricing_data, "cache_is_current", return_value=False), \
         patch.object(pricing_data, "refresh_pricing", side_effect=fake_refresh_pricing):
        rc = backend.main()

    assert rc == 0
    assert refresh_calls == 0
    out = json.loads(capsys.readouterr().out)
    assert "providers" in out and "totals" in out


def test_set_provider_status_and_status_notification_placeholder_guard():
    from accounting import default_provider, set_provider_status

    p = default_provider("Grok", "local")
    assert p["messageKey"] == "no-usage-data"
    set_provider_status(p, "unauthorized", "Renew sign-in", "grok-cli-expired", signInHint="terminal")
    assert p["status"] == "unauthorized"
    assert p["message"] == "Renew sign-in"
    assert p["messageKey"] == "grok-cli-expired"
    assert p["signInHint"] == "terminal"

    set_provider_status(p, "ok", "Grok usage")
    assert p["status"] == "ok"
    assert "messageKey" not in p

    # _status_notification never forwards stale no-usage-data or mismatched missing-cookies keys.
    n_stale = backend._status_notification(
        "grok", "Grok", "api-error", {"status": "api-error", "message": "Boom", "messageKey": "no-usage-data"},
    )
    assert "messageKey" not in n_stale

    n_mismatch = backend._status_notification(
        "claude", "Claude", "wallet-locked", {"status": "wallet-locked", "message": "Locked", "messageKey": "missing-cookies"},
    )
    assert "messageKey" not in n_mismatch

    n_valid_missing = backend._status_notification(
        "claude", "Claude", "missing-cookies", {"status": "missing-cookies", "message": "Missing", "messageKey": "missing-cookies"},
    )
    assert n_valid_missing["messageKey"] == "missing-cookies"

    n_grok_expired = backend._status_notification(
        "grok", "Grok", "unauthorized", {"status": "unauthorized", "message": "Expired", "messageKey": "grok-cli-expired"},
    )
    assert n_grok_expired["messageKey"] == "grok-cli-expired"


@pytest.mark.asyncio
async def test_cookie_relabeling_blocks_replace_missing_cookies_message_key():
    # 1. wallet-locked & wallet-state-unknown
    res_locked = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", wallet_status="wallet-locked")
    assert res_locked["providers"]["claude"]["status"] == "wallet-locked"
    assert res_locked["providers"]["claude"]["messageKey"] == "wallet-locked"
    assert res_locked["providers"]["gemini"]["messageKey"] == "wallet-locked"

    res_unknown = await _build_snapshot_walletlocked("missing-cookies", "missing-cookies", wallet_status="wallet-state-unknown")
    assert res_unknown["providers"]["claude"]["status"] == "wallet-state-unknown"
    assert res_unknown["providers"]["claude"]["messageKey"] == "wallet-state-unknown"

    # 2. missing-dependency
    res_dep = await _build_snapshot_walletlocked(
        "missing-cookies", "missing-cookies", browser_stats=_pygobject_missing_browser(".claude.ai", missing=True),
    )
    assert res_dep["providers"]["claude"]["status"] == "missing-dependency"
    assert res_dep["providers"]["claude"]["messageKey"] == "missing-dependency"
    assert res_dep["providers"]["gemini"]["status"] == "missing-cookies"

    # 3. cookie-decrypt-failed
    res_dec = await _build_snapshot_walletlocked(
        "missing-cookies", "missing-cookies", browser_stats=_pygobject_missing_browser(".claude.ai", missing=False),
    )
    assert res_dec["providers"]["claude"]["status"] == "cookie-decrypt-failed"
    assert res_dec["providers"]["claude"]["messageKey"] == "cookie-decrypt-failed"

    # 4. browser cookie collection timeout & error
    res_to = await _build_snapshot_walletlocked(
        "missing-cookies", "missing-cookies", browser_stats={"status": "timeout"},
    )
    assert res_to["providers"]["claude"]["status"] == "timeout"
    assert res_to["providers"]["claude"]["messageKey"] == "cookie-collection-timeout"

    res_err = await _build_snapshot_walletlocked(
        "missing-cookies", "missing-cookies", browser_stats={"status": "error"},
    )
    assert res_err["providers"]["claude"]["status"] == "timeout"
    assert res_err["providers"]["claude"]["messageKey"] == "cookie-collection-error"


@pytest.mark.asyncio
async def test_offline_and_task_failure_paths_never_retain_stale_placeholder_keys():
    import time as _time

    # Offline --no-network updates: cookies-ready clears missing-cookies, idle sets network-skipped.
    args_off = argparse.Namespace(no_network=True, timeout=1.0, background=False, provider=None)
    now_ts = int(_time.time())
    gemini_cookie = backend.BrowserCookie(
        browser="Chrome", profile="Default", host=".google.com", name="SID",
        path="/", value="tok", secure=True, expires_unix=now_ts + 3600,
        last_used_unix=now_ts - 10,
    )
    with patch("backend.load_config", return_value={"providerSources": {"claude": "oauth"}, "providers": list(backend.PROVIDER_ORDER), "providerCatalog": list(backend.PROVIDER_ORDER)}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([gemini_cookie], {"stores": []})), \
         patch("backend.run_antigravity_local", return_value={"label": "Antigravity", "status": "not-running", "source": "local", "message": "not running", "limits": []}), \
         patch("backend.run_codex_rpc", return_value={"label": "Codex", "status": "not-running", "source": "cli", "message": "not running", "limits": []}), \
         patch("backend.run_grok_local", return_value={"label": "Grok", "status": "idle", "source": "local-grok-build", "message": "Network skipped (--no-network)", "messageKey": "network-skipped", "limits": []}), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap_off = await backend.build_snapshot(args_off)

    assert snap_off["providers"]["gemini"]["status"] == "cookies-ready"
    assert "messageKey" not in snap_off["providers"]["gemini"]
    assert snap_off["providers"]["claude"]["status"] == "idle"
    assert snap_off["providers"]["claude"]["messageKey"] == "network-skipped"
    assert snap_off["providers"]["copilot"]["messageKey"] == "network-skipped"
    assert snap_off["providers"]["cursor"]["messageKey"] == "network-skipped"

    # Task exception in get_task_result() must clear inherited no-usage-data.
    args_err = argparse.Namespace(no_network=False, timeout=0.5, background=True, provider="codex")

    async def boom_codex(timeout):
        raise RuntimeError("boom")

    with patch("backend.load_config", return_value={"codexSource": "cli"}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_codex_rpc", side_effect=boom_codex):
        snap_err = await backend.build_snapshot(args_err)

    assert snap_err["providers"]["codex"]["status"] == "api-error"
    assert snap_err["providers"]["codex"].get("messageKey") != "no-usage-data"

