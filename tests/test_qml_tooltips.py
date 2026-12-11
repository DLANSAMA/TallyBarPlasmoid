"""Guards for WCAG 2.2 SC 1.4.13 / SC 2.1.1 tooltip focus, hover persistence, and Escape dismissal."""

import re
from pathlib import Path

REPO = Path(__file__).parent.parent
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"


def test_plain_tooltip_supports_focus_hover_persistence_and_dismiss():
    src = (UI / "components" / "PlainToolTip.qml").read_text(encoding="utf-8")
    assert "property bool triggerHovered" in src
    assert "property bool triggerFocused" in src
    assert "property bool dismissed" in src
    assert "function dismiss()" in src
    assert "HoverHandler {" in src
    assert "textFormat: Text.PlainText" in src
    assert "text: tip.text" in src


def test_provider_tab_bar_binds_tooltip_to_hover_focus_and_escape():
    src = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert "triggerHovered: tabMouse.containsMouse" in src
    assert "triggerFocused: tabMouse.keyboardFocused" in src
    assert "Qt.Key_Escape" in src
    assert "tabTip.dismiss()" in src
    assert "providerTab.statusTipText" in src
    assert "Accessible.description:" in src


def test_action_footer_binds_tooltip_to_hover_focus_and_escape():
    src = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert "triggerHovered: quickActionMouse.containsMouse" in src
    assert "triggerFocused: quickActionMouse.keyboardFocused" in src
    assert "Qt.Key_Escape" in src
    assert "quickActionTip.dismiss()" in src


def test_cost_section_supports_keyboard_window_cycling_and_escape():
    src = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    assert 'property string keyboardWindow: "30d"' in src
    assert "readonly property string activeWindow:" in src
    assert "Qt.Key_Up" in src
    assert "Qt.Key_Down" in src
    assert "Qt.Key_Escape" in src
    assert "costTip.dismiss()" in src
    assert "triggerHovered: costMouse.containsMouse" in src
    assert "triggerFocused: costMouse.keyboardFocused" in src
    assert "Layout.preferredHeight: visible ? root.costSectionHeight() : 0" in src
    assert "costSection.tipText" in src


def test_cost_popout_chart_tip_hover_escape_and_keyboard_buckets():
    src = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    # Escape dismisses open chartTip and expandedKey before closing CostPopout.
    esc = re.search(r"Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{(.*?)\n        \}", src, re.S)
    assert esc, "CostPopout must handle Keys.onEscapePressed"
    esc_body = esc.group(1)
    assert esc_body.index("chartArea.tipShown") < esc_body.index("root.costDrawerOpen = false")
    assert 'chartArea.expandedKey = ""' in esc_body
    assert "chartArea.tipShown = false" in esc_body

    # chartTip has a hover tracker that cancels chartTipHideTimer.
    assert "id: chartTipHover" in src
    assert "chartTipHideTimer.stop()" in src

    # All three bucket areas route through ChartBucketMouse (inheriting ActivateArea),
    # preserving the guarded exit check, center-mapped keyboard tips, and roving Tab focus.
    assert "component ChartBucketMouse: ActivateArea" in src
    assert re.search(r"if\s*\(\s*chartArea\.hoverKey\s*!==\s*key\s*\)\s*return\s*;", src)
    for mouse_id in ("weekBarMouse", "hourBarMouse", "monthCellMouse"):
        assert re.search(rf"ChartBucketMouse\s*\{{\s*id:\s*{mouse_id}\b", src)
    assert "bucketMouse.width / 2" in src and "bucketMouse.height / 2" in src
    assert src.count("activeFocusOnTab:") >= 3


def test_settings_browser_profile_chips_bind_tooltip_to_hover_focus_and_escape():
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "id: bpChipTip" in src
    assert "enabledCondition: !modelData.auto" in src
    assert "triggerHovered: bpChipMouse.containsMouse" in src
    assert "triggerFocused: bpChipMouse.activeFocus" in src
    assert "bpChipTip.dismiss()" in src
    assert "gridColumns: 2" in src

