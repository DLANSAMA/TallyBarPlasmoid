"""Guards for WCAG 2.2 SC 1.4.13 / SC 2.1.1 tooltip focus, hover persistence, and Escape dismissal."""

import re
from pathlib import Path

REPO = Path(__file__).parent.parent
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"


def _plain_tooltip_blocks(src: str):
    """Yield the brace-delimited body of every ``PlainToolTip { ... }`` in ``src``."""
    for m in re.finditer(r"\bPlainToolTip\s*\{", src):
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        yield src[m.end():i - 1]


def _top_level_body(body: str) -> str:
    """Strip nested brace blocks so regexes inspect only direct properties."""
    out = []
    depth = 0
    for ch in body:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def test_plain_tooltip_supports_focus_hover_persistence_and_dismiss():
    src = (UI / "components" / "PlainToolTip.qml").read_text(encoding="utf-8")
    assert "property var coordinator: null" in src
    assert "registerTooltip" in src
    assert "unregisterTooltip" in src
    assert "Component.onCompleted:" in src
    assert "Component.onDestruction:" in src
    assert "property bool triggerHovered" in src
    assert "property bool triggerFocused" in src
    assert "property bool enabledCondition" in src
    assert "property bool dismissed" in src
    assert "function dismiss()" in src
    assert "HoverHandler {" in src
    assert "textFormat: Text.PlainText" in src
    assert "text: tip.text" in src


def test_no_plain_tooltip_overrides_visible_directly():
    visible_offenders = []
    missing_bindings = []
    count = 0
    for path in sorted(UI.rglob("*.qml")):
        src = path.read_text(encoding="utf-8")
        for idx, body in enumerate(_plain_tooltip_blocks(src), 1):
            count += 1
            top = _top_level_body(body)
            rel = path.relative_to(REPO)
            if re.search(r"^\s*visible\s*:", top, re.M):
                visible_offenders.append(f"{rel} (PlainToolTip #{idx})")
            for prop in ("triggerHovered", "triggerFocused", "coordinator"):
                if not re.search(rf"^\s*{prop}\s*:", top, re.M):
                    missing_bindings.append(f"{rel} (PlainToolTip #{idx}) missing `{prop}:`")
    assert count >= 8, f"Expected at least 8 PlainToolTip instances, found {count}"
    assert not visible_offenders, "Direct visible: override on PlainToolTip:\n" + "\n".join(visible_offenders)
    assert not missing_bindings, "PlainToolTip missing required bindings:\n" + "\n".join(missing_bindings)


def test_tooltip_coordinator_component_and_no_inline_registries():
    coord = (UI / "components" / "TooltipCoordinator.qml").read_text(encoding="utf-8")
    assert "QtObject {" in coord
    assert "property var _tooltips: []" in coord
    assert "function registerTooltip(tip)" in coord
    assert "function unregisterTooltip(tip)" in coord
    assert "function dismissActiveTooltips()" in coord

    for name in ("FullRepresentation.qml", "CostPopout.qml", "SettingsPopout.qml"):
        src = (UI / name).read_text(encoding="utf-8")
        assert "TooltipCoordinator {" in src, f"{name} must instantiate TooltipCoordinator"
        assert "readonly property alias tooltipCoordinator:" in src, f"{name} must expose tooltipCoordinator alias"
        assert "_tooltips" not in src, f"{name} must not define an inline _tooltips registry"
        assert "function registerTooltip(" not in src, f"{name} must not define inline registerTooltip"
        assert "function unregisterTooltip(" not in src, f"{name} must not define inline unregisterTooltip"
        assert "function dismissActiveTooltips(" not in src, f"{name} must not define inline dismissActiveTooltips"


def test_provider_header_binds_tooltip_coordinator_without_local_escape():
    src = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    assert "coordinator: root.tooltipCoordinator" in src
    assert "triggerHovered: refreshProviderMouse.containsMouse" in src
    assert "triggerFocused: refreshProviderMouse.activeFocus" in src
    assert "Qt.Key_Escape" not in src


def test_provider_tab_bar_binds_tooltip_to_hover_focus_and_escape():
    src = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert "triggerHovered: tabMouse.containsMouse" in src
    assert "triggerFocused: tabMouse.keyboardFocused" in src
    assert src.count("coordinator: root.tooltipCoordinator") == 4
    assert "Qt.Key_Escape" not in src
    assert "providerTab.statusTipText" in src
    assert "Accessible.description:" in src


def test_action_footer_binds_tooltip_to_hover_focus_and_escape():
    src = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert "triggerHovered: quickActionMouse.containsMouse" in src
    assert "triggerFocused: quickActionMouse.keyboardFocused" in src
    assert src.count("coordinator: root.tooltipCoordinator") == 2
    assert "Qt.Key_Escape" not in src


def test_cost_section_supports_keyboard_window_cycling_and_escape():
    src = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    assert 'property string keyboardWindow: "30d"' in src
    assert "readonly property string activeWindow:" in src
    assert "Qt.Key_Up" in src
    assert "Qt.Key_Down" in src
    assert "Qt.Key_Escape" not in src
    assert "coordinator: root.tooltipCoordinator" in src
    assert "triggerHovered: costMouse.containsMouse" in src
    assert "triggerFocused: costMouse.keyboardFocused" in src
    assert "Layout.preferredHeight: visible ? root.costSectionHeight() : 0" in src
    assert "costSection.tipText" in src


def test_full_representation_centralizes_tooltip_dismissal_and_degraded_banner_a11y():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "focus: true" in src
    assert "TooltipCoordinator {" in src
    assert "readonly property alias tooltipCoordinator:" in src
    esc = re.search(r"Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{(.*?)\n    \}", src, re.S)
    assert esc, "FullRepresentation must handle top-level Keys.onEscapePressed"
    assert "root.tooltipCoordinator.dismissActiveTooltips()" in esc.group(1)
    assert "event.accepted = true" in esc.group(1)

    assert "readonly property int degradedBannerHeight: (root.degradedBannerExpanded ? root.degradedBannerExpandedHeight : root.degradedBannerStripHeight) + 8" in src
    assert "id: degradedBannerToggle" in src
    assert "Accessible.role: Accessible.Button" in src
    assert "Accessible.name: root.degradedText()" in src
    assert "enabledCondition: degradedBanner.visible && !root.degradedBannerExpanded && root.degradedText().length > 0" in src
    assert "triggerHovered: degradedBannerHover.hovered" in src
    assert "triggerFocused: degradedBannerToggle.keyboardFocused" in src
    assert "coordinator: root.tooltipCoordinator" in src


def test_settings_popout_centralizes_tooltip_dismissal():
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "TooltipCoordinator {" in src
    assert "readonly property alias tooltipCoordinator:" in src
    assert "coordinator: settingsPopout.tooltipCoordinator" in src
    assert "triggerHovered: configErrorHover.hovered" in src

    card_esc = re.search(
        r"id:\s*settingsCard\b.*?Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{(.*?)\n        \}",
        src,
        re.S,
    )
    assert card_esc, "settingsCard must handle Keys.onEscapePressed"
    card_body = card_esc.group(1)
    assert card_body.index("settingsPopout.tooltipCoordinator.dismissActiveTooltips()") < card_body.index("root.settingsDrawerOpen = false")

    budget_esc_bodies = []
    for m in re.finditer(r"Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{", src):
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        body = src[m.end():i - 1]
        if "settingsPopout.cancelBudgetEdit()" in body:
            budget_esc_bodies.append(body)
    assert len(budget_esc_bodies) >= 2, "budgetEditorRow and budgetField must both handle Escape"
    for body in budget_esc_bodies:
        assert body.index("settingsPopout.tooltipCoordinator.dismissActiveTooltips()") < body.index("settingsPopout.cancelBudgetEdit()")


def test_cost_popout_chart_tip_hover_escape_and_keyboard_buckets():
    src = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    assert "TooltipCoordinator {" in src
    assert "readonly property alias tooltipCoordinator:" in src
    assert src.count("coordinator: costPopout.tooltipCoordinator") == 6
    # Escape dismisses open chartTip and expandedKey before closing CostPopout.
    esc = re.search(r"Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{(.*?)\n        \}", src, re.S)
    assert esc, "CostPopout must handle Keys.onEscapePressed"
    esc_body = esc.group(1)
    assert esc_body.index("costPopout.tooltipCoordinator.dismissActiveTooltips()") < esc_body.index("root.costDrawerOpen = false")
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


def test_cost_popout_stepper_tooltip_teardown_and_plain_tooltips():
    src = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # Stepper hover and keyboard-focus tracking helpers on hourStepperRow.
    assert "readonly property bool anyHovered:" in src
    assert "readonly property bool anyKeyFocused: costPopout.keyNavigating" in src
    assert "readonly property bool anyTipActive:" in src
    assert "function scheduleTipHideIfIdle()" in src
    assert "function dismissTips()" in src

    # chartTipHideTimer and chartTipHover guard teardown with both stepper helpers.
    hide_timer = re.search(r"Timer\s*\{\s*id:\s*chartTipHideTimer\b(.*?)\n                    \}", src, re.S)
    assert hide_timer, "chartTipHideTimer block not found"
    assert "!hourStepperRow.anyHovered" in hide_timer.group(1)
    assert "!hourStepperRow.anyKeyFocused" in hide_timer.group(1)

    tip_hover = re.search(r"HoverHandler\s*\{\s*id:\s*chartTipHover\b(.*?)\n                        \}", src, re.S)
    assert tip_hover, "chartTipHover block not found"
    assert "!hourStepperRow.anyHovered" in tip_hover.group(1)
    assert "!hourStepperRow.anyKeyFocused" in tip_hover.group(1)

    # Escape dismisses active stepper button tooltips before closing CostPopout.
    esc = re.search(r"Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{(.*?)\n        \}", src, re.S)
    assert esc, "CostPopout must handle Keys.onEscapePressed"
    esc_body = esc.group(1)
    assert "hourStepperRow.anyTipActive" in esc_body
    assert "hourStepperRow.dismissTips()" in esc_body
    assert esc_body.index("hourStepperRow.dismissTips()") < esc_body.index("root.costDrawerOpen = false")

    # CostControlButton forwards hover/focus state and entered/exited signals for stepper teardown.
    assert "readonly property alias hovered: controlArea.containsMouse" in src
    assert "readonly property alias controlFocused: controlArea.activeFocus" in src
    assert "onEntered: controlBtn.entered()" in src
    assert "onExited: controlBtn.exited()" in src

    # Each stepper button has a PlainToolTip and restarts chartTipHideTimer on exit / focus loss.
    for btn_id, tip_id in (
        ("prevHourButton", "prevHourTip"),
        ("inspectHourButton", "inspectHourTip"),
        ("nextHourButton", "nextHourTip"),
        ("copyHourButton", "copyHourTip"),
    ):
        btn_match = re.search(rf"CostControlButton\s*\{{\s*id:\s*{btn_id}\b", src)
        assert btn_match, f"{btn_id} not found"
        brace = src.index("{", btn_match.start())
        depth, i = 1, brace + 1
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        btn_block = src[brace:i]

        assert f"id: {tip_id}" in btn_block
        assert "PlainToolTip {" in btn_block
        assert f"parent: {btn_id}" in btn_block
        assert f"triggerHovered: {btn_id}.hovered" in btn_block
        assert f"triggerFocused: costPopout.keyNavigating && {btn_id}.controlFocused" in btn_block
        assert "enabledCondition: hourStepperRow.hasHours" in btn_block
        assert re.search(r"text:\s*i18n\(", btn_block)

        assert "onEntered: chartTipHideTimer.stop()" in btn_block
        assert "onExited: hourStepperRow.scheduleTipHideIfIdle()" in btn_block
        assert "onControlFocusedChanged:" in btn_block
        assert f"{tip_id}.dismiss()" in btn_block


def test_overview_provider_row_binds_tooltip_to_hover_focus_and_escape():
    src = (UI / "components" / "OverviewProviderRow.qml").read_text(encoding="utf-8")
    assert "readonly property string statusTipText:" in src
    assert "root.tabStatusMessage(row.providerKey)" in src
    assert "PlainToolTip {" in src
    assert "coordinator: root.tooltipCoordinator" in src
    assert "enabledCondition: row.statusBad && row.statusTipText.length > 0" in src
    assert "triggerHovered: rowMouse.containsMouse" in src
    assert "triggerFocused: rowMouse.activeFocus" in src
    assert "Qt.Key_Escape" not in src
    assert "Accessible.description:" in src
    assert "row.statusTipText" in src


def test_incident_and_degraded_banners_use_plain_tooltip_contract_without_visible_override():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    incident_block = re.search(r"Rectangle\s*\{\s*id:\s*incidentBanner\b.*?\n        \}", src, re.S)
    assert incident_block, "incidentBanner block not found"
    inc = incident_block.group(0)
    assert "PlainToolTip {" in inc
    assert "id: incidentTip" in inc
    assert "coordinator: root.tooltipCoordinator" in inc
    assert "triggerHovered: incidentMouse.containsMouse" in inc
    assert "triggerFocused: incidentMouse.activeFocus" in inc
    assert "enabledCondition: root.incidentBannerText().length > 0" in inc
    assert not re.search(r"PlainToolTip\s*\{[^}]*\bvisible\s*:", inc, re.S)

    degraded_block = re.search(r"Rectangle\s*\{\s*id:\s*degradedBanner\b.*?\n        \}", src, re.S)
    assert degraded_block, "degradedBanner block not found"
    deg = degraded_block.group(0)
    assert "PlainToolTip {" in deg
    assert "id: degradedBannerTip" in deg
    assert "coordinator: root.tooltipCoordinator" in deg
    assert "triggerHovered: degradedBannerHover.hovered" in deg
    assert "triggerFocused: degradedBannerToggle.keyboardFocused" in deg
    assert "enabledCondition: degradedBanner.visible && !root.degradedBannerExpanded && root.degradedText().length > 0" in deg
    assert not re.search(r"PlainToolTip\s*\{[^}]*\bvisible\s*:", deg, re.S)


def test_settings_browser_profile_chips_bind_tooltip_to_hover_focus_and_escape():
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "id: bpChipTip" in src
    assert "coordinator: settingsPopout.tooltipCoordinator" in src
    assert "enabledCondition: (bpChip.opt !== null && !bpChip.isAuto && !bpChip.isManual) || bpChipLabel.truncated" in src
    assert "triggerHovered: bpChipMouse.containsMouse" in src
    assert "triggerFocused: bpChipMouse.activeFocus" in src
    assert "bpChipTip.dismiss()" not in src
    assert "gridColumns: 2" in src


def test_contextual_shortcut_hints_use_plain_tooltips_and_i18n():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert '"shortcut": i18n("Ctrl+R")' in full
    assert '"shortcut": i18n("Ctrl+,")' in full

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert 'i18n("%1 (%2)", quickAction.action.label || "", quickAction.shortcutText)' in footer
    assert 'i18n("Execute quick action: %1. Shortcut: %2", quickAction.action.label || "", quickAction.shortcutText)' in footer

    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    assert 'i18n("Refresh %1 (%2)", root.providerData().label, i18n("Ctrl+R"))' in header
    assert 'i18n("Refresh usage data for %1. Shortcut: %2", root.providerData().label, i18n("Ctrl+R"))' in header

    tabs = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert 'readonly property string shortcutKey: providerTab.index < 9 ? i18n("Alt+%1", providerTab.index + 1) : ""' in tabs
    assert 'i18n("%1 (%2)", root.tabLabel(providerTab.providerKey), providerTab.shortcutKey)' in tabs
    assert "enabledCondition: providerTab.hasStatusTip || providerTab.shortcutKey.length > 0" in tabs
    assert 'i18n("Shortcut: %1", providerTab.shortcutKey)' in tabs


