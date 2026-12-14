"""Unit tests for contents/ui/lib/ui_helpers.js."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

UI_HELPERS_JS = (
    Path(__file__).parent.parent
    / "io.github.dlansama.tallybar"
    / "contents"
    / "ui"
    / "lib"
    / "ui_helpers.js"
)


def _run_js_fn(fn_name: str, *args):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; QML UI helpers test skipped")
    assert UI_HELPERS_JS.is_file(), UI_HELPERS_JS

    script = f"""
    const h = require(process.argv[1]);
    const args = JSON.parse(process.argv[2]);
    const res = h['{fn_name}'].apply(null, args);
    console.log(JSON.stringify(res));
    """
    proc = subprocess.run(
        [node, "-e", script, str(UI_HELPERS_JS), json.dumps(list(args))],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def test_tab_label():
    assert _run_js_fn("tabLabel", "all") == "All"
    assert _run_js_fn("tabLabel", "gemini") == "Gemini"
    assert _run_js_fn("tabLabel", "antigravity") == "Antigravity"
    assert _run_js_fn("tabLabel", "codex") == "Codex"
    assert _run_js_fn("tabLabel", "claude") == "Claude"
    assert _run_js_fn("tabLabel", "grok") == "Grok"
    assert _run_js_fn("tabLabel", "copilot") == "Copilot"
    assert _run_js_fn("tabLabel", "cursor") == "Cursor"
    assert _run_js_fn("tabLabel", "openrouter") == "OpenRouter"
    assert _run_js_fn("tabLabel", "opencode") == "OpenCode"
    assert _run_js_fn("tabLabel", "unknown") == "Codex"


def test_provider_short_label():
    assert _run_js_fn("providerShortLabel", "all") == "All"
    assert _run_js_fn("providerShortLabel", "antigravity") == "Antigr."
    assert _run_js_fn("providerShortLabel", "codex") == "Codex"
    assert _run_js_fn("providerShortLabel", "copilot") == "Copilot"
    assert _run_js_fn("providerShortLabel", "cursor") == "Cursor"
    assert _run_js_fn("providerShortLabel", "openrouter") == "OpenRouter"
    assert _run_js_fn("providerShortLabel", "opencode") == "OpenCode"
    assert _run_js_fn("providerShortLabel", "custom") == "custom"


def test_provider_login_site_and_url():
    assert _run_js_fn("providerLoginSite", "claude") == "claude.ai"
    assert _run_js_fn("providerLoginSite", "copilot") == "github.com"
    assert _run_js_fn("providerLoginSite", "cursor") == "cursor.com"
    assert _run_js_fn("providerLoginSite", "openrouter") == "openrouter.ai"
    assert _run_js_fn("providerLoginUrl", "claude") == "https://claude.ai/login"
    assert _run_js_fn("providerLoginUrl", "antigravity") == ""
    # Grok, Copilot, Cursor, OpenRouter, and OpenCode do not sign in via browser cookies.
    assert _run_js_fn("providerLoginUrl", "grok") == ""
    assert _run_js_fn("providerLoginUrl", "copilot") == ""
    assert _run_js_fn("providerLoginUrl", "cursor") == ""
    assert _run_js_fn("providerLoginUrl", "openrouter") == ""
    assert _run_js_fn("providerLoginUrl", "opencode") == ""


def test_dashboard_and_status_urls():
    assert _run_js_fn("dashboardUrl", "claude") == "https://claude.ai/settings/usage"
    assert _run_js_fn("statusUrl", "claude") == "https://status.claude.com/"
    assert _run_js_fn("statusUrl", "grok") == "https://status.x.ai/"
    assert _run_js_fn("dashboardUrl", "grok") == "https://grok.com/?_s=usage"
    assert _run_js_fn("dashboardUrl", "copilot") == "https://github.com/settings/copilot"
    assert _run_js_fn("statusUrl", "copilot") == "https://www.githubstatus.com/"
    assert _run_js_fn("dashboardUrl", "cursor") == "https://www.cursor.com/settings"
    assert _run_js_fn("statusUrl", "cursor") == "https://status.cursor.com/"
    assert _run_js_fn("dashboardUrl", "openrouter") == "https://openrouter.ai/activity"
    assert _run_js_fn("statusUrl", "openrouter") == "https://status.openrouter.ai/"
    assert _run_js_fn("dashboardUrl", "opencode") == "https://opencode.ai/"
    assert _run_js_fn("statusUrl", "opencode") == "https://opencode.ai/"


def test_not_running_never_raises_tray_attention():
    assert _run_js_fn("needsAttention", {"status": "not-running", "limits": []}, False) is False


def test_safe_incident_url():
    # Legitimate hosts and Statuspage shortlinks pass through
    assert _run_js_fn("safeIncidentUrl", "https://stspg.io/claude1", "claude") == "https://stspg.io/claude1"
    assert _run_js_fn("safeIncidentUrl", "https://status.claude.com/incidents/1", "claude") == "https://status.claude.com/incidents/1"
    assert _run_js_fn("safeIncidentUrl", "https://status.claude.com:443/incidents/1", "claude") == "https://status.claude.com:443/incidents/1"
    assert _run_js_fn("safeIncidentUrl", "https://stspg.io/codex1", "codex") == "https://stspg.io/codex1"
    google_inc = "https://www.google.com/appsstatus/dashboard/incidents/abc"
    assert _run_js_fn("safeIncidentUrl", google_inc, "gemini") == google_inc
    assert _run_js_fn("safeIncidentUrl", google_inc, "antigravity") == google_inc
    assert _run_js_fn("safeIncidentUrl", "https://status.x.ai/inc", "grok") == "https://status.x.ai/inc"
    assert _run_js_fn("safeIncidentUrl", "https://www.githubstatus.com/incidents/1", "copilot") == "https://www.githubstatus.com/incidents/1"
    assert _run_js_fn("safeIncidentUrl", "https://stspg.io/copilot1", "copilot") == "https://stspg.io/copilot1"
    assert _run_js_fn("safeIncidentUrl", "https://status.cursor.com/incidents/1", "cursor") == "https://status.cursor.com/incidents/1"
    assert _run_js_fn("safeIncidentUrl", "https://stspg.io/cursor1", "cursor") == "https://stspg.io/cursor1"
    assert _run_js_fn("safeIncidentUrl", "https://status.openrouter.ai/incidents/1", "openrouter") == "https://status.openrouter.ai/incidents/1"
    assert _run_js_fn("safeIncidentUrl", "https://openrouter.ai/status", "openrouter") == "https://openrouter.ai/status"

    # Untrusted domains, spoofing, cross-provider hosts, non-standard ports, and control chars fall back
    claude_fallback = "https://status.claude.com/"
    for bad in (
        "",
        None,
        "http://status.claude.com/",
        "https://untrusted.example/incident",
        "https://status.claude.com@untrusted.example/",
        "https://status.claude.com.untrusted.example/",
        "https://status.claude.com:8443/incident",
        "https://status.claude.com/inc ident",
        "https://status.claude.com/inc\nident",
        "https://status.claude.com\\@untrusted.example/",
        "https://status.openai.com/",
    ):
        assert _run_js_fn("safeIncidentUrl", bad, "claude") == claude_fallback

    google_fallback = "https://www.google.com/appsstatus/dashboard/products/npdyhgECDJ6tB66MxXyo/history"
    assert _run_js_fn("safeIncidentUrl", "https://stspg.io/not-google", "gemini") == google_fallback
    assert _run_js_fn("safeIncidentUrl", "https://untrusted.example/x", "antigravity") == google_fallback


def test_status_is_bad():
    assert _run_js_fn("statusIsBad", "missing-cookies") is True
    assert _run_js_fn("statusIsBad", "cookie-decrypt-failed") is True
    assert _run_js_fn("statusIsBad", "wallet-locked") is True
    assert _run_js_fn("statusIsBad", "ok") is False
    assert _run_js_fn("statusIsBad", "") is False


def test_normalized_cost_line():
    assert _run_js_fn("normalizedCostLine", "$10 today", "Today") == "Today: $10"
    assert _run_js_fn("normalizedCostLine", "$50 last 30 days", "Last 30 days") == "Last 30 days: $50"
    assert _run_js_fn("normalizedCostLine", "Today: $5", "Today") == "Today: $5"


def test_compact_usd():
    assert _run_js_fn("compactUsd", 1500) == "$1.5K"
    assert _run_js_fn("compactUsd", 250) == "$250"
    assert _run_js_fn("compactUsd", 0.004) == "<$0.01"
    assert _run_js_fn("compactUsd", 12.34) == "$12.34"


@pytest.mark.parametrize("used, show_remaining, expected", [
    (0, False, 0), (0.4, False, 0), (12.5, False, 13), (99.6, False, 99), (100, False, 100),
    (0, True, 100), (0.01, True, 99), (0.4, True, 99), (12.5, True, 88), (14.5, True, 86),
    (68, True, 32), (85.5, True, 15), (87.5, True, 13), (99.5, True, 1), (99.6, True, 1),
    (99.99, True, 1), (100, True, 0), (105, True, 0), (-5, True, 100), (None, True, 100), ("x", True, 0),
])
def test_display_quota_percent(used, show_remaining, expected):
    assert _run_js_fn("displayQuotaPercent", used, show_remaining) == expected


def test_pretty_model_name():
    assert _run_js_fn("prettyModelName", "claude-opus-4-7") == "Claude Opus 4.7"
    assert _run_js_fn("prettyModelName", "gemini-3.5-flash") == "Gemini 3.5 Flash"
    assert _run_js_fn("prettyModelName", "Unknown") == "Other"
    assert _run_js_fn("prettyModelName", "Already Spaced Model") == "Already Spaced Model"


@pytest.mark.parametrize("text, dp, gs, expected", [
    ("12,50", ",", ".", 12.5),        # de_DE decimal comma
    ("1.234,56", ",", ".", 1234.56),  # de_DE with grouping
    ("1.234", ",", ".", 1234.0),      # de_DE group separator (3 digits) stays a group
    ("12.50", ",", ".", 12.5),        # C-style decimal typed in a comma locale
    ("1 234,5", ",", " ", 1234.5),  # fr_FR narrow no-break space grouping
    ("1,234.56", ".", ",", 1234.56),  # en_US
    ("1,234", ".", ",", 1234.0),      # en_US grouping
    ("250", ".", ",", 250.0),
    ("", ".", ",", None),
    ("abc", ".", ",", None),
    ("-5", ".", ",", None),
    ("1.2.3", ".", ",", None),
])
def test_parse_locale_amount(text, dp, gs, expected):
    assert _run_js_fn("parseLocaleAmount", text, dp, gs) == expected


def test_usage_limits_drops_extra_usage_rows():
    rows = [{"label": "Session", "percent": 10}, {"label": "Credits", "percent": 99, "isExtraUsage": True},
            {"label": "Weekly", "percent": 20}]
    assert [r["label"] for r in _run_js_fn("usageLimits", rows)] == ["Session", "Weekly"]
    assert _run_js_fn("usageLimits", None) == []
    idle = [{"label": "Session", "percent": 0, "idle": True}, {"label": "Weekly", "percent": 9}]
    assert [r["label"] for r in _run_js_fn("usageLimits", idle)] == ["Weekly"]


@pytest.mark.parametrize("mtd, budget, expected", [
    (0, 0, False),
    (50, 0, False),
    (50, -10, False),
    (79.99, 100, False),
    (99.99, 100, False),
    (100, 100, True),
    (108, 100, True),
    (540, 500, True),
    (None, 100, False),
    (100, None, False),
])
def test_budget_overrun(mtd, budget, expected):
    assert _run_js_fn("budgetOverrun", mtd, budget) is expected


@pytest.mark.parametrize("provider, muted, never_worked, expected", [
    ({"status": "ok", "limits": [{"percent": 95}]}, False, False, True),                        # capacity window
    ({"status": "ok", "limits": [{"percent": 50}, {"percent": 97, "isExtraUsage": True}]}, False, False, False),  # overage row ignored
    ({"status": "ok", "limits": [{"percent": 89.9}]}, False, False, False),
    ({"status": "unauthorized", "limits": []}, False, False, True),                             # actionable status
    ({"status": "wallet-state-unknown", "limits": []}, False, False, True),
    ({"status": "missing-dependency", "limits": []}, False, False, True),
    ({"status": "timeout", "limits": []}, False, False, False),                                 # transient: no flap
    ({"status": "unauthorized", "limits": [{"percent": 99}]}, True, False, False),              # muted never
    ({"status": "unauthorized", "limits": []}, False, True, False),                             # never-worked suppressed
    ({"status": "missing-cookies", "limits": []}, False, True, False),
    ({"status": "wallet-locked", "limits": []}, False, True, False),
    ({"status": "ok", "limits": [{"percent": 95}]}, False, True, True),                         # live capacity >= 90% still alerts
    (None, False, False, False),
])
def test_needs_attention(provider, muted, never_worked, expected):
    assert _run_js_fn("needsAttention", provider, muted, False, never_worked) is expected
    if not never_worked:
        assert _run_js_fn("needsAttention", provider, muted) is expected


@pytest.mark.parametrize("provider, muted, mtd, budget, expected", [
    ({"status": "ok", "limits": [{"percent": 40}]}, False, 400, 500, False),             # below cap (80%)
    ({"status": "ok", "limits": [{"percent": 40}]}, False, 500, 500, True),              # exact 100%
    ({"status": "ok", "limits": [{"percent": 40}]}, False, 540, 500, True),              # overrun (108%)
    ({"status": "ok", "limits": [{"percent": 40}]}, False, 540, 0, False),               # zero budget disables
    ({"status": "ok", "limits": [{"percent": 40}]}, True, 540, 500, True),               # muted tab still raises on budget overrun
    (None, True, 500, 500, True),                                                        # overrun even without selected provider
])
def test_needs_attention_with_budget_overrun(provider, muted, mtd, budget, expected):
    overrun = _run_js_fn("budgetOverrun", mtd, budget)
    assert _run_js_fn("needsAttention", provider, muted, overrun) is expected


@pytest.mark.parametrize("text, expected", [
    ("Codex app-server error: <a href='https://x'>login</a>", "Codex app-server error: &lt;a href='https://x'&gt;login&lt;/a&gt;"),
    ("R&D budget <img src=http://t/p.png>", "R&amp;D budget &lt;img src=http://t/p.png&gt;"),
    ("$12.00 of $50 this month (24%).", "$12.00 of $50 this month (24%)."),
    (None, ""),
])
def test_escape_notification_markup(text, expected):
    assert _run_js_fn("escapeNotificationMarkup", text) == expected


def test_notifications_escape_body_markup():
    """main.qml must route every notification body through the markup escape."""
    qml = (UI_HELPERS_JS.parent.parent / "main.qml").read_text(encoding="utf-8")
    assert "shellQuote(UIHelpers.escapeNotificationMarkup(formatted.body" in qml
    assert "shellQuote(n.body" not in qml
    assert "shellQuote(formatted.body" not in qml


def test_status_is_bad_is_not_re_inlined_in_qml():
    """lib/ui_helpers.js holds the ONE bad-status set; a QML statusIsBad may only delegate
    to it."""
    import re
    ui = UI_HELPERS_JS.parent.parent
    for qml in sorted(ui.rglob("*.qml")):
        src = qml.read_text(encoding="utf-8")
        m = re.search(r"function statusIsBad\([^)]*\)\s*\{(.*?)\n\s{4}\}", src, re.S)
        if not m:
            continue
        body = m.group(1)
        assert "UIHelpers.statusIsBad(" in body and "case " not in body, (
            f"{qml.name} re-implements statusIsBad instead of delegating to ui_helpers.js")


ALL_BAD_STATUSES = [
    "missing-cookies", "cookie-decrypt-failed", "missing-cli", "missing-dependency", "unauthorized",
    "api-error", "api-empty", "partial", "error", "timeout",
    "wallet-locked", "wallet-state-unknown", "not-running", "no-port",
    "missing-oauth", "oauth-expired", "oauth-unavailable",
]
VALID_RECOVERY_ACTIONS = {"unlock", "signin", "retry", "copy-install", "status-page", "settings"}


@pytest.mark.parametrize("status", ALL_BAD_STATUSES)
def test_recovery_actions_cover_all_bad_statuses(status):
    for provider in ("claude", "codex", "gemini", "antigravity", "grok"):
        actions = _run_js_fn("recoveryActionsFor", status, provider, "")
        assert len(actions) >= 1, (status, provider, actions)
        assert set(actions).issubset(VALID_RECOVERY_ACTIONS), (status, provider, actions)


@pytest.mark.parametrize("status", ["ok", "loading", "idle", "cookies-ready", ""])
def test_recovery_actions_empty_for_healthy_statuses(status):
    assert _run_js_fn("recoveryActionsFor", status, "claude", "") == []


def test_recovery_actions_specific_mappings():
    assert _run_js_fn("recoveryActionsFor", "wallet-locked", "claude", "") == ["unlock", "retry"]
    assert _run_js_fn("recoveryActionsFor", "wallet-state-unknown", "grok", "") == ["unlock", "retry"]
    assert _run_js_fn("recoveryActionsFor", "missing-cookies", "claude", "") == ["signin", "retry"]
    assert _run_js_fn("recoveryActionsFor", "missing-cookies", "grok", "") == ["retry", "settings"]
    assert _run_js_fn("recoveryActionsFor", "cookie-decrypt-failed", "claude", "") == ["retry", "settings"]
    assert _run_js_fn("recoveryActionsFor", "unauthorized", "codex", "terminal") == ["copy-install", "retry"]
    assert _run_js_fn("recoveryActionsFor", "unauthorized", "codex", "") == ["signin", "retry"]
    assert _run_js_fn("recoveryActionsFor", "missing-dependency", "claude", "") == ["copy-install", "retry"]
    assert _run_js_fn("recoveryActionsFor", "missing-cli", "codex", "") == ["copy-install", "retry"]
    assert _run_js_fn("recoveryActionsFor", "not-running", "antigravity", "") == ["retry", "settings"]
    assert _run_js_fn("recoveryActionsFor", "timeout", "claude", "") == ["retry", "status-page"]
    assert _run_js_fn("recoveryActionsFor", "api-error", "gemini", "") == ["retry", "status-page"]
    assert _run_js_fn("recoveryActionsFor", "api-empty", "claude", "", "claude-statusline") == ["retry", "settings"]
    assert _run_js_fn("recoveryActionsFor", "api-empty", "claude", "", "browser-api") == ["retry", "status-page"]
    assert _run_js_fn("recoveryActionsFor", "api-empty", "claude", "") == ["retry", "status-page"]
    assert _run_js_fn("recoveryActionsFor", "not-running", "claude", "", "claude-statusline") == ["retry", "settings"]
    assert _run_js_fn("recoveryActionsFor", "unauthorized", "grok", "terminal", "grok-billing-api") == ["retry", "settings"]


def test_recovery_actions_cookie_mode_manual_and_backward_compat():
    # Manual cookie mode switches missing-cookies and unauthorized to Open Settings + Retry.
    assert _run_js_fn("recoveryActionsFor", "missing-cookies", "claude", "", "", "manual") == ["settings", "retry"]
    assert _run_js_fn("recoveryActionsFor", "unauthorized", "claude", "", "", "manual") == ["settings", "retry"]
    assert _run_js_fn("recoveryActionsFor", "missing-cookies", "codex", "", "", "manual") == ["settings", "retry"]
    assert _run_js_fn("recoveryActionsFor", "unauthorized", "gemini", "", "", "manual") == ["settings", "retry"]
    # Omitting cookieMode or passing non-manual modes preserves browser Sign in + Retry.
    assert _run_js_fn("recoveryActionsFor", "missing-cookies", "claude", "", "") == ["signin", "retry"]
    assert _run_js_fn("recoveryActionsFor", "unauthorized", "claude", "", "") == ["signin", "retry"]
    for mode in ("", "auto", "provider-pin", "global-default", "none"):
        assert _run_js_fn("recoveryActionsFor", "missing-cookies", "claude", "", "", mode) == ["signin", "retry"]
        assert _run_js_fn("recoveryActionsFor", "unauthorized", "claude", "", "", mode) == ["signin", "retry"]
    # Other statuses are unaffected by manual cookie mode.
    assert _run_js_fn("recoveryActionsFor", "timeout", "claude", "", "", "manual") == ["retry", "status-page"]
    assert _run_js_fn("recoveryActionsFor", "wallet-locked", "claude", "", "", "manual") == ["unlock", "retry"]


def test_install_command_for():
    dep_cmd = _run_js_fn("installCommandFor", "missing-dependency", "claude")
    assert "python-gobject" in dep_cmd and "python3-gi" in dep_cmd and "python3-gobject" in dep_cmd
    assert "codex login" in _run_js_fn("installCommandFor", "missing-cli", "codex")
    assert _run_js_fn("installCommandFor", "unauthorized", "codex") == "codex login"
    assert _run_js_fn("installCommandFor", "timeout", "claude") == ""


def test_build_diagnostics_payload_keeps_safe_metadata_only():
    telemetry = {
        "ok": True,
        "timestamp": "2026-03-15T14:22:08-04:00",
        "diagnostics": {"fatal": "connection timed out", "neverWorked": ["gemini"]},
        "providers": {
            "claude": {
                "status": "timeout",
                "source": "browser",
                "message": "Timed out",
                "stale": True,
                "fetchedAt": "2026-03-15T14:00:00Z",
                "tier": "Pro",
                "limits": [{"label": "Session", "percent": 40}],
                "cookies": "secret_session_cookie",
                "token": "sk-ant-secret",
            }
        },
    }
    payload = _run_js_fn(
        "buildDiagnosticsPayload", telemetry, "refresh failed details", "permission denied", "claude"
    )
    assert payload["ok"] is True
    assert payload["selectedProvider"] == "claude"
    assert payload["lastError"] == "refresh failed details"
    assert payload["configError"] == "permission denied"
    assert payload["diagnostics"] == telemetry["diagnostics"]
    claude = payload["providers"]["claude"]
    assert claude["status"] == "timeout"
    assert claude["limitCount"] == 1
    assert "cookies" not in claude and "token" not in claude
    serialized = json.dumps(payload)
    assert "secret_session_cookie" not in serialized and "sk-ant-secret" not in serialized


def test_local_iso_date():
    import datetime as dt
    # Noon local time cannot shift across a calendar boundary in any timezone.
    noon = dt.datetime(2026, 4, 5, 12, 0, 0).timestamp() * 1000
    assert _run_js_fn("localIsoDate", noon) == "2026-04-05"
    assert _run_js_fn("localIsoDate", "not-a-date") == ""


@pytest.mark.parametrize("iso, expected", [
    ("2026-04-01", "1"),
    ("2026-04-09", "9"),
    ("2026-04-15", "15"),
    ("2026-12-31", "31"),
    ("2026-12-31T23:59:59Z", "31"),
    ("2026-04-00", ""),
    ("2026-04-32", ""),
    ("", ""),
    (None, ""),
    ("invalid", ""),
])
def test_iso_day_number(iso, expected):
    assert _run_js_fn("isoDayNumber", iso) == expected


@pytest.mark.parametrize("cell, today_iso, expected", [
    ({"date": "2026-04-14", "inMonth": True}, "2026-04-15", "past"),
    ({"date": "2026-04-15", "inMonth": True}, "2026-04-15", "today"),
    ({"date": "2026-04-16", "inMonth": True}, "2026-04-15", "future"),
    # Midnight rollover: advancing today_iso shifts yesterday to past and new day to today.
    ({"date": "2026-04-15", "inMonth": True}, "2026-04-16", "past"),
    ({"date": "2026-04-16", "inMonth": True}, "2026-04-16", "today"),
    # Out-of-month padding cells always classify as "out".
    ({"date": "2026-03-31", "inMonth": False}, "2026-04-15", "out"),
    ({"date": "2026-05-01"}, "2026-04-15", "out"),
    (None, "2026-04-15", "out"),
    # Missing or malformed dates fall back safely to "past".
    ({"date": "", "inMonth": True}, "2026-04-15", "past"),
    ({"date": "2026-04-15", "inMonth": True}, "", "past"),
])
def test_month_cell_temporal_state(cell, today_iso, expected):
    assert _run_js_fn("monthCellTemporalState", cell, today_iso) == expected


def test_provider_primary_limit_and_worst_percent():
    prov = {
        "limits": [
            {"label": "Weekly", "percent": 40},
            {"label": "Session", "percent": 68},
            {"label": "Credits", "percent": 99, "isExtraUsage": True},
        ]
    }
    assert _run_js_fn("providerPrimaryLimit", prov)["label"] == "Session"
    assert _run_js_fn("providerWorstPercent", prov) == 68
    weekly_only = {"limits": [{"label": "Weekly", "percent": 19}]}
    assert _run_js_fn("providerPrimaryLimit", weekly_only)["label"] == "Weekly"
    assert _run_js_fn("providerPrimaryLimit", {"limits": []}) is None


def test_highest_pressure_provider_key_respects_mute_and_custom_order():
    providers = {
        "claude": {"status": "ok", "limits": [{"label": "Session", "percent": 68}]},
        "codex": {"status": "ok", "limits": [{"label": "Session", "percent": 84}]},
        "gemini": {"status": "ok", "limits": [{"label": "Session", "percent": 84}]},
        "grok": {"status": "ok", "limits": [{"label": "Weekly", "percent": 95}]},
    }
    # Highest non-muted wins.
    assert _run_js_fn("highestPressureProviderKey", providers, ["claude", "codex", "gemini", "grok"], []) == "grok"
    # Muted provider is skipped; ties break by custom enabled order.
    assert _run_js_fn("highestPressureProviderKey", providers, ["claude", "gemini", "codex", "grok"], ["grok"]) == "gemini"
    assert _run_js_fn("highestPressureProviderKey", providers, ["claude", "codex", "gemini", "grok"], ["grok"]) == "codex"
    # All muted falls back to first enabled provider.
    assert _run_js_fn("highestPressureProviderKey", providers, ["claude", "codex"], ["claude", "codex"]) == "claude"


def test_any_needs_attention_and_any_status_bad():
    providers = {
        "claude": {"status": "ok", "limits": [{"label": "Session", "percent": 50}]},
        "codex": {"status": "ok", "limits": [{"label": "Session", "percent": 92}]},
        "gemini": {"status": "unauthorized", "limits": []},
        "grok": {"status": "timeout", "limits": []},
    }
    assert _run_js_fn("anyNeedsAttention", providers, ["claude", "codex"], []) is True
    assert _run_js_fn("anyNeedsAttention", providers, ["claude", "codex"], ["codex"]) is False
    assert _run_js_fn("anyNeedsAttention", providers, ["claude", "gemini"], []) is True
    assert _run_js_fn("anyNeedsAttention", providers, ["claude", "grok"], []) is False
    assert _run_js_fn("anyStatusBad", providers, ["claude", "grok"], []) is True
    assert _run_js_fn("anyStatusBad", providers, ["claude", "grok"], ["grok"]) is False
    assert _run_js_fn("anyStatusBad", providers, ["claude", "codex"], []) is False


def test_all_tab_ignores_never_worked_providers():
    providers = {
        "claude": {"status": "ok", "limits": [{"label": "Session", "percent": 50}]},
        "gemini": {"status": "unauthorized", "limits": []},
    }
    assert _run_js_fn("anyNeedsAttention", providers, ["claude", "gemini"], [], False, ["gemini"]) is False
    assert _run_js_fn("anyStatusBad", providers, ["claude", "gemini"], [], ["gemini"]) is False


def test_has_active_incident():
    assert _run_js_fn("hasActiveIncident", {"incident": {"title": "Elevated API errors on Claude"}}) is True
    assert _run_js_fn("hasActiveIncident", {"incident": {"title": "   "}}) is False
    assert _run_js_fn("hasActiveIncident", {"incident": {"title": ""}}) is False
    assert _run_js_fn("hasActiveIncident", {"incident": None}) is False
    assert _run_js_fn("hasActiveIncident", {"status": "ok"}) is False
    assert _run_js_fn("hasActiveIncident", None) is False


def test_any_status_bad_includes_active_incidents_and_respects_exclusions():
    providers = {
        "claude": {
            "status": "ok",
            "limits": [{"label": "Session", "percent": 68}],
            "incident": {"title": "Elevated API errors on Claude"},
        },
        "codex": {"status": "ok", "limits": [{"label": "Session", "percent": 42}]},
    }
    assert _run_js_fn("anyStatusBad", providers, ["codex", "claude"], [], []) is True
    assert _run_js_fn("anyStatusBad", providers, ["codex", "claude"], ["claude"], []) is False
    assert _run_js_fn("anyStatusBad", providers, ["codex", "claude"], [], ["claude"]) is False
    assert _run_js_fn("anyStatusBad", providers, ["codex"], [], []) is False


def test_status_label_key_maps_every_bad_status_and_excludes_healthy():
    bad_statuses = [
        "missing-cookies", "cookie-decrypt-failed", "missing-dependency", "missing-cli",
        "unauthorized", "api-error", "api-empty", "partial", "error", "timeout",
        "wallet-locked", "wallet-state-unknown", "not-running", "no-port",
        "missing-oauth", "oauth-expired", "oauth-unavailable",
    ]
    for status in bad_statuses:
        key = _run_js_fn("statusLabelKey", status)
        assert isinstance(key, str) and len(key) > 0, f"missing statusLabelKey for {status}"
    for healthy in ("ok", "loading", "idle", "cookies-ready", "", "unknown"):
        assert _run_js_fn("statusLabelKey", healthy) == ""


def test_all_ai_totals_matches_scalar_cost_month_to_date_and_legacy_buckets():
    legacy = {
        "claude": {
            "label": "Claude",
            "accentColor": "#d97757",
            "costSummary": {
                "cost30d": 120.0,
                "monthlyTokenUsage": [
                    {"inMonth": False, "cost": 40.0},
                    {"inMonth": True, "cost": 55.0},
                    {"inMonth": True, "cost": 25.0},
                ],
            },
        },
        "codex": {
            "label": "Codex",
            "accentColor": "#5b9cf6",
            "costSummary": {
                "cost30d": 60.0,
                "monthlyTokenUsage": [
                    {"inMonth": True, "cost": 20.0},
                ],
            },
        },
    }
    scalar_only = {
        "claude": {
            "label": "Claude",
            "accentColor": "#d97757",
            "costSummary": {"cost30d": 120.0, "costMonthToDate": 80.0},
        },
        "codex": {
            "label": "Codex",
            "accentColor": "#5b9cf6",
            "costSummary": {"cost30d": 60.0, "costMonthToDate": 20.0},
        },
    }
    res_legacy = _run_js_fn("allAiTotals", legacy, ["claude", "codex"], 200.0)
    res_scalar = _run_js_fn("allAiTotals", scalar_only, ["claude", "codex"], 200.0)
    assert res_scalar["mtd"] == res_legacy["mtd"] == 100.0
    assert res_scalar["m30"] == res_legacy["m30"] == 180.0
    assert [(e["key"], e["mtd"], e["sharePct"]) for e in res_scalar["entries"]] == [
        (e["key"], e["mtd"], e["sharePct"]) for e in res_legacy["entries"]
    ]
    assert [(e["key"], e["sharePct"]) for e in res_scalar["entries"]] == [("claude", 40), ("codex", 10)]


def test_main_qml_single_parse_and_shallow_config_copy():
    import re

    main_qml = (Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "ui" / "main.qml").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", main_qml, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)

    def _extract_block(src: str, start_brace: int) -> str:
        depth, i = 1, start_brace + 1
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        return src[start_brace + 1:i - 1]

    # telemetryWithConfig must use shallow copy, never JSON.parse(JSON.stringify(...)).
    m = re.search(r"function\s+telemetryWithConfig\s*\([^)]*\)\s*\{", code)
    assert m, "telemetryWithConfig not found in main.qml"
    body = _extract_block(code, m.end() - 1)
    assert "JSON.parse(JSON.stringify(" not in body
    assert "Object.assign(" in body

    # parseBackendResponse calls JSON.parse(stdout) once.
    m = re.search(r"function\s+parseBackendResponse\s*\([^)]*\)\s*\{", code)
    assert m, "parseBackendResponse not found in main.qml"
    parse_body = _extract_block(code, m.end() - 1)
    assert parse_body.count("JSON.parse(") == 1

    # executable and configExecutable handlers delegate to parseBackendResponse and never re-parse stdout.
    for ds_id in ("executable", "configExecutable"):
        m = re.search(rf"Plasma5Support\.DataSource\s*\{{[^}}]*id:\s*{ds_id}\b", code)
        assert m, f"DataSource {ds_id} not found"
        ds_body = _extract_block(code, code.index("{", m.start()))
        assert "root.parseBackendResponse(" in ds_body
        assert "JSON.parse(" not in ds_body

    # Periodic refresh and cold-start snapshot pass --omit-charts, and chartLoader uses --chart-history.
    assert "--omit-charts" in code
    assert "--chart-history" in code
    assert re.search(r"id:\s*chartLoader\b", code)


def test_bad_status_provider_keys_and_any_status_bad_delegation():
    providers = {
        "claude": {"status": "ok", "limits": [{"label": "Session", "percent": 80}]},
        "gemini": {"status": "unauthorized", "limits": []},
        "grok": {"status": "timeout", "limits": []},
        "codex": {"status": "wallet-locked", "limits": []},
    }
    assert _run_js_fn("badStatusProviderKeys", providers, ["claude", "grok", "gemini", "codex"], [], []) == [
        "grok", "gemini", "codex",
    ]
    assert _run_js_fn("badStatusProviderKeys", providers, ["claude", "grok", "gemini", "codex"], ["grok"], ["codex"]) == [
        "gemini",
    ]
    assert _run_js_fn("badStatusProviderKeys", providers, ["claude"], [], []) == []
    assert _run_js_fn("badStatusProviderKeys", None, ["claude", "gemini"], [], []) == []
    assert _run_js_fn("badStatusProviderKeys", providers, ["", "missing", "gemini"], [], []) == ["gemini"]

    src = UI_HELPERS_JS.read_text(encoding="utf-8")
    import re
    m = re.search(r"function anyStatusBad\([^)]*\)\s*\{(.*?)\n\}", src, re.S)
    assert m and "badStatusProviderKeys(" in m.group(1)


def test_cost_history_lru_cache_eviction_and_current_period_bypass():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; QML UI helpers test skipped")

    script = """
    const h = require(process.argv[1]);
    const today = "2026-06-15";
    const key = h.costHistoryCacheKey("claude", "month", "2026-05-01");

    // 1. Capacity 32 with true LRU eviction (touching oldest promotes it to MRU).
    const cache = h.createCostHistoryCache(32);
    for (let i = 0; i < 32; ++i) {
        const d = h.stepPeriodDate("2026-06-14", "day", -i);
        const ok = h.costHistoryCacheSet(cache, {
            ok: true, provider: "claude", mode: "day", date: d, buckets: [{ hour: 0, tokens: i }]
        }, today);
        if (!ok) throw new Error("expected insert to succeed for " + d);
    }
    const oldestDate = h.stepPeriodDate("2026-06-14", "day", 0);
    const secondOldestDate = h.stepPeriodDate("2026-06-14", "day", -1);
    const touched = h.costHistoryCacheGet(cache, "claude", "day", oldestDate, today);

    // Insert 33rd and 34th entries -> should evict secondOldestDate and third oldest, NOT oldestDate.
    const d33 = h.stepPeriodDate("2026-06-14", "day", -32);
    const d34 = h.stepPeriodDate("2026-06-14", "day", -33);
    h.costHistoryCacheSet(cache, { ok: true, provider: "claude", mode: "day", date: d33, buckets: [] }, today);
    h.costHistoryCacheSet(cache, { ok: true, provider: "claude", mode: "day", date: d34, buckets: [] }, today);

    const sizeAfter34 = cache.order.length;
    const entryCountAfter34 = Object.keys(cache.entries).length;
    const oldestStillPresent = h.costHistoryCacheGet(cache, "claude", "day", oldestDate, today) !== null;
    const secondOldestEvicted = h.costHistoryCacheGet(cache, "claude", "day", secondOldestDate, today) === null;

    // 2. Current-period bypass and eviction (day, week, month) + non-ok rejection.
    const storedTodayDay = h.costHistoryCacheSet(cache, {
        ok: true, provider: "claude", mode: "day", date: today, buckets: []
    }, today);
    const storedCurrentMonth = h.costHistoryCacheSet(cache, {
        ok: true, provider: "claude", mode: "month", date: "2026-06-01", buckets: []
    }, today);
    const storedFutureWeek = h.costHistoryCacheSet(cache, {
        ok: true, provider: "claude", mode: "week", date: "2026-06-20", buckets: []
    }, today);
    const storedNotOk = h.costHistoryCacheSet(cache, {
        ok: false, provider: "claude", mode: "day", date: "2026-01-01", buckets: []
    }, today);

    // Simulate midnight rollover / stale entry already in cache for a now-current period:
    // get() must bypass AND evict it.
    const rolloverKey = h.costHistoryCacheKey("codex", "month", "2026-06-01");
    cache.entries[rolloverKey] = { ok: true, provider: "codex", mode: "month", date: "2026-06-01", buckets: [] };
    cache.order.push(rolloverKey);
    const rolloverGet = h.costHistoryCacheGet(cache, "codex", "month", "2026-06-01", today);
    const rolloverEvicted = !Object.prototype.hasOwnProperty.call(cache.entries, rolloverKey)
        && cache.order.indexOf(rolloverKey) < 0;

    console.log(JSON.stringify({
        key,
        touchedDate: touched && touched.date,
        sizeAfter34,
        entryCountAfter34,
        oldestStillPresent,
        secondOldestEvicted,
        storedTodayDay,
        storedCurrentMonth,
        storedFutureWeek,
        storedNotOk,
        rolloverGet,
        rolloverEvicted,
    }));
    """
    proc = subprocess.run([node, "-e", script, str(UI_HELPERS_JS)], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout.strip())
    assert res["key"] == "claude|month|2026-05-01"
    assert res["touchedDate"] == "2026-06-14"
    assert res["sizeAfter34"] == 32
    assert res["entryCountAfter34"] == 32
    assert res["oldestStillPresent"] is True
    assert res["secondOldestEvicted"] is True
    assert res["storedTodayDay"] is False
    assert res["storedCurrentMonth"] is False
    assert res["storedFutureWeek"] is False
    assert res["storedNotOk"] is False
    assert res["rolloverGet"] is None
    assert res["rolloverEvicted"] is True


def test_changed_cookie_source_providers():
    # Single provider pinned from auto.
    prev = {"cookieSources": {"claude": "auto", "gemini": "auto", "codex": "auto"}}
    nxt = {"cookieSources": {"claude": {"browser": "Chrome", "profile": "Profile 1"}, "gemini": "auto", "codex": "auto"}}
    assert _run_js_fn("changedCookieSourceProviders", prev, nxt) == ["claude"]

    # Switching a pinned provider back to auto.
    assert _run_js_fn("changedCookieSourceProviders", nxt, prev) == ["claude"]

    # Multiple providers changed at once.
    nxt_multi = {
        "cookieSources": {
            "claude": {"browser": "Chrome", "profile": "Profile 2"},
            "gemini": {"browser": "Firefox", "profile": "default-release"},
            "codex": "auto",
        }
    }
    assert _run_js_fn("changedCookieSourceProviders", prev, nxt_multi) == ["claude", "gemini"]

    # Unrelated config change (identical cookieSources) -> empty list.
    assert _run_js_fn("changedCookieSourceProviders", prev, {"panelDisplayMode": "cost", **prev}) == []

    # Missing previous config with all-auto next config -> empty list; non-auto -> detected.
    assert _run_js_fn("changedCookieSourceProviders", None, prev) == []
    assert _run_js_fn("changedCookieSourceProviders", None, nxt) == ["claude"]


def test_format_period_csv_empty_suppression_and_aggregate_archive():
    # Empty buckets (or month buckets with no in-month cells) suppress header-only CSV.
    assert _run_js_fn("formatPeriodCsv", "claude", "day", [], "2026-03-05") == ""
    assert _run_js_fn("formatPeriodCsv", "claude", "week", None, "2026-03-05") == ""
    assert _run_js_fn(
        "formatPeriodCsv",
        "claude",
        "month",
        [{"date": "2026-02-28", "inMonth": False, "tokens": 99, "cost": 1.0}],
        "2026-03-01",
    ) == ""
    # Aggregate summary with zero totals still suppresses header-only CSV.
    assert _run_js_fn(
        "formatPeriodCsv",
        "claude",
        "day",
        [],
        "2026-03-05",
        {"totalTokens": 0, "totalCost": 0},
    ) == ""

    # Aggregate-only archived day emits header + single YYYY-MM-DD summary row.
    day_csv = _run_js_fn(
        "formatPeriodCsv",
        "claude",
        "day",
        [],
        "2026-01-18",
        {"totalTokens": 30000, "totalCost": 3.0},
    )
    assert day_csv == "date,provider,tokens,cost_usd\r\n2026-01-18,claude,30000,3.000000\r\n"

    # Aggregate-only archived v1 month emits header + single YYYY-MM summary row.
    month_csv = _run_js_fn(
        "formatPeriodCsv",
        "antigravity",
        "month",
        [],
        "2026-01-15",
        {"totalTokens": 50000, "totalCost": 4.5},
    )
    assert month_csv == "date,provider,tokens,cost_usd\r\n2026-01,antigravity,50000,4.500000\r\n"


@pytest.mark.parametrize("limit_or_key, fallback, expected", [
    ({"labelKey": "session", "label": "Custom"}, None, "Session"),
    ({"labelKey": "weekly", "label": "Custom"}, None, "Weekly"),
    ({"labelKey": "plan", "label": "Custom"}, None, "Plan"),
    ({"labelKey": "credits", "label": "Custom"}, None, "Credits"),
    ({"labelKey": "on-demand", "label": "Custom"}, None, "On-demand"),
    ({"label": "Session"}, None, "Session"),
    ({"label": "Spark"}, None, "Spark"),
    ("weekly", "Fallback", "Weekly"),
    ("", "On-demand", "On-demand"),
    ("", "Sonnet", "Sonnet"),
    (None, None, ""),
    (None, "Credits", "Credits"),
])
def test_localized_limit_label(limit_or_key, fallback, expected):
    assert _run_js_fn("localizedLimitLabel", limit_or_key, fallback) == expected
    if fallback is None:
        assert _run_js_fn("localizedLimitLabel", limit_or_key) == expected


@pytest.mark.parametrize("limit_or_key, fallback, expected", [
    ({"sublabelKey": "5-hour", "sublabel": "Custom"}, None, "5-hour"),
    ({"sublabelKey": "weekly", "sublabel": "Custom"}, None, "Weekly"),
    ({"sublabel": "5-hour"}, None, "5-hour"),
    ({"sublabel": "Weekly"}, None, "Weekly"),
    ({"sublabel": "Claude Code 80% · Chats 15%"}, None, "Claude Code 80% · Chats 15%"),
    ("5-hour", None, "5-hour"),
    ("weekly", None, "Weekly"),
    ("", "Weekly", "Weekly"),
    ("", "Claude · GPT", "Claude · GPT"),
    (None, None, ""),
])
def test_localized_limit_sublabel(limit_or_key, fallback, expected):
    assert _run_js_fn("localizedLimitSublabel", limit_or_key, fallback) == expected
    if fallback is None:
        assert _run_js_fn("localizedLimitSublabel", limit_or_key) == expected


@pytest.mark.parametrize("provider, key, label, opts, expected", [
    ("claude", "no-usage-data", "Claude", None, "No usage data"),
    ("claude", "missing-cookies", "Claude", None, "No matching browser cookies"),
    ("claude", "timeout", "Claude", None, "Claude request timed out"),
    ("codex", "unreachable", None, None, "Couldn't reach Codex"),
    ("claude", "unauthorized", "Claude", None, "Claude session expired — sign in to claude.ai in your browser"),
    ("gemini", "google-signed-out", "Gemini", None, "Google session signed out — sign in to gemini.google.com in your browser"),
    ("claude", "service-unavailable", "Claude", None, "Claude usage service is temporarily unavailable"),
    ("gemini", "page-empty", "Gemini", None, "Couldn't read Gemini usage from the page"),
    ("claude", "parse-error", "Claude", None, "Couldn't read Claude usage response"),
    ("claude", "no-usage-limits", "Claude", None, "Claude didn't return any usage limits"),
    ("claude", "request-rejected", "Claude", None, "Claude usage service rejected the request"),
    ("grok", "wallet-locked", "Grok", None, "KWallet is locked — unlock it to read the Grok Bot sign-in"),
    ("grok", "wallet-locked", "Grok", {"secretServiceKeyring": True}, "Desktop keyring is locked — unlock it to read the Grok Bot sign-in"),
    ("grok", "wallet-state-unknown", "Grok", None, "KWallet couldn't be checked, so the Grok Bot sign-in is unreadable"),
    ("grok", "wallet-state-unknown", "Grok", {"secretServiceKeyring": True}, "Desktop keyring couldn't be checked, so the Grok Bot sign-in is unreadable"),
    ("claude", "wallet-locked", "Claude", None, "KWallet is locked — unlock it to read browser cookies"),
    ("gemini", "wallet-locked", "Gemini", {"secretServiceKeyring": True}, "Desktop keyring is locked — unlock it to read browser cookies"),
    ("codex", "wallet-state-unknown", "Codex", None, "KWallet couldn't be checked, so browser cookies are unreadable"),
    ("claude", "wallet-state-unknown", "Claude", {"secretServiceKeyring": True}, "Desktop keyring couldn't be checked, so browser cookies are unreadable"),
    ("claude", "missing-dependency", "Claude", None, "System keyring tools aren't installed, so TallyBar can't read your browser cookies."),
    ("grok", "missing-dependency", "Grok", None, "System keyring tools aren't installed, so TallyBar can't read your Grok Bot sign-in."),
    ("claude", "cookie-decrypt-failed", "Claude", None, "Browser cookies couldn't be decrypted — check your keyring and browser profile, then retry."),
    ("gemini", "cookie-collection-timeout", "Gemini", None, "Browser cookie collection timed out — try again in a moment."),
    ("codex", "cookie-collection-error", "Codex", None, "Browser cookies couldn't be read this refresh — try again in a moment."),
    ("copilot", "network-skipped", "Copilot", None, "Network skipped (--no-network)"),
    ("grok", "grok-not-set-up", "Grok", None, "Grok Build isn't set up yet — install and sign in to Grok Build to see usage."),
    ("grok", "grok-not-authenticated", "Grok", None, "Grok Build installed but not authenticated"),
    ("grok", "grok-cli-expired", "Grok", None, "Grok CLI sign-in expired — run grok in a terminal to renew it"),
    ("grok", "grok-live-billing-error", "Grok", None, "Couldn't read live Grok billing usage"),
    ("grok", "grok-no-recent-usage", "Grok", None, "No recent Grok Build usage yet."),
    ("grok", "grok-signed-in-no-usage", "Grok", None, "Signed in to Grok Build, but no recent usage was found yet."),
    ("grok", "grok-sign-in-required", "Grok", None, "Sign in to Grok Build to see your usage."),
    ("grok", "grok-unreadable-usage", "Grok", None, "Couldn't read recent Grok Build usage — try again after your next session."),
    ("grok", "grok-bot-not-signed-in", "Grok", None, "Open Grok Bot and sign in to see its weekly usage"),
    ("grok", "grok-bot-sign-in-again", "Grok", None, "Grok Bot rejected its saved sign-in — open Grok Bot and sign in again"),
    ("grok", "grok-bot-undecryptable", "Grok", None, "Couldn't decrypt the Grok Bot sign-in"),
    ("grok", "grok-bot-store-error", "Grok", None, "Couldn't read Grok Bot's sign-in store"),
    ("grok", "grok-bot-pooled-allowance", "Grok", None, "This account uses your team's pooled Grok Bot allowance"),
    ("grok", "grok-bot-no-weekly", "Grok", None, "Grok Bot reported no weekly usage figure for this account"),
    ("copilot", "rate-limited", "Copilot", None, "Copilot API rate limited"),
    ("cursor", "no-local-credentials", "Cursor", None, "No local Cursor credentials found"),
    ("claude", "claude-oauth-expired", "Claude", None, "Claude Code sign-in expired — open Claude Code to renew it"),
    ("claude", "claude-statusline-missing", "Claude", None, "No Claude Code statusLine capture found — configure the hook in Settings and run Claude Code."),
    ("claude", "claude-statusline-invalid-timestamp", "Claude", None, "Claude Code statusLine capture has no valid timestamp — run Claude Code to refresh it."),
    ("claude", "claude-statusline-expired", "Claude", None, "Claude Code statusLine capture has expired — run Claude Code to refresh it."),
    ("claude", "claude-statusline-reset", "Claude", None, "Claude Code statusLine windows have reset — run Claude Code to refresh them."),
    ("codex", "codex-not-installed", "Codex", None, "Codex CLI not installed — install it, then run codex login."),
    ("codex", "codex-signed-out", "Codex", None, "Not signed in to Codex — run codex login in a terminal."),
    ("codex", "codex-api-key-sign-in", "Codex", None, "Codex is signed in with an API key, which has no plan limits — run codex login in a terminal to sign in with ChatGPT."),
    ("codex", "codex-cli-error", "Codex", None, "Couldn't read usage from Codex CLI"),
    ("codex", "codex-cli-unreachable", "Codex", None, "Couldn't reach Codex CLI"),
    ("copilot", "copilot-unauthorized", "Copilot", None, "GitHub Copilot sign-in was rejected — sign in again in your editor or run gh auth login."),
    ("cursor", "cursor-unauthorized", "Cursor", None, "Cursor sign-in was rejected — open Cursor and sign in again."),
    ("antigravity", "antigravity-no-saved-sign-in", "Antigravity", None, "No saved Antigravity sign-in found"),
    ("antigravity", "antigravity-sign-in-incomplete", "Antigravity", None, "Antigravity sign-in is incomplete — open Antigravity or sign in again."),
    ("antigravity", "antigravity-sign-in-expired", "Antigravity", None, "Antigravity sign-in expired — open Antigravity or sign in again."),
    ("antigravity", "antigravity-unauthorized", "Antigravity", None, "Antigravity sign-in was rejected — sign in again to restore usage."),
    ("antigravity", "antigravity-sign-in-unavailable", "Antigravity", None, "Antigravity sign-in isn't available — sign in again to restore usage."),
    ("antigravity", "antigravity-partial-unavailable", "Antigravity", None, "Full Antigravity session limits are temporarily unavailable — try again soon."),
    ("antigravity", "antigravity-not-installed", "Antigravity", None, "Antigravity isn't installed — install the app or the agy CLI from antigravity.google."),
    ("antigravity", "antigravity-not-running", "Antigravity", None, "Antigravity isn't running — open the app or run agy to read live usage."),
    ("antigravity", "antigravity-connecting", "Antigravity", None, "Antigravity is running, but TallyBar couldn't connect to it yet. Wait a moment and retry."),
    ("antigravity", "antigravity-no-response", "Antigravity", None, "Antigravity didn't respond with usage data. Try again in a moment."),
    ("claude", "unknown-key", "Claude", None, ""),
    (None, None, None, None, ""),
    ("claude", "", "Claude", None, ""),
])
def test_localized_message_key(provider, key, label, opts, expected):
    assert _run_js_fn("localizedMessageKey", provider, key, label, None, opts) == expected


@pytest.mark.parametrize("status, expected_default, expected_lower", [
    ("missing-cookies", "Sign-in needed", "sign-in needed"),
    ("unauthorized", "Sign-in needed", "sign-in needed"),
    ("missing-oauth", "Sign-in needed", "sign-in needed"),
    ("oauth-expired", "Sign-in needed", "sign-in needed"),
    ("oauth-unavailable", "Sign-in needed", "sign-in needed"),
    ("wallet-locked", "KWallet locked", "KWallet locked"),
    ("wallet-state-unknown", "KWallet locked", "KWallet locked"),
    ("cookie-decrypt-failed", "Cookie error", "cookie error"),
    ("missing-dependency", "Keyring tools missing", "keyring tools missing"),
    ("not-running", "Not running", "not running"),
    ("no-port", "Not running", "not running"),
    ("missing-cli", "Not installed", "not installed"),
    ("timeout", "Timed out", "timed out"),
    ("api-error", "Unavailable", "unavailable"),
    ("error", "Unavailable", "unavailable"),
    ("partial", "Unavailable", "unavailable"),
    ("api-empty", "No usage data", "no usage data"),
    ("idle", "No usage data", "no usage data"),
    ("ok", "", "unavailable"),
    ("", "", "unavailable"),
    (None, "", "unavailable"),
])
def test_localized_status_label_all_statuses(status, expected_default, expected_lower):
    assert _run_js_fn("localizedStatusLabel", status) == expected_default
    assert _run_js_fn("localizedStatusLabel", status, {"lowercase": True}) == expected_lower


def test_localized_status_label_options():
    assert _run_js_fn("localizedStatusLabel", "wallet-locked", {"keyringName": "Secret Service"}) == "Secret Service locked"
    assert _run_js_fn("localizedStatusLabel", "wallet-state-unknown", {"keyringName": "KWallet / Secret Service"}) == "KWallet / Secret Service locked"
    assert _run_js_fn("localizedStatusLabel", "wallet-locked", {"secretServiceKeyring": True}) == "Keyring locked"
    assert _run_js_fn("localizedStatusLabel", "wallet-locked", {"secretServiceKeyring": True, "lowercase": True}) == "keyring locked"
    assert _run_js_fn("localizedStatusLabel", "cookie-decrypt-failed", {"detailedCookieError": True}) == "Cookie decrypt failed"


def test_qml_localization_wrappers_delegate_to_ui_helpers():
    import re

    ui = UI_HELPERS_JS.parent.parent
    checks = [
        ("main.qml", "localizedLimitLabel", "UIHelpers.localizedLimitLabel("),
        ("main.qml", "localizedStatusKey", "UIHelpers.localizedMessageKey("),
        ("FullRepresentation.qml", "localizedLimitLabel", "UIHelpers.localizedLimitLabel("),
        ("FullRepresentation.qml", "localizedLimitSublabel", "UIHelpers.localizedLimitSublabel("),
        ("FullRepresentation.qml", "localizedMessageKey", "UIHelpers.localizedMessageKey("),
        ("FullRepresentation.qml", "overviewStatusCue", "UIHelpers.localizedStatusLabel("),
        ("CompactRepresentation.qml", "statusTextFor", "UIHelpers.localizedStatusLabel("),
    ]
    for filename, fn_name, expected_call in checks:
        src = (ui / filename).read_text(encoding="utf-8")
        m = re.search(rf"function\s+{fn_name}\s*\([^)]*\)\s*\{{(.*?)\n\s{{4}}\}}", src, re.S)
        assert m, f"{fn_name} not found in {filename}"
        body = m.group(1)
        assert expected_call in body, f"{filename}:{fn_name} must delegate to {expected_call}"
        assert "switch (" not in body and "case " not in body, (
            f"{filename}:{fn_name} re-inlines a localization switch instead of delegating to ui_helpers.js"
        )


def test_manual_cookie_ui_helpers_source_status_and_validation():
    telemetry = {
        "config": {
            "cookieSources": {"claude": "manual", "gemini": "auto"},
            "manualCookieStatus": {
                "claude": {
                    "configured": True,
                    "cookieCount": 2,
                    "updatedAt": "2026-12-10T23:00:00Z",
                },
                "gemini": {"configured": False, "cookieCount": 0, "updatedAt": ""},
            },
        },
        "diagnostics": {
            "browser": {
                "availableStores": [
                    {"browser": "Chrome", "profile": "Default", "displayName": "Default"},
                ],
            },
        },
    }
    assert _run_js_fn("cookieSourceForProvider", telemetry, "claude") == "manual"
    assert _run_js_fn("cookieSourceForProvider", telemetry, "gemini") == "auto"
    assert _run_js_fn("resolveCookieHintTarget", telemetry, "claude") is None
    assert _run_js_fn("manualCookieStatusForProvider", telemetry, "claude") == {
        "configured": True,
        "cookieCount": 2,
        "updatedAt": "2026-12-10T23:00:00Z",
    }
    assert _run_js_fn("manualCookieStatusForProvider", telemetry, "codex") == {
        "configured": False,
        "cookieCount": 0,
        "updatedAt": "",
    }

    assert _run_js_fn("validateManualCookieHeader", "sessionKey=sk-ant-123; __cf_bm=abc") == {
        "ok": True,
        "error": "",
        "cookieCount": 2,
    }
    assert _run_js_fn("validateManualCookieHeader", "Cookie: SID=abc; HSID=def")["ok"] is True
    assert _run_js_fn("validateManualCookieHeader", "")["error"] == "empty"
    assert _run_js_fn("validateManualCookieHeader", "Cookie:   ")["error"] == "empty"
    assert _run_js_fn("validateManualCookieHeader", "not-a-cookie")["error"] == "malformed"
    assert _run_js_fn("validateManualCookieHeader", "a=1\r\nX-Test: 1")["error"] == "control-chars"
    assert _run_js_fn("validateManualCookieHeader", "a=" + ("x" * 33000))["error"] == "too-large"


def test_sanitize_stderr_collapses_python_traceback_to_single_line():
    traceback_stderr = (
        "Traceback (most recent call last):\n"
        '  File "/home/user/.local/share/plasma/plasmoids/io.github.dlansama.tallybar/contents/code/backend.py", line 3520, in main\n'
        "    res = query_cost_history(provider, mode, date)\n"
        '  File "/home/user/.local/share/plasma/plasmoids/io.github.dlansama.tallybar/contents/code/cost_history.py", line 114, in query_cost_history\n'
        "    raise RuntimeError('corrupt archive index')\n"
        "RuntimeError: corrupt archive index\n"
    )
    cleaned = _run_js_fn("sanitizeStderr", traceback_stderr)
    assert cleaned == "RuntimeError: corrupt archive index"
    assert "Traceback" not in cleaned
    assert "/home/user/" not in cleaned
    assert "\n" not in cleaned

    assert _run_js_fn("sanitizeStderr", "  single   line   error  \n") == "single line error"
    assert _run_js_fn("sanitizeStderr", "\n   \n") == ""
    assert _run_js_fn("sanitizeStderr", None) == ""


def test_provider_and_panel_attention_state_separate_unreachable_from_incidents():
    assert _run_js_fn("activeIncidentTitle", {"incident": {"title": "  Elevated API errors  "}}) == "Elevated API errors"
    assert _run_js_fn("activeIncidentTitle", {"incident": {"title": "   "}}) == ""
    assert _run_js_fn("activeIncidentTitle", None) == ""

    healthy = {"status": "ok", "limits": [{"percent": 68}]}
    incident_only = {"status": "ok", "limits": [{"percent": 68}], "incident": {"title": "Elevated API errors"}}
    unreachable_only = {"status": "timeout", "limits": []}
    both = {"status": "api-error", "limits": [], "incident": {"title": "Service outage"}}

    assert _run_js_fn("providerAttentionState", healthy, False, False) == {
        "unreachable": False, "hasIncident": False, "incidentTitle": "", "needsAttention": False,
    }
    assert _run_js_fn("providerAttentionState", incident_only, False, False) == {
        "unreachable": False, "hasIncident": True, "incidentTitle": "Elevated API errors", "needsAttention": True,
    }
    assert _run_js_fn("providerAttentionState", unreachable_only, False, False) == {
        "unreachable": True, "hasIncident": False, "incidentTitle": "", "needsAttention": True,
    }
    assert _run_js_fn("providerAttentionState", both, False, False) == {
        "unreachable": True, "hasIncident": True, "incidentTitle": "Service outage", "needsAttention": True,
    }
    # Muted or never-worked providers suppress both unreachable and incident flags.
    assert _run_js_fn("providerAttentionState", both, True, False) == {
        "unreachable": False, "hasIncident": False, "incidentTitle": "", "needsAttention": False,
    }
    assert _run_js_fn("providerAttentionState", both, False, True) == {
        "unreachable": False, "hasIncident": False, "incidentTitle": "", "needsAttention": False,
    }

    providers = {
        "claude": incident_only,
        "gemini": healthy,
        "codex": unreachable_only,
    }
    # Pinned incident-only provider: needsAttention + hasIncident, not unreachable.
    assert _run_js_fn("panelAttentionState", providers, "claude", ["claude", "gemini"], [], []) == {
        "unreachableKeys": [],
        "incidentKeys": ["claude"],
        "attentionKeys": ["claude"],
        "unreachable": False,
        "hasIncident": True,
        "needsAttention": True,
    }
    # All mode with one healthy provider having an incident: not unreachable.
    assert _run_js_fn("panelAttentionState", providers, "all", ["claude", "gemini"], [], []) == {
        "unreachableKeys": [],
        "incidentKeys": ["claude"],
        "attentionKeys": ["claude"],
        "unreachable": False,
        "hasIncident": True,
        "needsAttention": True,
    }
    # All mode with both incident and unreachable providers preserves enabled order.
    assert _run_js_fn("panelAttentionState", providers, "all", ["claude", "gemini", "codex"], [], []) == {
        "unreachableKeys": ["codex"],
        "incidentKeys": ["claude"],
        "attentionKeys": ["claude", "codex"],
        "unreachable": True,
        "hasIncident": True,
        "needsAttention": True,
    }
    # Muted and never-worked suppression in both pinned and All modes.
    assert _run_js_fn("panelAttentionState", providers, "claude", ["claude"], ["claude"], [])["needsAttention"] is False
    assert _run_js_fn("panelAttentionState", providers, "claude", ["claude"], [], ["claude"])["needsAttention"] is False
    assert _run_js_fn("panelAttentionState", providers, "all", ["claude", "codex"], ["claude"], ["codex"]) == {
        "unreachableKeys": [],
        "incidentKeys": [],
        "attentionKeys": [],
        "unreachable": False,
        "hasIncident": False,
        "needsAttention": False,
    }


def test_format_attention_message_never_falls_back_to_unavailable_for_healthy_statuses():
    # Healthy provider with active incident: returns incident title only, never "unavailable".
    inc_ok = {"status": "ok", "incident": {"title": "Elevated API errors"}}
    assert _run_js_fn("formatAttentionMessage", inc_ok) == "Elevated API errors"
    assert _run_js_fn("formatAttentionMessage", inc_ok, {"lowercase": True}) == "Elevated API errors"

    # Healthy provider without incident: returns empty string even with lowercase=True.
    assert _run_js_fn("formatAttentionMessage", {"status": "ok"}, {"lowercase": True}) == ""
    assert _run_js_fn("formatAttentionMessage", {"status": "idle"}, {"lowercase": True}) == ""
    assert _run_js_fn("formatAttentionMessage", None, {"lowercase": True}) == ""

    # Unreachable provider without incident: returns localized bad-status label or statusDetail.
    assert _run_js_fn("formatAttentionMessage", {"status": "timeout"}, {"lowercase": True}) == "timed out"
    assert _run_js_fn("formatAttentionMessage", {"status": "wallet-locked"}, {"secretServiceKeyring": True}) == "Keyring locked"
    assert _run_js_fn("formatAttentionMessage", {"status": "timeout"}, {"statusDetail": "Request timed out"}) == "Request timed out"

    # Unreachable provider with active incident: joins incident title and bad-status label with middle dot.
    inc_bad = {"status": "timeout", "incident": {"title": "Elevated API errors"}}
    assert _run_js_fn("formatAttentionMessage", inc_bad, {"lowercase": True}) == "Elevated API errors · timed out"
    assert _run_js_fn("formatAttentionMessage", inc_bad, {"statusDetail": "Custom timeout"}) == "Elevated API errors · Custom timeout"


@pytest.mark.parametrize(
    "target_ts, loaded_ts, is_loading, has_cache, expected",
    [
        # First open before any load -> fetch even when snapshot timestamp is present or empty.
        ("2026-12-13T15:00:00Z", "", False, False, True),
        ("", "", False, False, True),
        # Matching non-empty timestamp with cached charts -> skip subprocess.
        ("2026-12-13T15:00:00Z", "2026-12-13T15:00:00Z", False, True, False),
        (" 2026-12-13T15:00:00Z ", "2026-12-13T15:00:00Z", False, True, False),
        # Matching timestamp without has_cache (e.g. never successfully loaded) -> fetch.
        ("2026-12-13T15:00:00Z", "2026-12-13T15:00:00Z", False, False, True),
        # Empty target timestamp (cold start before first snapshot) -> preserve fallback fetch.
        ("", "2026-12-13T15:00:00Z", False, True, True),
        ("", "", False, True, True),
        (None, "2026-12-13T15:00:00Z", False, True, True),
        # Loaded timestamp empty (e.g. previous disk snapshot was missing) -> fetch when real ts arrives.
        ("2026-12-13T15:05:00Z", "", False, True, True),
        # Snapshot timestamp advanced -> fetch fresh charts.
        ("2026-12-13T15:05:00Z", "2026-12-13T15:00:00Z", False, True, True),
        # In-flight load always suppresses overlapping subprocesses.
        ("2026-12-13T15:00:00Z", "", True, False, False),
        ("2026-12-13T15:05:00Z", "2026-12-13T15:00:00Z", True, True, False),
        ("", "", True, False, False),
    ],
)
def test_should_load_chart_history(target_ts, loaded_ts, is_loading, has_cache, expected):
    assert _run_js_fn("shouldLoadChartHistory", target_ts, loaded_ts, is_loading, has_cache) is expected


@pytest.mark.parametrize(
    "drawer_open, was_single_provider, degraded_reason, refresh_skipped, expected",
    [
        # Full live refresh while CostPopout is open -> reload charts.
        (True, False, "", False, True),
        (True, False, "   ", False, True),
        (True, False, None, False, True),
        # Drawer closed -> never reload.
        (False, False, "", False, False),
        # Single-provider refresh skips local cost scans -> skip reload.
        (True, True, "", False, False),
        # Degraded snapshot reprints cached data -> skip reload.
        (True, False, "backend failed: timeout", False, False),
        # Screen-locked or skipped refresh -> skip reload.
        (True, False, "", True, False),
    ],
)
def test_should_reload_chart_history_after_refresh(
    drawer_open, was_single_provider, degraded_reason, refresh_skipped, expected
):
    assert (
        _run_js_fn(
            "shouldReloadChartHistoryAfterRefresh",
            drawer_open,
            was_single_provider,
            degraded_reason,
            refresh_skipped,
        )
        is expected
    )


def test_main_qml_chart_history_timestamp_cache_and_gating():
    import re

    main_qml = (UI_HELPERS_JS.parent.parent / "main.qml").read_text(encoding="utf-8")

    # 1. State properties for timestamp cache and in-flight coalescing exist.
    for prop in (
        'property string chartHistoryTimestamp: ""',
        "property bool chartHistoryLoaded: false",
        "property bool chartHistoryLoading: false",
        "property bool chartHistoryPendingReload: false",
        'property string chartHistoryInFlightTimestamp: ""',
    ):
        assert prop in main_qml

    # 2. loadChartHistory gates on in-flight state and UIHelpers.shouldLoadChartHistory.
    load_fn = re.search(r"function\s+loadChartHistory\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert load_fn is not None
    load_body = load_fn.group(1)
    assert "if (root.chartHistoryLoading)" in load_body
    assert "root.chartHistoryPendingReload = true" in load_body
    assert "UIHelpers.shouldLoadChartHistory(" in load_body
    assert "root.chartHistoryInFlightTimestamp = targetTs" in load_body
    assert "root.chartHistoryPendingReload = false" in load_body
    # In-flight guard must return before spawning chartLoader.exec.
    assert load_body.index("if (root.chartHistoryLoading)") < load_body.index("chartLoader.exec(")

    # 3. chartLoader.onNewData records parsed.timestamp, skips redundant chartHistory replacement,
    #    and runs at most one follow-up fetch when chartHistoryPendingReload is set and drawer is open.
    chart_ds = main_qml[main_qml.index("id: chartLoader"):main_qml.index("id: notifier")]
    assert "parsed.timestamp" in chart_ds
    assert "root.chartHistoryTimestamp = returnedTs" in chart_ds
    assert "root.chartHistoryLoaded = true" in chart_ds
    assert "sameTimestamp" in chart_ds
    assert "root.chartHistoryPendingReload" in chart_ds
    assert "fullRepresentationItem.costDrawerOpen" in chart_ds
    # Failed loads must not clear root.chartHistory.
    assert "root.chartHistory = ({})" not in chart_ds
    assert "root.chartHistory = {}" not in chart_ds

    # 4. executable.onNewData gates post-refresh chart reloads via shouldReloadChartHistoryAfterRefresh.
    exec_ds = main_qml[main_qml.index("id: executable"):main_qml.index("id: cacheLoader")]
    assert "UIHelpers.shouldReloadChartHistoryAfterRefresh(" in exec_ds
    assert "wasSingleProvider" in exec_ds
    assert "degradedReason" in exec_ds
    assert "refresh_skipped" in exec_ds

    # 5. chartWatchdog resets loading, in-flight timestamp, and pending reload flag.
    watchdog = main_qml[main_qml.index("id: chartWatchdog"):main_qml.index("Plasmoid.backgroundHints")]
    assert "root.chartHistoryLoading = false" in watchdog
    assert 'root.chartHistoryInFlightTimestamp = ""' in watchdog
    assert "root.chartHistoryPendingReload = false" in watchdog



