"""Unit tests for manual cookie storage, validation, CLI commands, and build_snapshot integration."""
from __future__ import annotations

import argparse
import io
import json
import os
import stat
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

import backend
from cookies import BrowserCookie, select_session_cookies


# --- Header parsing & validation ---------------------------------------------

def test_parse_manual_cookie_header_accepts_valid_and_strips_prefix():
    pairs = backend.parse_manual_cookie_header("Cookie: sessionKey=sk-ant-123; __cf_bm=abc=def; ")
    assert pairs == [("sessionKey", "sk-ant-123"), ("__cf_bm", "abc=def")]

    pairs_no_prefix = backend.parse_manual_cookie_header("SID=val1; HSID=val2")
    assert pairs_no_prefix == [("SID", "val1"), ("HSID", "val2")]


@pytest.mark.parametrize("bad_input", [
    "",
    "   ",
    "Cookie:   ",
    "not-a-cookie-pair",
    "bad name=secret_val_123",
    "a=1; malformed_segment",
    "sessionKey=secret_val\r\nX-Injected: yes",
    "sessionKey=secret_val\nanother=2",
    "sessionKey=secret_val\x00",
    "sessionKey=secret_val\x7f",
    "sessionKey=" + ("a" * (32 * 1024 + 1)),
    "emptyOnly=",
])
def test_parse_manual_cookie_header_rejects_invalid_without_echoing_secret(bad_input):
    with pytest.raises(ValueError) as exc_info:
        backend.parse_manual_cookie_header(bad_input)
    msg = str(exc_info.value)
    assert "secret_val" not in msg
    assert "X-Injected" not in msg


# --- Atomic 0600 storage, O_NOFOLLOW, and non-secret metadata ----------------

def test_set_manual_cookie_writes_0600_and_never_leaks_into_config_or_public_config():
    secret = "sk-ant-sid01-SUPERSECRET_MANUAL_TOKEN_999"
    cfg = backend.set_manual_cookie("claude", f"Cookie: sessionKey={secret}; __cf_bm=cf_secret_777")

    assert backend.MANUAL_COOKIES_PATH.is_file()
    file_mode = stat.S_IMODE(backend.MANUAL_COOKIES_PATH.stat().st_mode)
    dir_mode = stat.S_IMODE(backend.MANUAL_COOKIES_PATH.parent.stat().st_mode)
    assert file_mode == 0o600
    assert dir_mode == 0o700

    # Raw cookie values must NEVER appear in config.json or public_config.
    config_text = backend.CONFIG_PATH.read_text(encoding="utf-8")
    assert secret not in config_text
    assert "cf_secret_777" not in config_text
    assert cfg["cookieSources"]["claude"] == "manual"

    pub = backend.public_config(cfg)
    pub_json = json.dumps(pub)
    assert secret not in pub_json
    assert "cf_secret_777" not in pub_json
    assert pub["cookieSources"]["claude"] == "manual"
    assert pub["manualCookieStatus"]["claude"]["configured"] is True
    assert pub["manualCookieStatus"]["claude"]["cookieCount"] == 2
    assert pub["manualCookieStatus"]["claude"]["updatedAt"]
    assert pub["manualCookieStatus"]["gemini"] == {
        "configured": False,
        "cookieCount": 0,
        "updatedAt": "",
    }


def test_load_manual_cookies_refuses_symlinks(tmp_path):
    target = tmp_path / "outside.json"
    target.write_text(json.dumps({"claude": {"header": "sessionKey=should_not_read"}}), encoding="utf-8")
    backend.MANUAL_COOKIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, backend.MANUAL_COOKIES_PATH)
    assert backend.load_manual_cookies() == {}


def test_clear_manual_cookie_deletes_header_and_resets_source_to_auto():
    backend.set_manual_cookie("gemini", "__Secure-1PSID=g_secret_1; SID=g_secret_2")
    assert backend.manual_cookie_status()["gemini"]["configured"] is True

    cfg = backend.clear_manual_cookie("gemini")
    assert cfg["cookieSources"]["gemini"] == "auto"
    assert backend.manual_cookie_status()["gemini"]["configured"] is False
    raw_disk = backend.MANUAL_COOKIES_PATH.read_text(encoding="utf-8")
    assert "g_secret_1" not in raw_disk
    assert "g_secret_2" not in raw_disk


# --- CLI commands ------------------------------------------------------------

def test_cli_set_and_clear_manual_cookie_via_stdin(monkeypatch, capsys):
    secret = "chatgpt_manual_secret_42"
    monkeypatch.setattr("sys.stdin", io.StringIO(f"__Secure-next-auth.session-token={secret}\n"))
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "codex"])
    rc = backend.main()
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["cookieSources"]["codex"] == "manual"
    assert out["config"]["manualCookieStatus"]["codex"]["configured"] is True
    assert out["config"]["manualCookieStatus"]["codex"]["cookieCount"] == 1
    assert secret not in json.dumps(out)

    monkeypatch.setattr("sys.argv", ["backend.py", "--clear-manual-cookie", "--provider", "codex"])
    rc = backend.main()
    assert rc == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ok"] is True
    assert out2["config"]["cookieSources"]["codex"] == "auto"
    assert out2["config"]["manualCookieStatus"]["codex"]["configured"] is False


def test_cli_set_manual_cookie_from_clipboard(monkeypatch, capsys):
    secret = "sk-ant-clipboard-secret-88"
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/wl-paste" if name == "wl-paste" else None)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout=f"Cookie: sessionKey={secret}", stderr=""),
    )
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard"])
    rc = backend.main()
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["cookieSources"]["claude"] == "manual"
    assert out["config"]["manualCookieStatus"]["claude"]["configured"] is True
    assert secret not in json.dumps(out)


def test_cli_set_manual_cookie_rejects_invalid_provider_and_malformed_input(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "grok"])
    assert backend.main() == 2
    assert "requires --provider" in capsys.readouterr().err

    monkeypatch.setattr("sys.stdin", io.StringIO("not_valid_cookie\n"))
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude"])
    assert backend.main() == 2
    err = capsys.readouterr().err
    assert "Malformed cookie header" in err
    assert "not_valid_cookie" not in err


# --- build_snapshot orchestration --------------------------------------------

@pytest.mark.asyncio
async def test_build_snapshot_feeds_manual_cookies_to_all_three_providers_and_skips_browser_scan(monkeypatch):
    claude_secret = "sk-ant-manual-claude-111"
    gemini_secret = "g.a000manual-gemini-222"
    codex_secret = "nextauth-manual-codex-333"

    backend.set_manual_cookie("claude", f"sessionKey={claude_secret}")
    backend.set_manual_cookie("gemini", f"__Secure-1PSID={gemini_secret}")
    backend.set_manual_cookie("codex", f"__Secure-next-auth.session-token={codex_secret}")
    backend.update_config_values({"providers": ["claude", "gemini", "codex"]})

    collect_mock = AsyncMock(side_effect=AssertionError("collect_browser_sessions must be skipped when all targeted providers are manual"))
    monkeypatch.setattr(backend, "collect_browser_sessions", collect_mock)
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda deadline=None: {})

    seen_jars: dict[str, dict[str, str]] = {}

    async def fake_claude(cookies, timeout, prev_claude=None, pinned_store=None):
        selected = select_session_cookies(cookies, ("claude.ai",), pinned_store=pinned_store)
        seen_jars["claude"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Claude", "browser-api"), "status": "ok", "limits": []}

    def fake_gemini(cookies, timeout, pinned_store=None):
        selected = select_session_cookies(cookies, backend.GEMINI_DOMAINS, pinned_store=pinned_store)
        seen_jars["gemini"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Gemini", "gemini-web"), "status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return {**backend.default_provider("Codex", "json-rpc"), "status": "missing-cli", "limits": []}

    async def fake_openai_cookie(cookies, timeout, pinned_store=None):
        selected = select_session_cookies(cookies, backend.OPENAI_COOKIE_DOMAINS, pinned_store=pinned_store)
        seen_jars["codex"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Codex", "browser-api"), "status": "ok", "limits": []}

    monkeypatch.setattr(backend, "run_claude_api", fake_claude)
    monkeypatch.setattr(backend, "run_gemini_web", fake_gemini)
    monkeypatch.setattr(backend, "run_codex_rpc", fake_codex_rpc)
    monkeypatch.setattr(backend, "run_openai_cookie_api", fake_openai_cookie)
    monkeypatch.setattr(backend, "pricing_data", MagicMock(catalog_age_days=lambda: 1, PRICING_STALE_AFTER_DAYS=14))

    args = argparse.Namespace(timeout=5.0, no_network=False, background=True, provider=None, cost=False)
    snapshot = await backend.build_snapshot(args)

    collect_mock.assert_not_called()
    assert snapshot["diagnostics"]["browser"]["status"] == "skipped"
    assert snapshot["diagnostics"]["browser"]["kwallet"]["status"] == "skipped"
    assert seen_jars["claude"] == {"sessionKey": claude_secret}
    assert seen_jars["gemini"] == {"__Secure-1PSID": gemini_secret}
    assert seen_jars["codex"] == {"__Secure-next-auth.session-token": codex_secret}

    # Raw cookie strings must NEVER appear in the snapshot JSON.
    snap_json = json.dumps(snapshot)
    assert claude_secret not in snap_json
    assert gemini_secret not in snap_json
    assert codex_secret not in snap_json


@pytest.mark.asyncio
async def test_build_snapshot_isolates_manual_provider_from_browser_cookies_when_mixed(monkeypatch):
    manual_secret = "sk-ant-manual-only-444"
    browser_secret = "sk-ant-browser-ignored-555"
    backend.set_manual_cookie("claude", f"sessionKey={manual_secret}")
    backend.update_config_values({
        "providers": ["claude", "gemini"],
        "cookieSources": {"claude": "manual", "gemini": "auto"},
    })

    browser_cookies = [
        BrowserCookie(browser="Chrome", profile="Default", host="claude.ai", name="sessionKey",
                      path="/", value=browser_secret, secure=True, expires_unix=None, last_used_unix=1e12),
        BrowserCookie(browser="Chrome", profile="Default", host="gemini.google.com", name="SID",
                      path="/", value="browser-gemini-sid", secure=True, expires_unix=None, last_used_unix=1e12),
    ]
    collect_mock = AsyncMock(return_value=(browser_cookies, {"kwallet": {"status": "ok"}, "stores": [], "availableStores": []}))
    monkeypatch.setattr(backend, "collect_browser_sessions", collect_mock)
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda deadline=None: {})

    seen: dict[str, dict[str, str]] = {}

    async def fake_claude(cookies, timeout, prev_claude=None, pinned_store=None):
        selected = select_session_cookies(cookies, ("claude.ai",), pinned_store=pinned_store)
        seen["claude"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Claude", "browser-api"), "status": "ok", "limits": []}

    def fake_gemini(cookies, timeout, pinned_store=None):
        selected = select_session_cookies(cookies, backend.GEMINI_DOMAINS, pinned_store=pinned_store)
        seen["gemini"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Gemini", "gemini-web"), "status": "ok", "limits": []}

    monkeypatch.setattr(backend, "run_claude_api", fake_claude)
    monkeypatch.setattr(backend, "run_gemini_web", fake_gemini)
    monkeypatch.setattr(backend, "pricing_data", MagicMock(catalog_age_days=lambda: 1, PRICING_STALE_AFTER_DAYS=14))

    args = argparse.Namespace(timeout=5.0, no_network=False, background=True, provider=None, cost=False)
    await backend.build_snapshot(args)

    collect_mock.assert_called_once()
    assert seen["claude"] == {"sessionKey": manual_secret}
    assert seen["gemini"] == {"SID": "browser-gemini-sid"}
