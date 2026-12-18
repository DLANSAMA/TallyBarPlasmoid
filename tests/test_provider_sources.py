"""Per-provider data source selection, cookie-skip gating, and read-only integration hook status."""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import backend
import integrations_status
import providers.claude as claude_mod
import providers.cost as cost_mod
import providers.grok as grok_mod

REPO = Path(__file__).parent.parent
BACKEND_SCRIPT = REPO / "io.github.dlansama.tallybar" / "contents" / "code" / "backend.py"
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"


def _args(*, no_network: bool = False, provider: str | None = None, timeout: float = 1.0) -> MagicMock:
    args = MagicMock()
    args.cost = False
    args.no_network = no_network
    args.background = True
    args.provider = provider
    args.timeout = timeout
    return args


def _write_claude_capture(path: Path, *, age_s: float = 30.0, pct: float = 42.0) -> None:
    now = dt.datetime.now(dt.UTC)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({
            "capturedAt": (now - dt.timedelta(seconds=age_s)).isoformat(),
            "rateLimits": {
                "five_hour": {"usedPercent": pct, "resetsAt": now.timestamp() + 3600},
                "seven_day": {"usedPercent": pct + 10.0, "resetsAt": now.timestamp() + 86400},
            },
        }),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Config persistence & validation
# ---------------------------------------------------------------------------

def test_public_config_defaults_provider_sources_to_auto():
    cfg = backend.public_config({})
    assert cfg["providerSources"] == {"claude": "auto", "codex": "auto", "grok": "auto"}


def test_update_config_values_validates_and_merges_provider_sources():
    saved = backend.update_config_values({
        "providerSources": {"claude": "statusline", "codex": "cli", "grok": "local"},
    })
    assert saved["providerSources"] == {"claude": "statusline", "codex": "cli", "grok": "local"}
    assert backend.public_config(backend.load_config())["providerSources"] == {
        "claude": "statusline",
        "codex": "cli",
        "grok": "local",
    }

    # Partial update preserves other providers and ignores invalid values/providers.
    saved2 = backend.update_config_values({
        "providerSources": {"claude": "oauth", "codex": "bogus", "gemini": "browser"},
    })
    assert saved2["providerSources"] == {"claude": "oauth", "codex": "cli", "grok": "local"}


def test_set_config_cli_persists_provider_sources(tmp_path):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    payload = json.dumps({"providerSources": {"claude": "statusline", "codex": "cli", "grok": "local"}})
    proc = subprocess.run(
        [sys.executable, str(BACKEND_SCRIPT), "--set-config", payload],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["ok"] is True
    assert out["config"]["providerSources"] == {"claude": "statusline", "codex": "cli", "grok": "local"}
    on_disk = json.loads((tmp_path / ".tallybar" / "config.json").read_text(encoding="utf-8"))
    assert on_disk["providerSources"] == {"claude": "statusline", "codex": "cli", "grok": "local"}


# ---------------------------------------------------------------------------
# Cookie bypass & provider routing
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("claude_source", ["oauth", "statusline"])
async def test_build_snapshot_skips_browser_cookies_when_no_provider_needs_them(claude_source):
    _write_claude_capture(claude_mod.CLAUDE_STATUSLINE_PATH)
    config = {
        "providers": ["claude", "codex"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "providerSources": {"claude": claude_source, "codex": "cli", "grok": "auto"},
    }
    cookie_calls = []

    async def fail_if_cookies_called(*a, **k):
        cookie_calls.append(1)
        return [], {"kwallet": {"status": "ok"}}

    async def fake_codex_rpc(timeout):
        return {"label": "Codex", "status": "ok", "source": "codex-json-rpc", "limits": [{"label": "Session", "percent": 10.0}]}

    async def fake_claude_oauth(timeout, prev=None):
        return {"label": "Claude", "status": "ok", "source": "claude-oauth", "limits": [{"label": "Weekly", "percent": 20.0}]}

    async def noop_pricing(*a, **k):
        return False

    with patch("backend.load_config", return_value=config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", side_effect=fail_if_cookies_called), \
         patch("backend.run_codex_rpc", side_effect=fake_codex_rpc), \
         patch("backend.run_claude_oauth", side_effect=fake_claude_oauth), \
         patch("backend.compute_local_cost_summaries", return_value={}), \
         patch("pricing_data.refresh_pricing", noop_pricing):
        snap = await backend.build_snapshot(_args())

    assert cookie_calls == []
    assert snap["providers"]["codex"]["status"] == "ok"
    assert snap["providers"]["claude"]["status"] == "ok"
    expected_source = "claude-oauth" if claude_source == "oauth" else "claude-statusline"
    assert snap["providers"]["claude"]["source"] == expected_source


@pytest.mark.asyncio
async def test_claude_statusline_primary_returns_live_reading_even_if_cookies_exist():
    _write_claude_capture(claude_mod.CLAUDE_STATUSLINE_PATH, age_s=20.0, pct=37.0)
    config = {
        "providers": ["claude"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "providerSources": {"claude": "statusline"},
    }
    api_calls = []

    async def fail_claude_api(*a, **k):
        api_calls.append(1)
        return {"label": "Claude", "status": "ok", "source": "browser-api", "limits": [{"label": "Session", "percent": 99.0}]}

    with patch("backend.load_config", return_value=config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_claude_api", side_effect=fail_claude_api), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap = await backend.build_snapshot(_args())

    assert api_calls == []
    claude = snap["providers"]["claude"]
    assert claude["status"] == "ok"
    assert claude["source"] == "claude-statusline"
    assert claude["limits"][0]["percent"] == 37.0
    assert "stale" not in claude


@pytest.mark.asyncio
async def test_claude_statusline_primary_handles_missing_and_expired_captures():
    config = {
        "providers": ["claude"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "providerSources": {"claude": "statusline"},
    }
    with patch("backend.load_config", return_value=config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        missing_snap = await backend.build_snapshot(_args())
    assert missing_snap["providers"]["claude"]["status"] == "not-running"
    assert missing_snap["providers"]["claude"]["source"] == "claude-statusline"

    _write_claude_capture(claude_mod.CLAUDE_STATUSLINE_PATH, age_s=claude_mod.STATUSLINE_MAX_AGE_SECONDS + 120)
    with patch("backend.load_config", return_value=config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        expired_snap = await backend.build_snapshot(_args())
    assert expired_snap["providers"]["claude"]["status"] == "api-empty"
    assert expired_snap["providers"]["claude"]["source"] == "claude-statusline"


@pytest.mark.asyncio
async def test_claude_oauth_primary_works_without_fallback_toggle_and_handles_missing_creds():
    config = {
        "providers": ["claude"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "claudeSignInFallback": False,
        "providerSources": {"claude": "oauth"},
    }
    api_calls = []

    async def fail_claude_api(*a, **k):
        api_calls.append(1)
        return {}

    async def fake_oauth_ok(timeout, prev=None):
        return {"label": "Claude", "status": "ok", "source": "claude-oauth", "limits": [{"label": "Weekly", "percent": 55.0}]}

    with patch("backend.load_config", return_value=config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_claude_api", side_effect=fail_claude_api), \
         patch("backend.run_claude_oauth", side_effect=fake_oauth_ok), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap = await backend.build_snapshot(_args())

    assert api_calls == []
    assert snap["providers"]["claude"]["status"] == "ok"
    assert snap["providers"]["claude"]["source"] == "claude-oauth"

    # Empty {} (no Claude Code credentials on disk) surfaces an actionable unauthorized state.
    async def fake_oauth_empty(timeout, prev=None):
        return {}

    with patch("backend.load_config", return_value=config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_claude_oauth", side_effect=fake_oauth_empty), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap_missing = await backend.build_snapshot(_args())

    assert snap_missing["providers"]["claude"]["status"] == "unauthorized"
    assert snap_missing["providers"]["claude"]["signInHint"] == "terminal"


@pytest.mark.asyncio
async def test_claude_browser_mode_skips_oauth_and_statusline_fallbacks():
    _write_claude_capture(claude_mod.CLAUDE_STATUSLINE_PATH)
    config = {
        "providers": ["claude"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "claudeSignInFallback": True,
        "providerSources": {"claude": "browser"},
    }
    oauth_calls = []

    async def fake_claude_api(cookies, timeout, prev=None):
        return {"label": "Claude", "status": "unauthorized", "source": "browser-api", "limits": [], "message": "403"}

    async def fail_oauth(*a, **k):
        oauth_calls.append(1)
        return {"label": "Claude", "status": "ok", "source": "claude-oauth", "limits": [{"label": "Weekly", "percent": 10.0}]}

    with patch("backend.load_config", return_value=config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {"kwallet": {"status": "ok"}})), \
         patch("backend.run_claude_api", side_effect=fake_claude_api), \
         patch("backend.run_claude_oauth", side_effect=fail_oauth), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap = await backend.build_snapshot(_args())

    assert oauth_calls == []
    assert snap["providers"]["claude"]["status"] == "unauthorized"
    assert snap["providers"]["claude"]["source"] == "browser-api"


@pytest.mark.asyncio
async def test_codex_cli_and_browser_modes_route_exclusively():
    # CLI mode: skips OpenAI cookie fallback even when CLI fails.
    cli_config = {
        "providers": ["codex"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "providerSources": {"codex": "cli"},
    }
    cookie_api_calls = []

    async def fake_cli_fail(timeout):
        return {"label": "Codex", "status": "missing-cli", "source": "json-rpc", "limits": [], "message": "not installed"}

    async def fake_cookie_ok(cookies, timeout):
        cookie_api_calls.append(1)
        return {"label": "Codex", "status": "ok", "source": "browser-api", "limits": [{"label": "Session", "percent": 25.0}]}

    with patch("backend.load_config", return_value=cli_config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_codex_rpc", side_effect=fake_cli_fail), \
         patch("backend.run_openai_cookie_api", side_effect=fake_cookie_ok), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap_cli = await backend.build_snapshot(_args())

    assert cookie_api_calls == []
    assert snap_cli["providers"]["codex"]["status"] == "missing-cli"

    # Browser mode: skips Codex CLI RPC and calls OpenAI cookie API directly.
    browser_config = {
        "providers": ["codex"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "providerSources": {"codex": "browser"},
    }
    cli_calls = []

    async def fail_cli(*a, **k):
        cli_calls.append(1)
        return {}

    with patch("backend.load_config", return_value=browser_config), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {"kwallet": {"status": "ok"}})), \
         patch("backend.run_codex_rpc", side_effect=fail_cli), \
         patch("backend.run_openai_cookie_api", side_effect=fake_cookie_ok), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap_browser = await backend.build_snapshot(_args())

    assert cli_calls == []
    assert len(cookie_api_calls) == 1
    assert snap_browser["providers"]["codex"]["status"] == "ok"
    assert snap_browser["providers"]["codex"]["source"] == "browser-api"


@pytest.mark.asyncio
async def test_grok_local_billing_and_grok_bot_modes():
    grok_local_kwargs = []
    grok_bot_calls = []

    def fake_grok_local(timeout=12.0, **kwargs):
        grok_local_kwargs.append(kwargs)
        src = "grok-billing-api" if kwargs.get("billing_only") else "local-grok-build"
        return {"label": "Grok", "status": "ok", "source": src, "limits": [{"label": "Weekly", "percent": 15.0}]}

    def fake_grok_bot(timeout=12.0, **kwargs):
        grok_bot_calls.append(kwargs)
        return {"label": "Grok Bot", "status": "ok", "source": "grok-bot", "limits": [{"label": "Weekly", "percent": 88.0}]}

    # local mode: network=False, no grok-bot
    local_cfg = {"providers": ["grok"], "providerCatalog": list(backend.PROVIDER_ORDER), "providerSources": {"grok": "local"}}
    with patch("backend.load_config", return_value=local_cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_grok_local", side_effect=fake_grok_local), \
         patch("backend.run_grok_bot", side_effect=fake_grok_bot), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap_local = await backend.build_snapshot(_args())
    assert grok_local_kwargs[-1] == {"network": False}
    assert grok_bot_calls == []
    assert snap_local["providers"]["grok"]["source"] == "local-grok-build"

    # billing mode: network=True, billing_only=True, no grok-bot
    billing_cfg = {"providers": ["grok"], "providerCatalog": list(backend.PROVIDER_ORDER), "providerSources": {"grok": "billing"}}
    with patch("backend.load_config", return_value=billing_cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_grok_local", side_effect=fake_grok_local), \
         patch("backend.run_grok_bot", side_effect=fake_grok_bot), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap_billing = await backend.build_snapshot(_args())
    assert grok_local_kwargs[-1] == {"network": True, "billing_only": True}
    assert grok_bot_calls == []
    assert snap_billing["providers"]["grok"]["source"] == "grok-billing-api"

    # grok-bot mode: no run_grok_local, uses grok_bot directly
    grok_local_kwargs.clear()
    bot_cfg = {"providers": ["grok"], "providerCatalog": list(backend.PROVIDER_ORDER), "providerSources": {"grok": "grok-bot"}}
    with patch("backend.load_config", return_value=bot_cfg), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.run_grok_local", side_effect=fake_grok_local), \
         patch("backend.run_grok_bot", side_effect=fake_grok_bot), \
         patch("backend.compute_local_cost_summaries", return_value={}):
        snap_bot = await backend.build_snapshot(_args())
    assert grok_local_kwargs == []
    assert len(grok_bot_calls) == 1
    assert snap_bot["providers"]["grok"]["label"] == "Grok"
    assert snap_bot["providers"]["grok"]["source"] == "grok-bot"
    assert snap_bot["providers"]["grok"]["limits"][0]["percent"] == 88.0


def test_run_grok_local_billing_only_does_not_fall_back_to_log(tmp_path):
    grok_home = tmp_path / ".grok"
    logs_dir = grok_home / "logs"
    logs_dir.mkdir(parents=True)
    # Write a valid local billing log event, plus an unexpired auth token, then fail HTTP.
    now = dt.datetime.now(dt.UTC)
    (grok_home / "auth.json").write_text(
        json.dumps({"grok::1": {"key": "tok-123", "expires_at": (now + dt.timedelta(hours=2)).isoformat()}}),
        encoding="utf-8",
    )
    log_event = {
        "ts": now.isoformat(),
        "msg": "billing: fetched credits config",
        "config": {"creditUsagePercent": 33, "planName": "SuperGrok"},
    }
    (logs_dir / "unified.jsonl").write_text(json.dumps(log_event) + "\n", encoding="utf-8")

    def failing_http(*a, **k):
        return 503, "{}"

    res = grok_mod.run_grok_local(grok_home=grok_home, network=True, http=failing_http, billing_only=True)
    assert res["status"] == "api-error"
    assert res["source"] == "grok-billing-api"


def test_run_grok_local_billing_only_unauthenticated_and_expired_token(tmp_path):
    grok_home = tmp_path / ".grok"
    grok_home.mkdir(parents=True)

    # Installed ~/.grok directory without auth.json -> not-running with exact message.
    unauth = grok_mod.run_grok_local(grok_home=grok_home, network=True, billing_only=True)
    assert unauth["status"] == "not-running"
    assert unauth["source"] == "grok-billing-api"
    assert unauth["message"] == "Grok Build installed but not authenticated"

    # Expired access token in auth.json -> unauthorized with terminal signInHint and exact message.
    past = dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)
    (grok_home / "auth.json").write_text(
        json.dumps({"grok::1": {"key": "tok-expired", "expires_at": past.isoformat()}}),
        encoding="utf-8",
    )
    expired = grok_mod.run_grok_local(grok_home=grok_home, network=True, billing_only=True)
    assert expired["status"] == "unauthorized"
    assert expired["signInHint"] == "terminal"
    assert expired["source"] == "grok-billing-api"
    assert expired["message"] == "Grok CLI sign-in expired — run grok in a terminal to renew it"


def test_claude_statusline_provider_all_error_messages():
    now = dt.datetime(2026, 12, 10, 12, 0, 0, tzinfo=dt.UTC)

    missing = claude_mod.read_claude_statusline_provider(None, now=now)
    assert missing["status"] == "not-running"
    assert missing["source"] == "claude-statusline"
    assert missing["message"] == (
        "No Claude Code statusLine capture found — configure the hook in Settings and run Claude Code."
    )

    bad_ts = claude_mod.read_claude_statusline_provider({"capturedAt": "not-a-timestamp"}, now=now)
    assert bad_ts["status"] == "api-empty"
    assert bad_ts["source"] == "claude-statusline"
    assert bad_ts["message"] == (
        "Claude Code statusLine capture has no valid timestamp — run Claude Code to refresh it."
    )

    expired = claude_mod.read_claude_statusline_provider(
        {"capturedAt": (now - dt.timedelta(seconds=claude_mod.STATUSLINE_MAX_AGE_SECONDS + 10)).isoformat()},
        now=now,
    )
    assert expired["status"] == "api-empty"
    assert expired["source"] == "claude-statusline"
    assert expired["message"] == (
        "Claude Code statusLine capture has expired — run Claude Code to refresh it."
    )

    reset = claude_mod.read_claude_statusline_provider(
        {
            "capturedAt": (now - dt.timedelta(seconds=30)).isoformat(),
            "rateLimits": {
                "five_hour": {"usedPercent": 40.0, "resetsAt": (now - dt.timedelta(seconds=10)).timestamp()},
            },
        },
        now=now,
    )
    assert reset["status"] == "api-empty"
    assert reset["source"] == "claude-statusline"
    assert reset["message"] == (
        "Claude Code statusLine windows have reset — run Claude Code to refresh them."
    )


# ---------------------------------------------------------------------------
# Read-only integration status probe
# ---------------------------------------------------------------------------

def test_probe_integrations_status_all_four_states_and_never_modifies_external_files():
    now = dt.datetime.now(dt.UTC)
    claude_settings = integrations_status.CLAUDE_SETTINGS_PATH
    agy_settings = integrations_status.ANTIGRAVITY_CLI_SETTINGS_PATH

    # 1. not-configured (neither settings nor capture files exist)
    state = integrations_status.probe_integrations_status(now)
    assert state["claudeStatusline"]["status"] == "not-configured"
    assert state["antigravityCliStatusline"]["status"] == "not-configured"
    assert not claude_settings.exists()
    assert not agy_settings.exists()

    # Snippets are valid JSON with statusLine command
    for key in ("claudeStatusline", "antigravityCliStatusline"):
        parsed = json.loads(state[key]["snippet"])
        assert parsed["statusLine"]["type"] == "command"
        assert isinstance(parsed["statusLine"]["command"], str) and parsed["statusLine"]["command"]

    # 2. configured-waiting (settings wire up the script, no capture yet)
    claude_settings.parent.mkdir(parents=True, exist_ok=True)
    claude_raw = json.dumps({"statusLine": {"type": "command", "command": "/opt/statusline_capture.py"}})
    claude_settings.write_text(claude_raw, encoding="utf-8")
    agy_settings.parent.mkdir(parents=True, exist_ok=True)
    agy_raw = json.dumps({"statusLine": {"type": "command", "command": "/opt/cli_statusline_capture.py"}})
    agy_settings.write_text(agy_raw, encoding="utf-8")

    before_claude = (claude_settings.read_bytes(), claude_settings.stat().st_mtime_ns)
    before_agy = (agy_settings.read_bytes(), agy_settings.stat().st_mtime_ns)

    state_waiting = integrations_status.probe_integrations_status(now)
    assert state_waiting["claudeStatusline"]["status"] == "configured-waiting"
    assert state_waiting["claudeStatusline"]["configured"] is True
    assert state_waiting["antigravityCliStatusline"]["status"] == "configured-waiting"
    assert state_waiting["antigravityCliStatusline"]["configured"] is True

    # 3. active (fresh captures present)
    _write_claude_capture(claude_mod.CLAUDE_STATUSLINE_PATH, age_s=60.0)
    cost_mod.ANTIGRAVITY_CLI_USAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
    cost_mod.ANTIGRAVITY_CLI_USAGE_PATH.write_text(
        json.dumps({"trackingStarted": "2026-12-09", "entries": {"cli:s1": {"d": "2026-12-09", "u": 10}}}),
        encoding="utf-8",
    )
    fresh_epoch = now.timestamp()
    os.utime(cost_mod.ANTIGRAVITY_CLI_USAGE_PATH, (fresh_epoch, fresh_epoch))
    state_active = integrations_status.probe_integrations_status(now)
    assert state_active["claudeStatusline"]["status"] == "active"
    assert state_active["antigravityCliStatusline"]["status"] == "active"

    # 4. stale (aged captures)
    _write_claude_capture(claude_mod.CLAUDE_STATUSLINE_PATH, age_s=claude_mod.STATUSLINE_STALE_AFTER_SECONDS + 120)
    old_epoch = time.time() - integrations_status.ANTIGRAVITY_CLI_STALE_AFTER_SECONDS - 120
    os.utime(cost_mod.ANTIGRAVITY_CLI_USAGE_PATH, (old_epoch, old_epoch))
    state_stale = integrations_status.probe_integrations_status(now)
    assert state_stale["claudeStatusline"]["status"] == "stale"
    assert state_stale["antigravityCliStatusline"]["status"] == "stale"

    # External settings files were never modified.
    assert before_claude == (claude_settings.read_bytes(), claude_settings.stat().st_mtime_ns)
    assert before_agy == (agy_settings.read_bytes(), agy_settings.stat().st_mtime_ns)


def test_probe_integrations_status_mcp_server_and_never_modifies_external_files():
    now = dt.datetime.now(dt.UTC)
    claude_mcp = integrations_status.CLAUDE_MCP_CONFIG_PATH
    cursor_mcp = integrations_status.CURSOR_MCP_CONFIG_PATH
    desktop_mcp = integrations_status.CLAUDE_DESKTOP_MCP_CONFIG_PATH

    # 1. not-configured when no client MCP config exists
    state = integrations_status.probe_integrations_status(now)
    mcp = state["mcpServer"]
    assert mcp["status"] == "not-configured"
    assert mcp["configured"] is False
    assert mcp["settingsPath"] == "~/.claude.json / ~/.cursor/mcp.json"
    parsed_snippet = json.loads(mcp["snippet"])
    assert "tallybar" in parsed_snippet["mcpServers"]
    assert "--mcp" in parsed_snippet["mcpServers"]["tallybar"]["args"]
    assert not claude_mcp.exists()
    assert not cursor_mcp.exists()
    assert not desktop_mcp.exists()

    # 2. configured in Cursor (~/.cursor/mcp.json)
    cursor_mcp.parent.mkdir(parents=True, exist_ok=True)
    cursor_mcp.write_text(
        json.dumps({"mcpServers": {"tallybar": {"command": "tallybar", "args": ["--mcp"]}}}),
        encoding="utf-8",
    )
    before_cursor = (cursor_mcp.read_bytes(), cursor_mcp.stat().st_mtime_ns)
    state_cursor = integrations_status.probe_integrations_status(now)
    assert state_cursor["mcpServer"]["status"] == "active"
    assert state_cursor["mcpServer"]["configured"] is True
    assert state_cursor["mcpServer"]["settingsPath"] == "~/.cursor/mcp.json"
    assert before_cursor == (cursor_mcp.read_bytes(), cursor_mcp.stat().st_mtime_ns)

    # 3. configured in Claude Code (~/.claude.json) via custom server name + backend.py --mcp
    cursor_mcp.unlink()
    claude_mcp.write_text(
        json.dumps({
            "mcpServers": {
                "my-usage": {"command": "python3", "args": ["/opt/tallybar/backend.py", "--mcp"]}
            }
        }),
        encoding="utf-8",
    )
    before_claude = (claude_mcp.read_bytes(), claude_mcp.stat().st_mtime_ns)
    state_claude = integrations_status.probe_integrations_status(now)
    assert state_claude["mcpServer"]["status"] == "active"
    assert state_claude["mcpServer"]["configured"] is True
    assert state_claude["mcpServer"]["settingsPath"] == "~/.claude.json"
    assert before_claude == (claude_mcp.read_bytes(), claude_mcp.stat().st_mtime_ns)


# ---------------------------------------------------------------------------
# QML static verification
# ---------------------------------------------------------------------------

def test_settings_popout_has_data_sources_terms_notice_and_integrations_ui():
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert 'text: i18n("DATA SOURCES")' in src
    assert "id: claudeSourceRow" in src
    assert "id: codexSourceRow" in src
    assert "id: grokSourceRow" in src
    assert "Anthropic's terms limit plan sign-in to its own apps" in src
    assert 'text: i18n("INTEGRATIONS")' in src
    assert "id: integrationsSection" in src
    assert 'i18n("TallyBar MCP server")' in src
    assert '"key": "mcpServer"' in src
    assert 'i18n("Copy snippet")' in src
    assert "snippetClipboardHelper" not in src
    copy_fn = re.search(r"function\s+copyIntegrationSnippet\s*\([^)]*\)\s*\{([^}]*)\}", src)
    assert copy_fn is not None
    assert "root.copyToClipboard(" in copy_fn.group(1)
