"""Tests for the OpenRouter provider, 0600 key storage, scrubbing, and snapshot integration."""
from __future__ import annotations

import argparse
import asyncio
import json
import stat
from unittest.mock import patch

import pytest

import backend
import http_helpers
import parsers
from providers import openrouter as openrouter_mod


def test_scrub_credentials_masks_openrouter_keys():
    raw = "Error with sk-or-v1-abc1234567890secret and OPENROUTER_API_KEY=sk-or-v1-xyz987654321"
    scrubbed = http_helpers.scrub_credentials(raw)
    assert "abc1234567890secret" not in scrubbed
    assert "xyz987654321" not in scrubbed
    assert "sk-or-[REDACTED]" in scrubbed


def test_openrouter_key_storage_0600_and_clear(tmp_path, monkeypatch):
    key_file = tmp_path / ".tallybar" / "openrouter_api_key.json"
    monkeypatch.setattr(backend, "OPENROUTER_KEY_PATH", key_file)
    monkeypatch.setattr(openrouter_mod, "OPENROUTER_KEY_PATH", key_file)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    assert backend.openrouter_key_status()["configured"] is False

    secret = "sk-or-v1-testsecretkey1234567890"
    backend.set_openrouter_key(secret)
    assert key_file.is_file()
    mode = stat.S_IMODE(key_file.stat().st_mode)
    assert mode == 0o600

    st = backend.openrouter_key_status()
    assert st["configured"] is True
    assert st["source"] == "file"
    assert secret not in json.dumps(st)

    discovered, source = openrouter_mod.discover_openrouter_key()
    assert discovered == secret
    assert source == "file"

    # Environment variable takes precedence over file.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-envoverride99999")
    assert backend.openrouter_key_status()["source"] == "env"
    discovered_env, source_env = openrouter_mod.discover_openrouter_key()
    assert discovered_env == "sk-or-v1-envoverride99999"
    assert source_env == "env"

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    backend.clear_openrouter_key()
    assert not key_file.exists()
    assert backend.openrouter_key_status()["configured"] is False


def test_parse_openrouter_usage_credits_key_limit_and_spend():
    credits_payload = {"data": {"total_credits": 50.0, "total_usage": 31.6}}
    key_payload = {
        "data": {
            "label": "sk-or-v1-...",
            "limit": 88.0,
            "limit_remaining": 56.4,
            "usage": 31.6,
            "usage_daily": 2.15,
            "usage_weekly": 14.90,
            "usage_monthly": 31.60,
            "is_free_tier": False,
        }
    }
    parsed = parsers.parse_openrouter_usage(credits_payload, key_payload)
    assert len(parsed["limits"]) == 2
    credits_row, key_row = parsed["limits"]
    assert credits_row["label"] == "Credits"
    assert credits_row["labelKey"] == "credits"
    assert credits_row["percent"] == pytest.approx(63.2, abs=0.1)
    assert "$18.40 remaining" in credits_row["detailText"]
    assert "$50.00 total" in credits_row["detailText"]

    assert key_row["label"] == "Key limit"
    assert key_row["percent"] == pytest.approx(35.9, abs=0.2)
    assert "$31.60 / $88.00" in key_row["detailText"]

    assert parsed["creditBalance"]["remaining"] == pytest.approx(18.4)
    assert parsed["creditBalance"]["total"] == pytest.approx(50.0)
    assert parsed["costSummary"]["todayCost"] == pytest.approx(2.15)
    assert parsed["costSummary"]["last7DaysCost"] == pytest.approx(14.90)
    assert parsed["costSummary"]["last30DaysCost"] == pytest.approx(31.60)


def test_run_openrouter_api_live_and_zero_raw_key_leak(monkeypatch):
    secret = "sk-or-v1-supersecret9876543210"
    monkeypatch.setenv("OPENROUTER_API_KEY", secret)

    def _fake_http_json(url, jar, timeout=10.0, headers=None, **_kwargs):
        assert headers and headers.get("Authorization") == f"Bearer {secret}"
        if url.endswith("/credits"):
            return 200, {"data": {"total_credits": 50.0, "total_usage": 31.6}}
        if url.endswith("/auth/key"):
            return 200, {
                "data": {
                    "limit": 88.0,
                    "usage": 31.6,
                    "usage_daily": 2.15,
                    "usage_weekly": 14.90,
                    "usage_monthly": 31.60,
                    "is_free_tier": False,
                }
            }
        raise AssertionError(f"unexpected url: {url}")

    with patch.object(openrouter_mod, "http_json", side_effect=_fake_http_json):
        res = openrouter_mod.run_openrouter_api(5.0)

    assert res["status"] == "ok"
    assert res["accentColor"] == "#2dd4bf"
    assert len(res["limits"]) == 2
    assert res["creditBalance"]["remaining"] == pytest.approx(18.4)
    assert secret not in json.dumps(res)


def test_run_openrouter_api_unauthorized_and_missing_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    missing = openrouter_mod.run_openrouter_api(5.0)
    assert missing["status"] == "not-running"
    assert missing["messageKey"] == "openrouter-missing-key"

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-badkey999999")
    with patch.object(openrouter_mod, "http_json", return_value=(401, {"error": "invalid"})):
        unauth = openrouter_mod.run_openrouter_api(5.0)
    assert unauth["status"] == "unauthorized"
    assert unauth["messageKey"] == "openrouter-unauthorized"
    assert "sk-or-v1-badkey999999" not in json.dumps(unauth)


def test_build_snapshot_openrouter_live_and_no_network(tmp_path, monkeypatch):
    secret = "sk-or-v1-snapshotsecret11223344"
    monkeypatch.setenv("OPENROUTER_API_KEY", secret)
    snap_path = tmp_path / ".tallybar" / "last_snapshot.json"
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)

    def _fake_http_json(url, jar, timeout=10.0, headers=None, **_kwargs):
        if url.endswith("/credits"):
            return 200, {"data": {"total_credits": 25.0, "total_usage": 5.0}}
        return 200, {"data": {"limit": 50.0, "usage": 5.0, "usage_daily": 1.25}}

    args_online = argparse.Namespace(
        once=True, timeout=5.0, background=True, no_network=False,
        pretty=False, provider="openrouter", cost=False, blocks=False,
    )
    with patch.object(openrouter_mod, "http_json", side_effect=_fake_http_json):
        snap = asyncio.run(backend.build_snapshot(args_online))
        backend.save_snapshot(snap)

    or_data = snap["providers"]["openrouter"]
    assert or_data["status"] == "ok"
    assert or_data["creditBalance"]["remaining"] == pytest.approx(20.0)
    assert secret not in json.dumps(snap)
    assert secret not in snap_path.read_text(encoding="utf-8")

    # --no-network must skip OpenRouter HTTP calls.
    args_offline = argparse.Namespace(
        once=True, timeout=5.0, background=True, no_network=True,
        pretty=False, provider="openrouter", cost=False, blocks=False,
    )
    with patch.object(openrouter_mod, "http_json", side_effect=AssertionError("must not call network")):
        offline_snap = asyncio.run(backend.build_snapshot(args_offline))
    assert offline_snap["providers"]["openrouter"]["status"] == "idle"
