"""Tests for native GitHub Copilot and Cursor providers, parsers, and orchestrator wiring."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

import backend  # noqa: E402
import parsers  # noqa: E402
from providers import copilot, cursor, grok_bot  # noqa: E402


def _write_cursor_db(db_path: Path, token: str | bytes | None) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value BLOB)")
        if token is not None:
            con.execute(
                "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
                ("cursorAuth/accessToken", token),
            )
        con.commit()
    finally:
        con.close()


# --- Shared helper parity with grok_bot -------------------------------------

def test_grok_bot_shares_timestamp_and_spend_limit_helpers_with_parsers():
    assert grok_bot._timestamp_iso is parsers.connect_timestamp_iso
    assert grok_bot.map_grok_bot_on_demand is parsers.parse_cursor_spend_limit_usage


# --- Copilot token discovery & parsing --------------------------------------

def test_copilot_token_discovery_across_candidate_paths(tmp_path):
    apps = tmp_path / "apps.json"
    hosts = tmp_path / "hosts.json"
    cfg = tmp_path / "config.json"

    assert copilot.discover_copilot_tokens((apps, hosts, cfg)) == []

    cfg.write_text(json.dumps({"token": "gho_from_config"}), encoding="utf-8")
    assert copilot.discover_copilot_tokens((apps, hosts, cfg)) == ["gho_from_config"]

    hosts.write_text(json.dumps({"github.com": {"oauth_token": "ghu_from_hosts"}}), encoding="utf-8")
    assert copilot.discover_copilot_tokens((apps, hosts, cfg)) == ["ghu_from_hosts", "gho_from_config"]

    apps.write_text(json.dumps({"github.com:Iv1.abc": {"oauth_token": "gho_from_apps"}}), encoding="utf-8")
    assert copilot.discover_copilot_tokens((apps, hosts, cfg)) == [
        "gho_from_apps",
        "ghu_from_hosts",
        "gho_from_config",
    ]


def test_parse_copilot_usage_quota_snapshots():
    reset_iso = (dt.datetime.now(dt.UTC) + dt.timedelta(days=12, hours=4)).isoformat()
    payload = {
        "copilot_plan": "individual",
        "quota_reset_date_utc": reset_iso,
        "quota_snapshots": {
            "premium_interactions": {"entitlement": 300, "remaining": 174, "percent_remaining": 58.0, "unlimited": False},
            "chat": {"entitlement": 500, "remaining": 410, "percent_remaining": 82.0, "unlimited": False},
            "completions": {"entitlement": 2000, "remaining": 1820, "percent_remaining": 91.0, "unlimited": False},
        },
    }
    parsed = parsers.parse_copilot_usage(payload)
    assert parsed["tier"] == "Pro"
    assert [r["label"] for r in parsed["limits"]] == ["Premium requests", "Chat", "Completions"]
    assert [round(r["percent"], 1) for r in parsed["limits"]] == [42.0, 18.0, 9.0]
    assert all(r["resetAt"] for r in parsed["limits"])
    assert all("pacePercent" in r for r in parsed["limits"])


def test_parse_copilot_usage_free_tier_monthly_quotas():
    reset_date = (dt.datetime.now(dt.UTC) + dt.timedelta(days=10)).date().isoformat()
    payload = {
        "copilot_plan": "free",
        "limited_user_reset_date": reset_date,
        "monthly_quotas": {"chat": 50, "completions": 2000},
        "limited_user_quotas": {"chat": 20, "completions": 1500},
    }
    parsed = parsers.parse_copilot_usage(payload)
    assert parsed["tier"] == "Free"
    assert [r["label"] for r in parsed["limits"]] == ["Chat", "Completions"]
    assert [round(r["percent"], 1) for r in parsed["limits"]] == [60.0, 25.0]


def test_run_copilot_api_missing_credentials_returns_not_running():
    res = copilot.run_copilot_api(5.0)
    assert res["status"] == "not-running"
    assert res["accentColor"] == "#a78bfa"
    assert res["limits"] == []


def test_run_copilot_api_success_and_auth_header(monkeypatch):
    apps = copilot.COPILOT_CREDENTIAL_PATHS[0]
    apps.parent.mkdir(parents=True, exist_ok=True)
    secret = "gho_super_secret_token_999"
    apps.write_text(json.dumps({"github.com": {"oauth_token": secret}}), encoding="utf-8")

    captured = {}

    def fake_http_json(url, jar, timeout, method="GET", body=None, headers=None):
        captured["url"] = url
        captured["headers"] = headers
        return 200, {
            "copilot_plan": "pro_plus",
            "quota_reset_date": "2030-01-01",
            "quota_snapshots": {
                "premium_interactions": {"percent_remaining": 70.0, "unlimited": False},
            },
        }

    monkeypatch.setattr(copilot, "http_json", fake_http_json)
    res = copilot.run_copilot_api(5.0)
    assert captured["url"] == copilot.COPILOT_USER_URL
    assert captured["headers"]["Authorization"] == f"token {secret}"
    assert res["status"] == "ok"
    assert res["tier"] == "Pro+"
    assert res["limits"][0]["label"] == "Premium requests"
    assert res["limits"][0]["percent"] == pytest.approx(30.0)


@pytest.mark.parametrize("code,expected_status", [(401, "unauthorized"), (403, "unauthorized"), (429, "api-error"), (500, "api-error")])
def test_run_copilot_api_error_statuses_never_leak_secrets(monkeypatch, code, expected_status):
    apps = copilot.COPILOT_CREDENTIAL_PATHS[0]
    apps.parent.mkdir(parents=True, exist_ok=True)
    secret = "gho_do_not_leak_me"
    apps.write_text(json.dumps({"oauth_token": secret}), encoding="utf-8")
    monkeypatch.setattr(
        copilot, "http_json",
        lambda *a, **kw: (code, {"message": f"raw error body with {secret}"}),
    )
    res = copilot.run_copilot_api(5.0)
    assert res["status"] == expected_status
    assert secret not in res["message"]
    assert "raw error body" not in res["message"]


# --- Cursor SQLite discovery & parsing --------------------------------------

def test_cursor_token_discovery_reads_copy_without_modifying_original(tmp_path):
    db = tmp_path / "state.vscdb"
    assert cursor.discover_cursor_token(db) is None

    _write_cursor_db(db, "eyJ.cursor.jwt")
    before = db.read_bytes()
    assert cursor.discover_cursor_token(db) == "eyJ.cursor.jwt"
    assert db.read_bytes() == before

    # Missing row -> None
    db_empty = tmp_path / "empty.vscdb"
    _write_cursor_db(db_empty, None)
    assert cursor.discover_cursor_token(db_empty) is None


def test_cursor_token_discovery_direct_wal_read_with_open_writer(tmp_path, monkeypatch):
    db = tmp_path / "state.vscdb"
    writer = sqlite3.connect(str(db))
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value BLOB)")
        writer.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            ("cursorAuth/accessToken", b"eyJ.wal.token"),
        )
        writer.commit()
        # Hold an active writer transaction to verify concurrent direct read-only lookup
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            ("other/key", b"pending"),
        )

        def fail_if_copied(*args, **kwargs):
            raise AssertionError("direct WAL read should not copy state.vscdb")

        monkeypatch.setattr(cursor.shutil, "copyfile", fail_if_copied)
        monkeypatch.setattr(cursor.tempfile, "TemporaryDirectory", fail_if_copied)
        assert cursor.discover_cursor_token(db) == "eyJ.wal.token"
    finally:
        writer.rollback()
        writer.close()


@pytest.mark.parametrize(
    "error_code",
    [
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_BUSY | (1 << 8),  # extended SQLITE_BUSY_RECOVERY
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_READONLY,
    ],
)
def test_cursor_token_discovery_lock_error_falls_back_to_streaming_copy(tmp_path, monkeypatch, error_code):
    db = tmp_path / "state.vscdb"
    _write_cursor_db(db, "eyJ.fallback.jwt")
    # Create dummy sidecar to verify sidecars are also streamed via shutil.copyfile
    wal = Path(f"{db}-wal")
    wal.write_bytes(b"")

    real_query = cursor._query_cursor_token_row
    real_copyfile = cursor.shutil.copyfile
    copied: list[tuple[Path, Path]] = []
    calls = 0

    def flaky_query(path: Path):
        nonlocal calls
        calls += 1
        if calls == 1:
            err = sqlite3.OperationalError("database is locked")
            err.sqlite_errorcode = error_code  # type: ignore[attr-defined]
            raise err
        return real_query(path)

    def tracking_copyfile(src, dst, *args, **kwargs):
        copied.append((Path(src), Path(dst)))
        return real_copyfile(src, dst, *args, **kwargs)

    monkeypatch.setattr(cursor, "_query_cursor_token_row", flaky_query)
    monkeypatch.setattr(cursor.shutil, "copyfile", tracking_copyfile)

    assert cursor.discover_cursor_token(db) == "eyJ.fallback.jwt"
    assert calls == 2
    assert [src.name for src, _ in copied] == ["state.vscdb", "state.vscdb-wal"]


def test_cursor_token_discovery_readonly_wal_dir_falls_back_to_streaming_copy(tmp_path, monkeypatch):
    ro_dir = tmp_path / "ro_storage"
    ro_dir.mkdir()
    db = ro_dir / "state.vscdb"
    con = sqlite3.connect(str(db))
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value BLOB)")
        con.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            ("cursorAuth/accessToken", "eyJ.readonly.dir.jwt"),
        )
        con.commit()
    finally:
        con.close()

    real_copyfile = cursor.shutil.copyfile
    copied: list[Path] = []

    def tracking_copyfile(src, dst, *args, **kwargs):
        copied.append(Path(src))
        return real_copyfile(src, dst, *args, **kwargs)

    monkeypatch.setattr(cursor.shutil, "copyfile", tracking_copyfile)
    ro_dir.chmod(0o555)
    try:
        assert cursor.discover_cursor_token(db) == "eyJ.readonly.dir.jwt"
    finally:
        ro_dir.chmod(0o755)
    assert copied and copied[0] == db


def test_cursor_token_discovery_no_such_table_and_corrupt_db_do_not_copy(tmp_path, monkeypatch):
    db_missing_table = tmp_path / "no_table.vscdb"
    con = sqlite3.connect(str(db_missing_table))
    try:
        con.execute("CREATE TABLE OtherTable (id INTEGER)")
        con.commit()
    finally:
        con.close()

    db_corrupt = tmp_path / "corrupt.vscdb"
    db_corrupt.write_bytes(b"not a valid sqlite database")

    def fail_if_copied(*args, **kwargs):
        raise AssertionError("non-lock SQLite error should not trigger copy fallback")

    monkeypatch.setattr(cursor.shutil, "copyfile", fail_if_copied)
    monkeypatch.setattr(cursor.tempfile, "TemporaryDirectory", fail_if_copied)

    assert cursor.discover_cursor_token(db_missing_table) is None
    assert cursor.discover_cursor_token(db_corrupt) is None


def test_parse_cursor_period_usage_maps_plan_and_on_demand():
    now_ms = int(dt.datetime.now(dt.UTC).timestamp() * 1000)
    start_ms = now_ms - 10 * 86400 * 1000
    end_ms = now_ms + 20 * 86400 * 1000
    payload = {
        "billingCycleStart": str(start_ms),
        "billingCycleEnd": str(end_ms),
        "membershipType": "pro",
        "planUsage": {
            "totalPercentUsed": 42.5,
            "includedSpend": 850,
            "limit": 2000,
        },
        "spendLimitUsage": {
            "individualUsed": 1250,
            "individualLimit": 5000,
        },
    }
    parsed = parsers.parse_cursor_period_usage(payload)
    assert parsed["tier"] == "Pro"
    assert [r["label"] for r in parsed["limits"]] == ["Plan", "On-demand"]
    plan_row, od_row = parsed["limits"]
    assert plan_row["percent"] == pytest.approx(42.5)
    assert plan_row["detailText"] == "$8.50 / $20 included"
    assert plan_row["resetAt"]
    assert od_row["unit"] == "usd"
    assert od_row["used"] == pytest.approx(12.5)
    assert od_row["limit"] == pytest.approx(50.0)
    assert od_row["percent"] == pytest.approx(25.0)


def test_parse_cursor_period_usage_skips_unlimited_on_demand_sentinel():
    payload = {
        "planUsage": {"includedSpend": 400, "limit": 2000},
        "spendLimitUsage": {"individualUsed": 100, "individualLimit": 2_147_483_647},
    }
    parsed = parsers.parse_cursor_period_usage(payload)
    assert [r["label"] for r in parsed["limits"]] == ["Plan"]
    assert parsed["limits"][0]["percent"] == pytest.approx(20.0)


def test_run_cursor_api_missing_db_returns_not_running():
    res = cursor.run_cursor_api(5.0)
    assert res["status"] == "not-running"
    assert res["accentColor"] == "#38bdf8"
    assert res["limits"] == []


def test_run_cursor_api_success_and_error_redaction(monkeypatch):
    secret = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig_secret"
    _write_cursor_db(cursor.CURSOR_STATE_DB, secret)

    captured = {}

    def fake_http_json(url, jar, timeout, method="GET", body=None, headers=None):
        captured["url"] = url
        captured["method"] = method
        captured["body"] = body
        captured["headers"] = headers
        return 200, {
            "membershipType": "ultra",
            "planUsage": {"totalPercentUsed": 15.0, "includedSpend": 300, "limit": 2000},
            "spendLimitUsage": {"individualUsed": 500, "individualLimit": 5000},
        }

    monkeypatch.setattr(cursor, "http_json", fake_http_json)
    res = cursor.run_cursor_api(5.0)
    assert captured["url"] == cursor.CURSOR_PERIOD_URL
    assert captured["method"] == "POST"
    assert captured["body"] == b"{}"
    assert captured["headers"]["Authorization"] == f"Bearer {secret}"
    assert res["status"] == "ok"
    assert res["tier"] == "Ultra"
    assert [r["label"] for r in res["limits"]] == ["Plan", "On-demand"]

    # 401 never leaks token or body
    monkeypatch.setattr(cursor, "http_json", lambda *a, **kw: (401, {"message": f"bad {secret}"}))
    err = cursor.run_cursor_api(5.0)
    assert err["status"] == "unauthorized"
    assert secret not in err["message"]


# --- Backend orchestrator integration ---------------------------------------

def _args(no_network: bool = False) -> argparse.Namespace:
    return argparse.Namespace(timeout=3.0, no_network=no_network, background=True)


@pytest.mark.asyncio
async def test_build_snapshot_no_network_sets_copilot_and_cursor_idle(monkeypatch):
    called = []
    monkeypatch.setattr(backend, "run_copilot_api", lambda t: called.append("copilot") or {})
    monkeypatch.setattr(backend, "run_cursor_api", lambda t: called.append("cursor") or {})
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda d=None: {})

    async def fake_cookies(*a, **kw):
        return [], {"status": "ok", "stores": []}

    monkeypatch.setattr(backend, "collect_browser_sessions", fake_cookies)
    monkeypatch.setattr(backend, "run_antigravity_local", lambda t: backend.default_provider("Antigravity", "local"))
    monkeypatch.setattr(backend, "run_grok_local", lambda t, network=False: backend.default_provider("Grok", "local"))

    async def fake_codex(t):
        return backend.default_provider("Codex", "json-rpc")

    monkeypatch.setattr(backend, "run_codex_rpc", fake_codex)

    snap = await backend.build_snapshot(_args(no_network=True))
    assert called == []
    assert snap["providers"]["copilot"]["status"] == "idle"
    assert snap["providers"]["cursor"]["status"] == "idle"
    assert snap["providers"]["copilot"]["accentColor"] == "#a78bfa"
    assert snap["providers"]["cursor"]["accentColor"] == "#38bdf8"


@pytest.mark.asyncio
async def test_build_snapshot_live_copilot_and_cursor_and_carry_forward(monkeypatch):
    monkeypatch.setattr(backend, "load_config", lambda: {
        "providers": list(backend.PROVIDER_ORDER), "providerCatalog": list(backend.PROVIDER_ORDER)})
    # Prepare mocked local credentials for both
    apps = copilot.COPILOT_CREDENTIAL_PATHS[0]
    apps.parent.mkdir(parents=True, exist_ok=True)
    apps.write_text(json.dumps({"oauth_token": "gho_test_token"}), encoding="utf-8")
    _write_cursor_db(cursor.CURSOR_STATE_DB, "eyJ.test.jwt")

    monkeypatch.setattr(
        copilot, "http_json",
        lambda *a, **kw: (200, {
            "copilot_plan": "individual",
            "quota_reset_date": "2030-01-01",
            "quota_snapshots": {
                "premium_interactions": {"percent_remaining": 60.0, "unlimited": False},
            },
        }),
    )
    monkeypatch.setattr(
        cursor, "http_json",
        lambda *a, **kw: (200, {
            "membershipType": "pro",
            "planUsage": {"totalPercentUsed": 25.0, "includedSpend": 500, "limit": 2000},
            "spendLimitUsage": {"individualUsed": 1000, "individualLimit": 5000},
        }),
    )
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda d=None: {})

    async def fake_cookies(*a, **kw):
        return [], {"status": "ok", "stores": []}

    async def fake_async_idle(*a, **kw):
        return backend.default_provider("Stub", "stub")

    monkeypatch.setattr(backend, "collect_browser_sessions", fake_cookies)
    monkeypatch.setattr(backend, "run_antigravity_local", lambda t: backend.default_provider("Antigravity", "local"))
    monkeypatch.setattr(backend, "run_antigravity_remote", lambda t: backend.default_provider("Antigravity", "remote"))
    monkeypatch.setattr(backend, "run_gemini_web", lambda c, t: backend.default_provider("Gemini", "gemini-web"))
    monkeypatch.setattr(backend, "run_claude_api", fake_async_idle)
    monkeypatch.setattr(backend, "run_codex_rpc", fake_async_idle)
    monkeypatch.setattr(backend, "run_openai_cookie_api", fake_async_idle)
    monkeypatch.setattr(backend, "run_grok_local", lambda t, network=False: backend.default_provider("Grok", "local"))
    monkeypatch.setattr(backend, "run_grok_bot", lambda t, background=True: backend.default_provider("Grok Bot", "grok-bot"))
    monkeypatch.setattr(backend, "run_google_one_credits", lambda c, t: {"status": "error", "creditBalance": None})

    with patch("pricing_data.cache_is_current", return_value=True):
        snap = await backend.build_snapshot(_args(no_network=False))

    cp = snap["providers"]["copilot"]
    cu = snap["providers"]["cursor"]
    assert cp["status"] == "ok" and cp["tier"] == "Pro" and cp["accentColor"] == "#a78bfa"
    assert cp["limits"][0]["label"] == "Premium requests" and cp["limits"][0]["isExtraUsage"] is False
    assert cu["status"] == "ok" and cu["tier"] == "Pro" and cu["accentColor"] == "#38bdf8"
    assert cu["limits"][0]["label"] == "Plan" and cu["limits"][0]["isExtraUsage"] is False
    assert cu["limits"][1]["label"] == "On-demand" and cu["limits"][1]["isExtraUsage"] is True

    # Save snapshot and verify transient outage carries forward both providers as stale ok
    backend.save_snapshot(snap)
    monkeypatch.setattr(copilot, "http_json", lambda *a, **kw: (503, {"error": "down"}))
    monkeypatch.setattr(cursor, "http_json", lambda *a, **kw: (401, {"error": "blip"}))
    with patch("pricing_data.cache_is_current", return_value=True):
        snap2 = await backend.build_snapshot(_args(no_network=False))

    assert snap2["providers"]["copilot"]["status"] == "ok"
    assert snap2["providers"]["copilot"]["stale"] is True
    assert snap2["providers"]["cursor"]["status"] == "ok"
    assert snap2["providers"]["cursor"]["stale"] is True


def test_missing_copilot_and_cursor_emit_zero_notifications():
    snap = {
        "providers": {
            "copilot": copilot.run_copilot_api(3.0),
            "cursor": cursor.run_cursor_api(3.0),
        }
    }
    assert snap["providers"]["copilot"]["status"] == "not-running"
    assert snap["providers"]["cursor"]["status"] == "not-running"
    notifs = backend.compute_notifications(snap, {"notificationsEnabled": True})
    assert notifs == []


_FIVE = ["codex", "claude", "gemini", "antigravity", "grok"]


@pytest.mark.parametrize("config", [
    {},
    {"providers": ["codex", "claude"]},
    {"providers": ["codex", "claude"], "providerCatalog": _FIVE},
])
def test_new_setup_leaves_copilot_and_cursor_off(config):
    enabled = backend.public_config(config)["providers"]
    assert not backend.OPT_IN_PROVIDERS & set(enabled)
    assert {"openrouter", "opencode"} <= set(enabled)


@pytest.mark.asyncio
async def test_new_setup_never_reads_copilot_or_cursor_credentials(monkeypatch):
    called = []

    async def fake_threaded(func, *a, **k):
        called.append(func.__name__)
        return backend.default_provider("Stub", "stub")

    async def fake_async(*a, **k):
        return backend.default_provider("Stub", "stub")

    async def fake_cookies(*a, **k):
        return [], {"status": "ok", "stores": []}

    monkeypatch.setattr(backend, "run_threaded_provider", fake_threaded)
    monkeypatch.setattr(backend, "collect_browser_sessions", fake_cookies)
    monkeypatch.setattr(backend, "run_claude_api", fake_async)
    monkeypatch.setattr(backend, "run_codex_rpc", fake_async)
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda d=None: {})
    with patch("pricing_data.cache_is_current", return_value=True):
        await backend.build_snapshot(_args(no_network=False))
    assert "run_openrouter_api" in called
    assert "run_copilot_api" not in called and "run_cursor_api" not in called


@pytest.mark.parametrize("config", [
    {},
    {"providers": ["codex", "claude"]},
    {"providers": ["codex", "claude"], "providerCatalog": _FIVE},
])
def test_copilot_or_cursor_already_in_use_stays_on(config):
    """A provider that has worked here was on before it became opt-in, also while its
    sign-in is currently broken."""
    backend._save_notify_state(set(), {"claude", "copilot"})
    enabled = backend.public_config(config)["providers"]
    assert "copilot" in enabled and "cursor" not in enabled


def test_an_unrelated_save_keeps_copilot_on_only_where_it_was_in_use():
    backend.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    backend.CONFIG_PATH.write_text(json.dumps({"providers": ["codex"], "providerCatalog": _FIVE}))
    backend._save_notify_state(set(), {"copilot"})
    saved = backend.update_config_values({"notificationsEnabled": False})
    assert "copilot" in saved["providers"] and "cursor" not in saved["providers"]


def test_a_saved_choice_wins_over_past_use():
    order = list(backend.PROVIDER_ORDER)
    backend._save_notify_state(set(), {"copilot", "cursor"})
    assert backend.public_config({"providers": ["codex"], "providerCatalog": order})["providers"] == ["codex"]
    backend._save_notify_state(set(), set())
    on = {"providers": ["codex", "cursor"], "providerCatalog": order}
    assert backend.public_config(on)["providers"] == ["codex", "cursor"]


# --- Copilot multi-source fallback & XDG / gh CLI tests ---------------------

def test_copilot_tokens_prioritize_github_com_and_deduplicate_fifo(tmp_path):
    apps = tmp_path / "apps.json"
    hosts = tmp_path / "hosts.json"
    cfg = tmp_path / "config.json"

    apps.write_text(json.dumps({
        "ghe.corp.com:Iv1.aaa": {"oauth_token": "ghu_enterprise"},
        "github.com:Iv1.bbb": {"oauth_token": "ghu_github_primary"},
        "github.com:Iv1.ccc": {"oauth_token": "ghu_github_second"},
        "https://github.com": {"oauth_token": "ghu_github_https"},
        "github.com.evil.com:Iv1.ddd": {"oauth_token": "ghu_spoof"},
    }), encoding="utf-8")
    hosts.write_text(json.dumps({
        "github.com": {"oauth_token": "ghu_github_primary"},  # duplicate
        "other.example.com": {"oauth_token": "ghu_other"},
    }), encoding="utf-8")
    cfg.write_text(json.dumps({"token": "gho_flat_config"}), encoding="utf-8")

    tokens = copilot.discover_copilot_tokens((apps, hosts, cfg))
    assert tokens == [
        "ghu_github_primary",
        "ghu_github_second",
        "ghu_github_https",
        "gho_flat_config",
    ]


def test_copilot_tokens_respect_xdg_config_home(tmp_path, monkeypatch):
    xdg = tmp_path / "custom_xdg"
    (xdg / "github-copilot").mkdir(parents=True)
    (xdg / "github-copilot" / "apps.json").write_text(
        json.dumps({"github.com:Iv1.x": {"oauth_token": "ghu_xdg_apps"}}),
        encoding="utf-8",
    )
    (xdg / "github-copilot" / "hosts.json").write_text(
        json.dumps({"github.com": {"oauth_token": "ghu_xdg_hosts"}}),
        encoding="utf-8",
    )
    cfg = copilot.COPILOT_CREDENTIAL_PATHS[2]
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"token": "gho_home_cfg"}), encoding="utf-8")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert copilot.discover_copilot_tokens() == [
        "ghu_xdg_apps",
        "ghu_xdg_hosts",
        "gho_home_cfg",
    ]


def test_copilot_gh_cli_and_hosts_yml_fallback(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg_gh"
    (xdg / "gh").mkdir(parents=True)
    (xdg / "gh" / "hosts.yml").write_text(
        "ghe.corp.com:\n"
        "    oauth_token: 'gho_from_ghe_yml'\n"
        "github.com:\n"
        "    user: dev\n"
        "    oauth_token: gho_from_hosts_yml # inline comment\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setattr(copilot, "GH_CLI_BINARY", "gh")

    seen_kwargs: dict = {}

    def fake_run(cmd, **kwargs):
        seen_kwargs["cmd"] = cmd
        seen_kwargs.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="gho_from_gh_cli\n", stderr="")

    monkeypatch.setattr(copilot.subprocess, "run", fake_run)
    tokens = copilot.discover_copilot_tokens()
    assert tokens == ["gho_from_gh_cli", "gho_from_hosts_yml"]
    assert seen_kwargs["cmd"] == ["gh", "auth", "token", "--hostname", "github.com"]
    assert seen_kwargs["stdin"] is subprocess.DEVNULL
    assert seen_kwargs["stderr"] is subprocess.DEVNULL
    assert seen_kwargs["env"]["GH_PROMPT_DISABLED"] == "1"
    assert seen_kwargs["timeout"] <= copilot.GH_CLI_TIMEOUT

    # Subprocess timeout still falls back cleanly to hosts.yml (github.com only)
    def raise_timeout(*a, **kw):
        raise subprocess.TimeoutExpired(cmd=["gh", "auth", "token", "--hostname", "github.com"], timeout=2.0)

    monkeypatch.setattr(copilot.subprocess, "run", raise_timeout)
    assert copilot.discover_gh_tokens(timeout=1.5) == ["gho_from_hosts_yml"]


def test_run_copilot_api_skips_non_github_com_tokens_with_zero_requests(tmp_path, monkeypatch):
    apps = copilot.COPILOT_CREDENTIAL_PATHS[0]
    hosts = copilot.COPILOT_CREDENTIAL_PATHS[1]
    cfg = copilot.COPILOT_CREDENTIAL_PATHS[2]
    apps.parent.mkdir(parents=True, exist_ok=True)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    apps.write_text(json.dumps({
        "ghe.corp.com:Iv1.aaa": {"oauth_token": "ghu_enterprise_apps"},
    }), encoding="utf-8")
    hosts.write_text(json.dumps({
        "other.example.com": {"oauth_token": "ghu_other_hosts"},
    }), encoding="utf-8")
    cfg.write_text(json.dumps({
        "host": "https://ghe.corp.com",
        "token": "gho_enterprise_cfg",
    }), encoding="utf-8")

    gh_hosts = Path.home() / ".config" / "gh" / "hosts.yml"
    gh_hosts.parent.mkdir(parents=True, exist_ok=True)
    gh_hosts.write_text(
        "ghe.corp.com:\n"
        "    oauth_token: gho_enterprise_yml\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(copilot, "GH_CLI_BINARY", None)
    sent: list[tuple[str, str]] = []

    def fake_http_json(url, jar, timeout, method="GET", body=None, headers=None):
        sent.append((url, (headers or {}).get("Authorization", "")))
        return 401, {}

    monkeypatch.setattr(copilot, "http_json", fake_http_json)
    assert copilot.discover_copilot_tokens() == []
    res = copilot.run_copilot_api(5.0)
    assert sent == []
    assert res["status"] == "not-running"


def test_run_copilot_api_retries_401_403_and_falls_back_to_gh(monkeypatch):
    apps = copilot.COPILOT_CREDENTIAL_PATHS[0]
    hosts = copilot.COPILOT_CREDENTIAL_PATHS[1]
    apps.parent.mkdir(parents=True, exist_ok=True)
    apps.write_text(json.dumps({"github.com:Iv1.a": {"oauth_token": "ghu_stale_401"}}), encoding="utf-8")
    hosts.write_text(json.dumps({"github.com": {"oauth_token": "ghu_stale_403"}}), encoding="utf-8")

    monkeypatch.setattr(copilot, "GH_CLI_BINARY", "gh")
    monkeypatch.setattr(
        copilot.subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="gho_good_gh_token\n", stderr=""),
    )

    attempted: list[str] = []

    def fake_http_json(url, jar, timeout, method="GET", body=None, headers=None):
        auth = (headers or {}).get("Authorization", "")
        attempted.append(auth)
        if auth == "token ghu_stale_401":
            return 401, {"message": "Bad credentials"}
        if auth == "token ghu_stale_403":
            return 403, {"message": "Forbidden"}
        return 200, {
            "copilot_plan": "individual",
            "quota_reset_date": "2030-01-01",
            "quota_snapshots": {
                "premium_interactions": {"percent_remaining": 80.0, "unlimited": False},
            },
        }

    monkeypatch.setattr(copilot, "http_json", fake_http_json)
    res = copilot.run_copilot_api(5.0)
    assert res["status"] == "ok"
    assert res["tier"] == "Pro"
    assert attempted == [
        "token ghu_stale_401",
        "token ghu_stale_403",
        "token gho_good_gh_token",
    ]


def test_run_copilot_api_skips_gh_when_json_token_succeeds(monkeypatch):
    apps = copilot.COPILOT_CREDENTIAL_PATHS[0]
    apps.parent.mkdir(parents=True, exist_ok=True)
    apps.write_text(json.dumps({"github.com": {"oauth_token": "ghu_valid_json"}}), encoding="utf-8")

    gh_called = False

    def fail_if_gh_called(*a, **kw):
        nonlocal gh_called
        gh_called = True
        raise AssertionError("gh CLI should not be invoked when local JSON token works")

    monkeypatch.setattr(copilot, "GH_CLI_BINARY", "gh")
    monkeypatch.setattr(copilot.subprocess, "run", fail_if_gh_called)
    monkeypatch.setattr(
        copilot, "http_json",
        lambda *a, **kw: (200, {
            "copilot_plan": "individual",
            "quota_reset_date": "2030-01-01",
            "quota_snapshots": {"chat": {"percent_remaining": 50.0, "unlimited": False}},
        }),
    )

    res = copilot.run_copilot_api(5.0)
    assert res["status"] == "ok"
    assert gh_called is False


def test_run_copilot_api_caps_attempts_and_redacts_secrets(monkeypatch):
    apps = copilot.COPILOT_CREDENTIAL_PATHS[0]
    apps.parent.mkdir(parents=True, exist_ok=True)
    secrets = [f"gho_secret_token_{i}" for i in range(6)]
    apps.write_text(
        json.dumps({f"github.com:Iv1.{i}": {"oauth_token": tok} for i, tok in enumerate(secrets)}),
        encoding="utf-8",
    )

    calls = 0

    def fake_http_json(url, jar, timeout, method="GET", body=None, headers=None):
        nonlocal calls
        calls += 1
        return 401, {"message": f"rejected {headers['Authorization']}"}

    monkeypatch.setattr(copilot, "http_json", fake_http_json)
    res = copilot.run_copilot_api(5.0)
    assert res["status"] == "unauthorized"
    assert calls == copilot.MAX_COPILOT_TOKEN_ATTEMPTS
    for secret in secrets:
        assert secret not in res["message"]


def test_copilot_qml_empty_state_hint_names_supported_sources():
    qml = (
        Path(__file__).parent.parent
        / "io.github.dlansama.tallybar"
        / "contents"
        / "ui"
        / "FullRepresentation.qml"
    ).read_text(encoding="utf-8")
    copilot_lines = [ln for ln in qml.splitlines() if 'case "copilot":' in ln]
    assert len(copilot_lines) == 1
    assert "gh auth login" in copilot_lines[0]
    assert "VS Code" not in copilot_lines[0]


# --- Cursor XDG/Flatpak, direct read-only SQLite, and 401 re-query tests ----

def test_cursor_token_discovery_xdg_default_and_flatpak_order(tmp_path, monkeypatch):
    flatpak_db = (
        Path.home()
        / ".var"
        / "app"
        / "com.cursor.Cursor"
        / "config"
        / "Cursor"
        / "User"
        / "globalStorage"
        / "state.vscdb"
    )
    _write_cursor_db(flatpak_db, "eyJ.flatpak.jwt")
    assert cursor.discover_cursor_token() == "eyJ.flatpak.jwt"

    _write_cursor_db(cursor.CURSOR_STATE_DB, "eyJ.default.jwt")
    assert cursor.discover_cursor_token() == "eyJ.default.jwt"

    xdg = tmp_path / "xdg_cursor"
    xdg_db = xdg / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    _write_cursor_db(xdg_db, "eyJ.xdg.jwt")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert cursor.discover_cursor_token() == "eyJ.xdg.jwt"


def test_cursor_token_discovery_direct_readonly_wal_without_copy(tmp_path, monkeypatch):
    db = tmp_path / "state.vscdb"
    _write_cursor_db(db, "eyJ.wal.jwt")

    # Enable WAL mode and leave an uncheckpointed write so WAL sidecars exist.
    con = sqlite3.connect(str(db))
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute(
            "INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)",
            ("cursorAuth/accessToken", "eyJ.wal.updated.jwt"),
        )
        con.commit()
    finally:
        con.close()

    before_mtime = db.stat().st_mtime_ns
    before_size = db.stat().st_size

    def forbid_read_bytes(self):
        raise AssertionError("discover_cursor_token must not copy state.vscdb via read_bytes()")

    monkeypatch.setattr(Path, "read_bytes", forbid_read_bytes)
    assert cursor.discover_cursor_token(db) == "eyJ.wal.updated.jwt"
    assert db.stat().st_mtime_ns == before_mtime
    assert db.stat().st_size == before_size


def test_cursor_token_discovery_retries_immutable_on_operational_error(tmp_path, monkeypatch):
    db = tmp_path / "state.vscdb"
    _write_cursor_db(db, "eyJ.immutable.jwt")

    real_connect = sqlite3.connect
    seen_uris: list[str] = []

    def flaky_connect(database, *args, **kwargs):
        seen_uris.append(str(database))
        if len(seen_uris) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(cursor.sqlite3, "connect", flaky_connect)
    assert cursor.discover_cursor_token(db) == "eyJ.immutable.jwt"
    assert len(seen_uris) == 2
    assert seen_uris[0].endswith("?mode=ro")
    assert seen_uris[1].endswith("?mode=ro&immutable=1")


def test_run_cursor_api_requeries_on_401_and_succeeds_with_fresher_token(monkeypatch):
    stale = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzdGFsZSJ9.sig1"
    fresh = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmcmVzaCJ9.sig2"
    _write_cursor_db(cursor.CURSOR_STATE_DB, stale)

    seen_auth: list[str] = []

    def fake_http_json(url, jar, timeout, method="GET", body=None, headers=None):
        auth = (headers or {}).get("Authorization", "")
        seen_auth.append(auth)
        if auth == f"Bearer {stale}":
            # Simulate Cursor desktop writing a refreshed access token to disk.
            con = sqlite3.connect(str(cursor.CURSOR_STATE_DB))
            try:
                con.execute(
                    "UPDATE ItemTable SET value = ? WHERE key = ?",
                    (fresh, "cursorAuth/accessToken"),
                )
                con.commit()
            finally:
                con.close()
            return 401, {"message": f"expired {stale}"}
        return 200, {
            "membershipType": "pro",
            "planUsage": {"totalPercentUsed": 33.0, "includedSpend": 660, "limit": 2000},
        }

    monkeypatch.setattr(cursor, "http_json", fake_http_json)
    res = cursor.run_cursor_api(5.0)
    assert res["status"] == "ok"
    assert seen_auth == [f"Bearer {stale}", f"Bearer {fresh}"]


def test_run_cursor_api_401_unchanged_token_does_not_retry_http(monkeypatch):
    secret = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzYW1lIn0.sig_same"
    _write_cursor_db(cursor.CURSOR_STATE_DB, secret)

    calls = 0

    def fake_http_json(url, jar, timeout, method="GET", body=None, headers=None):
        nonlocal calls
        calls += 1
        return 403, {"message": f"denied {secret}"}

    monkeypatch.setattr(cursor, "http_json", fake_http_json)
    res = cursor.run_cursor_api(5.0)
    assert res["status"] == "unauthorized"
    assert calls == 1
    assert secret not in res["message"]

