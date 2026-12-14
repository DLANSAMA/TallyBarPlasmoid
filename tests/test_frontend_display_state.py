"""What the widget shows for stale, failed, signed-out and boundary states.

Pure helpers (lib/ui_helpers.js, lib/format.js) run under `node`; the QML functions that
combine them run through tools/preview/probe.qml, which loads the real component against a
snapshot and prints what it WOULD show. Both skip where their tool is missing (CI has no Qt
modules), like the offscreen render tests.
"""

import copy
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
CODE_DIR = REPO / "io.github.dlansama.tallybar" / "contents" / "code"
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"
sys.path.insert(0, str(CODE_DIR))

import accounting  # noqa: E402
import parsers  # noqa: E402

UI_HELPERS_JS = UI / "lib" / "ui_helpers.js"
FORMAT_JS = UI / "lib" / "format.js"
MOCK = REPO / "tools" / "preview" / "mock-telemetry.json"


def _node(module: Path, script: str, *args):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    proc = subprocess.run([node, "-e", "const m=require(process.argv[1]);" + script, str(module),
                           *[json.dumps(a) for a in args]],
                          capture_output=True, text=True, timeout=20, check=True)
    return json.loads(proc.stdout)


def _js(fn, *args):
    return _node(UI_HELPERS_JS, f"const a=process.argv.slice(2).map(JSON.parse);"
                                f"console.log(JSON.stringify(m['{fn}'](...a)))", *args)


# ---- compact counts: a "T" tier in BOTH formatters -------------------------------------

T_GOLDEN = [
    (999_499_999_999, "999B"), (999_500_000_000, "1T"), (10**12, "1T"), (1_500_000_000_000, "1.5T"),
    (5 * 10**12, "5T"), (12_340_000_000_000, "12.3T"), (10**15, "1000T"),
]


def test_python_compact_count_has_a_trillion_tier():
    for value, expected in T_GOLDEN:
        assert accounting.compact_token_count(value) == expected, value


def test_qml_compact_count_has_a_trillion_tier_and_matches_python():
    # Before the fix 999.5e9 recursed forever in format.js.
    got = _node(FORMAT_JS, "const xs=JSON.parse(process.argv[2]);"
                           "console.log(JSON.stringify(xs.map(m.compactCount)))", [v for v, _ in T_GOLDEN])
    assert got == [e for _, e in T_GOLDEN]


# ---- compactUsd carries after rounding -------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    (999.5, "$1K"), (1000, "$1K"), (999.4, "$999"), (99.5, "$100"), (99.99, "$100"),
    (99.4, "$99.40"), (1500, "$1.5K"), (0.004, "<$0.01"), (12.34, "$12.34"),
])
def test_compact_usd_applies_thresholds_after_rounding(value, expected):
    assert _js("compactUsd", value) == expected


# ---- one bad-status set ----------------------------------------------------------------

BAD = ["missing-cookies", "cookie-decrypt-failed", "missing-dependency", "missing-cli", "unauthorized", "api-error", "api-empty", "partial", "error",
       "timeout", "wallet-locked", "wallet-state-unknown", "not-running", "no-port", "missing-oauth",
       "oauth-expired", "oauth-unavailable"]


@pytest.mark.parametrize("status", BAD)
def test_bad_statuses(status):
    assert _js("statusIsBad", status) is True


@pytest.mark.parametrize("status", ["ok", "loading", "idle", "cookies-ready", ""])
def test_healthy_or_in_progress_statuses_are_not_bad(status):
    assert _js("statusIsBad", status) is False


def test_tab_status_bad_delegates_to_the_one_set():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    body = re.search(r"function tabStatusBad\(.*?\n    \}", src, re.S).group(0)
    assert "UIHelpers.providerAttentionState(" in body
    assert "UIHelpers.panelAttentionState(" in body
    assert 's === "' not in body


# ---- percent shown by the QML itself ---------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    (99.6, 99), (99.5, 99), (99.49, 99), (100, 100), (0.4, 0), (57.5, 58), (34, 34), (150, 150),
    (None, 0), ("x", 0),
])
def test_display_percent_never_rounds_up_to_100(value, expected):
    assert _js("displayPercent", value) == expected


def test_qml_rounds_percent_through_the_helper():
    for name, needle in (("main.qml", "toFixed(0)"), ("CompactRepresentation.qml", "Math.round(Number(l.percent"),
                         ("CompactRepresentation.qml", "pct.toFixed(0)")):
        assert needle not in (UI / name).read_text(encoding="utf-8"), (name, needle)


# ---- reset countdown: parity with parsers.relative_reset -------------------------------

NOW = dt.datetime(2026, 3, 15, 12, 0, 0, tzinfo=dt.UTC)
NOW_MS = int(NOW.timestamp() * 1000)


def _python_relative_reset(value: str) -> str:
    class Fixed(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(NOW.timestamp(), tz)

    shim = types.SimpleNamespace(datetime=Fixed, timezone=dt.timezone, timedelta=dt.timedelta, UTC=dt.UTC)
    real = parsers.dt
    parsers.dt = shim
    try:
        return parsers.relative_reset(value)
    finally:
        parsers.dt = real


def _reset_vectors():
    out = []
    for seconds in (-100, -1, 0, 1, 59, 60, 61, 3599, 3600, 3661, 86399, 86400, 90061, 4 * 86400 + 7 * 3600 + 59 * 60,
                    30 * 86400):
        at = NOW + dt.timedelta(seconds=seconds)
        out += [at.isoformat(), at.isoformat().replace("+00:00", "Z"),
                at.astimezone(dt.timezone(dt.timedelta(hours=-4))).isoformat(),
                at.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).isoformat(),
                at.replace(tzinfo=None).isoformat()]
    out += ["2026-03-15T12:00:59.900Z", "2026-03-15T12:01:00.999999+00:00", "2026-03-15T12:00:00.0001Z",
            "2026-03-16", "2026-03-15T14:00", "2026-03-15 14:00:00+00:00", "2026-03-15T14:00:00+0000",
            "soon", "", "2026-13-01T00:00:00Z", "2026-02-30T00:00:00Z", "Resets in 3h"]
    return out


def test_relative_reset_js_matches_python_word_for_word():
    vectors = _reset_vectors()
    expected = [_python_relative_reset(v) for v in vectors]
    # An unparseable value comes back as itself from Python; the JS helper returns its
    # `fallback` (the baked string), which the widget sets to the same text.
    got = _node(UI_HELPERS_JS,
                "const [vs, now]=process.argv.slice(2).map(JSON.parse);"
                "console.log(JSON.stringify(vs.map(v=>m.relativeReset(v, now, v))))", vectors, NOW_MS)
    mismatches = [(v, e, g) for v, e, g in zip(vectors, expected, got) if e != g]
    assert not mismatches, mismatches[:5]


def test_reset_text_counts_down_from_reset_at():
    now = NOW_MS
    limit = {"reset": "Resets in 9h 0m", "resetAt": (NOW + dt.timedelta(hours=2, minutes=5)).isoformat()}
    assert _js("resetText", limit, now) == "Resets in 2h 5m"
    # the frozen string stays when there is no usable timestamp, or when it isn't a countdown
    assert _js("resetText", {"reset": "Resets in 9h 0m"}, now) == "Resets in 9h 0m"
    assert _js("resetText", {"reset": "Resets in 9h 0m", "resetAt": "garbage"}, now) == "Resets in 9h 0m"
    assert _js("resetText", {"reset": "Monthly credit pool", "resetAt": limit["resetAt"]}, now) == "Monthly credit pool"
    assert _js("resetText", {"reset": "", "resetAt": limit["resetAt"]}, now) == "Resets in 2h 5m"
    assert _js("resetText", None, now) == ""


def test_reset_parts_structured_output():
    now = NOW_MS
    dh = {"reset": "Resets in 9h 0m", "resetAt": (NOW + dt.timedelta(days=2, hours=5, minutes=30)).isoformat()}
    hm = {"reset": "Resets in 9h 0m", "resetAt": (NOW + dt.timedelta(hours=2, minutes=5)).isoformat()}
    m = {"reset": "", "resetAt": (NOW + dt.timedelta(minutes=12, seconds=40)).isoformat()}
    due = {"reset": "Resets in 1m", "resetAt": (NOW - dt.timedelta(seconds=5)).isoformat()}
    assert _js("resetParts", dh, now) == {"kind": "dh", "days": 2, "hours": 5, "minutes": 30, "text": ""}
    assert _js("resetParts", hm, now) == {"kind": "hm", "days": 0, "hours": 2, "minutes": 5, "text": ""}
    assert _js("resetParts", m, now) == {"kind": "m", "days": 0, "hours": 0, "minutes": 12, "text": ""}
    assert _js("resetParts", due, now) == {"kind": "due", "days": 0, "hours": 0, "minutes": 0, "text": ""}
    # Backward compatibility: cached snapshots lacking resetAt or with non-countdown text fall back to raw.
    assert _js("resetParts", {"reset": "Resets in 9h 0m"}, now) == {
        "kind": "raw", "days": 0, "hours": 0, "minutes": 0, "text": "Resets in 9h 0m",
    }
    assert _js("resetParts", {"reset": "Resets in 9h 0m", "resetAt": "garbage"}, now) == {
        "kind": "raw", "days": 0, "hours": 0, "minutes": 0, "text": "Resets in 9h 0m",
    }
    assert _js("resetParts", {"reset": "Monthly credit pool", "resetAt": hm["resetAt"]}, now) == {
        "kind": "raw", "days": 0, "hours": 0, "minutes": 0, "text": "Monthly credit pool",
    }
    assert _js("resetParts", None, now) == {"kind": "empty", "days": 0, "hours": 0, "minutes": 0, "text": ""}
    assert _js("resetParts", {}, now) == {"kind": "empty", "days": 0, "hours": 0, "minutes": 0, "text": ""}


def test_duration_parts_structured_output():
    assert _js("durationParts", 0) == {"kind": "now", "days": 0, "hours": 0, "minutes": 0}
    assert _js("durationParts", 59) == {"kind": "now", "days": 0, "hours": 0, "minutes": 0}
    assert _js("durationParts", 900) == {"kind": "m", "days": 0, "hours": 0, "minutes": 15}
    assert _js("durationParts", 3 * 3600 + 25 * 60) == {"kind": "hm", "days": 0, "hours": 3, "minutes": 25}
    assert _js("durationParts", 2 * 86400 + 4 * 3600 + 10 * 60) == {"kind": "dh", "days": 2, "hours": 4, "minutes": 10}


def test_limit_card_and_panel_read_the_live_countdown():
    assert "limitResetText(modelData)" in (UI / "components" / "UsageLimitCard.qml").read_text(encoding="utf-8")
    assert "UIHelpers.resetParts(" in (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    assert "UIHelpers.formatResetText(" in (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    main = (UI / "main.qml").read_text(encoding="utf-8")
    assert "UIHelpers.formatResetText(" in main and 'limit.reset || ""' not in main


def test_qml_localization_invariants_and_pot_coverage():
    for name in ("FullRepresentation.qml", "SettingsPopout.qml", "CostPopout.qml",
                 "CompactRepresentation.qml", "main.qml"):
        src = (UI / name).read_text(encoding="utf-8")
        assert 'Qt.locale("en_US")' not in src, f"{name} must use Qt.locale(), not en_US"
        assert ".slice(0, 3)" not in src, f"{name} must format weekdays with Qt.locale(), not slice English strings"
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert 'i18n("Cached · ")' not in full and 'i18n(" (cached)")' not in full
    assert 'i18n(" (paused: screen locked)")' not in full
    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    assert 'i18n(" (cached)")' not in compact
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert 'i18np("Refresh every %1 minute", "Refresh every %1 minutes", modelData)' in settings
    assert 'i18nc("short minutes", "%1m", modelData)' in settings

    # make pot extracts the .pot from these sources.
    ui_src = "\n".join(
        f.read_text(encoding="utf-8")
        for f in (*UI.rglob("*.qml"), *(UI / "lib").glob("*.js"))
    )
    pot_src = (REPO / "po" / "plasma_applet_io.github.dlansama.tallybar.pot").read_text(encoding="utf-8")
    for expected in (
        'msgid "Reset due"',
        'msgid "Resets in %1h %2m"',
        'msgid "Monthly credit pool"',
        'msgid "%1% used"',
        'msgid "%1% left"',
        'msgid "Not started"',
        'msgid "Session"',
        'msgid "Weekly"',
        'msgid "Plan"',
        'msgid "Credits"',
        'msgid "On-demand"',
        'msgid "Credits: %1 available"',
        'msgid "Credits: %1 available · expires in %2"',
        'msgid "Credits: %1 prompt / %2 flow available"',
        'msgid "Prepaid usage: %1 this month"',
        'msgid "This week (Grok Build): %1 tokens · %2"',
        'msgid "This month: %1 / %2"',
        'msgid "On pace"',
        'msgid "Pace: %1 · Lasts to reset"',
        'msgid "At this pace: runs out in %1"',
        'msgid "%1: KWallet locked"',
        'msgid "All AI: on pace to exceed monthly budget"',
        'msgid "Google session signed out — sign in to %1 in your browser"',
        'msgid "Grok Bot rejected its saved sign-in — open Grok Bot and sign in again"',
        'msgid "Cached · Updated %1m ago"',
        'msgid_plural "Cached · Updated %1m ago"',
        'msgid "Refresh every %1 minute"',
        'msgid_plural "Refresh every %1 minutes"',
    ):
        msgid = expected.split(" ", 1)[1]
        assert msgid in ui_src, f"No i18n() source for: {expected}"
        assert expected in pot_src, f"Missing .pot entry: {expected}"


def test_format_quota_percent_matches_python_word_for_word():
    from decimal import Decimal
    from accounting.limits import _format_percent_text

    vectors = [
        0.0, 0.01, 0.04, 0.05, 0.4, 0.95, 1.0, 5.5, 9.94, 9.95, 9.96,
        10.0, 34.0, 57.5, 90.04, 99.49, 99.5, 99.6, 99.9, 99.96, 100.0,
    ]
    for pct in vectors:
        py_used = _format_percent_text(pct, "used")
        js_used = f"{_js('formatQuotaPercent', pct, False)}% used"
        assert js_used == py_used, (pct, "used", js_used, py_used)

        rem = float(Decimal("100") - Decimal(str(pct)))
        py_left = _format_percent_text(rem, "left")
        js_left = f"{_js('formatQuotaPercent', pct, True)}% left"
        assert js_left == py_left, (pct, "left", js_left, py_left)


def test_canonical_label_key_maps_standard_labels_and_keeps_brands():
    assert _js("canonicalLabelKey", {"labelKey": "session", "label": "Custom"}) == "session"
    assert _js("canonicalLabelKey", {"label": "Session"}) == "session"
    assert _js("canonicalLabelKey", {"label": "Weekly"}) == "weekly"
    assert _js("canonicalLabelKey", {"label": "Plan"}) == "plan"
    assert _js("canonicalLabelKey", {"label": "Credits"}) == "credits"
    assert _js("canonicalLabelKey", {"label": "On-demand"}) == "on-demand"
    assert _js("canonicalLabelKey", {"label": "Spark"}) == ""
    assert _js("canonicalLabelKey", {"label": "Sonnet"}) == ""
    assert _js("canonicalLabelKey", "weekly", "Fallback") == "weekly"
    assert _js("canonicalLabelKey", "", "On-demand") == "on-demand"


def test_backend_emits_structured_localization_keys_with_legacy_compatibility():
    from providers import grok as grok_provider
    from providers import grok_bot

    # Codex rate limit rows emit labelKey alongside label, leaving Spark unmapped.
    codex_rows = accounting.codex_rate_limit_rows({
        "primary": {"usedPercent": 12.0, "windowDurationMins": 300},
        "secondary": {"usedPercent": 45.0, "windowDurationMins": 10080},
        "spark": {"usedPercent": 20.0},
        "credits": {"usedPercent": 5.0},
    })
    by_label = {r["label"]: r for r in codex_rows}
    assert by_label["Session"]["labelKey"] == "session"
    assert by_label["Weekly"]["labelKey"] == "weekly"
    assert by_label["Credits"]["labelKey"] == "credits"
    assert "labelKey" not in by_label["Spark"]

    # Antigravity credits emit promptAvailable, flowAvailable, labelKey, and resetKey.
    balance, limit = accounting.antigravity_credit_state({
        "userStatus": {
            "planStatus": {
                "availablePromptCredits": 500,
                "availableFlowCredits": 200,
                "planInfo": {"monthlyPromptCredits": 1000, "monthlyFlowCredits": 400},
            }
        }
    })
    assert balance is not None and limit is not None
    assert balance["promptAvailable"] == 500.0
    assert balance["flowAvailable"] == 200.0
    assert balance["detail"] == "Credits: 500 prompt / 200 flow available"
    assert limit["labelKey"] == "credits"
    assert limit["resetKey"] == "monthly-credit-pool"
    assert limit["reset"] == "Monthly credit pool"

    # Default and missing-cookie providers emit canonical messageKey alongside message.
    assert accounting.default_provider("Codex", "cli")["messageKey"] == "no-usage-data"
    assert accounting.missing_cookie_provider("Claude")["messageKey"] == "missing-cookies"

    # Grok billing week detail tags detailKind while keeping detailText.
    providers = {
        "grok": {
            "label": "Grok",
            "status": "ok",
            "limits": [{"label": "Weekly", "percent": 25.0}],
            "costSummary": {"billingWeekTokens": 1_500_000, "billingWeekCost": 4.25},
        }
    }
    accounting.enrich_ui_formatting(providers)
    weekly = providers["grok"]["limits"][0]
    assert weekly["labelKey"] == "weekly"
    assert weekly["detailKind"] == "grok-billing-week"
    assert "This week (Grok Build):" in weekly["detailText"]

    # Grok Bot emits labelKey, prepaidSpentCents, and folds them into Grok.
    bot_weekly = grok_bot.map_grok_bot_weekly({"usagePercent": 30.0})
    bot_od = grok_bot.map_grok_bot_on_demand({"spendLimitUsage": {"individualLimit": 5000, "individualUsed": 1250}})
    assert bot_weekly is not None and bot_weekly["labelKey"] == "weekly"
    assert bot_od is not None and bot_od["labelKey"] == "on-demand"
    assert grok_bot.grok_bot_prepaid_cents({"billingMode": "BILLING_MODE_PREPAID", "spentThisMonthCents": "1250"}) == 1250
    folded = grok_provider.fold_grok_bot(
        {"label": "Grok", "status": "not-running", "limits": []},
        {"status": "ok", "limits": [bot_weekly], "extraUsageText": "Prepaid usage: $12.50 this month", "prepaidSpentCents": 1250},
    )
    assert folded["prepaidSpentCents"] == 1250
    assert folded["extraUsageText"] == "Prepaid usage: $12.50 this month"


# ---- stale readings --------------------------------------------------------------------

def test_staleness_comes_from_the_providers_own_fetch_time():
    snap = (NOW - dt.timedelta(seconds=10)).isoformat()
    day3 = (NOW - dt.timedelta(days=3)).isoformat()
    h2 = (NOW - dt.timedelta(hours=2)).isoformat()
    age = lambda p: _js("readingAgeSeconds", p, snap, NOW_MS)  # noqa: E731
    assert age({"stale": True, "fetchedAt": day3}) == 3 * 86400
    assert age({"stale": True, "staleAsOf": h2, "fetchedAt": day3}) == 7200  # carried reading wins
    assert age({"fetchedAt": day3}) == 3 * 86400  # fresh per-provider fetchedAt wins over snapshotTimestamp
    assert _js("readingAgeSeconds", {"fetchedAt": snap}, h2, NOW_MS) == 10  # single-provider refresh beats older snapshot
    assert _js("readingAgeSeconds", {}, h2, NOW_MS) == 7200  # untouched provider without fetchedAt uses snapshotTimestamp
    assert age({"stale": True}) == 10  # no stamp of its own: the snapshot's
    assert age({"stale": True, "staleAsOf": "junk", "fetchedAt": h2}) == 7200
    assert _js("readingAgeSeconds", {}, "", NOW_MS) == -1


def test_age_parts_units():
    assert _js("ageParts", 10) == {"unit": "now", "n": 0}
    assert _js("ageParts", 150) == {"unit": "m", "n": 3}
    assert _js("ageParts", 7200) == {"unit": "h", "n": 2}
    assert _js("ageParts", 3 * 86400) == {"unit": "d", "n": 3}


def test_unpriced_models_reads_the_selected_providers_list():
    diag = {"unpriced_models": {"claude": ["a-1", " ", "b-2"], "codex": ["c"]}}
    assert _js("unpricedModels", diag, "claude") == ["a-1", "b-2"]
    assert _js("unpricedModels", diag, "grok") == []
    assert _js("unpricedModels", None, "claude") == []


def test_tooltip_reads_staleness_age_and_countdown():
    main = (UI / "main.qml").read_text(encoding="utf-8")
    body = re.search(r"function tooltipText\(\).*?\n    \}", main, re.S).group(0)
    assert "UIHelpers.panelHealthState(" in body and "root.tooltipTick" in body
    helpers = UI_HELPERS_JS.read_text(encoding="utf-8")
    health_fn = re.search(r"function panelHealthState\(.*?\n\}", helpers, re.S).group(0)
    assert "readingAgeSeconds(" in health_fn and "p.stale === true" in health_fn
    assert "nowTick: root.panelTick" in main
    assert "nowTick: root.popupTick" in main


# ---- the QML functions, run against the real component ---------------------------------

QML6 = shutil.which("qml6")


def _snapshot(**providers):
    snap = json.loads(MOCK.read_text())
    snap["timestamp"] = dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")
    for key, patch in providers.items():
        snap["providers"][key].update(copy.deepcopy(patch))
    return snap


def _probe(tmp_path, snap, exprs, provider="claude", component="FullRepresentation", **flags):
    if QML6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; probe skipped")
    path = tmp_path / "snap.json"
    path.write_text(json.dumps(snap))
    mk = (REPO / "Makefile").read_text()
    shot = re.search(r"^SHOT_ENV := ((?:.*\\\n)*.*)$", mk, re.M).group(1)
    shot = shot.replace("\\\n", " ").replace("$(QML_ENV)", re.search(r"^QML_ENV := (.+)$", mk, re.M).group(1))
    env = dict(os.environ, **dict(t.split("=", 1) for t in shot.replace("$(CURDIR)", str(REPO)).split()))
    args = [QML6, "tools/preview/probe.qml", "--", f"snapshot={path}", f"provider={provider}",
            f"component={component}", f"expr={json.dumps(exprs)}"]
    args += [f"{k}={v}" for k, v in flags.items()]
    proc = subprocess.run(args, cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    lines = [ln for ln in proc.stderr.splitlines() + proc.stdout.splitlines() if "PROBE " in ln]
    if "probe: expression failed" in proc.stderr:
        pytest.fail(proc.stderr[-400:])
    if not lines:
        pytest.skip(f"probe unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr, proc.stderr[-600:]
    return json.loads(lines[-1].split("PROBE ", 1)[1])


def _iso(delta):
    return (dt.datetime.now(dt.UTC) + delta).astimezone().isoformat(timespec="seconds")


@pytest.mark.real_clock("the QML child process reads the real clock")
def test_stale_provider_subtitle_ages_from_its_own_time(tmp_path):
    snap = _snapshot(grok={"stale": True, "fetchedAt": _iso(-dt.timedelta(days=3))},
                     claude={"stale": True, "staleAsOf": _iso(-dt.timedelta(hours=2))})
    grok, claude, fresh = (_probe(tmp_path, snap, ["item.updatedText()"], provider=p)[0]
                           for p in ("grok", "claude", "codex"))
    assert "3d ago" in grok and "(cached)" in grok
    assert "2h ago" in claude and "(cached)" in claude
    assert "just now" in fresh and "(cached)" not in fresh


@pytest.mark.real_clock("the QML child process reads the real clock")
def test_cost_title_marks_stale_totals(tmp_path):
    snap = _snapshot(codex={"costSummary": {**json.loads(MOCK.read_text())["providers"]["codex"]["costSummary"],
                                            "stale": True, "staleAsOf": _iso(-dt.timedelta(hours=5))}})
    title, plain = (_probe(tmp_path, snap, ["item.costTitleText(item.costSummary())"], provider=p)[0]
                    for p in ("codex", "claude"))
    assert "as of 5h ago" in title and "as of" not in plain


def test_unpriced_models_note_is_in_the_cost_section_height(tmp_path):
    snap = _snapshot()
    snap["diagnostics"] = {"unpriced_models": {"claude": ["mystery-1", "mystery-2"]}}
    # the selected provider carries the note, another provider's cost block does not
    got = _probe(tmp_path, snap, ["item.unpricedModelsText()", "item.costSectionHeight()"], provider="claude")
    plain = _probe(tmp_path, snap, ["item.unpricedModelsText()", "item.costSectionHeight()"], provider="codex")
    assert got[0] == "Estimated rate: mystery-1, mystery-2" and plain[0] == ""
    assert got[1] == plain[1] + 20


def test_failed_refresh_is_visible_while_limits_exist(tmp_path):
    snap = _snapshot()
    shown = _probe(tmp_path, snap, ["item.degradedText()"], provider="codex", lastError="Backend did not respond in time")[0]
    assert "Refresh failed" in shown and "Backend did not respond" in shown
    assert _probe(tmp_path, snap, ["item.degradedText()"], provider="codex")[0] == ""


def test_running_cost_scan_banner_says_what_the_totals_are(tmp_path):
    codex_cost = json.loads(MOCK.read_text())["providers"]["codex"]["costSummary"]
    carried = _snapshot(codex={"costSummary": {**codex_cost, "stale": True,
                                               "staleAsOf": _iso(-dt.timedelta(hours=1))}})
    carried["diagnostics"] = {"cost_scan_running": True, "cost_summary_timeout": True}
    assert _probe(tmp_path, carried, ["item.degradedText()"], provider="codex")[0] == \
        "Cost scan still running — showing the last totals"
    blank = _snapshot()
    for entry in blank["providers"].values():
        entry.pop("costSummary", None)
    blank["diagnostics"] = {"cost_scan_running": True, "cost_summary_timeout": True}
    assert _probe(tmp_path, blank, ["item.degradedText()"], provider="codex")[0] == \
        "First cost scan running — totals appear when done"
    # the in-process scan's timeout keeps its own wording
    blank["diagnostics"] = {"cost_summary_timeout": True}
    assert _probe(tmp_path, blank, ["item.degradedText()"], provider="codex")[0] == \
        "Cost scan timed out — totals may be stale"


def test_price_list_problems_ride_the_degraded_strip_below_the_louder_banners(tmp_path):
    def shown(diag):
        snap = _snapshot()
        snap["diagnostics"] = diag
        return _probe(tmp_path, snap, ["item.degradedText()"], provider="codex")[0]

    old = {"pricing_catalog_old": True, "pricing_catalog_age_days": 30}
    assert shown(old) == "Price list is 30 days old — costs use those rates"
    assert shown({"pricing_catalog": "built-in"}) == "No downloaded price list — costs use built-in rates"
    assert shown({"pricing_refresh_error": "OSError: offline", **old}).startswith("Price list update failed")
    assert shown({"pricing_refresh_error": "OSError: offline", "pricing_catalog": "built-in"}) == \
        "Price list update failed — costs use built-in rates"
    assert shown({"cost_summary_error": "x", **old}).startswith("Cost summary error")
    assert shown({"pricing_catalog_age_days": 2}) == ""


def test_cold_start_placeholder_status_reads_as_fetching(tmp_path):
    snap = _snapshot(gemini={"status": "loading", "limits": []})
    msg = _probe(tmp_path, snap, ["item.emptyStateMessage()"], provider="gemini", loading=1)[0]
    assert msg == "Fetching usage data…"


def test_first_run_hide_button_replaces_passive_hint_for_never_worked_providers(tmp_path):
    snap = _snapshot(gemini={"status": "missing-cookies", "limits": []},
                     codex={"status": "ok"})
    snap["diagnostics"] = {"neverWorked": ["gemini", "codex"]}
    msg, show_hide, tab_bad = _probe(
        tmp_path, snap,
        ["item.emptyStateMessage()", "item.emptyStateShowsHideTab()", "item.tabStatusBad('gemini')"],
        provider="gemini",
    )
    assert "SHOW PROVIDERS" not in msg
    assert show_hide is True and tab_bad is False
    # healthy tab, and a provider that has worked before: no hide button; worked-before bad tab keeps warning
    assert _probe(tmp_path, snap, ["item.emptyStateShowsHideTab()"], provider="codex") == [False]
    snap["diagnostics"] = {"neverWorked": []}
    assert _probe(tmp_path, snap, ["item.emptyStateShowsHideTab()", "item.tabStatusBad('gemini')"],
                  provider="gemini") == [False, True]
    # single visible tab: never offer hiding the last remaining tab
    snap["diagnostics"] = {"neverWorked": ["gemini"]}
    snap["config"]["providers"] = ["gemini"]
    # the probe does not wire `tabs` from config the way main.qml does, so set it directly
    assert _probe(tmp_path, snap, ["(item.tabs = ['gemini'], item.emptyStateShowsHideTab())",
                                   "item.switcherShowsAddButton()"],
                  provider="gemini") == [False, True]
    # four of five visible: the "All" tab is not a provider, so the + button still shows
    assert _probe(tmp_path, snap, ["(item.tabs = ['codex', 'claude', 'gemini', 'grok'], item.switcherShowsAddButton())"],
                  provider="gemini") == [True]


def test_first_run_hide_button_also_shows_in_the_compact_strip_and_fits(tmp_path):
    snap = _snapshot(claude={"status": "missing-cookies", "limits": []})
    snap["diagnostics"] = {"neverWorked": ["claude"]}
    msg, show_hide, mode, mirror, scroller = _probe(
        tmp_path, snap,
        ["item.emptyStateMessage()", "item.emptyStateShowsHideTab()", "item.emptyStateMode()",
         "item.metricsBodyHeight()", _SCROLLER],
        provider="claude",
    )
    assert mode == "compact" and show_hide is True and "SHOW PROVIDERS" not in msg
    assert scroller[0] is False, scroller
    assert mirror == 50 + 40 + 40 + 8 + 127


def test_first_run_hide_button_fits_the_full_empty_state(tmp_path):
    snap = _snapshot(gemini={"status": "missing-cookies", "limits": []})
    snap["diagnostics"] = {"neverWorked": ["gemini"]}
    show_hide, mirror, scroller = _probe(
        tmp_path, snap, ["item.emptyStateShowsHideTab()", "item.metricsBodyHeight()", _SCROLLER],
        provider="gemini",
    )
    assert show_hide is True
    assert mirror == 174 + 44
    assert scroller[0] is False and scroller[1] <= scroller[2], scroller


def test_tabs_mark_every_bad_status_but_honour_mute_and_never_worked(tmp_path):
    snap = _snapshot(gemini={"status": "api-empty"}, antigravity={"status": "missing-cookies"},
                     codex={"status": "partial"}, grok={"status": "not-running"})
    snap["config"]["mutedProviders"] = ["grok"]
    snap["diagnostics"] = {"neverWorked": ["antigravity"]}
    flags = _probe(tmp_path, snap, [f"item.tabStatusBad('{k}')" for k in
                                    ("gemini", "antigravity", "codex", "grok", "claude")])
    assert flags == [True, False, True, False, False]
    snap = _snapshot(claude={"status": "missing-cli"})
    assert _probe(tmp_path, snap, ["item.tabStatusBad('claude')"]) == [True]


def test_compact_panel_suppresses_bad_status_badge_for_never_worked(tmp_path):
    snap = _snapshot(claude={"status": "missing-cookies", "limits": []})
    snap["diagnostics"] = {"neverWorked": ["claude"]}
    assert _probe(tmp_path, snap, ["item.statusBad"], component="CompactRepresentation",
                  provider="claude") == [False]
    snap["diagnostics"] = {"neverWorked": []}
    assert _probe(tmp_path, snap, ["item.statusBad"], component="CompactRepresentation",
                  provider="claude") == [True]


def test_missing_dependency_names_the_package_and_offers_no_sign_in(tmp_path):
    snap = _snapshot(claude={"status": "missing-dependency", "limits": []})
    msg, sign_in, actions, bad = _probe(
        tmp_path, snap,
        ["item.emptyStateMessage()", "item.emptyStateShowsSignIn()", "item.emptyStateRecoveryActions()",
         "item.tabStatusBad('claude')"], provider="claude")
    assert "python-gobject" in msg and "python3-gi" in msg and "python3-gobject" in msg
    assert (sign_in, bad) == (False, True)
    assert "unlock" not in actions


def test_status_message_and_action_show_beside_cost_data(tmp_path):
    """A provider with no limits, a bad status and local cost data still shows its status."""
    snap = _snapshot(claude={"status": "missing-cookies", "limits": []},
                     codex={"status": "not-running", "limits": []})
    claude = _probe(tmp_path, snap, ["item.emptyStateMode()", "item.emptyStateShowsSignIn()",
                                     "item.hasCostSection()"], provider="claude")
    assert claude == ["compact", True, True]
    codex = _probe(tmp_path, snap, ["item.emptyStateMode()", "item.emptyStateMessage()"], provider="codex")
    assert codex[0] == "compact" and "Codex isn't running" in codex[1]
    # unchanged: ok with limits -> none; no cost and no limits -> full body; ok with no limits -> none
    assert _probe(tmp_path, _snapshot(), ["item.emptyStateMode()"], provider="claude") == ["none"]
    assert _probe(tmp_path, _snapshot(gemini={"status": "api-empty", "limits": []}),
                  ["item.emptyStateMode()"], provider="gemini") == ["full"]
    ok_empty = _snapshot(claude={"limits": []})
    assert _probe(tmp_path, ok_empty, ["item.emptyStateMode()"], provider="claude") == ["none"]


def test_signed_out_and_missing_tool_say_what_to_do(tmp_path):
    snap = _snapshot(codex={"status": "missing-cli", "limits": [],
                            "message": "Codex CLI not installed — install it, then run codex login."},
                     antigravity={"status": "missing-cli", "limits": [],
                                  "message": "Antigravity isn't installed — install the app or the agy CLI from antigravity.google."})
    codex = _probe(tmp_path, snap, ["item.emptyStateMessage()"], provider="codex")[0]
    assert codex == "Codex CLI not installed — install it, then run codex login."
    snap["providers"]["codex"].update(status="unauthorized", signInHint="terminal",
                                      message="Not signed in to Codex — run codex login in a terminal.")
    msg, button = _probe(tmp_path, snap, ["item.emptyStateMessage()", "item.emptyStateShowsSignIn()"], provider="codex")
    assert "codex login" in msg and button is False
    snap["providers"]["codex"].update(message="OpenAI session rejected", signInHint=None)
    assert _probe(tmp_path, snap, ["item.emptyStateShowsSignIn()"], provider="codex") == [True]
    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    assert "UIHelpers.localizedStatusLabel(" in compact
    helpers_js = UI_HELPERS_JS.read_text(encoding="utf-8")
    assert re.search(r'case "missing-cli":\s*return lowercase \? i18n\("not installed"\)', helpers_js)
    agy = _probe(tmp_path, snap, ["item.emptyStateMessage()"], provider="antigravity")[0]
    assert "isn't installed" in agy and "sign in" not in agy
    snap["providers"]["antigravity"].update(status="not-running", message="x")
    assert "open it" in _probe(tmp_path, snap, ["item.emptyStateMessage()"], provider="antigravity")[0]


_SCROLLER = ("(function f(o){for(let i=0;i<o.children.length;++i){const c=o.children[i];"
             "if(c.flickableDirection!==undefined)return [c.interactive,c.contentHeight,c.height];"
             "const r=f(c);if(r)return r;}return null;})(item)")


def test_compact_empty_state_keeps_the_body_free_of_a_scrollbar(tmp_path):
    snap = _snapshot(claude={"status": "missing-cookies", "limits": []})
    mirror, scroller = _probe(tmp_path, snap, ["item.metricsBodyHeight()", _SCROLLER], provider="claude")
    assert scroller is not None, "scroller not found"
    assert scroller[0] is False, scroller
    cost = 107 + 20  # section base + its token-type line
    assert mirror == 50 + 40 + 8 + cost  # message + sign-in button, one gap, the cost section


@pytest.mark.real_clock("the QML child process reads the real clock")
def test_compact_panel_counts_the_reset_down_and_flags_a_stale_reading(tmp_path):
    soon = _iso(dt.timedelta(hours=3, minutes=10))
    snap = _snapshot(grok={"stale": True, "fetchedAt": _iso(-dt.timedelta(days=1)),
                           "limits": [{"label": "Weekly", "percent": 99.6, "reset": "Resets in 9d 1h",
                                       "resetAt": soon}]})
    reset, stale, summary, pace = _probe(
        tmp_path, snap, ["item.panelResetText()", "item.readingStale", "item.usageSummary()", "item.panelPaceText()"],
        provider="grok", component="CompactRepresentation")
    assert reset == "3h" and stale is True and summary == "99%" and pace == "--"
    fresh = _probe(tmp_path, _snapshot(), ["item.readingStale"], provider="codex", component="CompactRepresentation")
    assert fresh == [False]


def test_compact_empty_state_prints_a_failed_refresh_once_and_keeps_the_status_hint(tmp_path):
    snap = _snapshot(codex={"status": "not-running", "limits": []})
    err = "Backend did not respond in time"
    msg, strip, mode = _probe(tmp_path, snap, ["item.emptyStateMessage()", "item.degradedText()",
                                               "item.emptyStateMode()"], provider="codex", lastError=err)
    assert mode == "compact"
    assert "Codex isn't running" in msg and err not in msg
    assert err in strip
    # full mode: the body prints the error itself and the strip stays quiet
    full = _snapshot(codex={"status": "not-running", "limits": []})
    for key in ("costSummary",):
        full["providers"]["codex"].pop(key, None)
    msg, strip, mode = _probe(tmp_path, full, ["item.emptyStateMessage()", "item.degradedText()",
                                               "item.emptyStateMode()"], provider="codex", lastError=err)
    assert mode == "full" and msg == err and strip == ""


def test_empty_state_uses_activate_area_and_data_driven_recovery():
    src = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", src)
    assert "ActivateArea {" in src
    assert "root.emptyStateRecoveryActions()" in src
    assert "root.emptyStateShowsHideTab()" in src
    assert 'root.triggerRecoveryAction("hide-tab")' in src


def test_degraded_banner_expands_inline_with_untruncated_error_and_actions():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    full_fn = re.search(r"function degradedFullText\(\)\s*\{(.*?)\n    \}", src, re.S)
    assert full_fn and ".slice(0, 80)" not in full_fn.group(1)
    assert "property bool degradedBannerExpanded: false" in src
    assert "degradedBannerExpandedHeight" in src
    assert "root.copyToClipboard(root.degradedFullText()" in src
    assert "TextEdit {" in src and "id: clipboardHelper" in src

    expanded = re.search(r"ColumnLayout\s*\{\s*id:\s*degradedBannerContent\b(.*?)\n            \}", src, re.S)
    assert expanded, "degradedBannerContent ColumnLayout not found"
    body = expanded.group(1)

    # Expanded primary action reuses degradedAction()/triggerDegradedAction() and hides on informational banners.
    assert "RowLayout {" in body
    assert "readonly property string actionKind: root.degradedAction()" in body
    assert "readonly property bool actionBusy: root.degradedActionBusy(actionKind)" in body
    assert "visible: actionKind.length > 0" in body
    assert "onActivated: root.triggerDegradedAction()" in body
    assert "root.refreshRequested()" not in body
    assert 'actionKind === "unlock"' in body
    assert 'actionKind === "dismiss-notify"' in body
    assert 'actionKind === "retry-config"' in body
    assert "root.degradedActionBusyLabel(bannerActionButton.actionKind)" in body
    assert "root.degradedActionBusyDescription(bannerActionButton.actionKind)" in body
    assert "Accessible.description:" in body

    # Context-aware copy label switches between Copy details (informational) and Copy error.
    assert 'root.degradedIsInformational() ? i18n("Copy details") : i18n("Copy error")' in body

    # Visible Collapse button with upward chevron aligned right in RowLayout, preserving focus handoff.
    assert 'text: "▴"' in body
    assert 'text: i18n("Collapse")' in body
    assert "Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)" in body
    assert "id: degradedBannerCollapse" in body
    assert "keyNavHost: root" in body
    assert "focusFallback: degradedBannerToggle" in body
    assert "onActivated: root.degradedBannerExpanded = false" in body
    assert 'Accessible.name: root.degradedIsInformational() ? i18n("Collapse notice details") : i18n("Collapse error details")' in body

    pot_src = (REPO / "po" / "plasma_applet_io.github.dlansama.tallybar.pot").read_text(encoding="utf-8")
    assert 'msgid "Collapse"' in pot_src
    assert 'msgid "Saving…"' in pot_src
    assert 'msgid "Copy details"' in pot_src
    assert 'msgid "Expand notice details"' in pot_src
    assert 'msgid "Collapse notice details"' in pot_src


def test_settings_popout_displays_config_error_and_diagnostics_copy():
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert 'i18n("Save failed: %1", root.configError)' in src
    assert 'root.copyToClipboard(root.configError, "config-error")' in src
    assert 'i18n("DIAGNOSTICS")' in src
    assert 'i18n("Copy diagnostics JSON")' in src
    assert "root.copyDiagnosticsJson()" in src


# ---- browser profile pinning & cookieHint ----------------------------------------------

def test_cookie_hint_target_prefers_pinned_profile_with_display_name():
    telemetry = {
        "config": {
            "cookieSources": {
                "claude": {"browser": "Chrome", "profile": "Profile 1"},
                "gemini": "auto",
            }
        },
        "diagnostics": {
            "browser": {
                "availableStores": [
                    {"browser": "Chrome", "profile": "Profile 1", "displayName": "Work", "family": "chrome"},
                    {"browser": "Zen", "profile": "abc.default", "displayName": "Default", "family": "gecko"},
                ],
                "stores": [
                    {"browser": "Chrome", "profile": "Default", "displayName": "Personal", "decrypted": 50, "lastUsedUnix": 1700000000},
                    {"browser": "Zen", "profile": "abc.default", "displayName": "Default", "decrypted": 0, "lastUsedUnix": 1750000000},
                ],
            }
        },
    }
    pinned = _js("resolveCookieHintTarget", telemetry, "claude")
    assert pinned["pinned"] is True
    assert pinned["label"] == "Chrome (Work)"

    # In Auto mode, the most recently active store wins — including Gecko stores with decrypted == 0.
    auto = _js("resolveCookieHintTarget", telemetry, "gemini")
    assert auto["pinned"] is False
    assert auto["label"] == "Zen (Default)"

    # No stores discovered -> null target (triggers generic hint).
    empty = {"config": {"cookieSources": {"claude": "auto"}}, "diagnostics": {"browser": {"stores": [], "availableStores": []}}}
    assert _js("resolveCookieHintTarget", empty, "claude") is None


def test_available_browser_stores_dedupes_and_formats_chip_labels():
    telemetry = {
        "diagnostics": {
            "browser": {
                "availableStores": [
                    {"browser": "Chrome", "profile": "Profile 1", "displayName": "Work", "family": "chrome"},
                    {"browser": "Chrome", "profile": "Profile 1", "displayName": "Work", "family": "chrome"},
                    {"browser": "Vivaldi", "profile": "Default", "displayName": "Default", "family": "vivaldi"},
                ]
            }
        }
    }
    stores = _js("availableBrowserStores", telemetry)
    assert len(stores) == 2
    assert _js("formatBrowserChipLabel", "Chrome", "Profile 1", "Work") == "Chrome · Work"
    assert _js("formatBrowserProfile", "Chrome", "Profile 1", "Work") == "Chrome (Work)"


def test_empty_state_has_change_profile_button_that_opens_settings():
    empty_qml = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    settings_qml = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert 'i18n("Change profile")' in empty_qml
    assert "root.openProfileSettings(" in empty_qml
    assert "root.triggerRecoveryAction(" in empty_qml
    assert "root.providerLoginUrl(root.selectedProvider)" in full_qml
    assert "function openProfileSettings(" in full_qml and "root.settingsDrawerOpen = true;" in full_qml
    assert 'root.settingsTargetSection = "browserProfiles";' in full_qml
    assert 'root.settingsTargetSection = "";' in full_qml
    assert "emptyStateShowsChangeProfile()" in full_qml
    assert 'targetSection === "browserProfiles"' in settings_qml
    assert "settingsPopout.focusBrowserProfiles" in settings_qml
    assert "settingsPopout.scrollToBrowserProfiles" in settings_qml
    assert "settingsScroller.contentY = 0;" in settings_qml
    assert "gridColumns: 2" in settings_qml


def test_cookie_source_save_refreshes_provider_and_queues_when_loading():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "property bool pendingConfigHadCookieSources: false" in main_qml
    assert 'property string pendingRefreshProvider: ""' in main_qml
    assert "UIHelpers.changedCookieSourceProviders(prevConfig, parsed.config)" in main_qml
    assert "root.scheduleCookieSourceRefresh(changed)" in main_qml
    assert "root.drainPendingRefresh()" in main_qml
    # Refreshing hint in cookieHint() prevents telling the user to sign in while refreshing.
    cookie_hint_m = re.search(r"function cookieHint\(\)\s*\{.*?\n    \}", full_qml, re.S)
    assert cookie_hint_m, "cookieHint() not found"
    assert "root.refreshingProvider === root.selectedProvider" in cookie_hint_m.group(0)
    assert "UIHelpers.resolveEffectiveCookieHintSource(root.telemetry, root.selectedProvider)" in cookie_hint_m.group(0)


def test_effective_cookie_hint_source_precedence():
    telemetry = {
        "config": {
            "browserProfile": "Chrome:Work",
            "cookieSources": {
                "claude": {"browser": "Firefox", "profile": "Personal"},
                "gemini": "auto",
                "codex": "manual",
            },
        },
        "diagnostics": {
            "browser": {
                "availableStores": [
                    {"browser": "Chrome", "profile": "Work", "displayName": "Work", "family": "chrome"},
                    {"browser": "Firefox", "profile": "Personal", "displayName": "Personal", "family": "gecko"},
                    {"browser": "Zen", "profile": "abc.default", "displayName": "Default", "family": "gecko"},
                ],
                "stores": [
                    {"browser": "Zen", "profile": "abc.default", "displayName": "Default", "decrypted": 0, "lastUsedUnix": 1750000000},
                ],
            }
        },
    }
    # 1. Per-provider manual cookie takes top precedence.
    assert _js("resolveEffectiveCookieHintSource", telemetry, "codex") == {"mode": "manual", "label": ""}
    # 2. Per-provider pin overrides global browserProfile.
    assert _js("resolveEffectiveCookieHintSource", telemetry, "claude") == {
        "mode": "provider-pin",
        "label": "Firefox (Personal)",
    }
    # 3. Global browserProfile applies to Auto providers.
    assert _js("resolveEffectiveCookieHintSource", telemetry, "gemini") == {
        "mode": "global-default",
        "label": "Chrome · Work",
    }
    # 4. Without global browserProfile, Auto falls back to most recently active store.
    telemetry_auto = {**telemetry, "config": {**telemetry["config"], "browserProfile": ""}}
    assert _js("resolveEffectiveCookieHintSource", telemetry_auto, "gemini") == {
        "mode": "auto",
        "label": "Zen (Default)",
    }
    # 5. No stores and no global profile -> none.
    empty = {"config": {"browserProfile": "", "cookieSources": {"gemini": "auto"}}, "diagnostics": {"browser": {"stores": [], "availableStores": []}}}
    assert _js("resolveEffectiveCookieHintSource", empty, "gemini") == {"mode": "none", "label": ""}


def test_settings_popout_consolidates_browser_profiles_into_advanced_tab():
    settings_qml = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # Display tab no longer renders a duplicate BROWSER PROFILE section.
    display_start = settings_qml.index("id: displayTabSection")
    alerts_start = settings_qml.index("id: alertsTabSection")
    advanced_start = settings_qml.index("id: advancedTabSection")
    display_sec = settings_qml[display_start:alerts_start]
    alerts_sec = settings_qml[alerts_start:advanced_start]
    advanced_sec = settings_qml[advanced_start:]

    assert 'i18n("BROWSER PROFILE")' not in settings_qml
    assert "browserProfileOptions()" not in display_sec
    assert "browserProfileOptions()" not in alerts_sec

    # Advanced tab ACCOUNTS renders both default profile picker and per-provider accounts list + profile pin picker.
    assert 'i18n("ACCOUNTS")' in advanced_sec
    assert "id: accountsListColumn" in advanced_sec
    assert "id: defaultBrowserProfileGrid" in advanced_sec
    assert "model: settingsCard.defaultBrowserProfileOptions.length" in advanced_sec
    assert "id: defaultBpChipTip" in advanced_sec
    assert "id: browserProfileGrid" in advanced_sec
    assert "model: settingsCard.advancedProfileOptions.length" in advanced_sec
    assert "text: root.browserProfileCaption()" in advanced_sec
    assert 'i18n("Default (%1)"' in settings_qml
    assert "only from" not in full_qml
    assert 'i18n("Pinned per provider. Never switches silently.")' not in settings_qml



def test_cost_section_height_definition_subtracts_missing_week_line():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "readonly property int costWeekLineHeight: root.scaledPx(21)" in src
    body = re.search(r"function costSectionHeight\(\)\s*\{.*?\n    \}", src, re.S).group(0)
    assert "root.weekCostText(" in body and "root.costWeekLineHeight" in body


def test_cost_section_height_collapses_without_week_line(tmp_path):
    with_week = _snapshot()
    without_week = _snapshot()
    without_week["providers"]["claude"]["costSummary"]["last7Days"] = ""
    without_week["providers"]["claude"]["costSummary"]["weekLine"] = ""
    h_with = _probe(tmp_path, with_week, ["item.costSectionHeight()"], provider="claude")[0]
    h_without, scroller = _probe(tmp_path, without_week, ["item.costSectionHeight()", _SCROLLER], provider="claude")
    assert h_without == h_with - 21
    assert scroller is not None and scroller[0] is False, scroller


def test_incident_strip_mirrors_height_and_marks_tabs(tmp_path):
    incident = {
        "level": "major",
        "title": "Elevated API errors on Claude",
        "updatedAt": "2026-12-09T12:00:00Z",
        "url": "https://status.claude.com/",
    }
    plain = _snapshot()
    plain_chrome, plain_fit = _probe(tmp_path, plain, ["item.popupChromeHeight", "item.popupFitHeight"],
                                     provider="claude")

    snap = _snapshot(
        claude={"status": "ok", "stale": True, "incident": incident},
        gemini={"status": "ok", "incident": {
            "level": "minor",
            "title": "Gemini API degraded",
            "updatedAt": "2026-12-09T12:00:00Z",
            "url": "https://www.google.com/appsstatus/dashboard/incidents/gem1",
        }},
    )
    snap["config"]["mutedProviders"] = ["gemini"]

    text, url, chrome, fit, claude_bad, claude_msg, gemini_bad = _probe(
        tmp_path, snap,
        [
            "item.incidentBannerText()",
            "item.incidentBannerUrl()",
            "item.popupChromeHeight",
            "item.popupFitHeight",
            "item.tabStatusBad('claude')",
            "item.tabStatusMessage('claude')",
            "item.tabStatusBad('gemini')",
        ],
        provider="claude",
    )
    assert text == "Elevated API errors on Claude"
    assert url == "https://status.claude.com/"
    assert chrome == plain_chrome + 36
    # The probe window has a fixed height, so the popup growing by the strip is the
    # no-scrollbar guarantee: the real popup is sized to popupFitHeight.
    assert fit == plain_fit + 36
    # A body short enough for the probe window shows the real layout matches the mirror.
    short = copy.deepcopy(snap)
    short["providers"]["claude"]["limits"] = short["providers"]["claude"]["limits"][:1]
    scroller = _probe(tmp_path, short, [_SCROLLER], provider="claude")[0]
    assert scroller is not None and scroller[0] is False, scroller
    assert claude_bad is True
    assert claude_msg == "Elevated API errors on Claude"
    assert gemini_bad is False


def test_per_provider_refresh_wiring_in_qml():
    main = (UI / "main.qml").read_text(encoding="utf-8")
    assert 'property string refreshingProvider: ""' in main
    assert "function refreshProvider(provider)" in main
    assert '" --provider " + provider' in main
    assert "root.providerOrder.indexOf(key) < 0" in main
    assert "refreshingProvider: root.refreshingProvider" in main
    assert "onProviderRefreshRequested:" in main
    refresh_provider = re.search(r"function refreshProvider\(provider\).*?\n    \}", main, re.S).group(0)
    assert 'key === "all"' in refresh_provider
    assert "root.refresh();" in refresh_provider
    assert refresh_provider.index('key === "all"') < refresh_provider.index("root.providerOrder.indexOf(key) < 0")
    watchdog = re.search(r"id:\s*refreshWatchdog.*?\n    \}", main, re.S).group(0)
    assert 'root.refreshingProvider = "";' in watchdog

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert 'property string refreshingProvider: ""' in full
    assert "signal providerRefreshRequested(string provider)" in full
    assert "function isSelectedProviderRefreshing()" in full
    updated = re.search(r"function updatedText\(\).*?\n    \}", full, re.S).group(0)
    assert "root.isSelectedProviderRefreshing()" in updated

    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    assert 'source: "view-refresh"' in header
    assert "PlainToolTip" in header
    assert "Accessible.role: Accessible.Button" in header
    assert "function requestRefresh()" in header
    assert "root.isAllView()" in header
    assert "root.refreshRequested()" in header
    assert "root.providerRefreshRequested(root.selectedProvider)" in header
    assert "ActivateArea" in header
    on_activated = re.search(r"onActivated:\s*\{.*?\}", header, re.S).group(0)
    assert "refreshProviderButton.requestRefresh();" in on_activated


_HEADER_REFRESH_PROBE = (
    "(function(){"
    "function findBtn(o){"
    "if(o&&typeof o.requestRefresh==='function')return o;"
    "for(let i=0;i<(o&&o.children?o.children.length:0);++i){"
    "const hit=findBtn(o.children[i]);if(hit)return hit;"
    "}return null;}"
    "const btn=findBtn(item);"
    "if(!btn)return null;"
    "let mouse=null;"
    "for(let i=0;i<btn.children.length;++i){"
    "if(typeof btn.children[i].clicked==='function'){mouse=btn.children[i];break;}"
    "}"
    "let fullCount=0;const provs=[];"
    "item.refreshRequested.connect(function(){fullCount+=1;});"
    "item.providerRefreshRequested.connect(function(p){provs.push(p);});"
    "if(mouse)mouse.clicked(null);"
    "btn.requestRefresh();"
    "item.loading=true;"
    "item.refreshingProvider=item.isAllView()?'':item.selectedProvider;"
    "const refreshing=item.isSelectedProviderRefreshing();"
    "const subtitle=item.updatedText();"
    "btn.requestRefresh();"
    "return [Boolean(mouse),item.isAllView(),fullCount,provs,refreshing,subtitle];"
    "})()"
)


def test_probe_header_refresh_routes_all_tab_to_full_refresh(tmp_path):
    snap = _snapshot()
    all_res = _probe(tmp_path, snap, [_HEADER_REFRESH_PROBE], provider="all")[0]
    assert all_res == [True, True, 2, [], True, "Refreshing"], all_res

    claude_res = _probe(tmp_path, snap, [_HEADER_REFRESH_PROBE], provider="claude")[0]
    assert claude_res == [True, False, 0, ["claude", "claude"], True, "Refreshing"], claude_res


_WARNING_PULSE_STATE = (
    "(function f(o){"
    "if(o.warning!==undefined&&o.pulse!==undefined&&o.resources){"
    "for(let j=0;j<o.resources.length;++j){"
    "const r=o.resources[j];"
    "if(r.running!==undefined&&r.loops!==undefined)"
    "return [Boolean(o.warning),Boolean(r.running),Number(o.pulse)];"
    "}}"
    "for(let i=0;i<(o.children?o.children.length:0);++i){"
    "const hit=f(o.children[i]);if(hit)return hit;"
    "}return null;})(item)"
)


def test_warning_pulse_stops_when_host_collapsed_and_runs_when_expanded(tmp_path):
    snap = _snapshot(codex={"limits": [{"label": "Session", "percent": 82.0, "reset": "Resets in 1h"}]})
    collapsed = _probe(tmp_path, snap, [_WARNING_PULSE_STATE], provider="codex", hostExpanded=0)[0]
    expanded = _probe(tmp_path, snap, [_WARNING_PULSE_STATE], provider="codex", hostExpanded=1)[0]
    assert collapsed == [True, False, 1.0], collapsed
    assert expanded is not None and expanded[0] is True and expanded[1] is True, expanded


def test_degraded_banner_has_plain_tooltip_and_inline_action_chip():
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "id: degradedBanner" in full_qml
    assert "PlainToolTip {" in full_qml
    assert "function degradedAction()" in full_qml
    assert "id: degradedActionButton" in full_qml
    assert "root.unlockWalletRequested()" in full_qml
    assert "root.refreshRequested()" in full_qml
    # No raw exception slicing in degradedText / refreshFailedText.
    assert "String(d.fatal).slice(" not in full_qml
    assert "root.lastError.slice(" not in full_qml


def test_empty_state_has_keyboard_accessible_retry_button_and_lockstep_height():
    empty_qml = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "id: recoveryRow" in empty_qml
    assert re.search(r"ActivateArea\s*\{\s*id:\s*actionMouse\b", empty_qml)
    assert "busy: actionButton.isBusy" in empty_qml
    assert "onActivated: root.triggerRecoveryAction(actionButton.modelData)" in empty_qml
    assert "Accessible.role: Accessible.Button" in empty_qml
    assert "function emptyStateRecoveryActions()" in full_qml
    assert "root.emptyStateShowsAction() ? root.emptyStateCompactButtonHeight : 0" in full_qml
    assert "root.emptyStateShowsAction() ? root.scaledPx(174) : root.scaledPx(130)" in full_qml
    assert 'status === "cookie-decrypt-failed"' in full_qml


def test_degraded_banner_action_and_empty_state_retry_probe(tmp_path):
    snap = _snapshot(claude={"status": "unauthorized", "signInHint": "terminal", "limits": [],
                             "message": "Claude Code sign-in expired; open Claude Code to renew it"})
    snap["diagnostics"] = {"browser": {"kwallet": {"status": "wallet-locked"}}}
    action, sign_in, actions, scroller = _probe(
        tmp_path, snap,
        ["item.degradedAction()", "item.emptyStateShowsSignIn()", "item.emptyStateRecoveryActions()", _SCROLLER],
        provider="claude")
    assert (action, sign_in) == ("unlock", False)
    assert "retry" in actions
    assert scroller[0] is False, scroller

    snap2 = _snapshot(claude={"status": "cookie-decrypt-failed", "limits": []})
    snap2["diagnostics"] = {"orchestrator_error": "boom"}
    action2, msg2, actions2, sign_in2 = _probe(
        tmp_path, snap2,
        ["item.degradedAction()", "item.emptyStateMessage()", "item.emptyStateRecoveryActions()", "item.emptyStateShowsSignIn()"],
        provider="claude")
    assert (action2, sign_in2) == ("retry", False)
    assert "retry" in actions2
    assert "decrypt" in msg2.lower()


def test_qml_has_secret_service_and_sandboxed_browser_recovery_copy():
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    helpers_js = UI_HELPERS_JS.read_text(encoding="utf-8")
    assert "UIHelpers.localizedStatusLabel(" in full_qml
    assert "detailedCookieError: true" in full_qml
    assert "keyringName: root.activeKeyringName()" in full_qml
    assert 'case "cookie-decrypt-failed":' in helpers_js
    assert 'i18n("Cookie decrypt failed")' in helpers_js
    assert "function activeKeyringName()" in full_qml
    assert "function keyringLockStatus()" in full_qml
    assert "(native, Flatpak, or Snap)" in full_qml


def test_secret_service_and_cookie_decrypt_failed_probe(tmp_path):
    snap = _snapshot(
        claude={"status": "cookie-decrypt-failed", "limits": [], "message": "Long backend paragraph"},
        gemini={"status": "wallet-locked", "limits": []},
        codex={"status": "missing-cookies", "limits": []},
    )
    snap["diagnostics"] = {
        "browser": {
            "kwallet": {"status": "unavailable"},
            "secretService": {"status": "wallet-locked"},
            "activeKeyring": "Secret Service",
            "stores": [],
        }
    }
    cue_decrypt, cue_locked, degraded_act, msg_decrypt = _probe(
        tmp_path,
        snap,
        [
            'item.overviewStatusCue("claude")',
            'item.overviewStatusCue("gemini")',
            "item.degradedAction()",
            "item.emptyStateMessage()",
        ],
        provider="claude",
    )
    assert cue_decrypt == "Cookie decrypt failed"
    assert cue_locked == "Secret Service locked"
    assert degraded_act == "unlock"
    assert "Secret Service" in msg_decrypt
    assert "Flatpak" in msg_decrypt

    msg_locked, msg_hint = _probe(
        tmp_path,
        snap,
        ["item.emptyStateMessage()", "item.cookieHint()"],
        provider="gemini",
    )
    assert "Secret Service" in msg_locked
    assert "Flatpak" in msg_hint and "Snap" in msg_hint


# ---- scoped All-AI totals, budget emphasis & CostPopout budget pace --------------------

def test_provider_in_budget_scope_excludes_hidden_only():
    assert _js("providerInBudgetScope", "claude", ["claude", "codex"]) is True
    assert _js("providerInBudgetScope", "gemini", ["claude", "codex"]) is False
    assert _js("providerInBudgetScope", "codex", ["claude", "codex"]) is True
    assert _js("providerInBudgetScope", "claude", []) is True


def test_all_ai_totals_scopes_sorts_and_computes_shares():
    providers = {
        "codex": {
            "label": "Codex",
            "accentColor": "#10a37f",
            "costSummary": {
                "cost30d": 120.0,
                "monthlyTokenUsage": [{"inMonth": True, "cost": 88.0}],
            },
        },
        "claude": {
            "label": "Claude",
            "accentColor": "#d97757",
            "costSummary": {
                "cost30d": 500.0,
                "monthlyTokenUsage": [
                    {"inMonth": True, "cost": 412.0},
                    {"inMonth": False, "cost": 99.0},
                ],
            },
        },
        "gemini": {
            "label": "Gemini",
            "accentColor": "#4285f4",
            "costSummary": {
                "cost30d": 60.0,
                "monthlyTokenUsage": [{"inMonth": True, "cost": 42.0}],
            },
        },
        "antigravity": {
            "label": "Antigravity",
            "accentColor": "#00c2a8",
            "costSummary": {
                "cost30d": 300.0,
                "monthlyTokenUsage": [{"inMonth": True, "cost": 250.0}],
            },
        },
        "grok": {
            "label": "Grok",
            "accentColor": "#d4d4d8",
            "costSummary": {
                "cost30d": 200.0,
                "monthlyTokenUsage": [{"inMonth": True, "cost": 180.0}],
            },
        },
    }
    # Antigravity is hidden (excluded); Grok is visible (included even if muted for alerts).
    enabled = ["codex", "claude", "gemini", "grok"]

    with_budget = _js("allAiTotals", providers, enabled, 500)
    assert with_budget["has"] is True
    assert with_budget["mtd"] == pytest.approx(722.0)
    assert with_budget["m30"] == pytest.approx(880.0)
    assert [e["key"] for e in with_budget["entries"]] == ["claude", "grok", "codex", "gemini"]
    assert [e["sharePct"] for e in with_budget["entries"]] == [82, 36, 18, 8]
    assert with_budget["entries"][0]["accentColor"] == "#d97757"

    no_budget = _js("allAiTotals", providers, enabled, 0)
    assert [e["key"] for e in no_budget["entries"]] == ["claude", "grok", "codex", "gemini"]
    assert [e["sharePct"] for e in no_budget["entries"]] == [57, 23, 14, 7]

    # When all providers with cost are hidden, has is False.
    none_in_scope = _js("allAiTotals", providers, ["other"], 500)
    assert none_in_scope["has"] is False
    assert none_in_scope["entries"] == []


@pytest.mark.parametrize("amount, budget, expected", [
    (0, 0, "normal"),
    (79.9, 100, "normal"),
    (80.0, 100, "near"),
    (99.9, 100, "near"),
    (100.0, 100, "over"),
    (108.0, 100, "over"),
])
def test_all_ai_budget_status_tiers(amount, budget, expected):
    assert _js("allAiBudgetStatus", amount, budget) == expected


def test_all_ai_projected_month_cost_matches_backend_calendar_pace():
    # Day 9 of June (30 days): $45 mtd -> 45 / 9 * 30 = $150.
    got_day9 = _node(
        UI_HELPERS_JS,
        "console.log(JSON.stringify(m.allAiProjectedMonthCost(45, new Date(2026, 5, 9))))",
    )
    assert got_day9 == pytest.approx(150.0)
    # Before day 3: left at mtd.
    got_day2 = _node(
        UI_HELPERS_JS,
        "console.log(JSON.stringify(m.allAiProjectedMonthCost(45, new Date(2026, 5, 2))))",
    )
    assert got_day2 == pytest.approx(45.0)


def test_action_footer_and_cost_popout_budget_wiring_and_height_mirrors():
    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    popout = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # ActionFooter: interactive allAiRow, PlainToolTip, keyboard/a11y, budget track, breakdown tab switch.
    assert "PlainToolTip" in footer
    assert "root.allAiExpanded = !root.allAiExpanded" in footer
    assert "root.allAiSectionHeight()" in footer
    assert "root.allAiHeaderHeight()" in footer
    assert "root.allAiBreakdownHeight()" in footer
    assert "actionFooter.root.providerRequested(entryRow.entry.key)" in footer
    assert "id: budgetTrack" in footer
    assert "triggerHovered: allAiMouse.containsMouse" in footer

    # FullRepresentation: height mirrors single-sourced for both ActionFooter and CostPopout.
    assert "root.allAiSectionHeight()" in full
    assert "root.costBudgetPaceRowHeight" in full
    assert "if (root.monthlyBudgetValue() > 0)" in full

    # CostPopout: conditional Budget pace row mirrored by costBudgetPaceRowHeight.
    assert 'i18n("Budget pace")' in popout
    assert "root.costBudgetPaceRowHeight" in popout
    assert "visible: root.monthlyBudgetValue() > 0" in popout
    assert "root.budgetPaceText()" in popout


# ---- busy actions & Settings recovery regressions --------------------------------------

def test_action_footer_disables_only_refresh_while_loading():
    src = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert 'readonly property bool isBusy: root.loading && String(quickAction.action.command || "") === "refresh"' in src
    assert "Layout.preferredHeight: root.quickActionStripHeight" in src
    assert 'readonly property string tooltipText: quickAction.isBusy' in src
    assert 'text: quickAction.tooltipText' in src
    assert re.search(r"ActivateArea\s*\{\s*id:\s*quickActionMouse\b", src)
    assert "busy: quickAction.isBusy" in src
    assert "enabled: !quickAction.isBusy" not in src
    assert "activeFocusOnTab: !quickAction.isBusy" not in src
    assert 'Accessible.name: quickAction.isBusy ? i18n("Refreshing…") : (quickAction.action.label || "")' in src


def test_empty_state_disables_unlock_button_while_loading():
    src = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    action_btn = re.search(r"Rectangle\s*\{\s*id:\s*actionButton\b.*?\n            \}", src, re.S)
    assert action_btn, "actionButton block not found"
    body = action_btn.group(0)
    assert "height: emptyStateSection.sp(32)" in body
    assert 'actionButton.modelData === "unlock"' in body
    assert "opacity: actionButton.isBusy ?" in body
    assert "textFormat: Text.PlainText" in body
    assert 'i18n("Refreshing…")' in body
    assert re.search(r"ActivateArea\s*\{\s*id:\s*actionMouse\b", body)
    assert "busy: actionButton.isBusy" in body
    assert "enabled: !actionButton.isBusy" not in body
    assert "activeFocusOnTab: !actionButton.isBusy" not in body


def test_qml_reflects_secret_service_and_kwallet_backends():
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    compact_qml = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    helpers_js = UI_HELPERS_JS.read_text(encoding="utf-8")
    assert "function isSecretServiceKeyring()" in full_qml
    assert 'i18n("Unlock Keyring")' in full_qml
    assert 'i18n("Unlock KWallet")' in full_qml
    assert 'i18n("Keyring is locked — unlock it for full usage data")' in full_qml
    assert 'i18n("KWallet is locked — unlock it for full usage data")' in full_qml
    assert "UIHelpers.localizedStatusLabel(" in compact_qml
    assert "secretServiceKeyring: root.isSecretServiceKeyring()" in compact_qml
    assert 'i18n("keyring locked")' in helpers_js
    assert 'i18n("KWallet locked")' in helpers_js
    assert 'i18n("Unlock Keyring")' in main_qml
    assert 'i18n("%1: keyring locked", plabel)' in main_qml


def test_degraded_banner_action_chip_disabled_while_loading():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    chip = re.search(r"ActivateArea\s*\{\s*id:\s*degradedActionMouse\b(.*?)\n                    \}", src, re.S)
    assert chip, "degradedActionMouse ActivateArea block not found"
    assert "busy: degradedActionButton.actionBusy" in chip.group(1)
    assert "enabled: !root.loading" not in chip.group(1)
    assert "activeFocusOnTab: !root.loading" not in chip.group(1)
    assert "enabled: !degradedActionButton.actionBusy" not in chip.group(1)
    assert "activeFocusOnTab: !degradedActionButton.actionBusy" not in chip.group(1)


def test_degraded_banner_scoped_busy_chevron_and_informational_copy_contracts():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    main = (UI / "main.qml").read_text(encoding="utf-8")

    # Scoped busy helpers and informational classifier exist with expected branches.
    busy_fn = re.search(r"function degradedActionBusy\(actionKind\)\s*\{(.*?)\n    \}", full, re.S)
    assert busy_fn, "degradedActionBusy helper not found"
    assert 'actionKind === "retry" || actionKind === "unlock"' in busy_fn.group(1)
    assert "return root.loading;" in busy_fn.group(1)
    assert 'actionKind === "retry-config"' in busy_fn.group(1)
    assert "return root.configSaving;" in busy_fn.group(1)
    assert "return false;" in busy_fn.group(1)

    label_fn = re.search(r"function degradedActionBusyLabel\(actionKind\)\s*\{(.*?)\n    \}", full, re.S)
    assert label_fn, "degradedActionBusyLabel helper not found"
    assert 'i18n("Saving…")' in label_fn.group(1)
    assert 'i18n("Refreshing…")' in label_fn.group(1)

    desc_fn = re.search(r"function degradedActionBusyDescription\(actionKind\)\s*\{(.*?)\n    \}", full, re.S)
    assert desc_fn, "degradedActionBusyDescription helper not found"
    assert 'actionKind === "retry-config"' in desc_fn.group(1)
    assert 'i18n("A refresh is already in progress")' in desc_fn.group(1)

    info_fn = re.search(r"function degradedIsInformational\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert info_fn, "degradedIsInformational helper not found"
    assert "root.degradedText().length > 0 && root.degradedAction().length === 0" in info_fn.group(1)

    # Collapsed banner includes a disclosure chevron and context-aware expand description.
    chevron = re.search(r"Text\s*\{\s*id:\s*degradedBannerChevron\b(.*?)\n                        \}", full, re.S)
    assert chevron, "degradedBannerChevron Text block not found"
    assert 'text: "▾"' in chevron.group(1)
    assert "textFormat: Text.PlainText" in chevron.group(1)
    assert "font.pixelSize: root.scaledPx(10)" in chevron.group(1)

    toggle = re.search(r"ActivateArea\s*\{\s*id:\s*degradedBannerToggle\b(.*?)\n                    \}", full, re.S)
    assert toggle, "degradedBannerToggle ActivateArea block not found"
    assert 'Accessible.description: root.degradedIsInformational() ? i18n("Expand notice details") : i18n("Expand error details")' in toggle.group(1)

    # Collapsed action chip binds opacity, hover color, label, and busy to actionBusy.
    collapsed_btn = re.search(r"Rectangle\s*\{\s*id:\s*degradedActionButton\b(.*?)\n                \}", full, re.S)
    assert collapsed_btn, "degradedActionButton block not found"
    cbody = collapsed_btn.group(1)
    assert "readonly property bool actionBusy: root.degradedActionBusy(actionKind)" in cbody
    assert "opacity: degradedActionButton.actionBusy ? 0.5 : 1.0" in cbody
    assert "!degradedActionButton.actionBusy && degradedActionMouse.containsMouse" in cbody
    assert "degradedActionButton.actionBusy ? root.degradedActionBusyLabel(degradedActionButton.actionKind) : degradedActionButton.actionLabel" in cbody

    # main.qml tracks configRetrying and keeps configError during an active retry.
    assert "property bool configRetrying: false" in main
    assert "configRetrying: root.configRetrying" in main
    retry_fn = re.search(r"function retryLastConfigWrite\(\)\s*\{(.*?)\n    \}", main, re.S)
    assert retry_fn and "root.configRetrying = true;" in retry_fn.group(1)
    assert "if (!root.configRetrying)" in main
    assert "if ((root.configSaving && !root.configRetrying) || root.configError.length === 0)" in full
    assert "((!root.configSaving || root.configRetrying) && root.configError.length > 0)" in full


def test_probe_degraded_banner_scoped_busy_retry_and_informational(tmp_path):
    snap = _snapshot()
    snap["config"]["notificationsEnabled"] = True
    # 1. dismiss-notify and retry-config stay unblocked while root.loading is true.
    res = _probe(
        tmp_path,
        snap,
        [
            "(item.loading = true, item.notifyError = 'notify-send failed', "
            "[item.degradedAction(), item.degradedActionBusy(item.degradedAction()), item.degradedIsInformational()])",
            "(item.notifyError = '', item.configError = 'could not write config', item.configSaving = false, "
            "[item.degradedAction(), item.degradedActionBusy(item.degradedAction()), item.degradedIsInformational()])",
            # 2. Active config retry keeps banner visible, busy === true, and labels Saving….
            "(item.configSaving = true, item.configRetrying = true, "
            "[item.degradedText().length > 0, item.degradedFullText().indexOf('could not write config') >= 0, "
            "item.degradedAction(), item.degradedActionBusy(item.degradedAction()), "
            "item.degradedActionBusyLabel(item.degradedAction())])",
            # 3. Unrelated save (not retrying) hides config error banner.
            "(item.configRetrying = false, item.configErrorBannerText())",
        ],
    )
    assert res[0] == ["dismiss-notify", False, False]
    assert res[1] == ["retry-config", False, False]
    assert res[2] == [True, True, "retry-config", True, "Saving…"]
    assert res[3] == ""

    # 4. retry and unlock gate on root.loading and label Refreshing….
    snap_retry = _snapshot()
    snap_retry["diagnostics"] = {"orchestrator_error": "boom"}
    res_retry = _probe(
        tmp_path,
        snap_retry,
        [
            "(item.loading = true, [item.degradedAction(), item.degradedActionBusy(item.degradedAction()), "
            "item.degradedActionBusyLabel(item.degradedAction()), item.degradedIsInformational()])",
        ],
    )
    assert res_retry[0] == ["retry", True, "Refreshing…", False]

    snap_unlock = _snapshot()
    snap_unlock["diagnostics"] = {"browser": {"kwallet": {"status": "wallet-locked"}}}
    res_unlock = _probe(
        tmp_path,
        snap_unlock,
        [
            "(item.loading = true, [item.degradedAction(), item.degradedActionBusy(item.degradedAction()), "
            "item.degradedActionBusyLabel(item.degradedAction()), item.degradedIsInformational()])",
        ],
    )
    assert res_unlock[0] == ["unlock", True, "Refreshing…", False]

    # 5. Informational notices return degradedIsInformational() === true.
    for diag in (
        {"cost_scan_running": True},
        {"pricing_catalog_old": True, "pricing_catalog_age_days": 30},
        {"pricing_catalog": "built-in"},
    ):
        snap_info = _snapshot()
        snap_info["diagnostics"] = diag
        res_info = _probe(
            tmp_path,
            snap_info,
            ["[item.degradedText().length > 0, item.degradedAction(), item.degradedIsInformational()]"],
        )
        assert res_info[0] == [True, "", True], (diag, res_info)


def test_pending_refresh_interval_resets_on_save_completion_or_error():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    on_saving = re.search(r"onConfigSavingChanged:\s*\{(.*?)\n    \}", src, re.S)
    assert on_saving, "onConfigSavingChanged not found"
    assert "if (!root.configSaving)" in on_saving.group(1)
    assert "root.pendingRefreshInterval = 0;" in on_saving.group(1)

    on_err = re.search(r"onConfigErrorChanged:\s*\{(.*?)\n    \}", src, re.S)
    assert on_err, "onConfigErrorChanged not found"
    assert "root.pendingRefreshInterval = 0;" in on_err.group(1)

    on_tel = re.search(r"onTelemetryChanged:\s*\{(.*?)\n    \}", src, re.S)
    assert on_tel, "onTelemetryChanged not found"
    assert "if (!root.configSaving)" in on_tel.group(1)
    assert "root.pendingRefreshInterval = 0;" in on_tel.group(1)


def test_settings_error_reopen_is_guarded_and_surfaces_in_degraded_strip_and_popout():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    on_err = re.search(r"onConfigErrorChanged:\s*\{(.*?)\n    \}", full, re.S)
    assert on_err, "onConfigErrorChanged not found"
    assert "if (root.hostExpanded && root.visible)" in on_err.group(1)
    assert "root.settingsDrawerOpen = true;" in on_err.group(1)

    degraded = re.search(r"function degradedText\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert degraded and "root.configErrorBannerText()" in degraded.group(1)

    popout = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", popout)
    detail = re.search(r"AccessibleAlertText\s*\{\s*id:\s*configErrorDetail\b(.*?)\n                    \}", popout, re.S)
    assert detail, "configErrorDetail AccessibleAlertText block not found"
    assert "textFormat: Text.PlainText" in detail.group(1)
    assert "root.configError" in detail.group(1)
    assert 'accessibleName: i18n("Save failed: %1", root.configError)' in detail.group(1)
    assert "PlainToolTip {" in popout and "HoverHandler {" in popout


def test_probe_pending_refresh_interval_recovers_after_failed_save(tmp_path):
    snap = _snapshot()
    snap["config"]["refreshIntervalMinutes"] = 5
    res = _probe(
        tmp_path,
        snap,
        [
            "(item.configSaving = true, item.selectRefreshInterval(15), "
            "item.telemetry = JSON.parse(JSON.stringify(item.telemetry)), "
            "[item.pendingRefreshInterval, item.effectiveRefreshInterval()])",
            "(item.configSaving = false, item.configError = 'disk full', "
            "[item.pendingRefreshInterval, item.effectiveRefreshInterval()])",
            "(item.selectRefreshInterval(15), item.pendingRefreshInterval)",
        ],
    )
    assert res == [[15, 15], [0, 5], 15]


def test_probe_config_error_never_reopens_settings_when_popup_closed(tmp_path):
    snap = _snapshot()
    res = _probe(
        tmp_path,
        snap,
        [
            "(item.settingsDrawerOpen = false, item.hostExpanded = false, "
            "item.configError = '<b>disk full</b>', "
            "[item.settingsDrawerOpen, item.degradedText()])",
            "(item.configError = '', item.settingsDrawerOpen = false, "
            "item.hostExpanded = true, item.visible = false, "
            "item.configError = 'timeout', item.settingsDrawerOpen)",
        ],
    )
    assert res[0][0] is False
    assert "Settings save failed" in res[0][1] and "<b>disk full</b>" in res[0][1]
    assert res[1] is False


# ---- decoupled panel state, Pace/Cost modes, and vertical panel gating -----------------

def test_panel_provider_pinning_percent_label_and_vertical_text_wiring():
    main = (UI / "main.qml").read_text(encoding="utf-8")
    assert "property string popupProvider:" in main
    assert "readonly property string panelProvider:" in main
    panel_prop = re.search(r"readonly property string panelProvider:\s*\{.*?\n    \}", main, re.S).group(0)
    assert "popupProvider" not in panel_prop
    assert "selectedProvider: root.panelProvider" in main
    assert "selectedProvider: root.popupProvider" in main
    assert "verticalPanel: Plasmoid.formFactor === PlasmaCore.Types.Vertical" in main
    assert "Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground" in main
    tooltip = re.search(r"function tooltipText\(\).*?\n    \}", main, re.S).group(0)
    assert "root.panelProvider" in tooltip and "root.popupProvider" not in tooltip
    status = re.search(r"Plasmoid\.status:.*?ActiveStatus", main, re.S).group(0)
    assert "UIHelpers.anyNeedsAttention(" in status
    assert "root.popupProvider" not in status and "root.panelProvider" not in status

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "property bool verticalPanel: false" in full
    assert "verticalPanel: root.verticalPanel" in full
    assert 'function panelProviderValue()' in full
    assert 'function openOnProviderKeys()' in full
    assert 'root.configValue("panelProvider", "")' in full

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "property bool verticalPanel: false" in settings
    assert '"m": "pace", "l": i18n("Pace")' in settings
    assert 'i18n("Vertical panels always show usage bars.")' in settings
    assert 'i18n("PANEL TRACKS")' in settings
    assert "model: settingsCard.openOnKeys.length" in settings
    assert "root.openOnProviderKeys()" in settings
    assert "root.panelProviderValue()" in settings
    assert '"panelProvider": panelProviderChip.targetKey' in settings

    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    assert 'readonly property bool textMode: root.panelMode !== "percent" && !root.vertical' in compact
    mode_label = re.search(r"function panelModeLabel\(\).*?\n    \}", compact, re.S).group(0)
    assert "if (root.vertical)" in mode_label
    assert 'return i18n("Pace");' in mode_label
    assert 'if (mouse.button === Qt.MiddleButton && !root.vertical)' in compact
    assert re.search(r"Keys\.onPressed:[\s\S]*?if\s*\(root\.vertical\)\s*return;", compact)
    assert re.search(r"onWheel:[\s\S]*?if\s*\(root\.vertical\)\s*\{\s*wheel\.accepted\s*=\s*false;\s*return;\s*\}", compact)


def test_compact_panel_pace_and_cost_formatters_via_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")

    def _extract_fn(name: str) -> str:
        m = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", compact)
        assert m, f"function {name} not found"
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(compact[i], 0)
            i += 1
        return compact[m.start():i]

    js = "\n".join([
        "const i18nc = (_ctx, s) => s;",
        _extract_fn("hasFiniteCostToday"),
        _extract_fn("panelCostText"),
        _extract_fn("panelPaceText"),
        """
        function runPace(limit) {
            global.root = { primaryLimit: () => limit };
            return panelPaceText();
        }
        function runCost(selectedProvider, providers, enabled) {
            global.root = {
                selectedProvider,
                telemetry: { providers },
                enabledProviders: () => enabled,
                providerData: () => providers[selectedProvider] || {},
                hasFiniteCostToday
            };
            return panelCostText();
        }
        const out = {
            paceOn: runPace({ paceState: "on-pace", paceDeltaPercent: 0 }),
            paceDeficit: runPace({ paceState: "deficit", paceDeltaPercent: 12.4 }),
            paceReserve: runPace({ paceState: "reserve", paceDeltaPercent: 8.2 }),
            paceMissing: runPace({ percent: 55 }),
            paceNull: runPace(null),
            costMissingSingle: runCost("gemini", { gemini: { limits: [] } }, ["gemini"]),
            costEmptySummary: runCost("gemini", { gemini: { costSummary: {} } }, ["gemini"]),
            costNullToday: runCost("gemini", { gemini: { costSummary: { costToday: null } } }, ["gemini"]),
            costZero: runCost("claude", { claude: { costSummary: { costToday: 0 } } }, ["claude"]),
            costSubDollar: runCost("claude", { claude: { costSummary: { costToday: 0.42 } } }, ["claude"]),
            costWhole: runCost("claude", { claude: { costSummary: { costToday: 41.2 } } }, ["claude"]),
            costThousand: runCost("claude", { claude: { costSummary: { costToday: 1250 } } }, ["claude"]),
            costAllMissing: runCost("all", { gemini: {}, antigravity: { costSummary: {} } }, ["gemini", "antigravity"]),
            costAllMixedZero: runCost("all", { gemini: {}, claude: { costSummary: { costToday: 0 } } }, ["gemini", "claude"]),
            costAllSum: runCost("all", { gemini: {}, claude: { costSummary: { costToday: 25 } }, codex: { costSummary: { costToday: 16 } } }, ["gemini", "claude", "codex"])
        };
        console.log(JSON.stringify(out));
        """,
    ])
    proc = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=20, check=True)
    res = json.loads(proc.stdout)
    assert res == {
        "paceOn": "On",
        "paceDeficit": "+12%",
        "paceReserve": "-8%",
        "paceMissing": "--",
        "paceNull": "--",
        "costMissingSingle": "--",
        "costEmptySummary": "--",
        "costNullToday": "--",
        "costZero": "$0",
        "costSubDollar": "<$1",
        "costWhole": "$41",
        "costThousand": "$1.3K",
        "costAllMissing": "--",
        "costAllMixedZero": "$0",
        "costAllSum": "$41",
    }


def test_probe_vertical_panel_text_mode_and_percent_label(tmp_path):
    snap = _snapshot()
    snap["config"]["panelDisplayMode"] = "pace"
    res = _probe(
        tmp_path,
        snap,
        [
            "(item.vertical = true, item.width = 28, "
            "[item.textMode, item.panelModeLabel(), item.Layout.minimumWidth, "
            "item.Layout.preferredWidth, item.Layout.maximumWidth])",
        ],
        provider="claude",
        component="CompactRepresentation",
    )[0]
    assert res == [False, "Bars", 24, 28, 32], res


def test_probe_pinned_panel_provider_value_in_full_representation(tmp_path):
    snap = _snapshot()
    snap["config"]["panelProvider"] = "codex"
    panel_prov, selected_prov = _probe(
        tmp_path,
        snap,
        ["item.panelProviderValue()", "item.selectedProvider"],
        provider="claude",
    )
    assert panel_prov == "codex"
    assert selected_prov == "claude"


def test_sanitize_stderr_collapses_multiline_and_tracebacks():
    assert _js("sanitizeStderr", "Permission denied: /tmp/config.json\n") == "Permission denied: /tmp/config.json"
    assert _js("sanitizeStderr", "   \n\t\n  ") == ""
    tb = (
        "Traceback (most recent call last):\n"
        "  File \"backend.py\", line 1991, in main\n"
        "    config = update_config_values(updates)\n"
        "PermissionError: [Errno 13] Permission denied: '/tmp/config.json'\n"
    )
    assert _js("sanitizeStderr", tb) == "PermissionError: [Errno 13] Permission denied: '/tmp/config.json'"
    assert _js("sanitizeStderr", "first line\n  second   line\n") == "first line second line"


def test_config_error_recovery_focus_retention_and_notify_clear_contracts():
    main = (UI / "main.qml").read_text(encoding="utf-8")
    assert "property var lastConfigWrite: null" in main
    assert "function retryLastConfigWrite()" in main
    assert "function clearConfigError()" in main
    assert "function clearNotifyError()" in main
    assert "UIHelpers.sanitizeStderr(stderr)" in main
    assert "if (parsed.config.notificationsEnabled === false)" in main
    assert 'root.notifyError = "";' in main
    assert "onRetryConfigWriteRequested:" in main
    assert "onClearConfigErrorRequested:" in main
    assert "onClearNotifyErrorRequested:" in main

    popout = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "enabled: !root.configSaving" not in popout
    assert "opacity: root.configSaving ? 0.55 : 1.0" in popout
    assert "id: configErrorCard" in popout
    assert "id: retryConfigMouse" in popout
    assert "id: dismissConfigMouse" in popout
    assert "root.retryLastConfigWrite()" in popout
    assert "root.clearConfigError()" in popout
    assert "id: notifyErrorRow" in popout
    assert "visible: root.notificationsEnabledValue() && root.notifyError.length > 0" in popout
    assert "id: dismissNotifyMouse" in popout
    assert "root.clearNotifyError()" in popout

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "signal retryConfigWriteRequested()" in full
    assert "signal clearConfigErrorRequested()" in full
    assert "signal clearNotifyErrorRequested()" in full
    assert 'return "retry-config";' in full
    assert 'return "dismiss-notify";' in full
    assert 'else if (action === "retry-config")' in full
    assert 'else if (action === "dismiss-notify")' in full


# ---- accessibility status helpers & non-color text cues -------------------------------

def test_updated_text_has_localized_stale_cue_for_aged_snapshot():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    m = re.search(r"function updatedText\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert m, "updatedText() not found"
    body = m.group(1)
    assert "root.liveLoaded && root.stalenessLevel() > 0" in body
    assert 'i18n("Updated just now (stale)")' in body
    assert 'i18np("Updated %1m ago (stale)"' in body
    assert 'i18np("Updated %1h ago (stale)"' in body
    assert 'i18np("Updated %1d ago (stale)"' in body


def test_budget_pace_and_action_footer_non_color_budget_cues():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    m = re.search(r"function budgetPaceText\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert m, "budgetPaceText() not found"
    pace_body = m.group(1)
    assert "projectedMonthlyCost" not in pace_body
    assert "root.allAiProjectedMonthCost()" in pace_body
    assert "root.monthlyBudgetValue()" in pace_body
    assert 'i18n("~%1 / %2"' in pace_body

    status_m = re.search(r"function budgetPaceStatusText\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert status_m, "budgetPaceStatusText() not found"
    status_body = status_m.group(1)
    assert "root.budgetPaceStatus()" in status_body
    assert 'i18n("Over budget")' in status_body
    assert 'i18n("Near budget")' in status_body

    tip_m = re.search(r"function budgetPaceTooltipText\(nowDate\)\s*\{(.*?)\n    \}", full, re.S)
    assert tip_m, "budgetPaceTooltipText() not found"
    tip_body = tip_m.group(1)
    assert "projectedMonthlyCost" not in tip_body
    assert "root.allAiTotals()" in tip_body
    assert "UIHelpers.allAiProjectedMonthCost(" in tip_body
    assert "root.selectedProvider" in tip_body
    assert "d.getDate() < 3" in tip_body
    assert 'i18n("Days 1–2: projection equals month-to-date spend until day 3.")' in tip_body

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert "property string spendText:" in footer
    assert 'i18n("%1 · Over budget"' in footer
    assert 'i18n("%1 · Near budget"' in footer
    assert "text: allAiRow.spendText" in footer
    mouse = re.search(r"ActivateArea\s*\{\s*id:\s*allAiMouse\b(.*?)\n            \}", footer, re.S)
    assert mouse, "allAiMouse block not found"
    assert "allAiRow.spendText" in mouse.group(1)
    assert 'i18n("Collapse per-provider spend breakdown")' in mouse.group(1)
    assert 'i18n("Expand per-provider spend breakdown")' in mouse.group(1)


def test_overview_provider_row_a11y_ignores_and_description():
    src = (UI / "components" / "OverviewProviderRow.qml").read_text(encoding="utf-8")
    for item_id in ("providerIcon", "statusBadge", "mutedBadge", "chevronLabel"):
        m = re.search(rf"id:\s*{item_id}\b(.*?)\n\s*\}}", src, re.S)
        assert m, f"{item_id} block not found"
        assert "Accessible.ignored: true" in m.group(1), f"{item_id} missing Accessible.ignored: true"

    progress_bar = (UI / "components" / "UsageProgressBar.qml").read_text(encoding="utf-8")
    pace_marker = re.search(r"id:\s*paceMarker\b(.*?)\n\s*\}", progress_bar, re.S)
    assert pace_marker, "paceMarker block not found in UsageProgressBar.qml"
    assert "Accessible.ignored: true" in pace_marker.group(1), "paceMarker missing Accessible.ignored: true"

    assert "readonly property string resetText: row.resetDisplayText()" in src
    desc = re.search(r"function accessibleDescription\(\)\s*\{(.*?)\n    \}", src, re.S)
    assert desc, "accessibleDescription() not found"
    body = desc.group(1)
    assert "row.summaryText()" in body
    assert "row.resetText" in body
    assert "track.pacePct >= 0" in body and 'i18n("Pace %1%"' in body
    assert "row.statusBad" in body and "root.tabStatusMessage(row.providerKey)" in body
    assert "row.muted" in body and 'i18n("Muted")' in body
    assert 'i18n("Open %1 details", row.providerLabel)' in body
    assert "Accessible.description: row.accessibleDescription()" in src


def test_compact_representation_all_mode_status_and_text_mode_a11y():
    src = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    assert "UIHelpers.badStatusProviderKeys(" in src
    assert "function statusTextFor(status)" in src
    assert 'i18np("%1 provider needs attention", "%1 providers need attention"' in src
    assert "root.textMode ? root.panelText() : root.usageSummary()" in src


@pytest.mark.real_clock("the QML child process reads the real clock")
def test_probe_updated_text_marks_aged_live_snapshot_stale(tmp_path):
    snap = _snapshot()
    snap["timestamp"] = _iso(-dt.timedelta(minutes=25))
    snap["config"]["refreshIntervalMinutes"] = 5
    for p in snap["providers"].values():
        p.pop("fetchedAt", None)
        p.pop("stale", None)
    txt = _probe(tmp_path, snap, ["item.updatedText()"], provider="claude", liveLoaded=1)[0]
    assert "(stale)" in txt and "25m ago" in txt


@pytest.mark.real_clock("the QML child process reads the real clock")
def test_probe_budget_pace_text_includes_near_and_over_labels(tmp_path):
    snap_near = _snapshot()
    snap_near["config"]["monthlyBudget"] = 100
    for k, p in snap_near["providers"].items():
        if "costSummary" in p:
            p["costSummary"]["monthlyTokenUsage"] = [{"inMonth": True, "cost": 85.0 if k == "claude" else 0.0}]
            p["costSummary"]["projectedMonthlyCost"] = 999.0 if k == "claude" else 0.0
    near_pace, near_status, early_tip, mid_tip = _probe(
        tmp_path,
        snap_near,
        [
            "item.budgetPaceText()",
            "item.budgetPaceStatusText()",
            "item.budgetPaceTooltipText(new Date(2026, 5, 2))",
            "item.budgetPaceTooltipText(new Date(2026, 5, 15))",
        ],
        provider="claude",
    )
    assert near_pace.startswith("~$") and "/ $100" in near_pace
    assert "%" not in near_pace
    assert near_status in ("Near budget", "Over budget")
    assert "Days 1–2: projection equals month-to-date spend until day 3." in early_tip
    assert "Claude this month: $85.00 (85% of budget)" in early_tip
    assert "All AI calendar pace: ~$170 / $100 (170%)" in mid_tip
    assert "Over budget" in mid_tip

    snap_over = copy.deepcopy(snap_near)
    snap_over["config"]["monthlyBudget"] = 50
    over_status = _probe(tmp_path, snap_over, ["item.budgetPaceStatusText()"], provider="claude")[0]
    assert over_status == "Over budget"


# ---- ExtraUsageSection remaining mode & credit-only label guard ------------------------

_EXTRA_USAGE_STATE = (
    "(function f(o){"
    "if(o.hasBar!==undefined&&o.barPct!==undefined){"
    "const track=o.children&&o.children[2];"
    "const fill=track&&((track.contentItem&&track.contentItem.children&&track.contentItem.children[0])"
    "||(track.children&&track.children[0]));"
    "const pctText=o.children&&o.children[4];"
    "return {"
    "visible:Boolean(o.visible),"
    "hasBar:Boolean(o.hasBar),"
    "barPct:Number(o.barPct),"
    "fillWidth:fill?Number(fill.width):-1,"
    "percentVisible:pctText?Boolean(pctText.visible):null,"
    "percentText:pctText?String(pctText.text):null"
    "};}"
    "for(let i=0;i<(o.children?o.children.length:0);++i){"
    "const hit=f(o.children[i]);if(hit)return hit;"
    "}return null;})(item)"
)


def test_extra_usage_section_inverts_bar_and_guards_percent_label():
    extra = (UI / "components" / "ExtraUsageSection.qml").read_text(encoding="utf-8")
    assert "readonly property real barPct:" in extra
    assert "!hasBar" in extra and "extraLimit.idle" in extra
    assert "root.showRemainingUsage()" in extra
    assert "Math.max(0, 100 - pct)" in extra

    track = re.search(r"UsageProgressBar\s*\{\s*id:\s*extraTrack\b(.*?)\n    \}", extra, re.S)
    assert track, "extraTrack block not found"
    track_body = track.group(1)
    assert "visible: extraUsageSection.hasBar" in track_body
    assert "pct: extraUsageSection.barPct" in track_body
    assert "barPct: extraUsageSection.barPct" in track_body
    assert "pulseEnabled: false" in track_body
    assert "fillColor: root.accentColor()" in track_body
    assert "extraUsageSection.pct" not in track_body

    pct_label = re.search(r"Text\s*\{\s*id:\s*extraPercent\b(.*?)\n    \}", extra, re.S)
    assert pct_label, "extraPercent block not found"
    pct_body = pct_label.group(1)
    assert "visible: extraUsageSection.hasBar" in pct_body
    assert "textFormat: Text.PlainText" in pct_body
    assert 'text: extraUsageSection.hasBar ? root.metricUsedText(extraUsageSection.extraLimit) : ""' in pct_body

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    metric_fn = re.search(r"function metricUsedText\(limit\)\s*\{.*?\n    \}", full, re.S)
    assert metric_fn, "metricUsedText function not found"
    fn_body = metric_fn.group(0)
    assert "UIHelpers.formatQuotaPercent" in fn_body
    assert "isFinite(Number(limit.percent))" in fn_body


def test_metric_used_text_rejects_empty_limits_and_preserves_zero_percent_and_idle():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    metric_fn = re.search(r"function metricUsedText\(limit\)\s*\{.*?\n    \}", full, re.S)
    assert metric_fn, "metricUsedText function not found"
    cases = [
        (True, None, ""),
        (True, {}, ""),
        (True, {"percent": ""}, ""),
        (True, {"percent": None}, ""),
        (True, {"percent": "invalid"}, ""),
        (True, {"percent": 0}, "100% left"),
        (True, {"percent": 25}, "75% left"),
        (True, {"idle": True}, "Not started"),
        (True, {"formattedRemainingText": "42% left", "percent": 58}, "42% left"),
        (True, {"formattedUsedText": "40% used"}, ""),
        (False, {}, ""),
        (False, {"formattedUsedText": "25% used", "percent": 25}, "25% used"),
        (False, {"idle": True, "formattedUsedText": "Not started"}, "Not started"),
    ]
    script = (
        "const UIHelpers = m;"
        "const i18n = (fmt, ...vals) => vals.reduce((s, v, idx) => s.replace('%' + (idx + 1), String(v)), fmt);"
        "let remainingMode = false;"
        "const root = { showRemainingUsage: () => remainingMode };"
        + metric_fn.group(0)
        + "const cases = JSON.parse(process.argv[2]);"
        "const out = cases.map(([rem, lim]) => { remainingMode = rem; return metricUsedText(lim); });"
        "console.log(JSON.stringify(out));"
    )
    got = _node(UI_HELPERS_JS, script, [[rem, lim] for rem, lim, _ in cases])
    assert got == [expected for _, _, expected in cases]


def test_probe_extra_usage_section_remaining_mode_idle_and_credit_only(tmp_path):
    extra_limit = {
        "label": "Extra usage",
        "percent": 25.0,
        "unit": "usd",
        "isExtraUsage": True,
        "formattedUsedText": "25% used",
        "formattedRemainingText": "75% left",
    }
    snap_rem = _snapshot(claude={
        "limits": [
            {"label": "Session", "percent": 40.0, "isExtraUsage": False,
             "formattedUsedText": "40% used", "formattedRemainingText": "60% left"},
            extra_limit,
        ],
        "formattedExtraUsageDetail": "$5.00 / $20.00 spent",
    })
    snap_rem["config"]["usageDisplayMode"] = "remaining"
    rem_state, empty_txt, zero_txt, idle_txt = _probe(
        tmp_path,
        snap_rem,
        [
            _EXTRA_USAGE_STATE,
            "item.metricUsedText({})",
            "item.metricUsedText({percent: 0})",
            "item.metricUsedText({idle: true})",
        ],
        provider="claude",
    )
    assert rem_state is not None
    assert rem_state["visible"] is True
    assert rem_state["hasBar"] is True
    assert rem_state["barPct"] == pytest.approx(75.0)
    assert rem_state["fillWidth"] > 0
    assert rem_state["percentVisible"] is True
    assert rem_state["percentText"] == "75% left"
    assert empty_txt == ""
    assert zero_txt == "100% left"
    assert idle_txt == "Not started"

    snap_used = copy.deepcopy(snap_rem)
    snap_used["config"]["usageDisplayMode"] = "used"
    used_state = _probe(tmp_path, snap_used, [_EXTRA_USAGE_STATE], provider="claude")[0]
    assert used_state is not None
    assert used_state["barPct"] == pytest.approx(25.0)
    assert 0 < used_state["fillWidth"] < rem_state["fillWidth"]
    assert used_state["percentVisible"] is True
    assert used_state["percentText"] == "25% used"

    snap_idle = _snapshot(claude={
        "limits": [
            {"label": "Extra usage", "percent": 0.0, "idle": True, "unit": "usd",
             "isExtraUsage": True, "formattedUsedText": "Not started",
             "formattedRemainingText": "Not started"},
        ],
        "formattedExtraUsageDetail": "$0.00 / $20.00 spent",
    })
    snap_idle["config"]["usageDisplayMode"] = "remaining"
    idle_state = _probe(tmp_path, snap_idle, [_EXTRA_USAGE_STATE], provider="claude")[0]
    assert idle_state is not None
    assert idle_state["hasBar"] is True
    assert idle_state["barPct"] == 0
    assert idle_state["fillWidth"] == 0
    assert idle_state["percentVisible"] is True
    assert idle_state["percentText"] == "Not started"

    snap_credit = _snapshot(claude={
        "limits": [
            {"label": "Session", "percent": 30.0, "isExtraUsage": False,
             "formattedUsedText": "30% used", "formattedRemainingText": "70% left"},
        ],
        "formattedExtraUsageDetail": "$12.50 credits remaining",
    })
    snap_credit["config"]["usageDisplayMode"] = "remaining"
    credit_state, scroller = _probe(
        tmp_path, snap_credit, [_EXTRA_USAGE_STATE, _SCROLLER], provider="claude"
    )
    assert credit_state is not None
    assert credit_state["visible"] is True
    assert credit_state["hasBar"] is False
    assert credit_state["barPct"] == 0
    assert credit_state["percentVisible"] is False
    assert credit_state["percentText"] == ""
    assert scroller is not None and scroller[0] is False, scroller


# ---- shared status helpers, loading tooltips & All-tab incidents -----------------------

def _extract_qml_function(path: Path, name: str) -> str:
    src = path.read_text(encoding="utf-8")
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", src)
    assert m, f"{name} not found in {path.name}"
    depth, i = 1, m.end()
    while depth:
        ch = src[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return src[m.start():i]


def _eval_main_tooltip(state: dict, translations: dict[str, str] | None = None) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    limit_label_fn = _extract_qml_function(UI / "main.qml", "localizedLimitLabel")
    status_key_fn = _extract_qml_function(UI / "main.qml", "localizedStatusKey")
    keyring_fn = _extract_qml_function(UI / "main.qml", "isSecretServiceKeyring")
    tooltip_fn = _extract_qml_function(UI / "main.qml", "tooltipText")
    ago_fn = _extract_qml_function(UI / "main.qml", "agoText")
    reset_fn = _extract_qml_function(UI / "main.qml", "formatResetText")
    script = f"""
    const UIHelpers = require(process.argv[1]);
    const st = JSON.parse(process.argv[2]);
    const tr = JSON.parse(process.argv[3]);
    function i18n(s, ...args) {{
        let out = Object.prototype.hasOwnProperty.call(tr, s) ? String(tr[s]) : String(s);
        for (let i = 0; i < args.length; ++i)
            out = out.split("%" + (i + 1)).join(String(args[i]));
        return out;
    }}
    const root = {{
        nowTick: 0,
        tooltipTick: 0,
        selectedProvider: st.selectedProvider || "claude",
        panelProvider: st.panelProvider || st.selectedProvider || "claude",
        activeProviders: st.activeProviders || ["codex", "claude"],
        loading: Boolean(st.loading),
        liveLoaded: st.liveLoaded !== undefined ? Boolean(st.liveLoaded) : true,
        lastError: st.lastError || "",
        refreshingProvider: st.refreshingProvider || "",
        telemetry: st.telemetry || {{ timestamp: "", config: {{}}, providers: {{}} }},
        showRemainingUsage: () => Boolean(st.showRemaining),
        providerData: (k) => (st.telemetry && st.telemetry.providers && st.telemetry.providers[k])
            || {{ label: k, limits: [], status: "" }},
    }};
    {ago_fn}
    {reset_fn}
    {limit_label_fn}
    {status_key_fn}
    {keyring_fn}
    {tooltip_fn}
    root.agoText = agoText;
    root.formatResetText = formatResetText;
    root.localizedLimitLabel = localizedLimitLabel;
    root.localizedStatusKey = localizedStatusKey;
    root.isSecretServiceKeyring = isSecretServiceKeyring;
    console.log(JSON.stringify(tooltipText()));
    """
    proc = subprocess.run(
        [node, "-e", script, str(UI_HELPERS_JS), json.dumps(state), json.dumps(translations or {})],
        capture_output=True, text=True, timeout=20, check=True,
    )
    return json.loads(proc.stdout)


def _eval_full_tab_status(
    providers: dict,
    enabled: list[str],
    muted: list[str],
    never_worked: list[str],
    key: str,
    diagnostics: dict | None = None,
    translations: dict[str, str] | None = None,
):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    keyring_backend_fn = _extract_qml_function(UI / "FullRepresentation.qml", "keyringBackend")
    keyring_fn = _extract_qml_function(UI / "FullRepresentation.qml", "isSecretServiceKeyring")
    msg_key_fn = _extract_qml_function(UI / "FullRepresentation.qml", "localizedMessageKey")
    inc_fn = _extract_qml_function(UI / "FullRepresentation.qml", "providerIncident")
    bad_fn = _extract_qml_function(UI / "FullRepresentation.qml", "tabStatusBad")
    msg_fn = _extract_qml_function(UI / "FullRepresentation.qml", "tabStatusMessage")
    payload = {
        "providers": providers,
        "diagnostics": diagnostics or {},
        "enabled": enabled,
        "muted": muted,
        "neverWorked": never_worked,
        "key": key,
    }
    script = f"""
    const UIHelpers = require(process.argv[1]);
    const st = JSON.parse(process.argv[2]);
    const tr = JSON.parse(process.argv[3]);
    function i18n(s, ...args) {{
        let out = Object.prototype.hasOwnProperty.call(tr, s) ? String(tr[s]) : String(s);
        for (let i = 0; i < args.length; ++i)
            out = out.split("%" + (i + 1)).join(String(args[i]));
        return out;
    }}
    const root = {{
        selectedProvider: st.key,
        telemetry: {{ providers: st.providers, diagnostics: st.diagnostics }},
        overviewProviders: () => st.enabled,
        mutedProvidersValue: () => st.muted,
        providerMuted: (k) => st.muted.indexOf(k) >= 0,
        providerNeverWorked: (k) => st.neverWorked.indexOf(k) >= 0,
        statusIsBad: (s) => UIHelpers.statusIsBad(s),
        tabLabel: (k) => UIHelpers.tabLabel(k),
    }};
    {keyring_backend_fn}
    {keyring_fn}
    {msg_key_fn}
    {inc_fn}
    {bad_fn}
    {msg_fn}
    root.keyringBackend = keyringBackend;
    root.isSecretServiceKeyring = isSecretServiceKeyring;
    root.localizedMessageKey = localizedMessageKey;
    root.providerIncident = providerIncident;
    root.tabStatusBad = tabStatusBad;
    root.tabStatusMessage = tabStatusMessage;
    console.log(JSON.stringify({{
        bad: tabStatusBad(st.key),
        msg: tabStatusMessage(st.key),
    }}));
    """
    proc = subprocess.run(
        [node, "-e", script, str(UI_HELPERS_JS), json.dumps(payload), json.dumps(translations or {})],
        capture_output=True, text=True, timeout=20, check=True,
    )
    return json.loads(proc.stdout)


def test_legacy_status_label_switches_removed_and_tooltips_are_keyring_aware():
    main_src = (UI / "main.qml").read_text(encoding="utf-8")
    full_src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "function statusLabel(" not in main_src
    assert "function statusLabel(" not in full_src
    assert '"PyGObject missing"' not in main_src
    assert '"PyGObject missing"' not in full_src

    secret_diag = {"browser": {"keyring": {"backend": "secret-service"}}}
    kwallet_diag = {"browser": {"keyring": {"backend": "kwallet"}}}
    cases = [
        ("wallet-locked", secret_diag, "Keyring locked"),
        ("wallet-locked", kwallet_diag, "KWallet locked"),
        ("missing-dependency", secret_diag, "Keyring tools missing"),
        ("cookie-decrypt-failed", kwallet_diag, "Cookie error"),
        ("api-empty", kwallet_diag, "No usage data"),
    ]
    for status, diag, expected in cases:
        providers = {"codex": {"label": "Codex", "status": status, "message": "", "limits": []}}
        tip = _eval_main_tooltip({
            "selectedProvider": "codex",
            "loading": False,
            "telemetry": {"timestamp": "", "diagnostics": diag, "providers": providers},
        })
        assert tip == f"Codex: {expected}"

        all_tip = _eval_main_tooltip({
            "selectedProvider": "all",
            "activeProviders": ["codex"],
            "loading": False,
            "telemetry": {"timestamp": "", "diagnostics": diag, "providers": providers},
        })
        assert f"Codex: {expected}" in all_tip

        tab = _eval_full_tab_status(providers, ["codex"], [], [], "codex", diagnostics=diag)
        assert tab["bad"] is True
        assert tab["msg"] == expected

    # Localized messageKey takes precedence over raw English p.message.
    tr = {"%1 request timed out": "%1: Anfrage abgelaufen"}
    providers = {
        "claude": {
            "label": "Claude",
            "status": "timeout",
            "message": "Claude request timed out",
            "messageKey": "timeout",
            "limits": [],
        },
    }
    localized_tip = _eval_main_tooltip(
        {"selectedProvider": "claude", "loading": False, "telemetry": {"timestamp": "", "providers": providers}},
        translations=tr,
    )
    assert localized_tip == "Claude: Claude: Anfrage abgelaufen"
    localized_tab = _eval_full_tab_status(providers, ["claude"], [], [], "claude", translations=tr)
    assert localized_tab["msg"] == "Claude: Anfrage abgelaufen"


def test_missing_dependency_empty_state_uses_plain_language():
    full_src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    empty_fn = _extract_qml_function(UI / "FullRepresentation.qml", "emptyStateBaseMessage")
    for forbidden in (
        "PyGObject",
        "libsecret",
        "python-gobject",
        "python3-gi",
        "python3-gobject",
        "libsecret-tools",
    ):
        assert forbidden not in empty_fn, f"missing-dependency empty state must not expose {forbidden}"
    assert "System keyring tools aren't installed" in empty_fn
    assert "Copy the install command below" in empty_fn
    assert "function localizedLimitSublabel(" in full_src


def test_overview_provider_row_and_usage_limit_card_localize_labels_and_sublabels():
    overview_src = (UI / "components" / "OverviewProviderRow.qml").read_text(encoding="utf-8")
    card_src = (UI / "components" / "UsageLimitCard.qml").read_text(encoding="utf-8")
    assert "root.localizedLimitLabel(row.primaryLimit)" in overview_src
    assert "root.localizedLimitSublabel(row.modelData)" in card_src

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    summary_fn = _extract_qml_function(UI / "components" / "OverviewProviderRow.qml", "summaryText")
    script = f"""
    const UIHelpers = require(process.argv[1]);
    const tr = {{
        "Session": "Sitzung",
        "Weekly": "Wöchentlich",
        "%1 · %2% used": "%1 · %2% genutzt",
    }};
    function i18n(s, ...args) {{
        let out = Object.prototype.hasOwnProperty.call(tr, s) ? String(tr[s]) : String(s);
        for (let i = 0; i < args.length; ++i)
            out = out.split("%" + (i + 1)).join(String(args[i]));
        return out;
    }}
    const root = {{
        localizedLimitLabel: (limit) => UIHelpers.localizedLimitLabel(limit, undefined, i18n),
    }};
    const row = {{
        hasLimit: true,
        statusCue: "",
        primaryLimit: {{ label: "Session", labelKey: "session", percent: 68 }},
        pct: 68,
        showRemaining: false,
        provider: {{ stale: false }},
    }};
    {summary_fn}
    console.log(JSON.stringify(summaryText()));
    """
    proc = subprocess.run([node, "-e", script, str(UI_HELPERS_JS)], capture_output=True, text=True, timeout=20, check=True)
    assert json.loads(proc.stdout) == "Sitzung · 68% genutzt"


def test_panel_tooltip_preserves_cached_limits_while_loading_and_localizes_status_slugs():
    providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "limits": [{"label": "Session", "percent": 68, "reset": "Resets in 1h 12m"}],
            "incident": {"title": "Elevated API errors on Claude"},
        },
        "codex": {
            "label": "Codex",
            "status": "wallet-locked",
            "message": "",
            "limits": [],
        },
    }
    # Single provider with cached limits while loading: keeps limits + countdown + incident and appends Refreshing…
    loading_single = _eval_main_tooltip({
        "selectedProvider": "claude",
        "loading": True,
        "refreshingProvider": "",
        "telemetry": {"timestamp": "", "providers": providers},
    })
    assert "Session 68% · Resets in 1h 12m" in loading_single
    assert "Elevated API errors on Claude" in loading_single
    assert loading_single.endswith("\nRefreshing…")

    # Single provider with no limits while loading: falls back to "Refreshing <provider> usage".
    loading_empty = _eval_main_tooltip({
        "selectedProvider": "codex",
        "loading": True,
        "refreshingProvider": "codex",
        "telemetry": {"timestamp": "", "providers": providers},
    })
    assert loading_empty == "Refreshing Codex usage"

    # Single provider with no limits when idle: localized copy, never raw slug.
    idle_empty = _eval_main_tooltip({
        "selectedProvider": "codex",
        "loading": False,
        "telemetry": {"timestamp": "", "providers": providers},
    })
    assert idle_empty == "Codex: KWallet locked"
    assert "wallet-locked" not in idle_empty

    # All tab while loading with cached readings: keeps readings, localized bad status, incident, and Refreshing…
    loading_all = _eval_main_tooltip({
        "selectedProvider": "all",
        "activeProviders": ["claude", "codex"],
        "loading": True,
        "telemetry": {"timestamp": "", "providers": providers},
    })
    assert "Claude 68% · Resets in 1h 12m · Elevated API errors on Claude" in loading_all
    assert "Codex: KWallet locked" in loading_all
    assert "wallet-locked" not in loading_all
    assert loading_all.endswith("\nRefreshing…")

    # All tab while loading with zero readings: falls back to "Refreshing usage".
    loading_all_empty = _eval_main_tooltip({
        "selectedProvider": "all",
        "activeProviders": ["codex"],
        "loading": True,
        "telemetry": {"timestamp": "", "providers": providers},
    })
    assert loading_all_empty == "Refreshing usage"


def test_all_tab_status_surfaces_active_incidents_and_never_prints_raw_slugs_or_ok():
    providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "message": "",
            "incident": {"title": "Elevated API errors on Claude"},
        },
        "codex": {
            "label": "Codex",
            "status": "ok",
            "message": "",
        },
        "gemini": {
            "label": "Gemini",
            "status": "missing-cookies",
            "message": "",
        },
    }
    res = _eval_full_tab_status(providers, ["codex", "claude"], [], [], "all")
    assert res["bad"] is True
    assert res["msg"] == "Claude: Elevated API errors on Claude"
    assert "Claude: ok" not in res["msg"]

    res_with_bad = _eval_full_tab_status(providers, ["codex", "claude", "gemini"], [], [], "all")
    assert res_with_bad["bad"] is True
    assert res_with_bad["msg"] == "Claude: Elevated API errors on Claude\nGemini: Sign-in needed"
    assert "missing-cookies" not in res_with_bad["msg"]

    # Muted provider with active incident is excluded from All tab status.
    res_muted = _eval_full_tab_status(providers, ["codex", "claude"], ["claude"], [], "all")
    assert res_muted == {"bad": False, "msg": ""}

    # Healthy provider never prints "ok".
    res_healthy = _eval_full_tab_status(providers, ["codex"], [], [], "codex")
    assert res_healthy == {"bad": False, "msg": ""}


def test_all_tab_incident_aggregation_probe(tmp_path):
    snap = _snapshot(
        claude={
            "status": "ok",
            "stale": True,
            "incident": {
                "level": "major",
                "title": "Elevated API errors on Claude",
                "updatedAt": "2026-12-09T12:00:00Z",
                "url": "https://status.claude.com/",
            },
        },
    )
    all_bad, all_msg = _probe(
        tmp_path,
        snap,
        ["item.tabStatusBad('all')", "item.tabStatusMessage('all')"],
        provider="all",
    )
    assert all_bad is True
    assert all_msg == "Claude: Elevated API errors on Claude"


def test_ui_helpers_consolidated_provider_and_telemetry_lookups():
    keys = _node(UI_HELPERS_JS, "console.log(JSON.stringify(m.ALL_PROVIDER_KEYS))")
    assert keys == ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode"]

    # isRemainingUsageMode handles null/missing telemetry/config cleanly
    assert _js("isRemainingUsageMode", None) is False
    assert _js("isRemainingUsageMode", {}) is False
    assert _js("isRemainingUsageMode", {"config": None}) is False
    assert _js("isRemainingUsageMode", {"config": {"usageDisplayMode": "used"}}) is False
    assert _js("isRemainingUsageMode", {"config": {"usageDisplayMode": "remaining"}}) is True

    # mutedProviders guards null telemetry/config and non-array values
    assert _js("mutedProviders", None) == []
    assert _js("mutedProviders", {}) == []
    assert _js("mutedProviders", {"config": {"mutedProviders": "codex"}}) == []
    assert _js("mutedProviders", {"config": {"mutedProviders": ["codex", "grok"]}}) == ["codex", "grok"]

    # neverWorkedProviders and isProviderNeverWorked guard null telemetry/diagnostics
    assert _js("neverWorkedProviders", None) == []
    assert _js("neverWorkedProviders", {"diagnostics": None}) == []
    tel = {"diagnostics": {"neverWorked": ["copilot", "cursor"]}}
    assert _js("neverWorkedProviders", tel) == ["copilot", "cursor"]
    assert _js("isProviderNeverWorked", None, "copilot") is False
    assert _js("isProviderNeverWorked", {}, "copilot") is False
    assert _js("isProviderNeverWorked", tel, "copilot") is True
    assert _js("isProviderNeverWorked", tel, "claude") is False


def test_ui_helpers_format_reset_text():
    now = NOW_MS
    dh = {"reset": "Resets in 9h 0m", "resetAt": (NOW + dt.timedelta(days=2, hours=5, minutes=30)).isoformat()}
    hm = {"reset": "Resets in 9h 0m", "resetAt": (NOW + dt.timedelta(hours=2, minutes=5)).isoformat()}
    m = {"reset": "", "resetAt": (NOW + dt.timedelta(minutes=12, seconds=40)).isoformat()}
    due = {"reset": "Resets in 1m", "resetAt": (NOW - dt.timedelta(seconds=5)).isoformat()}

    # Default passthrough fallback when i18n is omitted
    assert _js("formatResetText", dh, now) == "Resets in 2d 5h"
    assert _js("formatResetText", hm, now) == "Resets in 2h 5m"
    assert _js("formatResetText", m, now) == "Resets in 12m"
    assert _js("formatResetText", due, now) == "Reset due"
    assert _js("formatResetText", {"resetKey": "monthly-credit-pool"}, now) == "Monthly credit pool"
    assert _js("formatResetText", {"reset": "Monthly credit pool"}, now) == "Monthly credit pool"
    assert _js("formatResetText", {"reset": "Enterprise spend limit"}, now) == "Enterprise spend limit"
    assert _js("formatResetText", None, now) == ""
    assert _js("formatResetText", {}, now) == ""

    # Custom i18n callback receives exact message templates and positional args
    translated = _node(
        UI_HELPERS_JS,
        "const [lim, now] = process.argv.slice(2).map(JSON.parse);"
        "const calls = [];"
        "const fakeI18n = (tpl, ...rest) => { calls.push([tpl, ...rest]); return 'TR:' + tpl + ':' + rest.join(','); };"
        "const out = m.formatResetText(lim, now, fakeI18n);"
        "console.log(JSON.stringify({ out, calls }));",
        hm,
        now,
    )
    assert translated == {"out": "TR:Resets in %1h %2m:2,5", "calls": [["Resets in %1h %2m", 2, 5]]}


def test_ui_helpers_format_locale_usd():
    assert _js("formatLocaleUsd", 12.345, 2) == "$12.35"
    assert _js("formatLocaleUsd", 50, 0) == "$50"
    assert _js("formatLocaleUsd", 0, 2) == "$0.00"
    assert _js("formatLocaleUsd", -7.5, 2) == "$0.00"
    assert _js("formatLocaleUsd", None, 2) == "$0.00"
    assert _js("formatLocaleUsd", "not-a-number", 2) == "$0.00"
    assert _js("formatLocaleUsd", 12.5) == "$12.50"
    assert _js("formatLocaleUsd", 1234.5, 2, "en-US") == "$1,234.50"


def test_provider_dock_add_button_chevrons_and_focus_reveal_contracts():
    tab_bar = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # addProviderButton must be inside tabRow so tabRow positions it after the last tab.
    row_start = tab_bar.index("id: tabRow")
    add_pos = tab_bar.index("id: addProviderButton")
    depth, idx = 1, tab_bar.rindex("{", 0, row_start) + 1
    while idx < len(tab_bar) and depth:
        depth += {"{": 1, "}": -1}.get(tab_bar[idx], 0)
        idx += 1
    assert row_start < add_pos < idx, "addProviderButton must be inside tabRow"

    # FullRepresentation switcher math reserves switcherAddButtonWidth when add button is shown.
    assert "if (root.switcherShowsAddButton())" in full
    assert "width += root.switcherAddButtonWidth;" in full

    # 24px+ scaled chevron gutters + tooltips + focus-reveal helpers.
    assert tab_bar.count("Layout.preferredWidth: Math.max(root.minPointerTargetSize, root.scaledPx(24))") >= 2
    assert 'i18n("Scroll provider tabs left")' in tab_bar
    assert 'i18n("Scroll provider tabs right")' in tab_bar
    assert "function ensureItemVisible(item)" in tab_bar
    assert "function inMetricsContent(item)" in full
    assert "function revealMetricsItem(item)" in full


_DOCK_GEOMETRY = (
    "(function(){"
    "function byChildren(o, pred){if(!o)return null;if(pred(o))return o;"
    "const cs=o.children||[];for(let i=0;i<cs.length;++i){const r=byChildren(cs[i],pred);if(r)return r;}return null;}"
    "const dock=byChildren(item,o=>typeof o.ensureItemVisible==='function');"
    "if(!dock)return null;"
    "const flick=byChildren(dock,o=>o.flickableDirection===1);"
    "const row=flick&&byChildren(flick.contentItem,o=>o.spacing!==undefined&&o.children&&o.children.length>=2);"
    "let tabs=[],addBtn=null;"
    "if(row){for(let i=0;i<row.children.length;++i){const c=row.children[i];"
    "if(!c||!c.visible||c.width<=0)continue;"
    "if(c.providerKey!==undefined)tabs.push({x:c.x,w:c.width,key:c.providerKey});"
    "else if(c.width===item.switcherAddButtonWidth)addBtn={x:c.x,w:c.width,visible:c.visible};}}"
    "const host=(flick&&flick.parent)||dock;"
    "const chevrons=[];for(let i=0;i<host.children.length;++i){const c=host.children[i];"
    "if(c&&c!==flick&&c.height===36)chevrons.push({x:c.x,w:c.width,visible:c.visible});}"
    "return {overflows:dock.overflows,flickX:flick?flick.x:-1,flickW:flick?flick.width:-1,"
    "tabs:tabs,addBtn:addBtn,chevrons:chevrons};"
    "})()"
)


def test_probe_provider_dock_inline_add_button_and_chevron_gutters(tmp_path):
    snap = _snapshot()
    # Partial provider setups (1 to 6 visible): addProviderButton follows the last tab without overlap.
    for visible_tabs in (
        ["claude"],
        ["codex", "claude", "gemini"],
        ["codex", "claude", "gemini", "antigravity", "grok", "copilot"],
    ):
        geom = _probe(
            tmp_path,
            snap,
            [f"(item.tabs = {json.dumps(visible_tabs)}, {_DOCK_GEOMETRY})"],
            provider=visible_tabs[0],
        )[0]
        assert geom is not None and geom["addBtn"] is not None
        assert geom["addBtn"]["visible"] is True
        last_tab = geom["tabs"][-1]
        assert geom["addBtn"]["x"] >= last_tab["x"] + last_tab["w"], geom

    # All 7 providers enabled: add button hidden, overflows true, 24px chevrons outside tabFlickable.
    all_geom = _probe(tmp_path, snap, [_DOCK_GEOMETRY], provider="claude")[0]
    assert all_geom is not None
    assert all_geom["addBtn"] is None
    assert all_geom["overflows"] is True
    assert len(all_geom["chevrons"]) == 2
    left_c, right_c = sorted(all_geom["chevrons"], key=lambda c: c["x"])
    assert left_c["w"] >= 24 and right_c["w"] >= 24
    assert left_c["x"] + left_c["w"] <= all_geom["flickX"]
    assert all_geom["flickX"] + all_geom["flickW"] <= right_c["x"]


def test_source_aware_remediation_contracts():
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # notRunningHint has an explicit claude branch.
    hint_m = re.search(r"function notRunningHint\(providerKey\)\s*\{.*?\n    \}", full_qml, re.S)
    assert hint_m, "notRunningHint() not found"
    assert 'case "claude":' in hint_m.group(0)

    # emptyStateRecoveryActions passes String(p.source || "") to UIHelpers.recoveryActionsFor.
    rec_m = re.search(r"function emptyStateRecoveryActions\(\)\s*\{.*?\n    \}", full_qml, re.S)
    assert rec_m, "emptyStateRecoveryActions() not found"
    assert 'String(p.source || "")' in rec_m.group(0)

    # emptyStateBaseMessage preserves p.message for claude-statusline on not-running & api-empty,
    # and for grok-billing-api / grok-billing-live on not-running.
    msg_m = re.search(r"function emptyStateBaseMessage\(\)\s*\{.*?\n    \}", full_qml, re.S)
    assert msg_m, "emptyStateBaseMessage() not found"
    body = msg_m.group(0)
    assert 'source === "claude-statusline"' in body
    assert 'source === "grok-billing-api"' in body
    assert 'source === "grok-billing-live"' in body
    assert 'p.signInHint === "terminal"' in body


def test_provider_sources_change_queues_refresh_when_loading():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    assert "property bool pendingRefreshAfterLoad: false" in main_qml

    # configExecutable sets pendingRefreshAfterLoad when providerSources changes or shouldRefresh is set while loading.
    cfg_m = re.search(r"if \(prevSources !== nextSources \|\| shouldRefresh\)\s*\{.*?\n\s*\} else if \(hadCookieSources\)", main_qml, re.S)
    assert cfg_m, "prevSources !== nextSources || shouldRefresh block not found"
    assert "root.pendingRefreshAfterLoad = true;" in cfg_m.group(0)

    # drainPendingRefresh clears pendingRefreshAfterLoad and triggers root.refresh(),
    # and is invoked from both executable.onNewData and refreshWatchdog.onTriggered.
    drain_m = re.search(r"function drainPendingRefresh\(\)\s*\{.*?\n    \}", main_qml, re.S)
    assert drain_m, "drainPendingRefresh() not found"
    drain_body = drain_m.group(0)
    assert "if (root.pendingRefreshAfterLoad)" in drain_body
    assert "root.pendingRefreshAfterLoad = false;" in drain_body
    assert "root.refresh();" in drain_body
    assert main_qml.count("root.drainPendingRefresh();") >= 2


def test_settings_popout_inline_claude_hook_badge_and_disabled_signin_fallback():
    settings_qml = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")

    # Inline hook status badge on the Claude DATA SOURCES header row.
    assert "id: claudeSourceHeaderRow" in settings_qml
    assert 'root.integrationInfo("claudeStatusline")' in settings_qml
    assert "id: claudeStatuslineHookBadge" in settings_qml
    assert "settingsPopout.integrationStatusLabel(claudeSourceHeaderRow.hookStatus)" in settings_qml
    assert "settingsPopout.integrationStatusColor(claudeSourceHeaderRow.hookStatus)" in settings_qml

    # signInToggle is disabled and its section dimmed outside Claude Auto mode.
    assert "id: signInFallbackSection" in settings_qml
    assert 'root.providerSourceValue("claude") === "auto"' in settings_qml
    assert "opacity: activeForSource ? 1.0 : 0.45" in settings_qml
    assert "controlEnabled: signInFallbackSection.activeForSource" in settings_qml
    assert 'i18n("Only applies when Claude is on Auto.")' in settings_qml
    # INTEGRATIONS section remains intact.
    assert 'text: i18n("INTEGRATIONS")' in settings_qml
    assert "id: integrationsSection" in settings_qml


def test_probe_pinned_source_remediation_messages_and_actions(tmp_path):
    # Pinned Claude statusLine: missing (not-running) and expired/invalid/reset (api-empty)
    # preserve exact backend messages and offer ["retry", "settings"].
    for status, msg in (
        ("not-running", "No Claude Code statusLine capture found — configure the hook in Settings and run Claude Code."),
        ("api-empty", "Claude Code statusLine capture has no valid timestamp — run Claude Code to refresh it."),
        ("api-empty", "Claude Code statusLine capture has expired — run Claude Code to refresh it."),
        ("api-empty", "Claude Code statusLine windows have reset — run Claude Code to refresh them."),
    ):
        snap = _snapshot()
        snap["providers"]["claude"] = {
            "label": "Claude",
            "status": status,
            "source": "claude-statusline",
            "message": msg,
            "limits": [],
        }
        got_msg, got_actions = _probe(
            tmp_path,
            snap,
            ["item.emptyStateBaseMessage()", "item.emptyStateRecoveryActions()"],
            provider="claude",
        )
        assert got_msg == msg
        assert got_actions == ["retry", "settings"]

    # Pinned Grok billing: unauthenticated (not-running) and expired token (unauthorized + terminal)
    # preserve exact backend messages and suppress browser sign-in.
    for status, extra, msg in (
        ("not-running", {}, "Grok Build installed but not authenticated"),
        ("unauthorized", {"signInHint": "terminal"}, "Grok CLI sign-in expired — run grok in a terminal to renew it"),
    ):
        snap = _snapshot()
        snap["providers"]["grok"] = {
            "label": "Grok",
            "status": status,
            "source": "grok-billing-api",
            "message": msg,
            "limits": [],
            **extra,
        }
        got_msg, shows_signin, got_actions = _probe(
            tmp_path,
            snap,
            ["item.emptyStateBaseMessage()", "item.emptyStateShowsSignIn()", "item.emptyStateRecoveryActions()"],
            provider="grok",
        )
        assert got_msg == msg
        assert shows_signin is False
        assert got_actions == ["retry", "settings"]


def test_action_footer_spend_elision_overview_row_cap_and_empty_state_statusline_mirror():
    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    overview = (UI / "components" / "OverviewProviderRow.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # ActionFooter.qml: spendText must fill remaining width with minimumWidth: 0 (no greedy spacer).
    m_hdr = re.search(r"id:\s*allAiHeader\b(.*?)\n        \}", footer, re.S)
    assert m_hdr, "allAiHeader block not found"
    hdr_block = m_hdr.group(1)
    assert "Item { Layout.fillWidth: true }" not in hdr_block
    m_spend = re.search(r"Text\s*\{[^{}]*text:\s*allAiRow\.spendText[^{}]*\}", hdr_block, re.S)
    assert m_spend, "spendText Text block not found in allAiHeader"
    spend_block = m_spend.group(0)
    assert "Layout.fillWidth: true" in spend_block
    assert "Layout.minimumWidth: 0" in spend_block
    assert "elide: Text.ElideRight" in spend_block

    # OverviewProviderRow.qml: resetLabel width is capped and nameLabel subtracts resetLabel.width with a floor.
    m_reset = re.search(r"Text\s*\{\s*id:\s*resetLabel\b(.*?)\n    \}", overview, re.S)
    assert m_reset, "resetLabel block not found"
    assert "parent.width * 0.42" in m_reset.group(1)
    m_name = re.search(r"Text\s*\{\s*id:\s*nameLabel\b(.*?)\n    \}", overview, re.S)
    assert m_name, "nameLabel block not found"
    assert "resetLabel.width + 10" in m_name.group(1)
    assert "resetLabel.implicitWidth" not in m_name.group(1)
    assert "row.sp(72)" in m_name.group(1)

    # FullRepresentation.qml: full empty-state branch of metricsBodyHeight() mirrors statusLineSetupButton.
    m_body = re.search(r"function\s+metricsBodyHeight\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert m_body, "metricsBodyHeight() not found"
    m_empty = re.search(r"if\s*\(\s*parts\.length\s*===\s*0\s*\)\s*\{(.*?)\n        \}", m_body.group(1), re.S)
    assert m_empty, "empty-state branch in metricsBodyHeight() not found"
    assert "root.emptyStateShowsStatusLineSetup()" in m_empty.group(1)


def test_probe_full_empty_state_metrics_body_height_includes_statusline_setup(tmp_path):
    snap_unconfigured = _snapshot()
    snap_unconfigured["providers"]["claude"] = {
        "label": "Claude",
        "status": "api-error",
        "message": "HTTP 500",
        "limits": [],
    }
    snap_unconfigured.setdefault("diagnostics", {})["claudeStatusLine"] = {"configured": False}

    snap_configured = copy.deepcopy(snap_unconfigured)
    snap_configured["diagnostics"]["claudeStatusLine"] = {"configured": True}

    shows_false, h_configured = _probe(
        tmp_path,
        snap_configured,
        ["item.emptyStateShowsStatusLineSetup()", "item.metricsBodyHeight()"],
        provider="claude",
    )
    shows_true, h_unconfigured, scroller = _probe(
        tmp_path,
        snap_unconfigured,
        ["item.emptyStateShowsStatusLineSetup()", "item.metricsBodyHeight()", _SCROLLER],
        provider="claude",
    )
    assert shows_false is False
    assert shows_true is True
    assert h_unconfigured > h_configured
    assert scroller["interactive"] is False


def test_settings_open_on_provider_keys_scoped_to_enabled_via_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    def _extract_fn(name: str) -> str:
        m = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", full)
        assert m, f"function {name} not found"
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(full[i], 0)
            i += 1
        return full[m.start():i]

    js = "\n".join([
        "const UIHelpers = require('./io.github.dlansama.tallybar/contents/ui/lib/ui_helpers.js');",
        "let currentProviders = null;",
        "const root = {",
        "  allProviderKeys: UIHelpers.ALL_PROVIDER_KEYS,",
        "  configValue(key, fallback) { return key === 'providers' && currentProviders !== null ? currentProviders : fallback; },",
        "};",
        _extract_fn("providersValue"),
        _extract_fn("openOnProviderKeys"),
        "root.providersValue = providersValue;",
        "root.openOnProviderKeys = openOnProviderKeys;",
        """
        function run(providers) {
          currentProviders = providers;
          return root.openOnProviderKeys();
        }
        const out = {
          threeEnabled: run(['codex', 'claude', 'gemini']),
          twoReordered: run(['gemini', 'codex']),
          singleEnabled: run(['claude']),
          duplicateSingle: run(['claude', 'claude']),
          unknownFiltered: run(['unknown', 'codex']),
          emptyFallback: run([]),
          missingFallback: run(null),
        };
        process.stdout.write(JSON.stringify(out));
        """,
    ])
    proc = subprocess.run(
        [node, "-e", js],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    res = json.loads(proc.stdout)
    assert res["threeEnabled"] == ["all", "codex", "claude", "gemini"]
    assert res["twoReordered"] == ["all", "gemini", "codex"]
    assert res["singleEnabled"] == ["claude"]
    assert res["duplicateSingle"] == ["claude"]
    assert res["unknownFiltered"] == ["codex"]
    assert res["emptyFallback"][0] == "all"
    assert len(res["emptyFallback"]) > 2
    assert res["missingFallback"] == res["emptyFallback"]


def test_live_chart_loading_and_error_subtitle_csv_and_overlay_state():
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    cost_qml = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # costGraphSubtitle returns "Loading…" and "Chart unavailable" in live mode before "0 this week".
    subtitle_fn = re.search(r"function\s+costGraphSubtitle\s*\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert subtitle_fn is not None
    sub_body = subtitle_fn.group(1)
    live_part = sub_body[sub_body.index("if (root.chartHistoryLoading)"):]
    assert 'i18n("Loading…")' in live_part
    assert 'i18n("Chart unavailable")' in live_part
    assert live_part.index('i18n("Loading…")') < live_part.index("root.costGraphTotal()")
    assert live_part.index('i18n("Chart unavailable")') < live_part.index("root.costGraphTotal()")

    # canCopyCostCsv disables CSV copy in live mode while chartHistoryLoading or chartHistoryError is set.
    csv_fn = re.search(r"function\s+canCopyCostCsv\s*\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert csv_fn is not None
    assert "if (root.chartHistoryLoading || root.chartHistoryError.length > 0)" in csv_fn.group(1)

    # CostPopout keeps fixed chartHeight, keeps liveFooterSection visible in live mode, and routes Retry.
    assert "readonly property int chartHeight: root.scaledPx(150)" in cost_qml
    assert "readonly property bool showChartLoading: root.isViewingHistory() ? root.costHistoryLoading : root.chartHistoryLoading" in cost_qml
    assert "readonly property bool showChartError: !showChartLoading && (root.isViewingHistory() ? root.costHistoryError.length > 0 : root.chartHistoryError.length > 0)" in cost_qml
    assert "onActivated: root.isViewingHistory() ? root.retryCostHistory() : root.retryChartHistory()" in cost_qml
    live_footer = cost_qml[cost_qml.index("id: liveFooterSection"):cost_qml.index("id: activeBlockSection")]
    assert "visible: !root.isViewingHistory()" in live_footer


def test_panel_health_state_covers_all_states_and_priorities():
    fresh_ts = (NOW - dt.timedelta(seconds=60)).isoformat()
    old_ts = (NOW - dt.timedelta(minutes=12)).isoformat()
    boundary_ts = (NOW - dt.timedelta(minutes=10)).isoformat()
    stale_as_of = (NOW - dt.timedelta(minutes=18)).isoformat()

    base_providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "limits": [{"label": "Session", "percent": 68}],
            "fetchedAt": fresh_ts,
        },
        "codex": {
            "label": "Codex",
            "status": "ok",
            "limits": [{"label": "Session", "percent": 42}],
            "fetchedAt": fresh_ts,
        },
        "gemini": {
            "label": "Gemini",
            "status": "ok",
            "limits": [{"label": "Session", "percent": 19}],
            "fetchedAt": fresh_ts,
        },
    }

    # 1. Healthy live snapshot (both all and pinned).
    healthy_all = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": base_providers},
        "selectedProvider": "all",
        "enabledProviders": ["claude", "codex", "gemini"],
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert healthy_all["state"] == "healthy"
    assert healthy_all["statusBad"] is False
    assert healthy_all["readingStale"] is False
    assert healthy_all["refreshFailed"] is False

    healthy_pinned = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": base_providers},
        "selectedProvider": "claude",
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert healthy_pinned["state"] == "healthy"
    assert healthy_pinned["statusBad"] is False
    assert healthy_pinned["readingStale"] is False

    # 2. Initial cold-start placeholder before cacheLoader populates data is not flagged stale.
    placeholder = _js("panelHealthState", {
        "telemetry": {
            "ok": False,
            "timestamp": "",
            "providers": {"claude": {"label": "Claude", "status": "loading", "limits": []}},
        },
        "selectedProvider": "claude",
        "liveLoaded": False,
        "lastError": "",
        "loading": True,
        "nowMs": NOW_MS,
    })
    assert placeholder["state"] == "healthy"
    assert placeholder["coldCache"] is False

    # 3. Cold-start disk cache (liveLoaded === false) marks panel stale even while loading === true.
    cold = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": base_providers},
        "selectedProvider": "all",
        "enabledProviders": ["claude", "codex"],
        "liveLoaded": False,
        "lastError": "",
        "loading": True,
        "nowMs": NOW_MS,
    })
    assert cold["state"] == "stale"
    assert cold["coldCache"] is True
    assert cold["readingStale"] is True
    assert cold["statusBad"] is False
    assert cold["ageSeconds"] == 60

    # 4. Refresh timeout, backend error, diagnostics.fatal, and diagnostics.post_snapshot_error -> refresh-failed.
    timeout_st = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "providers": base_providers},
        "selectedProvider": "all",
        "enabledProviders": ["claude", "codex"],
        "liveLoaded": True,
        "lastError": "Backend did not respond in time",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert timeout_st["state"] == "refresh-failed"
    assert timeout_st["statusBad"] is True
    assert timeout_st["readingStale"] is False
    assert timeout_st["isTimeoutError"] is True

    fatal_st = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "diagnostics": {"fatal": "crash"}, "providers": base_providers},
        "selectedProvider": "claude",
        "liveLoaded": False,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert fatal_st["state"] == "refresh-failed"
    assert fatal_st["statusBad"] is True
    assert fatal_st["readingStale"] is False
    assert fatal_st["isTimeoutError"] is False
    assert fatal_st["refreshError"] == "crash"

    post_err = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "diagnostics": {"post_snapshot_error": "save failed"}, "providers": base_providers},
        "selectedProvider": "all",
        "enabledProviders": ["claude"],
        "liveLoaded": False,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert post_err["state"] == "refresh-failed"
    assert post_err["refreshError"] == "save failed"

    # 5. Non-dominant provider stale in "all" mode flags panel stale; muted/disabled stale providers are ignored.
    partial_stale_providers = copy.deepcopy(base_providers)
    partial_stale_providers["codex"]["stale"] = True
    partial_stale_providers["codex"]["staleAsOf"] = stale_as_of
    partial_stale = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": partial_stale_providers},
        "selectedProvider": "all",
        "enabledProviders": ["claude", "codex", "gemini"],
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert partial_stale["state"] == "stale"
    assert partial_stale["readingStale"] is True
    assert partial_stale["staleProviderKeys"] == ["codex"]
    assert partial_stale["ageSeconds"] == 18 * 60

    muted_stale = _js("panelHealthState", {
        "telemetry": {
            "timestamp": fresh_ts,
            "config": {"refreshIntervalMinutes": 5, "mutedProviders": ["codex"]},
            "providers": partial_stale_providers,
        },
        "selectedProvider": "all",
        "enabledProviders": ["claude", "codex", "gemini"],
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert muted_stale["state"] == "healthy"
    assert muted_stale["staleProviderKeys"] == []

    # 6. Snapshot aged past 2x refreshIntervalMinutes transitions to stale when loading is false, not when loading is true.
    aged_providers = {
        "claude": {"label": "Claude", "status": "ok", "limits": [{"label": "Session", "percent": 40}]},
    }
    aged_stale = _js("panelHealthState", {
        "telemetry": {"timestamp": old_ts, "config": {"refreshIntervalMinutes": 5}, "providers": aged_providers},
        "selectedProvider": "claude",
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert aged_stale["state"] == "stale"
    assert aged_stale["agedStale"] is True
    assert aged_stale["staleThresholdSeconds"] == 600
    assert aged_stale["ageSeconds"] == 720

    aged_loading = _js("panelHealthState", {
        "telemetry": {"timestamp": old_ts, "config": {"refreshIntervalMinutes": 5}, "providers": aged_providers},
        "selectedProvider": "claude",
        "liveLoaded": True,
        "lastError": "",
        "loading": True,
        "nowMs": NOW_MS,
    })
    assert aged_loading["state"] == "healthy"
    assert aged_loading["agedStale"] is False

    at_boundary = _js("panelHealthState", {
        "telemetry": {"timestamp": boundary_ts, "config": {"refreshIntervalMinutes": 5}, "providers": aged_providers},
        "selectedProvider": "claude",
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert at_boundary["state"] == "healthy"

    # 7. Priority: refresh-failed > status-bad > stale; neverWorked suppresses status-bad.
    bad_providers = copy.deepcopy(partial_stale_providers)
    bad_providers["gemini"]["status"] = "unauthorized"
    status_bad = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "providers": bad_providers},
        "selectedProvider": "all",
        "enabledProviders": ["claude", "codex", "gemini"],
        "liveLoaded": False,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert status_bad["state"] == "status-bad"
    assert status_bad["statusBad"] is True
    assert status_bad["readingStale"] is False

    never_worked_bad = _js("panelHealthState", {
        "telemetry": {"timestamp": fresh_ts, "diagnostics": {"neverWorked": ["gemini"]}, "providers": bad_providers},
        "selectedProvider": "gemini",
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "nowMs": NOW_MS,
    })
    assert never_worked_bad["state"] == "healthy"


@pytest.mark.real_clock("the Node child process reads the real clock")
def test_tooltip_surfaces_refresh_failures_and_cached_age_in_all_and_pinned_modes():
    fresh_ts = _iso(-dt.timedelta(minutes=1))
    cached_ts = _iso(-dt.timedelta(minutes=8))
    aged_ts = _iso(-dt.timedelta(minutes=15))

    providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "limits": [{"label": "Session", "percent": 68, "reset": "Resets in 1h 12m"}],
            "fetchedAt": fresh_ts,
        },
        "codex": {
            "label": "Codex",
            "status": "ok",
            "limits": [{"label": "Session", "percent": 42, "reset": "Resets in 2h 05m"}],
            "stale": True,
            "staleAsOf": cached_ts,
        },
    }

    # All-provider mode + refresh timeout after prior readings: keeps percentages, (cached) tag, and appends timeout footer.
    tip_all_timeout = _eval_main_tooltip({
        "panelProvider": "all",
        "activeProviders": ["claude", "codex"],
        "liveLoaded": True,
        "lastError": "Backend did not respond in time",
        "loading": False,
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": providers},
    })
    assert "Claude 68%" in tip_all_timeout
    assert "Codex 42%" in tip_all_timeout and "(cached)" in tip_all_timeout
    assert "Refresh failed — Backend did not respond in time" in tip_all_timeout

    # All-provider mode + generic refresh failure: appends "Refresh failed — showing last values".
    tip_all_err = _eval_main_tooltip({
        "panelProvider": "all",
        "activeProviders": ["claude", "codex"],
        "liveLoaded": False,
        "lastError": "backend exited with 1",
        "loading": False,
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": providers},
    })
    assert "Claude 68%" in tip_all_err
    assert "Refresh failed — showing last values" in tip_all_err

    # Pinned mode + refresh failure with limits: keeps breakdown and appends refresh-failed notice.
    tip_pinned_err = _eval_main_tooltip({
        "panelProvider": "claude",
        "liveLoaded": True,
        "lastError": "backend exited with 1",
        "loading": False,
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": providers},
    })
    assert "Session 68%" in tip_pinned_err
    assert "Refresh failed — showing last values" in tip_pinned_err

    # Initial refresh failure BEFORE any limits exist: shows refresh-failed notice instead of "No usage data".
    empty_providers = {
        "claude": {"label": "Claude", "status": "loading", "limits": []},
        "codex": {"label": "Codex", "status": "loading", "limits": []},
    }
    tip_empty_all = _eval_main_tooltip({
        "panelProvider": "all",
        "activeProviders": ["claude", "codex"],
        "liveLoaded": False,
        "lastError": "Backend did not respond in time",
        "loading": False,
        "telemetry": {"timestamp": "", "providers": empty_providers},
    })
    assert tip_empty_all == "Refresh failed — Backend did not respond in time"
    assert "No usage data" not in tip_empty_all

    tip_empty_pinned = _eval_main_tooltip({
        "panelProvider": "claude",
        "liveLoaded": False,
        "lastError": "backend exited with 1",
        "loading": False,
        "telemetry": {"timestamp": "", "providers": empty_providers},
    })
    assert tip_empty_pinned == "Refresh failed: backend exited with 1"
    assert "No usage data" not in tip_empty_pinned

    # Cold-start disk cache (liveLoaded === false) shows cached reading age in both all and pinned modes.
    cold_providers = {
        "claude": {"label": "Claude", "status": "ok", "limits": [{"label": "Session", "percent": 68}]},
        "codex": {"label": "Codex", "status": "ok", "limits": [{"label": "Session", "percent": 42}]},
    }
    tip_cold_all = _eval_main_tooltip({
        "panelProvider": "all",
        "activeProviders": ["claude", "codex"],
        "liveLoaded": False,
        "lastError": "",
        "loading": False,
        "telemetry": {"timestamp": cached_ts, "config": {"refreshIntervalMinutes": 5}, "providers": cold_providers},
    })
    assert "Cached reading · updated 8m ago" in tip_cold_all

    tip_cold_pinned = _eval_main_tooltip({
        "panelProvider": "claude",
        "liveLoaded": False,
        "lastError": "",
        "loading": False,
        "telemetry": {"timestamp": cached_ts, "config": {"refreshIntervalMinutes": 5}, "providers": cold_providers},
    })
    assert "Cached reading · updated 8m ago" in tip_cold_pinned

    # Aged-out live snapshot (> 2x refresh interval) shows cached reading age.
    tip_aged = _eval_main_tooltip({
        "panelProvider": "claude",
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "telemetry": {"timestamp": aged_ts, "config": {"refreshIntervalMinutes": 5}, "providers": cold_providers},
    })
    assert "Cached reading · updated 15m ago" in tip_aged

    # Healthy live refresh omits both error and cached notices.
    tip_healthy_all = _eval_main_tooltip({
        "panelProvider": "all",
        "activeProviders": ["claude", "codex"],
        "liveLoaded": True,
        "lastError": "",
        "loading": False,
        "telemetry": {"timestamp": fresh_ts, "config": {"refreshIntervalMinutes": 5}, "providers": cold_providers},
    })
    assert "Refresh failed" not in tip_healthy_all
    assert "Cached reading" not in tip_healthy_all


def test_compact_representation_wires_panel_health_state_and_main_bindings():
    main = (UI / "main.qml").read_text(encoding="utf-8")
    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    pot = (REPO / "po" / "plasma_applet_io.github.dlansama.tallybar.pot").read_text(encoding="utf-8")

    compact_block = re.search(r"compactRepresentation:\s*CompactRepresentation\s*\{(.*?)\n    \}", main, re.S).group(1)
    assert "liveLoaded: root.liveLoaded" in compact_block
    assert "lastError: root.lastError" in compact_block
    assert "loading: root.loading" in compact_block

    # Plasmoid.status must not flap on transient refresh errors or cold-start cache loads.
    status_expr = re.search(r"Plasmoid\.status:.*?ActiveStatus", main, re.S).group(0)
    assert "lastError" not in status_expr and "liveLoaded" not in status_expr

    assert "property bool liveLoaded: false" in compact
    assert 'property string lastError: ""' in compact
    assert "property bool loading: false" in compact
    assert "readonly property var healthState:" in compact
    assert "UIHelpers.panelHealthState(" in compact
    assert "readonly property bool statusBad: root.healthState.statusBad" in compact
    assert "readonly property bool readingStale: root.healthState.readingStale" in compact
    assert 'root.healthState.state === "refresh-failed"' in compact
    assert "opacity: root.statusUnreachable ? 0.82 :" in compact

    for expected in (
        'msgid "All providers — refresh failed, display mode: %1"',
        'msgid "%1 — refresh failed, display mode: %2"',
        'msgid "Refresh failed: %1"',
        'msgid "Refresh failed"',
    ):
        assert expected in pot, f"Missing .pot entry: {expected}"


def test_offline_pricing_toggle_and_banner_guard():
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    settings_qml = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")

    # FullRepresentation exposes offlinePricingValue() and guards price-list banners on !d.pricing_offline.
    assert 'function offlinePricingValue()' in full_qml
    assert 'root.configValue("offlinePricing", false) === true' in full_qml
    degraded_fn = re.search(r"function\s+degradedText\s*\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert degraded_fn is not None
    degraded_body = degraded_fn.group(1)
    assert "if (!d.pricing_offline)" in degraded_body
    guard_idx = degraded_body.index("if (!d.pricing_offline)")
    assert guard_idx < degraded_body.index("d.pricing_refresh_error")
    assert guard_idx < degraded_body.index("d.pricing_catalog_old")
    assert guard_idx < degraded_body.index('d.pricing_catalog === "built-in"')

    # SettingsPopout renders Offline pricing mode ToggleRow below signInFallbackSection.
    assert "id: offlinePricingSection" in settings_qml
    assert "id: offlinePricingToggle" in settings_qml
    assert 'label: i18n("Offline pricing mode")' in settings_qml
    assert "checked: root.offlinePricingValue()" in settings_qml
    assert '"offlinePricing": !offlinePricingToggle.checked' in settings_qml
    assert settings_qml.index("id: signInFallbackSection") < settings_qml.index("id: offlinePricingSection")


def test_grok_and_relabeled_cookie_message_keys_render_across_popup_tooltips_and_notifications():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    # 1. Expired Grok CLI renders terminal renewal guidance across panel tooltip, tab tooltip, and notification.
    grok_expired = {
        "grok": {
            "label": "Grok",
            "status": "unauthorized",
            "source": "grok-billing-api",
            "signInHint": "terminal",
            "message": "Grok CLI sign-in expired — run grok in a terminal to renew it",
            "messageKey": "grok-cli-expired",
            "limits": [],
        },
    }
    tip = _eval_main_tooltip({
        "selectedProvider": "grok",
        "loading": False,
        "telemetry": {"timestamp": "", "providers": grok_expired},
    })
    assert "run grok in a terminal" in tip
    assert "No usage data" not in tip
    tab = _eval_full_tab_status(grok_expired, ["grok"], [], [], "grok")
    assert tab["bad"] is True
    assert "run grok in a terminal" in tab["msg"]

    # 2. Locked keyring on Claude/Gemini/Codex uses browser-cookie copy (never Grok Bot or missing-cookies).
    secret_diag = {"browser": {"keyring": {"backend": "secret-service"}}}
    kwallet_diag = {"browser": {"keyring": {"backend": "kwallet"}}}
    for key, label in (("claude", "Claude"), ("gemini", "Gemini"), ("codex", "Codex")):
        prov = {
            key: {
                "label": label,
                "status": "wallet-locked",
                "message": "KWallet is locked; background refresh skipped credential access",
                "messageKey": "wallet-locked",
                "limits": [],
            },
        }
        tip_kw = _eval_main_tooltip({
            "selectedProvider": key,
            "loading": False,
            "telemetry": {"timestamp": "", "diagnostics": kwallet_diag, "providers": prov},
        })
        assert tip_kw == f"{label}: KWallet is locked — unlock it to read browser cookies"
        assert "Grok Bot" not in tip_kw
        assert "No matching browser cookies" not in tip_kw

        tab_ss = _eval_full_tab_status(prov, [key], [], [], key, diagnostics=secret_diag)
        assert tab_ss["msg"] == "Desktop keyring is locked — unlock it to read browser cookies"
        assert "Grok Bot" not in tab_ss["msg"]

    # 3. Relabeled missing-dependency tooltip uses plain language (no PyGObject/libsecret).
    dep_prov = {
        "claude": {
            "label": "Claude",
            "status": "missing-dependency",
            "message": "PyGObject and libsecret tools are not installed",
            "messageKey": "missing-dependency",
            "limits": [],
        },
    }
    dep_tip = _eval_main_tooltip({
        "selectedProvider": "claude",
        "loading": False,
        "telemetry": {"timestamp": "", "providers": dep_prov},
    })
    assert "System keyring tools aren't installed" in dep_tip
    assert "PyGObject" not in dep_tip
    assert "libsecret" not in dep_tip

    # 4. formatNotification() in main.qml uses grok-cli-expired copy for Grok unauthorized alerts.
    status_key_fn = _extract_qml_function(UI / "main.qml", "localizedStatusKey")
    limit_label_fn = _extract_qml_function(UI / "main.qml", "localizedLimitLabel")
    format_notif_fn = _extract_qml_function(UI / "main.qml", "formatNotification")
    js = "\n".join([
        "const UIHelpers = require('./io.github.dlansama.tallybar/contents/ui/lib/ui_helpers.js');",
        "function i18n(s, ...args) { let out = String(s); args.forEach((a, i) => { out = out.replace('%' + (i + 1), String(a)); }); return out; }",
        "const root = { isSecretServiceKeyring() { return false; } };",
        limit_label_fn,
        status_key_fn,
        format_notif_fn,
        "root.localizedLimitLabel = localizedLimitLabel;",
        "root.localizedStatusKey = localizedStatusKey;",
        "const notif = formatNotification({kind: 'status', provider: 'grok', providerLabel: 'Grok', status: 'unauthorized', messageKey: 'grok-cli-expired'});",
        "process.stdout.write(JSON.stringify(notif));",
    ])
    proc = subprocess.run([node, "-e", js], cwd=REPO, capture_output=True, text=True, check=True)
    notif_out = json.loads(proc.stdout)
    assert notif_out["title"] == "Grok: sign-in needed"
    assert notif_out["body"] == "Grok CLI sign-in expired — run grok in a terminal to renew it"


def _eval_compact_attention_view(state: dict):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    compact_path = UI / "CompactRepresentation.qml"
    compact_src = compact_path.read_text(encoding="utf-8")
    attention_text_fn = _extract_qml_function(compact_path, "attentionTextFor")
    status_text_fn = _extract_qml_function(compact_path, "statusText")
    usage_summary_fn = _extract_qml_function(compact_path, "usageSummary")
    panel_mode_label_fn = _extract_qml_function(compact_path, "panelModeLabel")
    keyring_fn = _extract_qml_function(compact_path, "isSecretServiceKeyring")
    desc_match = re.search(r"Accessible\.description:\s*\{(.*?)\n        \}", compact_src, re.S)
    assert desc_match is not None, "Accessible.description block not found in CompactRepresentation.qml"
    desc_body = desc_match.group(1)

    script = f"""
    const UIHelpers = require(process.argv[1]);
    const st = JSON.parse(process.argv[2]);
    function i18n(s, ...args) {{
        let out = String(s);
        for (let i = 0; i < args.length; ++i)
            out = out.split("%" + (i + 1)).join(String(args[i]));
        return out;
    }}
    function i18np(singular, plural, count) {{
        return (count === 1 ? singular : plural).replace("%1", String(count));
    }}
    const providers = (st.telemetry && st.telemetry.providers) || {{}};
    const enabled = st.activeProviders || Object.keys(providers);
    const muted = UIHelpers.mutedProviders(st.telemetry);
    const neverWorked = UIHelpers.neverWorkedProviders(st.telemetry);
    const selectedProvider = st.selectedProvider || "all";
    const effectiveProviderKey = selectedProvider !== "all"
        ? selectedProvider
        : (UIHelpers.highestPressureProviderKey(providers, enabled, muted) || enabled[0] || "claude");
    const currentProviderData = providers[effectiveProviderKey] || {{ label: "TallyBar", limits: [] }};
    const healthState = UIHelpers.panelHealthState({{
        telemetry: st.telemetry || {{}},
        selectedProvider: selectedProvider,
        enabledProviders: enabled,
        mutedProviders: muted,
        neverWorkedProviders: neverWorked,
        liveLoaded: st.liveLoaded !== undefined ? Boolean(st.liveLoaded) : true,
        lastError: st.lastError || "",
        loading: Boolean(st.loading),
        nowMs: Date.now(),
    }});
    const attentionState = healthState.attention;
    const root = {{
        telemetry: st.telemetry || {{}},
        selectedProvider: selectedProvider,
        effectiveProviderKey: effectiveProviderKey,
        currentProviderData: currentProviderData,
        showRemaining: UIHelpers.isRemainingUsageMode(st.telemetry),
        vertical: Boolean(st.vertical),
        panelMode: st.panelMode || "percent",
        textMode: (st.panelMode || "percent") !== "percent" && !st.vertical,
        warning: Boolean(st.warning),
        warningPulse: st.warningPulse !== undefined ? st.warningPulse : 1.0,
        healthState: healthState,
        attentionState: attentionState,
        statusUnreachable: healthState.statusUnreachable,
        hasActiveIncident: healthState.hasActiveIncident,
        statusBad: healthState.statusBad,
        readingStale: healthState.readingStale,
        providerData: () => currentProviderData,
        usageRows: () => UIHelpers.usageLimits(currentProviderData.limits),
        badStatusKeys: () => UIHelpers.badStatusProviderKeys(providers, enabled, muted, neverWorked),
        panelText: () => st.panelText || "--",
    }};
    {keyring_fn}
    {attention_text_fn}
    {status_text_fn}
    {usage_summary_fn}
    {panel_mode_label_fn}
    root.isSecretServiceKeyring = isSecretServiceKeyring;
    root.attentionTextFor = attentionTextFor;
    root.statusText = statusText;
    root.usageSummary = usageSummary;
    root.panelModeLabel = panelModeLabel;
    const accessibleDescription = (function() {{
        {desc_body}
    }})();
    const menuGlyphOpacity = root.statusUnreachable ? 0.4 : 1.0;
    const panelLabelOpacity = root.statusUnreachable
        ? 0.82
        : (root.warning ? (0.82 + (root.warningPulse - 0.62) / 0.38 * 0.18) : 1.0);
    console.log(JSON.stringify({{
        statusUnreachable: root.statusUnreachable,
        hasActiveIncident: root.hasActiveIncident,
        statusBad: root.statusBad,
        readingStale: root.readingStale,
        menuGlyphOpacity: menuGlyphOpacity,
        panelLabelOpacity: panelLabelOpacity,
        statusText: root.statusText(),
        accessibleDescription: accessibleDescription,
    }}));
    """
    proc = subprocess.run(
        [node, "-e", script, str(UI_HELPERS_JS), json.dumps(state)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    return json.loads(proc.stdout)


def test_compact_panel_separates_incidents_from_unreachable_dimming_and_a11y():
    compact_src = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    # Dimming is bound strictly to statusUnreachable; badge visibility stays bound to statusBad.
    assert "opacity: root.statusUnreachable ? 0.4 : 1.0" in compact_src
    assert "opacity: root.statusUnreachable ? 0.82 :" in compact_src
    assert "visible: root.statusBad" in compact_src
    assert "readonly property bool readingStale: root.healthState.readingStale" in compact_src

    providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "stale": True,
            "limits": [{"label": "Session", "percent": 68}, {"label": "Weekly", "percent": 31}],
            "incident": {"title": "Elevated API errors"},
        },
        "gemini": {
            "label": "Gemini",
            "status": "ok",
            "limits": [{"label": "Daily", "percent": 20}],
        },
        "codex": {
            "label": "Codex",
            "status": "timeout",
            "limits": [],
        },
    }

    # 1. Pinned provider with status "ok" and active incident: badge shown, full opacity, live metric + incident announced.
    pinned_inc = _eval_compact_attention_view({
        "selectedProvider": "claude",
        "activeProviders": ["claude", "gemini"],
        "telemetry": {"providers": providers, "config": {}, "diagnostics": {}},
    })
    assert pinned_inc["statusBad"] is True
    assert pinned_inc["statusUnreachable"] is False
    assert pinned_inc["hasActiveIncident"] is True
    assert pinned_inc["readingStale"] is False
    assert pinned_inc["menuGlyphOpacity"] == 1.0
    assert pinned_inc["panelLabelOpacity"] == 1.0
    assert pinned_inc["statusText"] == "Elevated API errors"
    assert pinned_inc["accessibleDescription"] == "Claude 68%/31%: Elevated API errors, display mode: Bars"
    assert "unavailable" not in pinned_inc["accessibleDescription"].lower()

    # 2. All mode with one healthy provider experiencing an incident: badge shown, full opacity, incident announced.
    all_inc = _eval_compact_attention_view({
        "selectedProvider": "all",
        "activeProviders": ["claude", "gemini"],
        "telemetry": {"providers": providers, "config": {}, "diagnostics": {}},
    })
    assert all_inc["statusBad"] is True
    assert all_inc["statusUnreachable"] is False
    assert all_inc["hasActiveIncident"] is True
    assert all_inc["menuGlyphOpacity"] == 1.0
    assert all_inc["statusText"] == "Elevated API errors"
    assert "Claude" in all_inc["accessibleDescription"]
    assert "Elevated API errors" in all_inc["accessibleDescription"]
    assert "unavailable" not in all_inc["accessibleDescription"].lower()

    # 3. Unreachable provider dims bars to 0.4 and text to 0.82 and announces localized bad status.
    pinned_bad = _eval_compact_attention_view({
        "selectedProvider": "codex",
        "activeProviders": ["codex"],
        "telemetry": {"providers": providers, "config": {}, "diagnostics": {}},
    })
    assert pinned_bad["statusBad"] is True
    assert pinned_bad["statusUnreachable"] is True
    assert pinned_bad["menuGlyphOpacity"] == 0.4
    assert pinned_bad["panelLabelOpacity"] == 0.82
    assert pinned_bad["statusText"] == "timed out"
    assert pinned_bad["accessibleDescription"] == "Codex — timed out, display mode: Bars"

    # 4. Muted and never-worked providers suppress badge, dimming, and incident announcements in both modes.
    for suppression in (
        {"config": {"mutedProviders": ["claude"]}, "diagnostics": {}},
        {"config": {}, "diagnostics": {"neverWorked": ["claude"]}},
    ):
        for mode in ("claude", "all"):
            res = _eval_compact_attention_view({
                "selectedProvider": mode,
                "activeProviders": ["claude", "gemini"],
                "telemetry": {"providers": providers, **suppression},
            })
            assert res["statusBad"] is False
            assert res["statusUnreachable"] is False
            assert res["hasActiveIncident"] is False
            assert res["menuGlyphOpacity"] == 1.0
            assert "Elevated API errors" not in res["accessibleDescription"]


def test_compact_full_and_main_surfaces_agree_on_incident_and_attention_state():
    providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "limits": [{"label": "Session", "percent": 68, "reset": "Resets in 2h"}],
            "incident": {"title": "Elevated API errors"},
        },
        "gemini": {
            "label": "Gemini",
            "status": "ok",
            "limits": [{"label": "Daily", "percent": 20}],
        },
    }
    telemetry = {"timestamp": "", "providers": providers, "config": {}, "diagnostics": {}}

    compact_pinned = _eval_compact_attention_view({
        "selectedProvider": "claude",
        "activeProviders": ["claude", "gemini"],
        "telemetry": telemetry,
    })
    compact_all = _eval_compact_attention_view({
        "selectedProvider": "all",
        "activeProviders": ["claude", "gemini"],
        "telemetry": telemetry,
    })
    full_pinned = _eval_full_tab_status(providers, ["claude", "gemini"], [], [], "claude")
    full_all = _eval_full_tab_status(providers, ["claude", "gemini"], [], [], "all")
    tip_pinned = _eval_main_tooltip({
        "selectedProvider": "claude",
        "loading": False,
        "telemetry": telemetry,
    })
    tip_all = _eval_main_tooltip({
        "selectedProvider": "all",
        "activeProviders": ["claude", "gemini"],
        "loading": False,
        "telemetry": telemetry,
    })

    assert compact_pinned["statusBad"] is True and full_pinned["bad"] is True
    assert compact_all["statusBad"] is True and full_all["bad"] is True
    assert "Elevated API errors" in compact_pinned["accessibleDescription"]
    assert "Elevated API errors" in compact_all["accessibleDescription"]
    assert full_pinned["msg"] == "Elevated API errors"
    assert full_all["msg"] == "Claude: Elevated API errors"
    assert "Elevated API errors" in tip_pinned
    assert "Elevated API errors" in tip_all


def _eval_format_notification(payload: dict, secret_service: bool = False) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    limit_label_fn = _extract_qml_function(UI / "main.qml", "localizedLimitLabel")
    status_key_fn = _extract_qml_function(UI / "main.qml", "localizedStatusKey")
    keyring_fn = _extract_qml_function(UI / "main.qml", "isSecretServiceKeyring")
    format_fn = _extract_qml_function(UI / "main.qml", "formatNotification")
    telemetry = {
        "diagnostics": {
            "browser": {
                "keyring": {
                    "backend": "secret-service" if secret_service else "kwallet",
                }
            }
        }
    }
    script = f"""
    const UIHelpers = require(process.argv[1]);
    const notif = JSON.parse(process.argv[2]);
    const telemetry = JSON.parse(process.argv[3]);
    function i18n(s, ...args) {{
        let out = String(s);
        for (let i = 0; i < args.length; ++i)
            out = out.split("%" + (i + 1)).join(String(args[i]));
        return out;
    }}
    const root = {{
        telemetry: telemetry,
        formatNotificationUsd: (v, d) => "$" + Number(v || 0).toFixed(d),
    }};
    {limit_label_fn}
    {status_key_fn}
    {keyring_fn}
    {format_fn}
    root.localizedLimitLabel = localizedLimitLabel;
    root.localizedStatusKey = localizedStatusKey;
    root.isSecretServiceKeyring = isSecretServiceKeyring;
    console.log(JSON.stringify(formatNotification(notif)));
    """
    proc = subprocess.run(
        [node, "-e", script, str(UI_HELPERS_JS), json.dumps(payload), json.dumps(telemetry)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    return json.loads(proc.stdout)


def test_format_notification_handles_grouped_and_single_status_payloads():
    grouped_wallet = {
        "kind": "status",
        "provider": "all",
        "providerLabel": "Claude, Codex, Gemini",
        "providerLabels": ["Claude", "Codex", "Gemini"],
        "status": "wallet-locked",
    }
    assert _eval_format_notification(grouped_wallet, secret_service=False) == {
        "title": "KWallet locked",
        "body": "Unlock KWallet so TallyBar can read session usage for Claude, Codex, Gemini.",
    }
    assert _eval_format_notification(grouped_wallet, secret_service=True) == {
        "title": "Keyring locked",
        "body": "Unlock your desktop keyring so TallyBar can read session usage for Claude, Codex, Gemini.",
    }

    grouped_unknown = {
        "kind": "status",
        "provider": "all",
        "providerLabel": "Claude, Codex",
        "providerLabels": ["Claude", "Codex"],
        "status": "wallet-state-unknown",
    }
    assert _eval_format_notification(grouped_unknown, secret_service=False) == {
        "title": "KWallet unavailable",
        "body": "TallyBar couldn't check KWallet, so session usage is unavailable for Claude, Codex.",
    }
    assert _eval_format_notification(grouped_unknown, secret_service=True) == {
        "title": "Keyring unavailable",
        "body": "TallyBar couldn't check your desktop keyring, so session usage is unavailable for Claude, Codex.",
    }

    grouped_timeout = {
        "kind": "status",
        "provider": "all",
        "providerLabel": "Claude, Codex",
        "providerLabels": ["Claude", "Codex"],
        "status": "timeout",
    }
    assert _eval_format_notification(grouped_timeout) == {
        "title": "Providers not responding",
        "body": "Usage requests timed out for Claude, Codex.",
    }

    grouped_outage = {
        "kind": "status",
        "provider": "all",
        "providerLabel": "Claude, Codex, Gemini",
        "providerLabels": ["Claude", "Codex", "Gemini"],
        "status": "api-error",
    }
    assert _eval_format_notification(grouped_outage) == {
        "title": "Multiple providers unavailable",
        "body": "Couldn't load usage for Claude, Codex, Gemini.",
    }

    # Single-provider payloads keep their exact existing formatting.
    single_wallet = {
        "kind": "status",
        "provider": "claude",
        "providerLabel": "Claude",
        "status": "wallet-locked",
    }
    assert _eval_format_notification(single_wallet, secret_service=False) == {
        "title": "Claude: KWallet locked",
        "body": "Unlock KWallet so TallyBar can read Claude's session usage.",
    }
    assert _eval_format_notification(single_wallet, secret_service=True) == {
        "title": "Claude: keyring locked",
        "body": "Unlock your desktop keyring so TallyBar can read Claude's session usage.",
    }

    single_timeout = {
        "kind": "status",
        "provider": "codex",
        "providerLabel": "Codex",
        "status": "timeout",
    }
    assert _eval_format_notification(single_timeout) == {
        "title": "Codex: not responding",
        "body": "The Codex usage request timed out.",
    }


def test_manual_cookie_mode_recovery_actions_and_compact_change_profile_flow():
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    empty_qml = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")

    # emptyStateShowsSignIn suppresses browser Sign in when effective cookie mode is manual.
    signin_m = re.search(r"function emptyStateShowsSignIn\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert signin_m, "emptyStateShowsSignIn() not found"
    assert 'resolveEffectiveCookieHintSource(root.telemetry, root.selectedProvider).mode === "manual"' in signin_m.group(1)

    # emptyStateRecoveryActions passes effective cookie mode into UIHelpers.recoveryActionsFor.
    rec_m = re.search(r"function emptyStateRecoveryActions\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert rec_m, "emptyStateRecoveryActions() not found"
    assert "resolveEffectiveCookieHintSource(root.telemetry, root.selectedProvider).mode" in rec_m.group(1)

    # triggerRecoveryAction("settings") routes manual-cookie missing-cookies/unauthorized to openProfileSettings().
    trig_m = re.search(r"function triggerRecoveryAction\(actionId\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert trig_m, "triggerRecoveryAction() not found"
    trig_body = trig_m.group(1)
    assert 'cookieMode === "manual"' in trig_body
    assert 's === "missing-cookies" || s === "unauthorized"' in trig_body
    assert "root.openProfileSettings();" in trig_body

    # emptyStateCompactHeight reserves a second wrapped button row when compact actions wrap.
    assert "function emptyStateCompactWraps()" in full_qml
    compact_h_m = re.search(r"function emptyStateCompactHeight\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert compact_h_m, "emptyStateCompactHeight() not found"
    assert "root.emptyStateCompactWraps() ? root.emptyStateCompactButtonHeight : 0" in compact_h_m.group(1)

    # EmptyStateSection uses a wrapping Flow for recoveryRow with compact Change profile backed by ActivateArea,
    # while preserving secondaryActionsRow for full mode.
    assert re.search(r"\bFlow\s*\{\s*id:\s*recoveryRow\b", empty_qml)
    assert "id: compactChangeProfileButton" in empty_qml
    assert "visible: emptyStateSection.compact && emptyStateSection.showChangeProfile" in empty_qml
    assert re.search(r"ActivateArea\s*\{\s*id:\s*compactChangeProfileMouse\b", empty_qml)
    assert "onActivated: root.openProfileSettings(compactChangeProfileMouse)" in empty_qml
    assert "id: secondaryActionsRow" in empty_qml
    assert "visible: !emptyStateSection.compact && (root.emptyStateShowsChangeProfile() || emptyStateSection.showHideTab)" in empty_qml


def test_probe_manual_cookie_mode_and_compact_wrap_height(tmp_path):
    # Manual cookie mode on Claude missing-cookies & unauthorized: Open Settings + Retry, no Sign in / Change profile.
    for status in ("missing-cookies", "unauthorized"):
        snap = _snapshot(claude={"status": status, "limits": []})
        snap["config"]["cookieSources"] = {"claude": "manual"}
        actions, shows_signin, shows_profile, mode, wraps, height = _probe(
            tmp_path,
            snap,
            [
                "item.emptyStateRecoveryActions()",
                "item.emptyStateShowsSignIn()",
                "item.emptyStateShowsChangeProfile()",
                "item.emptyStateMode()",
                "item.emptyStateCompactWraps()",
                "item.emptyStateCompactHeight()",
            ],
            provider="claude",
        )
        assert actions == ["settings", "retry"]
        assert shows_signin is False
        assert shows_profile is False
        assert mode == "compact"
        assert wraps is False
        assert height == 90

    # Browser-profile mode in compact state with Hide Tab (neverWorked) wraps to two rows and shows Change profile.
    snap_browser = _snapshot(claude={"status": "missing-cookies", "limits": []})
    snap_browser["diagnostics"] = {"neverWorked": ["claude"]}
    actions_b, shows_signin_b, shows_profile_b, shows_hide_b, wraps_b, height_b = _probe(
        tmp_path,
        snap_browser,
        [
            "item.emptyStateRecoveryActions()",
            "item.emptyStateShowsSignIn()",
            "item.emptyStateShowsChangeProfile()",
            "item.emptyStateShowsHideTab()",
            "item.emptyStateCompactWraps()",
            "item.emptyStateCompactHeight()",
        ],
        provider="claude",
    )
    assert actions_b == ["signin", "retry"]
    assert shows_signin_b is True
    assert shows_profile_b is True
    assert shows_hide_b is True
    assert wraps_b is True
    assert height_b == 130


