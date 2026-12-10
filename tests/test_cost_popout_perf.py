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
        m = re.search(r"Repeater\s*\{(?:\s*id:\s*\w+\s*)?\s*model:\s*" + re.escape(model_expr) + r"\b", code)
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

    # Split updateTipPosition() and updateTipContent() across all three chart MouseAreas.
    pos_bodies = _function_bodies(code, "updateTipPosition")
    content_bodies = _function_bodies(code, "updateTipContent")
    assert len(pos_bodies) == 3
    assert len(content_bodies) == 3
    assert not _function_bodies(code, "updateTip")

    for body in pos_bodies:
        assert "chartArea.tipX" in body and "chartArea.tipY" in body
        for forbidden in ("weekDayTooltipText", "hourTooltipText", "monthCellTooltipText", "withModelLines", "pendingTip"):
            assert forbidden not in body, f"updateTipPosition() must not touch `{forbidden}`"

    # Every onPositionChanged calls only updateTipPosition().
    pos_handlers = re.findall(r"onPositionChanged\s*:\s*([^\n]+)", code)
    assert len(pos_handlers) == 3
    assert all(h.strip() in ("updateTipPosition()", "updateTipPosition(false)") for h in pos_handlers)

    # Tooltip jump state machine preserved.
    assert code.count("if (chartArea.hoverKey !== tipKey()) return;") == 3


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
            const kids = obj.children || obj.data || [];
            for (let i = 0; i < kids.length; ++i) findAll(kids[i], pred, out);
            if (obj.mainItem) findAll(obj.mainItem, pred, out);
            return out;
        }
        const popouts = findAll(root, (o) => o.popupDirection !== undefined && o.mainItem !== undefined && o.mainItem.typeRows !== undefined, []);
        if (popouts.length !== 1) return { error: "costPopout not found: " + popouts.length };
        const pop = popouts[0];
        const repeaters = findAll(pop.mainItem, (o) => o.count !== undefined && o.itemAt !== undefined, []);
        const dataRepeaters = repeaters.slice(1); // skip the 3-tab Day/Week/Month switcher
        const counts = () => dataRepeaters.map((r) => r.count);

        // 1. Hidden popout stays at 0 delegates across initial load, refresh, and tab switch.
        const hiddenInitial = counts();
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const hiddenAfterRefresh = counts();
        root.selectedProvider = "codex";
        const hiddenAfterSwitch = counts();
        root.selectedProvider = "claude";

        // 2. Open popout: count maxCostTokens calls per mode and verify delegate reuse on refresh.
        let maxCalls = 0;
        const origMax = root.maxCostTokens;
        root.maxCostTokens = function(h, m) { maxCalls += 1; return origMax(h, m); };

        root.costGraphMode = "week";
        root.costDrawerOpen = true;
        const weekMaxCalls = maxCalls;
        const weekRepeater = dataRepeaters[0];
        const firstBarBefore = weekRepeater.itemAt(0);
        root.telemetry = JSON.parse(JSON.stringify(root.telemetry));
        const firstBarAfter = weekRepeater.itemAt(0);
        const delegateReused = (firstBarBefore !== null && firstBarBefore === firstBarAfter);

        // 3. Pointer move (updateTipPosition) does not re-invoke tooltip formatters.
        let fmtCalls = 0;
        const wrap = (fn) => function() { fmtCalls += 1; return fn.apply(this, arguments); };
        root.weekDayTooltipText = wrap(root.weekDayTooltipText);
        root.hourTooltipText = wrap(root.hourTooltipText);
        root.monthCellTooltipText = wrap(root.monthCellTooltipText);
        root.withModelLines = wrap(root.withModelLines);
        const mouseAreas = findAll(firstBarAfter, (o) => typeof o.updateTipPosition === "function", []);
        if (mouseAreas.length !== 1) return { error: "mouseArea not found" };
        mouseAreas[0].updateTipPosition();
        const moveFmtCalls = fmtCalls;

        return {
            hiddenInitial: hiddenInitial,
            hiddenAfterRefresh: hiddenAfterRefresh,
            hiddenAfterSwitch: hiddenAfterSwitch,
            weekMaxCalls: weekMaxCalls,
            delegateReused: delegateReused,
            moveFmtCalls: moveFmtCalls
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
    assert res["hiddenInitial"] == [0, 0, 0, 0, 0]
    assert res["hiddenAfterRefresh"] == [0, 0, 0, 0, 0]
    assert res["hiddenAfterSwitch"] == [0, 0, 0, 0, 0]
    assert res["weekMaxCalls"] == 1
    assert res["delegateReused"] is True
    assert res["moveFmtCalls"] == 0
