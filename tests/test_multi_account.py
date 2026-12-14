"""Tests for per-provider labeled multi-account tracking, switching, and notifications."""

import argparse
import asyncio
import json
import os
import stat
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import backend
from accounting.limits import enrich_ui_formatting

BrowserCookie = backend.BrowserCookie

REPO = Path(__file__).resolve().parent.parent
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"


def _patch_state_paths(monkeypatch, tmp_path):
    cfg = tmp_path / "config.json"
    snap = tmp_path / "last_snapshot.json"
    notif = tmp_path / "notify_state.json"
    manual = tmp_path / "manual_cookies.json"
    monkeypatch.setattr(backend, "CONFIG_PATH", cfg)
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap)
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", notif)
    monkeypatch.setattr(backend, "MANUAL_COOKIES_PATH", manual)
    return cfg, snap, notif, manual


# ---------------------------------------------------------------------------
# 1. Config schema, legacy migration, and 5-account cap
# ---------------------------------------------------------------------------


def test_legacy_cookie_sources_migrate_to_default_account(monkeypatch, tmp_path):
    cfg_path, _, _, _ = _patch_state_paths(monkeypatch, tmp_path)
    cfg_path.write_text(
        json.dumps({
            "cookieSources": {
                "claude": {"browser": "Chrome", "profile": "Profile 1"},
                "gemini": "manual",
                "codex": "auto",
            }
        }),
        encoding="utf-8",
    )
    pub = backend.public_config(backend.load_config())
    assert pub["accounts"]["claude"] == [{
        "id": "default",
        "label": "Default",
        "sourceMode": "profile",
        "browser": "Chrome",
        "profile": "Profile 1",
    }]
    assert pub["accounts"]["gemini"] == [{
        "id": "default",
        "label": "Default",
        "sourceMode": "manual",
    }]
    assert pub["accounts"]["codex"] == [{
        "id": "default",
        "label": "Default",
        "sourceMode": "auto",
    }]
    assert pub["activeAccountId"] == {
        "claude": "default",
        "gemini": "default",
        "codex": "default",
    }


def test_update_config_accounts_enforces_five_account_cap_and_syncs_active(monkeypatch, tmp_path):
    _patch_state_paths(monkeypatch, tmp_path)
    initial_provider_order = tuple(backend.PROVIDER_ORDER)
    raw_accounts = [
        {"id": f"acct-{i}", "label": f"Account {i}", "sourceMode": "profile", "browser": "Chrome", "profile": f"Profile {i}"}
        for i in range(1, 8)
    ]
    cfg = backend.update_config_values({
        "accounts": {"claude": raw_accounts},
        "activeAccountId": {"claude": "acct-2"},
    })
    assert len(cfg["accounts"]["claude"]) == 5
    assert [a["id"] for a in cfg["accounts"]["claude"]] == [f"acct-{i}" for i in range(1, 6)]
    assert cfg["activeAccountId"]["claude"] == "acct-2"
    # Active account's source stays mirrored onto legacy cookieSources for compatibility.
    assert cfg["cookieSources"]["claude"] == {"browser": "Chrome", "profile": "Profile 2"}
    # Fixed provider tabs are untouched.
    assert tuple(backend.PROVIDER_ORDER) == initial_provider_order


def test_active_account_falls_back_to_first_when_deleted(monkeypatch, tmp_path):
    _patch_state_paths(monkeypatch, tmp_path)
    backend.update_config_values({
        "accounts": {
            "claude": [
                {"id": "work", "label": "Work", "sourceMode": "auto"},
                {"id": "personal", "label": "Personal", "sourceMode": "manual"},
            ]
        },
        "activeAccountId": {"claude": "personal"},
    })
    cfg = backend.update_config_values({
        "accounts": {
            "claude": [
                {"id": "work", "label": "Work", "sourceMode": "auto"},
            ]
        },
    })
    assert cfg["activeAccountId"]["claude"] == "work"


# ---------------------------------------------------------------------------
# 2. Manual cookie store keyed by <provider>:<account_id> + legacy migration
# ---------------------------------------------------------------------------


def test_manual_cookies_keyed_per_account_preserve_sibling_and_migrate_legacy(monkeypatch, tmp_path):
    _, _, _, manual_path = _patch_state_paths(monkeypatch, tmp_path)
    # Seed a legacy flat "claude" entry in manual_cookies.json
    manual_path.write_text(
        json.dumps({
            "claude": {
                "header": "sessionKey=legacy-secret-1",
                "updatedAt": "2026-01-01T00:00:00Z",
            }
        }),
        encoding="utf-8",
    )
    os.chmod(manual_path, 0o600)

    loaded = backend.load_manual_cookies()
    assert "claude:default" in loaded
    assert loaded["claude:default"]["header"] == "sessionKey=legacy-secret-1"

    # Configure Work and Personal accounts, then import manual cookies for each independently.
    backend.update_config_values({
        "accounts": {
            "claude": [
                {"id": "work", "label": "Work", "sourceMode": "manual"},
                {"id": "personal", "label": "Personal", "sourceMode": "manual"},
            ]
        },
        "activeAccountId": {"claude": "work"},
    })

    backend.set_manual_cookie("claude", "sessionKey=work-token-abc", account_id="work")
    backend.set_manual_cookie("claude", "sessionKey=personal-token-xyz", account_id="personal")

    # Verify 0600 file permissions
    mode = stat.S_IMODE(manual_path.stat().st_mode)
    assert mode == 0o600

    # Both accounts coexist independently without clobbering each other
    work_recs = backend.manual_cookies_for_provider("claude", account_id="work")
    personal_recs = backend.manual_cookies_for_provider("claude", account_id="personal")
    assert [r.value for r in work_recs] == ["work-token-abc"]
    assert work_recs[0].profile == "claude:work"
    assert [r.value for r in personal_recs] == ["personal-token-xyz"]
    assert personal_recs[0].profile == "claude:personal"

    # Status exposes per-account metadata without leaking cookie values
    pub = backend.public_config(backend.load_config())
    st = pub["manualCookieStatus"]
    assert st["claude:work"]["configured"] is True
    assert st["claude:personal"]["configured"] is True
    assert "work-token-abc" not in json.dumps(pub)
    assert "personal-token-xyz" not in json.dumps(pub)

    # Clearing personal leaves work intact
    backend.clear_manual_cookie("claude", account_id="personal")
    assert [r.value for r in backend.manual_cookies_for_provider("claude", account_id="work")] == ["work-token-abc"]
    assert backend.manual_cookies_for_provider("claude", account_id="personal") == []


# ---------------------------------------------------------------------------
# 3. Parallel multi-account build_snapshot, active mirroring, & instant switch
# ---------------------------------------------------------------------------


def test_build_snapshot_fetches_all_accounts_in_parallel_and_mirrors_active(monkeypatch, tmp_path):
    _patch_state_paths(monkeypatch, tmp_path)
    backend.update_config_values({
        "providers": ["claude"],
        "accounts": {
            "claude": [
                {"id": "work", "label": "Work", "sourceMode": "profile", "browser": "Chrome", "profile": "Profile 1"},
                {"id": "personal", "label": "Personal", "sourceMode": "profile", "browser": "Firefox", "profile": "default-release"},
            ]
        },
        "activeAccountId": {"claude": "work"},
    })

    seen_only_stores = []
    seen_pins = []

    async def fake_collect(timeout, background, **kwargs):
        seen_only_stores.append(kwargs.get("only_stores"))
        return [
            BrowserCookie("Chrome", "Profile 1", ".claude.ai", "sessionKey", "/", "work-cookie", True),
            BrowserCookie("Firefox", "default-release", ".claude.ai", "sessionKey", "/", "personal-cookie", True),
        ], {"status": "ok", "stores": [], "availableStores": [], "kwallet": {"status": "ok", "locked": False}}

    async def fake_claude_api(cookies, timeout, prev=None, *, pinned_store=None, preferred_profile=None):
        seen_pins.append(pinned_store)
        if pinned_store == ("Chrome", "Profile 1"):
            return {
                "label": "Claude",
                "status": "ok",
                "source": "claude-web",
                "plan": "Claude Max",
                "limits": [{"label": "Session", "labelKey": "session", "percent": 68, "resetsAt": "2026-12-14T00:00:00Z"}],
            }
        return {
            "label": "Claude",
            "status": "ok",
            "source": "claude-web",
            "plan": "Claude Pro",
            "limits": [{"label": "Session", "labelKey": "session", "percent": 22, "resetsAt": "2026-12-14T00:00:00Z"}],
        }

    monkeypatch.setattr(backend, "collect_browser_sessions", fake_collect)
    monkeypatch.setattr(backend, "run_claude_api", fake_claude_api)
    monkeypatch.setattr(backend, "poll_provider_statuses", AsyncMock(return_value=({}, None)))
    monkeypatch.setattr(backend, "load_claude_statusline", lambda: None)

    args = argparse.Namespace(
        timeout=5.0,
        background=True,
        no_network=False,
        provider="claude",
        cost_only=False,
    )
    snap = asyncio.run(backend.build_snapshot(args))

    # Both pinned browser stores were scanned
    assert seen_only_stores == [{("Chrome", "Profile 1"), ("Firefox", "default-release")}]
    assert set(seen_pins) == {("Chrome", "Profile 1"), ("Firefox", "default-release")}

    claude = snap["providers"]["claude"]
    assert claude["activeAccountId"] == "work"
    assert claude["accountLabel"] == "Work"
    assert claude["limits"][0]["percent"] == 68
    assert len(claude["accounts"]) == 2
    assert {a["id"]: a["limits"][0]["percent"] for a in claude["accounts"]} == {"work": 68, "personal": 22}

    # enrich_ui_formatting formats both top-level and each account entry
    enrich_ui_formatting(snap["providers"])
    assert claude["limits"][0]["formattedUsedText"] == "68% used"
    assert claude["accounts"][1]["limits"][0]["formattedUsedText"] == "22% used"

    # Switching activeAccountId in config and calling _refresh_config immediately mirrors Personal
    # from the cached snapshot without any network call!
    backend.update_config_values({"activeAccountId": {"claude": "personal"}})
    backend._refresh_config(snap)
    assert snap["providers"]["claude"]["activeAccountId"] == "personal"
    assert snap["providers"]["claude"]["accountLabel"] == "Personal"
    assert snap["providers"]["claude"]["limits"][0]["percent"] == 22


def test_build_snapshot_no_network_calls_select_session_cookies_per_account(monkeypatch, tmp_path):
    _patch_state_paths(monkeypatch, tmp_path)
    backend.update_config_values({
        "providers": ["claude"],
        "accounts": {
            "claude": [
                {"id": "work", "label": "Work", "sourceMode": "profile", "browser": "Chrome", "profile": "Profile 1"},
                {"id": "personal", "label": "Personal", "sourceMode": "profile", "browser": "Firefox", "profile": "default-release"},
            ]
        },
        "activeAccountId": {"claude": "work"},
    })

    async def fake_collect(timeout, background, **kwargs):
        return [
            BrowserCookie("Chrome", "Profile 1", ".claude.ai", "sessionKey", "/", "work-cookie", True),
        ], {"status": "ok", "stores": [], "availableStores": [], "kwallet": {"status": "ok", "locked": False}}

    monkeypatch.setattr(backend, "collect_browser_sessions", fake_collect)
    monkeypatch.setattr(backend, "load_cached_statuses", lambda: {})
    monkeypatch.setattr(backend, "load_claude_statusline", lambda: None)

    args = argparse.Namespace(
        timeout=5.0,
        background=True,
        no_network=True,
        provider="claude",
        cost_only=False,
    )
    snap = asyncio.run(backend.build_snapshot(args))
    by_id = {a["id"]: a for a in snap["providers"]["claude"]["accounts"]}
    assert by_id["work"]["status"] == "cookies-ready"
    assert by_id["personal"]["status"] == "missing-cookies"


# ---------------------------------------------------------------------------
# 4. Per-account namespaced notifications
# ---------------------------------------------------------------------------


def test_compute_notifications_tracks_two_accounts_independently_with_labels(monkeypatch, tmp_path):
    _patch_state_paths(monkeypatch, tmp_path)
    config = {
        "notificationsEnabled": True,
        "resetAlertsEnabled": True,
        "notificationThresholds": [90, 100],
        "providers": ["claude"],
    }

    # Seed baseline state (both accounts below 90%)
    snap0 = {
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "limits": [{"label": "Session", "labelKey": "session", "percent": 50, "resetsAt": "2026-12-14T00:00:00Z"}],
                "accounts": [
                    {
                        "id": "work",
                        "label": "Work",
                        "status": "ok",
                        "limits": [{"label": "Session", "labelKey": "session", "percent": 50, "resetsAt": "2026-12-14T00:00:00Z"}],
                    },
                    {
                        "id": "personal",
                        "label": "Personal",
                        "status": "ok",
                        "limits": [{"label": "Session", "labelKey": "session", "percent": 30, "resetsAt": "2026-12-14T00:00:00Z"}],
                    },
                ],
            }
        }
    }
    assert backend.compute_notifications(snap0["providers"], config) == []

    # First crossing: Work crosses 90%, Personal stays at 30%
    snap1 = {
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "limits": [{"label": "Session", "labelKey": "session", "percent": 92, "resetsAt": "2026-12-14T00:00:00Z"}],
                "accounts": [
                    {
                        "id": "work",
                        "label": "Work",
                        "status": "ok",
                        "limits": [{"label": "Session", "labelKey": "session", "percent": 92, "resetsAt": "2026-12-14T00:00:00Z"}],
                    },
                    {
                        "id": "personal",
                        "label": "Personal",
                        "status": "ok",
                        "limits": [{"label": "Session", "labelKey": "session", "percent": 30, "resetsAt": "2026-12-14T00:00:00Z"}],
                    },
                ],
            }
        }
    }
    alerts1 = backend.compute_notifications(snap1["providers"], config)
    assert len(alerts1) == 1
    assert alerts1[0]["accountId"] == "work"
    assert alerts1[0]["accountLabel"] == "Work"
    assert alerts1[0]["providerLabel"] == "Claude"
    assert "Claude (Work)" in alerts1[0]["title"]

    # Second snapshot: Work stays at 93% (already alerted), Personal crosses 90% -> fires independently!
    snap2 = {
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "limits": [{"label": "Session", "labelKey": "session", "percent": 93, "resetsAt": "2026-12-14T00:00:00Z"}],
                "accounts": [
                    {
                        "id": "work",
                        "label": "Work",
                        "status": "ok",
                        "limits": [{"label": "Session", "labelKey": "session", "percent": 93, "resetsAt": "2026-12-14T00:00:00Z"}],
                    },
                    {
                        "id": "personal",
                        "label": "Personal",
                        "status": "ok",
                        "limits": [{"label": "Session", "labelKey": "session", "percent": 95, "resetsAt": "2026-12-14T00:00:00Z"}],
                    },
                ],
            }
        }
    }
    alerts2 = backend.compute_notifications(snap2["providers"], config)
    assert len(alerts2) == 1
    assert alerts2[0]["accountId"] == "personal"
    assert alerts2[0]["accountLabel"] == "Personal"
    assert alerts2[0]["providerLabel"] == "Claude"
    assert "Claude (Personal)" in alerts2[0]["title"]


# ---------------------------------------------------------------------------
# 5. Frontend QML & JS helper contracts
# ---------------------------------------------------------------------------


def test_qml_account_switcher_and_settings_contracts():
    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")

    # ProviderHeader hides switcher pill when provider has <= 1 account
    assert "id: accountSwitcherPill" in header
    assert "visible: root.hasMultipleAccounts()" in header
    assert "Accessible.role: Accessible.ComboBox" in header

    # FullRepresentation has floating dropdown overlay + Escape dismissal + Manage accounts
    assert "id: accountSwitcherMenu" in full
    assert "signal accountSwitchRequested(string provider, string accountId)" in full
    assert 'i18n("Manage accounts…")' in full
    assert "root.accountMenuOpen = false" in full

    # main.qml switches immediately from cached accounts without triggering a network refresh
    assert "function switchProviderAccount(provider, accountId)" in main_qml
    assert "onAccountSwitchRequested:" in main_qml
    assert 'root.writeConfig({ "activeAccountId": activePatch })' in main_qml

    # SettingsPopout has ACCOUNTS section with add, rename, profile pin, manual cookie, and delete
    assert 'i18n("ACCOUNTS")' in settings
    assert "id: accountsListColumn" in settings
    assert "id: addAccountButton" in settings
    assert "id: accountLabelField" in settings
    assert "id: accountDeleteBtn" in settings
    assert "UIHelpers.MAX_ACCOUNTS_PER_PROVIDER" in settings


def test_ui_helpers_multi_account_functions():
    js_path = UI / "lib" / "ui_helpers.js"
    script = f"""
const h = require({json.dumps(str(js_path))});
const tel = {{
  config: {{
    accounts: {{
      claude: [
        {{ id: "work", label: "Work", sourceMode: "profile", browser: "Chrome", profile: "Profile 1" }},
        {{ id: "personal", label: "Personal", sourceMode: "manual" }}
      ]
    }},
    activeAccountId: {{ claude: "work" }},
    manualCookieStatus: {{
      "claude:personal": {{ configured: true, cookieCount: 3, updatedAt: "2026-01-01T00:00:00Z" }}
    }}
  }},
  providers: {{
    claude: {{
      accounts: [
        {{ id: "work", label: "Work", status: "ok", limits: [{{ label: "Session", labelKey: "session", percent: 68 }}] }},
        {{ id: "personal", label: "Personal", status: "ok", limits: [{{ label: "Session", labelKey: "session", percent: 22 }}] }}
      ]
    }}
  }}
}};
console.log(JSON.stringify({{
  accts: h.providerAccounts(tel, "claude").length,
  activeId: h.activeAccountIdForProvider(tel, "claude"),
  activeLabel: h.activeAccountData(tel, "claude").label,
  snap: h.snapshotAccountsForProvider(tel, "claude").map(a => [a.id, h.accountPrimaryUsageText(a, false)]),
  manualPersonal: h.manualCookieStatusForAccount(tel, "claude", "personal"),
  slug: h.slugifyAccountId("Work", ["work"]),
  changedOnRename: h.changedAccountProviders(
    {{ accounts: {{ claude: [{{ id: "work", label: "Work", sourceMode: "auto" }}] }} }},
    {{ accounts: {{ claude: [{{ id: "work", label: "Office", sourceMode: "auto" }}] }} }}
  ),
  changedOnSource: h.changedAccountProviders(
    {{ accounts: {{ claude: [{{ id: "work", label: "Work", sourceMode: "auto" }}] }} }},
    {{ accounts: {{ claude: [{{ id: "work", label: "Work", sourceMode: "manual" }}] }} }}
  )
}}));
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout)
    assert out["accts"] == 2
    assert out["activeId"] == "work"
    assert out["activeLabel"] == "Work"
    assert out["snap"] == [["work", "68% used"], ["personal", "22% used"]]
    assert out["manualPersonal"]["configured"] is True
    assert out["manualPersonal"]["cookieCount"] == 3
    assert out["slug"] == "work-2"
    assert out["changedOnRename"] == []
    assert out["changedOnSource"] == ["claude"]
