"""Unit tests for shared popout helpers (lib/popout_helpers.js) and PopoutCloseButton.qml."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"
POPOUT_HELPERS_JS = UI / "lib" / "popout_helpers.js"


def _run_node(script: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "-e", f"const H = require({json.dumps(str(POPOUT_HELPERS_JS))});\n{script}"],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout)


def test_is_descendant_of_walks_parent_chain_and_guards_nulls():
    res = _run_node("""
        const root = { parent: null };
        const mid = { parent: root };
        const leaf = { parent: mid };
        const other = { parent: null };
        console.log(JSON.stringify({
            nullItem: H.isDescendantOf(null, root),
            nullContainer: H.isDescendantOf(leaf, null),
            selfMatch: H.isDescendantOf(root, root),
            directChild: H.isDescendantOf(mid, root),
            deepDescendant: H.isDescendantOf(leaf, root),
            unrelated: H.isDescendantOf(other, root),
            reverseOrder: H.isDescendantOf(root, leaf),
        }));
    """)
    assert res == {
        "nullItem": False,
        "nullContainer": False,
        "selfMatch": True,
        "directChild": True,
        "deepDescendant": True,
        "unrelated": False,
        "reverseOrder": False,
    }


def test_reveal_item_in_flickable_guards_invalid_or_non_interactive_views():
    res = _run_node("""
        const makeItem = (y, h) => ({
            height: h,
            mapToItem: () => ({ x: 0, y: y }),
        });
        const cases = {};

        // null view / null item
        cases.nullView = H.revealItemInFlickable(null, makeItem(500, 20), 0, 8);
        const v0 = { height: 200, contentHeight: 600, contentY: 100, interactive: true, contentItem: {} };
        cases.nullItem = H.revealItemInFlickable(v0, null, 0, 8);
        cases.v0Y = v0.contentY;

        // zero height
        const vZero = { height: 0, contentHeight: 600, contentY: 50, interactive: true, contentItem: {} };
        cases.zeroHeight = H.revealItemInFlickable(vZero, makeItem(400, 20), 0, 8);
        cases.vZeroY = vZero.contentY;

        // non-interactive
        const vNonInt = { height: 200, contentHeight: 600, contentY: 50, interactive: false, contentItem: {} };
        cases.nonInteractive = H.revealItemInFlickable(vNonInt, makeItem(400, 20), 0, 8);
        cases.vNonIntY = vNonInt.contentY;

        // maxY <= 0 (content fits viewport)
        const vFits = { height: 300, contentHeight: 250, contentY: 0, interactive: true, contentItem: {} };
        cases.fitsViewport = H.revealItemInFlickable(vFits, makeItem(200, 20), 8, 8);
        cases.vFitsY = vFits.contentY;

        console.log(JSON.stringify(cases));
    """)
    assert res == {
        "nullView": False,
        "nullItem": False,
        "v0Y": 100,
        "zeroHeight": False,
        "vZeroY": 50,
        "nonInteractive": False,
        "vNonIntY": 50,
        "fitsViewport": False,
        "vFitsY": 0,
    }


def test_reveal_item_in_flickable_scrolls_above_and_below_with_edge_margins_and_clamping():
    res = _run_node("""
        const makeItem = (y, h) => ({
            height: h,
            mapToItem: () => ({ x: 0, y: y }),
        });

        // Popout mode: edgeMargin=0, padding=8
        const popView = { height: 200, contentHeight: 600, contentY: 100, interactive: true, contentItem: {} };
        const insidePop = H.revealItemInFlickable(popView, makeItem(102, 20), 0, 8);
        const insidePopY = popView.contentY;
        const abovePop = H.revealItemInFlickable(popView, makeItem(50, 20), 0, 8);
        const abovePopY = popView.contentY;
        const belowPop = H.revealItemInFlickable(popView, makeItem(350, 30), 0, 8);
        const belowPopY = popView.contentY;
        const clampMaxPop = H.revealItemInFlickable(popView, makeItem(585, 30), 0, 8);
        const clampMaxPopY = popView.contentY;
        const clampMinPop = H.revealItemInFlickable(popView, makeItem(2, 20), 0, 8);
        const clampMinPopY = popView.contentY;

        // FullRepresentation metricsScroller mode: edgeMargin=8, padding=8
        const fullView = { height: 200, contentHeight: 600, contentY: 100, interactive: true, contentItem: {} };
        // top=104 is inside [100, 300] but within top edgeMargin (100+8=108), so it scrolls!
        const nearTopFull = H.revealItemInFlickable(fullView, makeItem(104, 20), 8, 8);
        const nearTopFullY = fullView.contentY;
        // Reset and test near bottom edgeMargin (100+200-8=292): item bottom 295 > 292
        fullView.contentY = 100;
        const nearBottomFull = H.revealItemInFlickable(fullView, makeItem(275, 20), 8, 8);
        const nearBottomFullY = fullView.contentY;

        console.log(JSON.stringify({
            insidePop, insidePopY,
            abovePop, abovePopY,
            belowPop, belowPopY,
            clampMaxPop, clampMaxPopY,
            clampMinPop, clampMinPopY,
            nearTopFull, nearTopFullY,
            nearBottomFull, nearBottomFullY,
        }));
    """)
    assert res == {
        "insidePop": False,
        "insidePopY": 100,
        "abovePop": True,
        "abovePopY": 42,
        "belowPop": True,
        "belowPopY": 188,
        "clampMaxPop": True,
        "clampMaxPopY": 400,
        "clampMinPop": True,
        "clampMinPopY": 0,
        "nearTopFull": True,
        "nearTopFullY": 96,
        "nearBottomFull": True,
        "nearBottomFullY": 103,
    }


def test_capped_popout_height_uses_available_screen_or_1000_fallback_minus_48():
    res = _run_node("""
        console.log(JSON.stringify({
            fits: H.cappedPopoutHeight(500, 1080),
            capped: H.cappedPopoutHeight(900, 720),
            zeroAvail: H.cappedPopoutHeight(1200, 0),
            negAvail: H.cappedPopoutHeight(1200, -100),
            nullAvail: H.cappedPopoutHeight(800, null),
            exactCap: H.cappedPopoutHeight(952, 0),
        }));
    """)
    assert res == {
        "fits": 500,
        "capped": 672,
        "zeroAvail": 952,
        "negAvail": 952,
        "nullAvail": 800,
        "exactCap": 952,
    }


def test_handoff_popout_open_transfers_keyboard_flag_and_clears_root_state():
    res = _run_node("""
        const popout = { keyNavigating: false };
        const root = { costOpenedByKeyboard: true, settingsOpenedByKeyboard: false };
        const r1 = H.handoffPopoutOpen(popout, root, "costOpenedByKeyboard");
        const snap1 = { keyNavigating: popout.keyNavigating, flag: root.costOpenedByKeyboard, ret: r1 };
        const r2 = H.handoffPopoutOpen(popout, root, "settingsOpenedByKeyboard");
        const snap2 = { keyNavigating: popout.keyNavigating, flag: root.settingsOpenedByKeyboard, ret: r2 };
        const rNull = H.handoffPopoutOpen(null, root, "costOpenedByKeyboard");
        console.log(JSON.stringify({ snap1, snap2, rNull }));
    """)
    assert res == {
        "snap1": {"keyNavigating": True, "flag": False, "ret": True},
        "snap2": {"keyNavigating": False, "flag": False, "ret": False},
        "rNull": False,
    }


def test_restore_popout_opener_delegates_to_restore_focus_or_fallback_and_clears_opener():
    res = _run_node("""
        const calls = [];
        const openerA = { id: "costSection", forceActiveFocus: (r) => calls.push(["direct", r]) };
        const rootWithFallback = {
            costOpener: openerA,
            restoreFocusOrFallback: (item) => { calls.push(["fallback", item && item.id]); return true; },
        };
        const r1 = H.restorePopoutOpener(rootWithFallback, "costOpener", 7);

        const openerB = { id: "settingsBtn", forceActiveFocus: (r) => calls.push(["directB", r]) };
        const rootDirect = { settingsOpener: openerB };
        const r2 = H.restorePopoutOpener(rootDirect, "settingsOpener", 7);

        const rootEmpty = { settingsOpener: null };
        const r3 = H.restorePopoutOpener(rootEmpty, "settingsOpener", 7);

        console.log(JSON.stringify({
            r1,
            cleared1: rootWithFallback.costOpener === null,
            r2,
            cleared2: rootDirect.settingsOpener === null,
            r3,
            calls,
        }));
    """)
    assert res == {
        "r1": True,
        "cleared1": True,
        "r2": True,
        "cleared2": True,
        "r3": False,
        "calls": [["fallback", "costSection"], ["directB", 7]],
    }


def test_popout_close_button_component_and_wiring_contracts():
    comp = (UI / "components" / "PopoutCloseButton.qml").read_text(encoding="utf-8")
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # PopoutCloseButton.qml contract
    assert "Layout.preferredWidth: closeButton.root.scaledPx(24)" in comp
    assert "Layout.preferredHeight: closeButton.root.scaledPx(24)" in comp
    assert "ringRadius: 5" in comp
    assert "Accessible.role: Accessible.Button" in comp
    assert "required property string accessibleName" in comp
    assert 'property string accessibleDescription: ""' in comp
    assert "signal activated()" in comp
    assert "readonly property alias focusTarget: closeArea" in comp
    assert "textFormat: Text.PlainText" in comp
    assert 'text: "×"' in comp

    # SettingsPopout focusFirstControl preserves focus chain via focusTarget alias
    assert "closeSettingsButton.focusTarget.nextItemInFocusChain(true)" in settings
    assert "first !== closeSettingsButton.focusTarget" in settings

    # CostPopout Escape handler calls dismissActiveTooltips() exactly once ahead of close
    esc = re.search(r"Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{(.*?)\n        \}", cost, re.S)
    assert esc, "CostPopout must handle Keys.onEscapePressed"
    esc_body = esc.group(1)
    assert esc_body.count("dismissActiveTooltips()") == 1
    assert esc_body.index("dismissActiveTooltips()") < esc_body.index("root.costDrawerOpen = false")

    # Both popouts use PopoutHelpers for height capping and scroll reveal
    assert "PopoutHelpers.cappedPopoutHeight(root.drawerHeight, Screen.desktopAvailableHeight)" in cost
    assert "PopoutHelpers.cappedPopoutHeight(settingsColumn.implicitHeight + 28, Screen.desktopAvailableHeight)" in settings
    assert "PopoutHelpers.revealItemInFlickable(costScroller, item, 0, 8)" in cost
    assert "PopoutHelpers.revealItemInFlickable(settingsScroller, item, 0, 8)" in settings
    assert "PopoutHelpers.revealItemInFlickable(metricsScroller, item, 8, 8)" in full
    assert "PopoutHelpers.isDescendantOf(item, costColumn)" in cost
    assert "PopoutHelpers.isDescendantOf(item, settingsColumn)" in settings
    assert "PopoutHelpers.isDescendantOf(item, metricsContent)" in full

    # FullRepresentation deduplicates opener capture between toggleCostPopout and toggleSettingsPopout
    assert "function captureOpener(" in full
    assert full.count("root.captureOpener(root, fromKeyboard)") == 2
