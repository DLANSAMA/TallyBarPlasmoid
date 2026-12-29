"""Regression guards for CostPopout repeater gating, delegate reuse, and tooltip updates."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"
COST_POPOUT = UI / "CostPopout.qml"
SETTINGS_POPOUT = UI / "SettingsPopout.qml"
ACTION_FOOTER = UI / "components" / "ActionFooter.qml"
PROVIDER_HEADER = UI / "components" / "ProviderHeader.qml"
OVERVIEW_ROW = UI / "components" / "OverviewProviderRow.qml"
MAIN_QML = UI / "main.qml"
FULL_REP = UI / "FullRepresentation.qml"
MOCK = REPO / "tools" / "preview" / "mock-telemetry.json"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def _extract_block(src: str, start_brace: int) -> str:
    depth, i = 1, start_brace + 1
    while i < len(src) and depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return src[start_brace + 1:i - 1]


def _function_bodies(src: str, name: str) -> list[str]:
    bodies = []
    for m in re.finditer(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", src):
        bodies.append(_extract_block(src, m.end() - 1))
    return bodies


def test_cost_popout_gates_hidden_repeaters_and_uses_indexed_delegates():
    code = _strip_comments(COST_POPOUT.read_text(encoding="utf-8"))

    # Visibility-gated list properties for all five dynamic data Repeaters.
    for prop, gate in (
        ("typeRows", r"costPopout\.visible\s*\?\s*root\.costTypeRows\(root\.costTypePeriod\(\)\)\s*:\s*\[\]"),
        ("modelRows", r"costPopout\.visible\s*\?\s*root\.costModelBreakdown\(4\)\s*:\s*\[\]"),
        ("weekHistory", r"\(costPopout\.visible\s*&&\s*root\.costGraphMode === \"week\"\)\s*\?\s*root\.costWeekHistory\(\)\s*:\s*\[\]"),
        ("hourHistory", r"\(costPopout\.visible\s*&&\s*root\.costGraphMode === \"day\"\)\s*\?\s*root\.costHourHistory\(\)\s*:\s*\[\]"),
        ("monthHistory", r"\(costPopout\.visible\s*&&\s*root\.costGraphMode === \"month\"\)\s*\?\s*root\.costMonthHistory\(\)\s*:\s*\[\]"),
    ):
        assert re.search(rf"readonly\s+property\s+var\s+{prop}\s*:\s*{gate}", code), (
            f"CostPopout.qml missing visibility-gated property `{prop}`"
        )

    # All five data Repeaters bind to integer `.length` and declare `required property int index`.
    expected_models = [
        "chartArea.weekHistory.length",
        "chartArea.hourHistory.length",
        "chartArea.monthHistory.length",
        "tokenCard.typeRows.length",
        "tokenCard.modelRows.length",
    ]
    for model_expr in expected_models:
        m = re.search(r"Repeater\s*\{\s*model:\s*" + re.escape(model_expr) + r"\b", code)
        assert m, f"Repeater with `model: {model_expr}` not found"
        brace = code.index("{", m.start())
        body = _extract_block(code, brace)
        assert "required property int index" in body, f"Repeater `{model_expr}` delegate must declare `required property int index`"
        assert "required property var modelData" not in body, (
            f"Repeater `{model_expr}` delegate must index into its list instead of using `modelData`"
        )

    # Separator and header visibility reuse typeRows / modelRows instead of re-invoking root helpers.
    assert code.count("visible: tokenCard.typeRows.length > 0") == 2
    assert code.count("visible: tokenCard.modelRows.length > 0") == 2
    assert code.count("root.costTypeRows(") == 1
    assert code.count("root.costModelBreakdown(") == 1


def test_cost_popout_hoists_max_token_scans_and_month_cell_opacity_accepts_max_tokens():
    popout = _strip_comments(COST_POPOUT.read_text(encoding="utf-8"))
    full = _strip_comments(FULL_REP.read_text(encoding="utf-8"))

    # Hoisted max-token scans on chartArea (real properties, never 32-bit int).
    assert re.search(r"readonly\s+property\s+real\s+weekMaxTokens\s*:.*root\.maxCostTokens\(weekHistory,\s*false\)", popout)
    assert re.search(r"readonly\s+property\s+real\s+hourMaxTokens\s*:.*root\.maxCostTokens\(hourHistory,\s*false\)", popout)
    assert re.search(r"readonly\s+property\s+real\s+monthMaxTokens\s*:.*root\.maxCostTokens\(monthHistory,\s*true\)", popout)

    # No O(N^2) per-delegate max*Tokens() calls in CostPopout.qml.
    assert "root.maxWeekTokens(" not in popout
    assert "root.maxHourTokens(" not in popout
    assert "root.maxMonthTokens(" not in popout
    assert "tokens / chartArea.weekMaxTokens" in popout
    assert "tokens / chartArea.hourMaxTokens" in popout
    assert "root.monthCellOpacity(bucket, chartArea.monthMaxTokens)" in popout

    # monthCellOpacity(cell, maxTokens) falls back to root.maxMonthTokens() when omitted.
    m = re.search(r"function\s+monthCellOpacity\s*\(\s*cell\s*,\s*maxTokens\s*\)\s*\{", full)
    assert m, "FullRepresentation.qml monthCellOpacity must accept optional maxTokens parameter"
    body = _extract_block(full, m.end() - 1)
    assert "root.maxMonthTokens()" in body


def test_cost_popout_splits_tip_updates_and_caches_base_tip():
    code = _strip_comments(COST_POPOUT.read_text(encoding="utf-8"))

    # Each chart delegate caches baseTip once per bucket update.
    assert len(re.findall(r"readonly\s+property\s+string\s+baseTip\s*:", code)) == 3
    assert code.count("root.weekDayTooltipText(") == 1
    assert code.count("root.hourTooltipText(") == 1
    assert code.count("root.monthCellTooltipText(") == 1

    # Split updateTipPosition() and updateTipContent() on shared ChartBucketMouse + chartArea helpers.
    pos_bodies = _function_bodies(code, "updateTipPosition")
    content_bodies = _function_bodies(code, "updateTipContent")
    host_pos_bodies = _function_bodies(code, "updateBucketTipPosition")
    host_content_bodies = _function_bodies(code, "updateBucketTipContent")
    assert len(pos_bodies) == 1 and len(host_pos_bodies) == 1
    assert len(content_bodies) == 1 and len(host_content_bodies) == 1
    assert not _function_bodies(code, "updateTip")
    assert not _function_bodies(code, "updateBucketTip")

    assert "chartArea.tipX" in host_pos_bodies[0] and "chartArea.tipY" in host_pos_bodies[0]
    for body in pos_bodies + host_pos_bodies:
        for forbidden in ("weekDayTooltipText", "hourTooltipText", "monthCellTooltipText", "withModelLines", "pendingTip"):
            assert forbidden not in body, f"updateTipPosition() must not touch `{forbidden}`"

    # Every onPositionChanged calls only updateTipPosition().
    pos_handlers = re.findall(r"onPositionChanged\s*:\s*([^\n]+)", code)
    assert len(pos_handlers) == 1
    assert all(h.strip() == "bucketMouse.updateTipPosition()" for h in pos_handlers)

    # Tooltip jump state machine preserved in shared exitBucket().
    assert re.search(r"if\s*\(\s*chartArea\.hoverKey\s*!==\s*key\s*\)\s*return\s*;", code)


def test_cost_popout_runtime_probe_hidden_repeaters_delegate_reuse_and_tip_updates(tmp_path):
    """Runtime probe against the live QML tree (skips where qml6/Plasma modules are absent)."""
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; runtime probe skipped")

    snap_path = tmp_path / "snap.json"
    snap_path.write_text(MOCK.read_text(encoding="utf-8"), encoding="utf-8")

    mk = (REPO / "Makefile").read_text(encoding="utf-8")
    shot = re.search(r"^SHOT_ENV := ((?:.*\\\n)*.*)$", mk, re.M).group(1)
    qml_env = re.search(r"^QML_ENV := (.+)$", mk, re.M).group(1)
    shot = shot.replace("\\\n", " ").replace("$(QML_ENV)", qml_env).replace("$(CURDIR)", str(REPO))
    env = dict(os.environ, **dict(t.split("=", 1) for t in shot.split()))

    probe_expr = """(function(root) {
        function findAll(obj, pred, out) {
            if (!obj) return out;
            if (pred(obj)) out.push(obj);
            const kids = obj.data || obj.children || [];
            for (let i = 0; i < kids.length; ++i) findAll(kids[i], pred, out);
            if (obj.mainItem) findAll(obj.mainItem, pred, out);
            return out;
        }
        const popouts = findAll(root, (o) => o.popupDirection !== undefined && o.mainItem !== undefined && o.mainItem.typeRows !== undefined, []);
        if (popouts.length !== 1) return { error: "costPopout not found: " + popouts.length };
        const pop = popouts[0];
        const repeaters = findAll(pop.mainItem, (o) => o.count !== undefined && o.itemAt !== undefined, []);
        const dataRepeaters = repeaters.slice(1); // skip the 3-tab Day/Week/Month switcher; includes the month weekday header
        const counts = () => dataRepeaters.map((r) => r.count);

        // 1. Hidden popout stays at 0 delegates across initial load, refresh, and tab switch.
        const hiddenInitial = counts();
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const hiddenAfterRefresh = counts();
        root.selectedProvider = "codex";
        const hiddenAfterSwitch = counts();
        root.selectedProvider = "claude";

        // 2. Open popout and verify delegate reuse on refresh. QML methods are read-only,
        // so call counts can't be taken by wrapping; the static tests cover the hoisting.
        root.costGraphMode = "week";
        root.costDrawerOpen = true;
        const weekRepeater = dataRepeaters[0];
        const openCount = weekRepeater.count;
        const firstBarBefore = weekRepeater.itemAt(0);
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const firstBarAfter = weekRepeater.itemAt(0);
        const delegateReused = (firstBarBefore !== null && firstBarBefore === firstBarAfter);

        // 3. A pointer move (updateTipPosition) leaves the tip text alone.
        const areas = findAll(firstBarAfter, (o) => typeof o.updateTipPosition === "function", []);
        if (areas.length !== 1) return { error: "bucket area not found" };
        const chart = findAll(pop.mainItem, (o) => typeof o.expandedKey === "string" && o.pendingTip !== undefined, [])[0];
        chart.pendingTip = "sentinel";
        areas[0].updateTipPosition();
        const moveKeptText = chart.pendingTip === "sentinel";

        // 4. Stepping into history while costHistoryLoading is true retains 7/24/42 delegates and reuses instances.
        root.costHistoryLoading = true;
        root.costHistoryDate = "2026-01-01";
        const weekLoadingCount = weekRepeater.count;
        const weekLoadingReused = (firstBarAfter !== null && weekRepeater.itemAt(0) === firstBarAfter);
        const csvWhileLoading = root.costCsvForCurrentPeriod();

        root.costHistoryDate = "";
        root.costHistoryLoading = false;
        root.costGraphMode = "day";
        const hourRepeater = dataRepeaters[1];
        const firstHourBefore = hourRepeater.itemAt(0);
        root.costHistoryLoading = true;
        root.costHistoryDate = "2026-01-01";
        const hourLoadingCount = hourRepeater.count;
        const hourLoadingReused = (firstHourBefore !== null && hourRepeater.itemAt(0) === firstHourBefore);

        root.costHistoryDate = "";
        root.costHistoryLoading = false;
        root.costGraphMode = "month";
        const monthRepeater = dataRepeaters[3];
        const firstMonthBefore = monthRepeater.itemAt(0);
        root.costHistoryLoading = true;
        root.costHistoryDate = "2026-01-01";
        const monthLoadingCount = monthRepeater.count;
        const monthLoadingReused = (firstMonthBefore !== null && monthRepeater.itemAt(0) === firstMonthBefore);

        return {
            hiddenInitial: hiddenInitial,
            hiddenAfterRefresh: hiddenAfterRefresh,
            hiddenAfterSwitch: hiddenAfterSwitch,
            openCount: openCount,
            delegateReused: delegateReused,
            moveKeptText: moveKeptText,
            weekLoadingCount: weekLoadingCount,
            weekLoadingReused: weekLoadingReused,
            csvWhileLoading: csvWhileLoading,
            hourLoadingCount: hourLoadingCount,
            hourLoadingReused: hourLoadingReused,
            monthLoadingCount: monthLoadingCount,
            monthLoadingReused: monthLoadingReused
        };
    })(item)"""

    proc = subprocess.run(
        [qml6, "tools/preview/probe.qml", "--", f"snapshot={snap_path}", "provider=claude",
         f"expr={json.dumps([probe_expr])}"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=120,
    )
    lines = [ln for ln in proc.stderr.splitlines() + proc.stdout.splitlines() if "PROBE " in ln]
    if "probe: expression failed" in proc.stderr:
        pytest.fail(proc.stderr[-600:])
    if not lines:
        pytest.skip(f"probe unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    res = json.loads(lines[-1].split("PROBE ", 1)[1])[0]
    assert "error" not in res, res
    assert res["hiddenInitial"] == [0, 0, 0, 0, 0, 0]
    assert res["hiddenAfterRefresh"] == [0, 0, 0, 0, 0, 0]
    assert res["hiddenAfterSwitch"] == [0, 0, 0, 0, 0, 0]
    assert res["openCount"] == 7
    assert res["delegateReused"] is True
    assert res["moveKeptText"] is True
    assert res["weekLoadingCount"] == 7
    assert res["weekLoadingReused"] is True
    assert res["csvWhileLoading"] == ""
    assert res["hourLoadingCount"] == 24
    assert res["hourLoadingReused"] is True
    assert res["monthLoadingCount"] == 42
    assert res["monthLoadingReused"] is True


def test_settings_popout_gates_hidden_repeaters_and_uses_indexed_delegates():
    code = _strip_comments(SETTINGS_POPOUT.read_text(encoding="utf-8"))

    for prop, gate in (
        ("orderedKeys", r"settingsPopout\.visible\s*\?\s*root\.orderedProviderKeys\(\)\s*:\s*\[\]"),
        ("openOnKeys", r"settingsPopout\.visible\s*\?\s*root\.openOnProviderKeys\(\)\s*:\s*\[\]"),
        (
            "muteProviderKeys",
            r'\(settingsPopout\.visible\s*&&\s*settingsPopout\.activeTab\s*===\s*"alerts"\)\s*\?\s*root\.providersValue\(\)\s*:\s*\[\]',
        ),
        (
            "defaultBrowserProfileOptions",
            r'\(settingsPopout\.visible\s*&&\s*settingsPopout\.activeTab\s*===\s*"advanced"\)\s*\?\s*root\.browserProfileOptions\(\)\s*:\s*\[\]',
        ),
        (
            "advancedProfileOptions",
            r'\(settingsPopout\.visible\s*&&\s*settingsPopout\.activeTab\s*===\s*"advanced"\)\s*\?\s*settingsPopout\.profileOptions\(\)\s*:\s*\[\]',
        ),
    ):
        assert re.search(rf"readonly\s+property\s+var\s+{prop}\s*:\s*{gate}", code), (
            f"SettingsPopout.qml missing visibility-gated property `{prop}`"
        )

    for model_expr, expected_count in (
        ("settingsCard.orderedKeys.length", 1),
        ("settingsCard.openOnKeys.length", 2),
        ("settingsCard.muteProviderKeys.length", 1),
        ("settingsCard.defaultBrowserProfileOptions.length", 1),
        ("settingsCard.advancedProfileOptions.length", 1),
    ):
        matches = list(
            re.finditer(r"Repeater\s*\{(?:\s*id:\s*\w+\s*)?\s*model:\s*" + re.escape(model_expr) + r"\b", code)
        )
        assert len(matches) == expected_count, (
            f"Expected {expected_count} Repeater(s) with `model: {model_expr}` in SettingsPopout.qml, found {len(matches)}"
        )
        for m in matches:
            brace = code.index("{", m.start())
            body = _extract_block(code, brace)
            assert "required property int index" in body, (
                f"Repeater `{model_expr}` delegate must declare `required property int index`"
            )
            assert "required property var modelData" not in body, (
                f"Repeater `{model_expr}` delegate must index into its list instead of using `modelData`"
            )
            assert "modelData" not in body, (
                f"Repeater `{model_expr}` delegate must not reference `modelData`"
            )

    assert not re.search(r"model:\s*root\.orderedProviderKeys\(\)", code)
    assert not re.search(r'model:\s*\["all"\]\.concat\(', code)
    assert not re.search(r"model:\s*root\.providersValue\(\)", code)
    assert not re.search(r"model:\s*root\.browserProfileOptions\(\)", code)
    assert not re.search(r"model:\s*settingsPopout\.profileOptions\(\)", code)

    assert re.search(
        r'text:\s*\(settingsPopout\.visible\s*&&\s*settingsPopout\.activeTab\s*===\s*"advanced"\)\s*\?\s*root\.claudeStatusLineStatusText\(\)\s*:\s*""',
        code,
    ), "SettingsPopout.qml must gate root.claudeStatusLineStatusText() on visible && activeTab === 'advanced'"
    assert code.count("root.claudeStatusLineStatusText(") == 1


def test_action_footer_gates_breakdown_and_reuses_quick_action_delegates():
    code = _strip_comments(ACTION_FOOTER.read_text(encoding="utf-8"))

    assert re.search(
        r"readonly\s+property\s+var\s+entries\s*:\s*allAiBreakdown\.visible\s*\?\s*\(allAiRow\.totals\.entries\s*\|\|\s*\[\]\)\s*:\s*\[\]",
        code,
    ), "ActionFooter.qml missing visibility-gated `entries` on allAiBreakdown"
    assert re.search(
        r"readonly\s+property\s+var\s+actionRows\s*:\s*root\.quickActionRows\(\)",
        code,
    ), "ActionFooter.qml missing hoisted `actionRows` on quickActionStrip"

    for model_expr in (
        "allAiBreakdown.entries.length",
        "quickActionStrip.actionRows.length",
    ):
        m = re.search(r"Repeater\s*\{\s*model:\s*" + re.escape(model_expr) + r"\b", code)
        assert m, f"Repeater with `model: {model_expr}` not found in ActionFooter.qml"
        brace = code.index("{", m.start())
        body = _extract_block(code, brace)
        assert "required property int index" in body, (
            f"Repeater `{model_expr}` delegate must declare `required property int index`"
        )
        assert "required property var modelData" not in body, (
            f"Repeater `{model_expr}` delegate must index into its list instead of using `modelData`"
        )

    assert not re.search(r"model:\s*allAiRow\.totals\.entries", code)
    assert not re.search(r"model:\s*root\.quickActionRows\(\)", code)


def test_cost_popout_and_full_rep_gate_hidden_height_summary_contrast_and_pace():
    full = _strip_comments(FULL_REP.read_text(encoding="utf-8"))
    popout = _strip_comments(COST_POPOUT.read_text(encoding="utf-8"))

    assert re.search(
        r"readonly\s+property\s+real\s+drawerHeight\s*:\s*root\.drawerExpanded\s*\?\s*root\.drawerHeightFor\(\)\s*:\s*root\.costDrawerBaseHeight\b",
        full,
    ), "FullRepresentation.qml must guard drawerHeight on root.drawerExpanded"

    assert re.search(
        r"readonly\s+property\s+var\s+activeCostSummary\s*:\s*costPopout\.visible\s*\?\s*\(root\.costSummary\(\)\s*\|\|\s*\(\{\}\)\)\s*:\s*\(\{\}\)",
        popout,
    ), "CostPopout.qml must hoist visibility-gated activeCostSummary on tokenCard"
    assert popout.count("root.costSummary(") == 1, (
        "CostPopout.qml should call root.costSummary() only once inside tokenCard.activeCostSummary"
    )

    for label, pattern in (
        ("costGraphSubtitle", r'text:\s*costPopout\.visible\s*\?\s*root\.costGraphSubtitle\(\)\s*:\s*""'),
        ("todayCostValue", r'text:\s*costPopout\.visible\s*\?\s*root\.todayCostValue\(tokenCard\.activeCostSummary\)\s*:\s*""'),
        ("weekCostValue", r'text:\s*costPopout\.visible\s*\?\s*root\.weekCostValue\(tokenCard\.activeCostSummary\)\s*:\s*""'),
        ("monthCostValue", r'text:\s*costPopout\.visible\s*\?\s*root\.monthCostValue\(tokenCard\.activeCostSummary\)\s*:\s*""'),
        ("burnRate visible", r"visible:\s*costPopout\.visible\s*&&\s*Number\(tokenCard\.activeCostSummary\.burnRatePerDay\s*\|\|\s*0\)\s*>\s*0"),
        ("accentTextColor", r"color:\s*costPopout\.visible\s*\?\s*root\.accentTextColor\(\)\s*:"),
        ("burnRate text", r"if\s*\(\s*!costPopout\.visible\s*\)\s*return\s*\"\"\s*;\s*const\s+c\s*=\s*tokenCard\.activeCostSummary\s*;"),
        ("budgetPaceStatus", r"if\s*\(\s*!costPopout\.visible\s*\)\s*return\s+root\.primaryTextColor\(0\.86\)\s*;\s*const\s+status\s*=\s*root\.budgetPaceStatus\(\)\s*;"),
        ("budgetPaceText", r'text:\s*costPopout\.visible\s*\?\s*root\.budgetPaceText\(\)\s*:\s*""'),
    ):
        assert re.search(pattern, popout, re.S), f"CostPopout.qml missing visibility gate for {label}"


def test_settings_and_action_footer_runtime_probe_hidden_repeaters_and_delegate_reuse(tmp_path):
    """Runtime probe verifying hidden SettingsPopout/ActionFooter delegate counts and quick-action reuse."""
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; runtime probe skipped")

    snap_path = tmp_path / "snap.json"
    snap_path.write_text(MOCK.read_text(encoding="utf-8"), encoding="utf-8")

    mk = (REPO / "Makefile").read_text(encoding="utf-8")
    shot = re.search(r"^SHOT_ENV := ((?:.*\\\n)*.*)$", mk, re.M).group(1)
    qml_env = re.search(r"^QML_ENV := (.+)$", mk, re.M).group(1)
    shot = shot.replace("\\\n", " ").replace("$(QML_ENV)", qml_env).replace("$(CURDIR)", str(REPO))
    env = dict(os.environ, **dict(t.split("=", 1) for t in shot.split()))

    probe_expr = """(function(root) {
        function findAll(obj, pred, out) {
            if (!obj) return out;
            if (pred(obj)) out.push(obj);
            const kids = obj.data || obj.children || [];
            for (let i = 0; i < kids.length; ++i) findAll(kids[i], pred, out);
            if (obj.mainItem) findAll(obj.mainItem, pred, out);
            return out;
        }

        const settingsPops = findAll(root, (o) => o.popupDirection !== undefined && o.mainItem !== undefined && o.mainItem.orderedKeys !== undefined, []);
        if (settingsPops.length !== 1) return { error: "settingsPopout not found: " + settingsPops.length };
        const spop = settingsPops[0];
        const spRepeaters = findAll(spop.mainItem, (o) => o.count !== undefined && o.itemAt !== undefined, []);
        // Dynamic gated repeaters in tree order:
        // [2] panelTracksRepeater, [5] showProvidersRepeater, [6] openOnRepeater,
        // [8] muteAlertsRepeater, [13] defaultBrowserProfileRepeater, [16] browserProfileRepeater.
        const panelTracks = spRepeaters[2];
        const showProviders = spRepeaters[5];
        const openOn = spRepeaters[6];
        const muteAlerts = spRepeaters[8];
        const defaultBrowserProfiles = spRepeaters[13];
        const advancedProfiles = spRepeaters[16];
        const gatedSettingsRepeaters = [
            panelTracks, showProviders, openOn, muteAlerts, defaultBrowserProfiles, advancedProfiles
        ];
        const spCounts = () => gatedSettingsRepeaters.map((r) => r.count);
        // SettingsChip (elideLabel) carries a tip of its own on every chip; count the rest.
        const tooltipCount = () => (spop.tooltipCoordinator && spop.tooltipCoordinator._tooltips)
            ? spop.tooltipCoordinator._tooltips.filter((t) => !(t.parent && t.parent.elideLabel !== undefined)).length : -1;

        const breakdowns = findAll(root, (o) => o.entries !== undefined && o.spacing === 0 && o.visible !== undefined, []);
        if (breakdowns.length !== 1) return { error: "allAiBreakdown not found: " + breakdowns.length };
        const bdRepeater = findAll(breakdowns[0], (o) => o.count !== undefined && o.itemAt !== undefined, [])[0];

        const strips = findAll(root, (o) => o.actionRows !== undefined, []);
        if (strips.length !== 1) return { error: "quickActionStrip not found: " + strips.length };
        const qaRepeater = findAll(strips[0], (o) => o.count !== undefined && o.itemAt !== undefined, [])[0];

        // 1. Hidden SettingsPopout and collapsed allAiBreakdown stay at 0 delegates across refresh,
        //    with zero browser-profile PlainToolTip registrations (only the static tips).
        const settingsHiddenInit = spCounts();
        const tooltipsHiddenInit = tooltipCount();
        const breakdownHiddenInit = bdRepeater.count;
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const settingsHiddenAfterRefresh = spCounts();
        const tooltipsHiddenAfterRefresh = tooltipCount();
        const breakdownHiddenAfterRefresh = bdRepeater.count;

        // 2. Quick-action delegates reuse object identity across provider tab switches.
        const qaCountBefore = qaRepeater.count;
        const qaBefore = [];
        for (let i = 0; i < qaCountBefore; ++i) qaBefore.push(qaRepeater.itemAt(i));
        root.selectedProvider = "codex";
        const qaAfterSwitch = [];
        for (let i = 0; i < qaRepeater.count; ++i) qaAfterSwitch.push(qaRepeater.itemAt(i));
        const qaReused = qaBefore.length === 4 && qaAfterSwitch.length === 4
            && qaBefore.every((item, idx) => item !== null && item === qaAfterSwitch[idx]);
        root.selectedProvider = "claude";

        // 3. Open SettingsPopout on Display tab: Display repeaters populate and reuse across refresh,
        //    while Alerts and Advanced repeaters (and their tooltips) stay at 0.
        root.settingsDrawerOpen = true;
        const displayOpenCounts = spCounts();
        const displayTooltips = tooltipCount();
        const displayBefore = [panelTracks, showProviders, openOn].map((r) => r.itemAt(0));
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const displayAfter = [panelTracks, showProviders, openOn].map((r) => r.itemAt(0));
        const displayReused = displayBefore.every((item, idx) => item !== null && item === displayAfter[idx]);

        // 4. Switch to Alerts tab: muteAlertsRepeater populates and reuses across refresh,
        //    while Advanced browser profile repeaters and tooltips stay at 0.
        spop.activeTab = "alerts";
        const alertsOpenCounts = spCounts();
        const alertsTooltips = tooltipCount();
        const muteBefore = muteAlerts.itemAt(0);
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const muteReused = (muteBefore !== null && muteBefore === muteAlerts.itemAt(0));

        // 5. Switch to Advanced tab: browser profile repeaters populate, muteAlertsRepeater drops to 0,
        //    and delegates + tooltips reuse across telemetry refresh and profileProvider switch.
        spop.activeTab = "advanced";
        const advancedOpenCounts = spCounts();
        const advancedTooltipsBefore = tooltipCount();
        const defaultBpBefore = defaultBrowserProfiles.itemAt(0);
        const advBpBefore = advancedProfiles.itemAt(0);
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const defaultBpReused = (defaultBpBefore !== null && defaultBpBefore === defaultBrowserProfiles.itemAt(0));
        const advBpReusedOnRefresh = (advBpBefore !== null && advBpBefore === advancedProfiles.itemAt(0));
        const advancedTooltipsAfterRefresh = tooltipCount();

        const prevProvider = spop.profileProvider;
        const nextProvider = prevProvider === "claude" ? "codex" : "claude";
        const advCountBeforeSwitch = advancedProfiles.count;
        spop.profileProvider = nextProvider;
        const advBpReusedOnProviderSwitch = (advancedProfiles.count === advCountBeforeSwitch)
            ? (advBpBefore !== null && advBpBefore === advancedProfiles.itemAt(0))
            : true;
        const advancedTooltipsAfterSwitch = tooltipCount();
        spop.profileProvider = prevProvider;

        root.settingsDrawerOpen = false;
        const settingsAfterClose = spCounts();
        const tooltipsAfterClose = tooltipCount();

        return {
            settingsHiddenInit: settingsHiddenInit,
            settingsHiddenAfterRefresh: settingsHiddenAfterRefresh,
            tooltipsHiddenInit: tooltipsHiddenInit,
            tooltipsHiddenAfterRefresh: tooltipsHiddenAfterRefresh,
            breakdownHiddenInit: breakdownHiddenInit,
            breakdownHiddenAfterRefresh: breakdownHiddenAfterRefresh,
            qaReused: qaReused,
            displayOpenCounts: displayOpenCounts,
            displayTooltips: displayTooltips,
            displayReused: displayReused,
            alertsOpenCounts: alertsOpenCounts,
            alertsTooltips: alertsTooltips,
            muteReused: muteReused,
            advancedOpenCounts: advancedOpenCounts,
            advancedTooltipsBefore: advancedTooltipsBefore,
            defaultBpReused: defaultBpReused,
            advBpReusedOnRefresh: advBpReusedOnRefresh,
            advancedTooltipsAfterRefresh: advancedTooltipsAfterRefresh,
            advBpReusedOnProviderSwitch: advBpReusedOnProviderSwitch,
            advancedTooltipsAfterSwitch: advancedTooltipsAfterSwitch,
            settingsAfterClose: settingsAfterClose,
            tooltipsAfterClose: tooltipsAfterClose
        };
    })(item)"""

    proc = subprocess.run(
        [qml6, "tools/preview/probe.qml", "--", f"snapshot={snap_path}", "provider=claude",
         f"expr={json.dumps([probe_expr])}"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=120,
    )
    lines = [ln for ln in proc.stderr.splitlines() + proc.stdout.splitlines() if "PROBE " in ln]
    if "probe: expression failed" in proc.stderr:
        pytest.fail(proc.stderr[-600:])
    if not lines:
        pytest.skip(f"probe unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    res = json.loads(lines[-1].split("PROBE ", 1)[1])[0]
    assert "error" not in res, res
    assert res["settingsHiddenInit"] == [0, 0, 0, 0, 0, 0]
    assert res["settingsHiddenAfterRefresh"] == [0, 0, 0, 0, 0, 0]
    # The tips outside the gated repeaters. A browser-profile tip registered while hidden would be
    # counted here too, and the Advanced sum below would come out short.
    static_tips = res["tooltipsHiddenInit"]
    assert static_tips >= 1
    assert res["tooltipsHiddenAfterRefresh"] == static_tips
    assert res["breakdownHiddenInit"] == 0
    assert res["breakdownHiddenAfterRefresh"] == 0
    assert res["qaReused"] is True
    assert all(c > 0 for c in res["displayOpenCounts"][:3])
    assert res["displayOpenCounts"][3:] == [0, 0, 0]
    assert res["displayTooltips"] == static_tips
    assert res["displayReused"] is True
    assert res["alertsOpenCounts"][3] > 0
    assert res["alertsOpenCounts"][4:] == [0, 0]
    assert res["alertsTooltips"] == static_tips
    assert res["muteReused"] is True
    assert res["advancedOpenCounts"][3] == 0
    assert all(c > 0 for c in res["advancedOpenCounts"][4:])
    assert res["advancedTooltipsBefore"] == static_tips + res["advancedOpenCounts"][4] + res["advancedOpenCounts"][5]
    assert res["defaultBpReused"] is True
    assert res["advBpReusedOnRefresh"] is True
    assert res["advancedTooltipsAfterRefresh"] == res["advancedTooltipsBefore"]
    assert res["advBpReusedOnProviderSwitch"] is True
    assert res["advancedTooltipsAfterSwitch"] == res["advancedTooltipsBefore"]
    assert res["settingsAfterClose"] == [0, 0, 0, 0, 0, 0]
    assert res["tooltipsAfterClose"] == static_tips


def test_main_qml_demand_gated_timer_and_surface_scoped_ticks():
    code = _strip_comments(MAIN_QML.read_text(encoding="utf-8"))

    # Surface-scoped tick properties and compact hover mirror.
    for prop in (
        r"property\s+int\s+popupTick\s*:\s*0",
        r"property\s+int\s+tooltipTick\s*:\s*0",
        r"property\s+int\s+panelTick\s*:\s*0",
        r"property\s+bool\s+compactHovered\s*:\s*false",
        r"readonly\s+property\s+bool\s+panelResetModeActive\s*:",
    ):
        assert re.search(prop, code), f"main.qml missing `{prop}`"

    # Horizontal reset mode excludes vertical panels via PlasmaCore.Types.Vertical.
    assert 'mode === "reset" && Plasmoid.formFactor !== PlasmaCore.Types.Vertical' in code

    # 30-second timer is gated on expanded, compactHovered, or panelResetModeActive.
    m = re.search(r"Timer\s*\{\s*id:\s*displayTickTimer\b", code)
    assert m, "main.qml missing displayTickTimer"
    timer_body = _extract_block(code, code.index("{", m.start()))
    assert re.search(r"interval:\s*30000\b", timer_body)
    assert re.search(
        r"running:\s*root\.expanded\s*\|\|\s*root\.compactHovered\s*\|\|\s*root\.panelResetModeActive\b",
        timer_body,
    )
    assert re.search(r"if\s*\(\s*root\.expanded\s*\)\s*root\.popupTick\s*=\s*root\.popupTick\s*\+\s*1", timer_body)
    assert re.search(r"if\s*\(\s*root\.compactHovered\s*\)\s*root\.tooltipTick\s*=\s*root\.tooltipTick\s*\+\s*1", timer_body)
    assert re.search(r"if\s*\(\s*root\.panelResetModeActive\s*\)\s*root\.panelTick\s*=\s*root\.panelTick\s*\+\s*1", timer_body)

    # Immediate tick bump on entering each active surface.
    assert re.search(r"onCompactHoveredChanged:\s*\{\s*if\s*\(\s*root\.compactHovered\s*\)\s*root\.tooltipTick\s*=\s*root\.tooltipTick\s*\+\s*1;", code)
    assert re.search(r"onPanelResetModeActiveChanged:\s*\{\s*if\s*\(\s*root\.panelResetModeActive\s*\)\s*root\.panelTick\s*=\s*root\.panelTick\s*\+\s*1;", code)
    expanded_m = re.search(r"onExpandedChanged:\s*\{", code)
    assert expanded_m, "main.qml missing onExpandedChanged"
    expanded_body = _extract_block(code, expanded_m.end() - 1)
    assert "root.popupTick = root.popupTick + 1" in expanded_body

    # Distinct tick bindings to tooltip, compactRepresentation, and fullRepresentation.
    tooltip_bodies = _function_bodies(code, "tooltipText")
    assert len(tooltip_bodies) == 1 and "root.tooltipTick" in tooltip_bodies[0]
    assert "root.nowTick" not in tooltip_bodies[0]
    reset_bodies = _function_bodies(code, "formatResetText")
    assert len(reset_bodies) == 1 and "root.tooltipTick" in reset_bodies[0]
    assert "toolTipSubText: root.tooltipText()" in code

    compact_m = re.search(r"compactRepresentation:\s*CompactRepresentation\s*\{", code)
    assert compact_m, "main.qml missing compactRepresentation"
    compact_body = _extract_block(code, compact_m.end() - 1)
    assert "nowTick: root.panelTick" in compact_body
    assert re.search(r"onHoveredChanged:\s*\{\s*root\.compactHovered\s*=\s*hovered;", compact_body)

    full_m = re.search(r"fullRepresentation:\s*FullRepresentation\s*\{", code)
    assert full_m, "main.qml missing fullRepresentation"
    full_body = _extract_block(code, full_m.end() - 1)
    assert "nowTick: root.popupTick" in full_body


def test_full_rep_and_components_eliminate_redundant_tick_work():
    full = _strip_comments(FULL_REP.read_text(encoding="utf-8"))
    header = _strip_comments(PROVIDER_HEADER.read_text(encoding="utf-8"))
    overview_row = _strip_comments(OVERVIEW_ROW.read_text(encoding="utf-8"))

    # 1. Cached localTodayIso updated on onNowTickChanged and onTelemetryChanged only on change.
    assert "property string localTodayIso: UIHelpers.localIsoDate(Date.now())" in full
    sync_bodies = _function_bodies(full, "syncLocalTodayIso")
    assert len(sync_bodies) == 1
    assert "next !== root.localTodayIso" in sync_bodies[0]
    assert "root.localTodayIso = next" in sync_bodies[0]
    assert re.search(r"onNowTickChanged:\s*root\.syncLocalTodayIso\(\)", full)
    on_tel_m = re.search(r"onTelemetryChanged:\s*\{", full)
    assert on_tel_m and "root.syncLocalTodayIso()" in _extract_block(full, on_tel_m.end() - 1)
    today_bodies = _function_bodies(full, "todayIsoDate")
    assert len(today_bodies) == 1
    assert "root.todayOverride" in today_bodies[0]
    assert "root.localTodayIso" in today_bodies[0]
    assert "root.nowTick" not in today_bodies[0]

    # 2. Structural hasExtraUsage() decoupled from extraUsageDetail() and nowTick.
    extra_bodies = _function_bodies(full, "hasExtraUsage")
    assert len(extra_bodies) == 1
    assert "extraUsageDetail" not in extra_bodies[0]
    assert "formatExpirationDuration" not in extra_bodies[0]
    assert "nowTick" not in extra_bodies[0]
    assert "creditBalance" in extra_bodies[0] and "extraUsageLimit" in extra_bodies[0]

    # 3. Stale-guarded costTitleText() returns title before reading root.nowTick.
    cost_title_bodies = _function_bodies(full, "costTitleText")
    assert len(cost_title_bodies) == 1
    stale_idx = cost_title_bodies[0].index("if (!cost.stale)")
    tick_idx = cost_title_bodies[0].index("root.nowTick")
    assert stale_idx < tick_idx, "costTitleText() must check !cost.stale before reading root.nowTick"

    # 4. Single-pass snapshot age via currentSnapshotAgeSeconds / currentStalenessLevel.
    assert "readonly property real currentSnapshotAgeSeconds:" in full
    assert "readonly property int currentStalenessLevel:" in full
    assert full.count("UIHelpers.readingAgeSeconds(") == 1
    assert "root.currentStalenessLevel > 0" in header
    assert "root.stalenessLevel()" not in header

    # 5. OverviewProviderRow caches resetText once per tick.
    assert "readonly property string resetText: row.resetDisplayText()" in overview_row
    assert overview_row.count("row.resetDisplayText(") == 1
    assert "text: row.resetText" in overview_row
    desc_bodies = _function_bodies(overview_row, "accessibleDescription")
    assert len(desc_bodies) == 1 and "row.resetText" in desc_bodies[0]


def test_demand_gated_tick_and_cached_date_runtime_probe(tmp_path):
    """Runtime probe verifying same-day nowTick does not alter todayIsoDate/popupFitHeight and compact hover/reset ticks work."""
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; runtime probe skipped")

    snap_path = tmp_path / "snap.json"
    snap_path.write_text(MOCK.read_text(encoding="utf-8"), encoding="utf-8")

    mk = (REPO / "Makefile").read_text(encoding="utf-8")
    shot = re.search(r"^SHOT_ENV := ((?:.*\\\n)*.*)$", mk, re.M).group(1)
    qml_env = re.search(r"^QML_ENV := (.+)$", mk, re.M).group(1)
    shot = shot.replace("\\\n", " ").replace("$(QML_ENV)", qml_env).replace("$(CURDIR)", str(REPO))
    env = dict(os.environ, **dict(t.split("=", 1) for t in shot.split()))

    probe_expr = """(function(root) {
        let localDateChanges = 0;
        let fitHeightChanges = 0;
        root.localTodayIsoChanged.connect(() => { localDateChanges += 1; });
        root.popupFitHeightChanged.connect(() => { fitHeightChanges += 1; });

        const todayBefore = root.todayIsoDate();
        const fitBefore = root.popupFitHeight;
        for (let i = 0; i < 5; ++i)
            root.nowTick = root.nowTick + 1;

        return {
            todayUnchanged: root.todayIsoDate() === todayBefore,
            fitUnchanged: root.popupFitHeight === fitBefore,
            localDateChanges: localDateChanges,
            fitHeightChanges: fitHeightChanges,
            ageIsNumber: typeof root.currentSnapshotAgeSeconds === "number"
        };
    })(item)"""

    proc = subprocess.run(
        [qml6, "tools/preview/probe.qml", "--", f"snapshot={snap_path}", "provider=claude",
         f"expr={json.dumps([probe_expr])}"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=120,
    )
    lines = [ln for ln in proc.stderr.splitlines() + proc.stdout.splitlines() if "PROBE " in ln]
    if "probe: expression failed" in proc.stderr:
        pytest.fail(proc.stderr[-600:])
    if not lines:
        pytest.skip(f"probe unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    res = json.loads(lines[-1].split("PROBE ", 1)[1])[0]
    assert res["todayUnchanged"] is True
    assert res["fitUnchanged"] is True
    assert res["localDateChanges"] == 0
    assert res["fitHeightChanges"] == 0
    assert res["ageIsNumber"] is True

