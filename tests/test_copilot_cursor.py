"""Tests for native GitHub Copilot and Cursor providers, parsers, and orchestrator wiring."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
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

    assert copilot.discover_copilot_token((apps, hosts, cfg)) is None

    cfg.write_text(json.dumps({"token": "gho_from_config"}), encoding="utf-8")
    assert copilot.discover_copilot_token((apps, hosts, cfg)) == "gho_from_config"

    hosts.write_text(json.dumps({"github.com": {"oauth_token": "ghu_from_hosts"}}), encoding="utf-8")
    assert copilot.discover_copilot_token((apps, hosts, cfg)) == "ghu_from_hosts"

    apps.write_text(json.dumps({"github.com:Iv1.abc": {"oauth_token": "gho_from_apps"}}), encoding="utf-8")
    assert copilot.discover_copilot_token((apps, hosts, cfg)) == "gho_from_apps"


def test_parse_copilot_usage_quota_snapshots():
    reset_iso = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=12, hours=4)).isoformat()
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
    reset_date = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=10)).date().isoformat()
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
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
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


def test_legacy_five_provider_config_auto_enables_copilot_and_cursor():
    legacy_no_catalog = {"providers": ["codex", "claude"]}
    assert backend.public_config(legacy_no_catalog)["providers"] == [
        "codex", "claude", "copilot", "cursor",
    ]
    legacy_five_catalog = {
        "providers": ["codex", "claude", "gemini"],
        "providerCatalog": ["codex", "claude", "gemini", "antigravity", "grok"],
    }
    assert backend.public_config(legacy_five_catalog)["providers"] == [
        "codex", "claude", "gemini", "copilot", "cursor",
    ]
