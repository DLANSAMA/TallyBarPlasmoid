"""Guards against the FullRepresentation component split silently emptying the UI.

Regression: ``delegate: UsageLimitCard { root: root }``. A Repeater delegate is its own
component scope, so the right-hand ``root`` resolved to the card's OWN ``root`` property
(undefined) instead of the outer ``id: root``. Every binding in the card is guarded with
``(root && ...) ? ... : default``, so nothing errored — the limit cards just rendered as
collapsed "Usage" rows, and the README screenshots were regenerated from that.
"""

import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"
# The expected renders of the mock fixture (`make render-baselines`). The README's
# docs/screenshots/ are rendered from a live snapshot instead, so they can't be compared.
SHOTS = REPO / "tests" / "render-baselines"
# Mirrors the Makefile's SHOT_ENV + SHOT_DAY. Both are what make a render byte-stable: the
# day pins where the fixture's week/month buckets land (rebasing onto the REAL today broke
# the week/month comparisons every day after the screenshots were taken), and the repo-local
# XDG_CONFIG_HOME pins the icon theme (the kde platform theme otherwise follows the
# developer's desktop kdeglobals, so switching desktop icon themes broke the widget shots).
SHOT_DAY = re.search(r"^SHOT_DAY := (\S+)$", (REPO / "Makefile").read_text(), re.M).group(1)
CURSOR_PX = re.search(r"^CURSOR_PX := (\d+)", (REPO / "Makefile").read_text(), re.M).group(1)
def _shot_env() -> dict:
    mk = (REPO / "Makefile").read_text()
    qml_env = re.search(r"^QML_ENV := (.+)$", mk, re.M).group(1)
    shot = re.search(r"^SHOT_ENV := ((?:.*\\\n)*.*)$", mk, re.M).group(1)
    shot = shot.replace("\\\n", " ").replace("$(QML_ENV)", qml_env).replace("$(CURDIR)", str(REPO))
    return dict(tok.split("=", 1) for tok in shot.split())


SHOT_ENV = _shot_env()


def _delegate_blocks(src: str):
    """Yield the brace-delimited body of every ``delegate: Type { ... }`` in ``src``."""
    for m in re.finditer(r"\bdelegate\s*:\s*[A-Za-z_][\w.]*\s*\{", src):
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        yield src[m.end():i - 1]


def test_no_delegate_binds_a_property_to_its_own_name():
    # Static, so it runs in CI (which has no QtQuick modules and cannot render).
    offenders = []
    for path in sorted(UI.rglob("*.qml")):
        for body in _delegate_blocks(path.read_text(encoding="utf-8")):
            top = re.sub(r"\{[^{}]*\}", "", body)  # drop nested objects' own bindings
            for name, value in re.findall(r"^\s*(\w+)\s*:\s*(\w+)\s*(?://.*)?$", top, re.M):
                if name == value:
                    offenders.append(f"{path.relative_to(REPO)}: `{name}: {value}` inside a delegate")
    assert not offenders, (
        "self-shadowing delegate binding (resolves to the delegate's own undefined "
        "property, not the outer id) — pass the outer item under another name:\n"
        + "\n".join(offenders)
    )


def test_delegate_scanner_catches_the_original_bug():
    bad = "Repeater {\n  delegate: UsageLimitCard {\n    root: root\n  }\n}\n"
    good = "Repeater {\n  delegate: UsageLimitCard {\n    root: host   // ok\n  }\n}\n"
    hit = lambda s: [b for b in _delegate_blocks(s) if re.search(r"^\s*(\w+)\s*:\s*\1\s*(?://.*)?$", b, re.M)]
    assert hit(bad) and not hit(good)


@pytest.mark.parametrize("provider", ["claude", "antigravity", "grok"])
def test_offscreen_render_matches_committed_screenshot(provider, tmp_path):
    # Local-only (needs qml6 + the QtQuick modules). The committed baselines ARE the
    # expected render of the mock fixture, so a UI change that alters them must be a
    # deliberate `make render-baselines` that a human has LOOKED at — not a silent side effect.
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen render test skipped")
    out = tmp_path / f"{provider}.png"
    env = dict(os.environ, **SHOT_ENV)
    proc = subprocess.run([qml6, "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}",
                           f"provider={provider}", f"out={out}"],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    if not out.is_file():
        pytest.skip(f"offscreen render unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    assert out.read_bytes() == (SHOTS / f"widget-{provider}.png").read_bytes(), (
        f"offscreen render of '{provider}' no longer matches tests/render-baselines/widget-{provider}.png. "
        "Open BOTH images and compare before regenerating."
    )


@pytest.mark.parametrize("mode", ["day", "week", "month"])
def test_cost_popout_render_matches_committed_screenshot(mode, tmp_path):
    """Same guard as above for the cost flyout's three tabs.

    The flyout is a separate PopupPlasmaWindow and used to be uncapturable offscreen, so it
    was the one large piece of UI with no render regression test at all — the component that
    would most easily go silently empty. It is capturable once the window is actually made
    visible through the widget's own costDrawerOpen state; see tools/preview/screenshot.qml.
    """
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen render test skipped")
    out = tmp_path / f"cost-{mode}.png"
    env = dict(os.environ, **SHOT_ENV)
    proc = subprocess.run([qml6, "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}", "component=CostPopout",
                           f"graphMode={mode}", f"out={out}"],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    if not out.is_file():
        pytest.skip(f"offscreen render unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    assert out.read_bytes() == (SHOTS / f"cost-{mode}.png").read_bytes(), (
        f"offscreen render of the cost flyout '{mode}' tab no longer matches "
        f"tests/render-baselines/cost-{mode}.png. Open BOTH images and compare before regenerating."
    )


def test_cost_popout_tooltip_shows_after_a_jump_between_bars(tmp_path):
    """The busiest Day bar's tooltip shows after the pointer jumps onto it from the next bar.

    When one move event carries the pointer from a bar straight into its neighbour (past the
    2 px gap), Qt delivers the new bar's enter BEFORE the old bar's exit. The late exit used to
    stop the tooltip timer the new bar had just started, so the tip never showed. The pointer
    is driven through Qt's own test events (`walk=hover` in screenshot.qml) and the baseline
    shows the tip; a render without it differs.
    """
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen render test skipped")
    cursors = tmp_path / "cursors"
    made = subprocess.run([sys.executable, "tools/preview/demo_gif.py", "cursors", str(cursors), CURSOR_PX],
                          cwd=REPO, capture_output=True, text=True)
    if made.returncode != 0:
        pytest.skip(f"no Breeze cursor theme here: {made.stderr[-200:]}")
    out = tmp_path / "cost-day-hover.png"
    env = dict(os.environ, **SHOT_ENV)
    proc = subprocess.run([qml6, "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}", "component=CostPopout",
                           "graphMode=day", "walk=hover", f"cursors={cursors}", f"out={out}"],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    if not out.is_file():
        pytest.skip(f"offscreen render unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    assert out.read_bytes() == (SHOTS / "cost-day-hover.png").read_bytes(), (
        "the hovered Day bar no longer renders like tests/render-baselines/cost-day-hover.png "
        "(the tooltip over the busiest bar). Open BOTH images and compare before regenerating."
    )


def test_extracted_components_do_not_size_themselves_from_parent():
    # Inside a layout the parent's size is DERIVED from its children, so a component sizing
    # itself from `parent.height` collapses to its floor.
    # A component's ROOT object must take such sizes from the host via a property.
    offenders = []
    for path in sorted((UI / "components").glob("*.qml")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.match(r"^ {4}(Layout\.\w+|width|height|implicitWidth|implicitHeight)\s*:.*\bparent\.(width|height)\b", line):
                offenders.append(f"{path.relative_to(REPO)}:{n}: {line.strip()}")
    assert not offenders, "component root sized from parent:\n" + "\n".join(offenders)


def test_render_env_is_pinned():
    """The render must not depend on the day or the developer's desktop icon theme/font size."""
    kdeglobals = REPO / "tools" / "preview" / "xdg-config" / "kdeglobals"
    kdeglobals_text = kdeglobals.read_text(encoding="utf-8")
    assert "Theme=breeze-dark" in kdeglobals_text
    assert "font=Noto Sans,10," in kdeglobals_text
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", SHOT_DAY)
    shot_qml = (REPO / "tools" / "preview" / "screenshot.qml").read_text()
    assert 'argValue("today"' in shot_qml


def _render(tmp_path, name, *args, strict=False):
    """Run screenshot.qml with the pinned render env; returns (png path, stderr) or skips.

    strict: a missing PNG is a failure, not a skip, unless the Qt platform or QtTest is absent.
    """
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen render test skipped")
    out = tmp_path / f"{name}.png"
    proc = subprocess.run([qml6, "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}", *args, f"out={out}"],
                          cwd=REPO, env=dict(os.environ, **SHOT_ENV), capture_output=True, text=True, timeout=120)
    if not out.is_file() and strict and not re.search(r"Could not load the Qt platform plugin|module \"QtTest\" is not installed", proc.stderr):
        pytest.fail(f"render '{name}' wrote no PNG:\n{proc.stderr[-800:]}")
    if not out.is_file():
        pytest.skip(f"offscreen render unavailable here: {proc.stderr[-200:]}")
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    return out, proc.stderr


@pytest.mark.parametrize("name,args", [
    ("settings", ["component=SettingsPopout"]),
    ("settings-focus", ["component=SettingsPopout", "keys=Tab,Tab,Tab,Tab,Right"]),
    ("panel-reset", ["component=CompactRepresentation", "panelMode=reset"]),
    ("panel-cost", ["component=CompactRepresentation", "panelMode=cost"]),
    ("panel-pace", ["component=CompactRepresentation", "panelMode=pace"]),
])
def test_settings_and_panel_text_modes_match_committed_render(name, args, tmp_path):
    # settings-focus: Tab past the three section tabs to the second chip, Right to the third;
    # the focus ring sits on Cost.
    out, _ = _render(tmp_path, name, *args)
    assert out.read_bytes() == (SHOTS / f"{name}.png").read_bytes(), (
        f"render '{name}' no longer matches tests/render-baselines/{name}.png. "
        "Open BOTH images and compare before regenerating."
    )


def test_settings_keys_activate_the_focused_control(tmp_path):
    # Opening focuses the first section tab (Display). Three Tabs pass the section tabs to the first
    # chip (Bars), a fourth reaches Reset, Right lands on Cost; Space and Return both save it.
    _, err = _render(tmp_path, "keys", "component=SettingsPopout",
                     "keys=Tab,Tab,Tab,Tab,Right,Space,Return", strict=True)
    assert err.count('configChangeRequested {"panelDisplayMode":"cost"}') == 2, err[-600:]


def test_settings_escape_closes_the_flyout(tmp_path):
    # The flyout hides, so the harness has nothing visible to grab.
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen render test skipped")
    out = tmp_path / "esc.png"
    proc = subprocess.run([qml6, "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}",
                           "component=SettingsPopout", "keys=Tab,Escape", f"out={out}"],
                          cwd=REPO, env=dict(os.environ, **SHOT_ENV), capture_output=True, text=True, timeout=120)
    if re.search(r"Could not load the Qt platform plugin|module \"QtTest\" is not installed", proc.stderr):
        pytest.skip(f"offscreen render unavailable here: {proc.stderr[-200:]}")
    assert "settingsDrawerOpen false" in proc.stderr, proc.stderr[-600:]
    assert not out.exists()


def _inline_component_block(src: str, name: str):
    """Return (start, end, body) for ``component <name>: Type { ... }`` in ``src``."""
    m = re.search(rf"\bcomponent\s+{re.escape(name)}\s*:\s*[A-Za-z_][\w.]*\s*\{{", src)
    assert m, f"inline component {name} not found"
    depth, i = 1, m.end()
    while i < len(src) and depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return m.start(), i, src[m.end():i - 1]


def test_every_settings_control_is_keyboard_reachable():
    # A bare MouseArea takes no Tab focus and has no focus ring; ActivateArea has both.
    # Static, so it runs in CI.
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", src)
    spans = []
    for comp in ("OptionChip", "ToggleSwitch"):
        start, end, body = _inline_component_block(src, comp)
        assert "ActivateArea {" in body, f"{comp} must wrap ActivateArea"
        spans.append((start, end))
    tr_start, tr_end, tr_body = _inline_component_block(src, "ToggleRow")
    assert "ToggleSwitch {" in tr_body, "ToggleRow must wrap ToggleSwitch"
    spans.append((tr_start, tr_end))
    body_without_defs = src
    for start, end in sorted(spans, reverse=True):
        body_without_defs = body_without_defs[:start] + body_without_defs[end:]
    controls = (
        body_without_defs.count("ActivateArea {")
        + body_without_defs.count("OptionChip {")
        + body_without_defs.count("ToggleSwitch {")
        + body_without_defs.count("ToggleRow {")
        + body_without_defs.count("StepTargetButton {")
    )
    assert controls >= 14
    assert 'i18n("ACCOUNTS")' in src
    assert "root.setProviderAccounts(" in src
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "activeFocusOnTab: true" in area and "Qt.Key_Space" in area and "border.width: 2" in area


def test_panel_menu_has_a_settings_entry_that_opens_the_settings_view():
    main = (UI / "main.qml").read_text(encoding="utf-8")
    action = re.search(r"PlasmaCore\.Action \{\s*text: i18n\(\"Settings\"\)(.*?)\n        \}", main, re.S)
    assert action and 'icon.name: "configure"' in action.group(1)
    assert "root.settingsRequested = true" in action.group(1) and "root.expanded = true" in action.group(1)
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "settingsRequested: root.settingsRequested" in main
    assert "root.settingsDrawerOpen = true" in full and "signal settingsRequestHandled()" in full


@pytest.mark.parametrize("request_mode", ["1", "early", "deferred"])
def test_right_click_settings_request_opens_the_flyout(request_mode, tmp_path):
    # 1: asked after the widget loaded; early: asked before FullRepresentation completes
    # (Component.onCompleted); deferred: asked while collapsed, opens once expanded.
    out, err = _render(tmp_path, "request", "component=SettingsPopout", f"request={request_mode}", strict=True)
    assert "settingsDrawerOpen true" in err, err[-600:]
    if request_mode != "early":
        assert "settingsRequestHandled" in err, err[-600:]
    assert out.stat().st_size > 0


def test_settings_focus_returns_to_the_same_control_after_a_config_write(tmp_path):
    # configSaving dims the column and sets ActivateArea.busy without disabling it, so focus
    # stays on the same control before, during, and after the write.
    _, err = _render(tmp_path, "restore", "component=SettingsPopout",
                     "keys=Tab,Right,Report,Saving,Report,Saved,Report", strict=True)
    focus = [line.rsplit(" ", 1)[1] for line in err.splitlines() if line.startswith("qml: focus ")]
    assert len(focus) == 3 and focus[0] != "none" and focus[1] == focus[0] and focus[2] == focus[0], err[-600:]


def test_a_mouse_click_moves_focus_to_the_clicked_control(tmp_path):
    # A click must move keyboard focus to the control, so the next key acts on it.
    _, err = _render(tmp_path, "click", "component=SettingsPopout", "keys=ClickNext", strict=True)
    clicked = [line for line in err.splitlines() if line.startswith("qml: clicked ")]
    assert len(clicked) == 1 and clicked[0].endswith(" focused=true"), err[-600:]


def test_activate_area_takes_focus_on_press():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "area.forceActiveFocus(Qt.MouseFocusReason)" in area


def test_activate_area_exposes_extended_keyboard_controls():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property bool stepRow: true" in area
    assert "property int gridColumns: 0" in area
    assert "readonly property bool keyboardFocused:" in area
    assert "signal copyRequested()" in area
    assert "StandardKey.Copy" in area
    assert "Qt.Key_Up" in area and "Qt.Key_Down" in area


@pytest.mark.parametrize("rel_path,min_controls", [
    ("CostPopout.qml", 5),
    ("components/EmptyStateSection.qml", 5),
    ("components/ProviderTabBar.qml", 1),
    ("components/ActionFooter.qml", 4),
    ("components/CostSection.qml", 1),
])
def test_every_audited_control_uses_activate_area_with_accessibility(rel_path, min_controls):
    # Static, so it runs in CI without QtQuick.
    src = (UI / rel_path).read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", src), f"bare MouseArea remains in {rel_path}"
    controls = list(re.finditer(r"\b(ActivateArea|AccessibleTabButton|CostControlButton)\s*\{", src))
    assert len(controls) >= min_controls, (
        f"expected >= {min_controls} ActivateArea/AccessibleTabButton/CostControlButton in {rel_path}"
    )
    # Every ActivateArea declares Accessible.role/name; AccessibleTabButton and CostControlButton
    # wrap/inherit role and require accessibleName.
    for m in controls:
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        body = src[m.end():i - 1]
        if m.group(1) in ("AccessibleTabButton", "CostControlButton"):
            assert "accessibleName:" in body, f"{m.group(1)} missing accessibleName in {rel_path}"
        else:
            assert "Accessible.role:" in body and "Accessible.name:" in body, (
                f"ActivateArea missing Accessible.role/name in {rel_path}"
            )


def test_cost_popout_focus_lifecycle_and_checked_tabs():
    popout = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    helpers = (UI / "lib" / "popout_helpers.js").read_text(encoding="utf-8")
    assert "property Item costOpener: null" in full
    assert "function captureOpener(" in full
    assert "const opener = win ? win.activeFocusItem : null;" in full
    assert "root.costOpener = captured.opener;" in full
    assert "property bool keyNavigating: false" in full
    assert "property bool keyNavigating: false" in popout
    assert "Qt.callLater(costPopout.focusSelectedTab)" in popout
    assert 'PopoutHelpers.restorePopoutOpener(root, "costOpener"' in popout
    assert "const opener = root[openerProp];" in helpers
    assert "selected: parent.selected" in popout
    assert "gridColumns: 7" in popout
    assert "readonly property bool inMonthCell: Boolean(monthCell.bucket && monthCell.bucket.inMonth === true)" in popout
    assert "interactive: inMonthCell" in popout
    assert "activeFocusOnTab: inMonthCell" in popout
    assert "onCopyRequested:" in popout


def test_empty_state_and_popup_components_keyboard_contracts():
    empty = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    assert "HoverHandler" not in empty and "TapHandler" not in empty
    assert "activeFocusOnTab: emptyStateText.isLink" in empty
    assert "enabled: emptyStateText.isLink" in empty
    assert "emptyStateLinkArea.keyboardFocused" in empty

    tabs = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert "selected: providerTab.selected" in tabs
    assert "triggerFocused: tabMouse.keyboardFocused" in tabs

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert "triggerFocused: quickActionMouse.keyboardFocused" in footer

    cost = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    assert 'property string keyboardWindow: "30d"' in cost
    assert "triggerFocused: costMouse.keyboardFocused" in cost
    assert "Qt.Key_Up" in cost and "Qt.Key_Down" in cost


def test_cost_popout_chart_views_share_bucket_mouse_and_hover_key_guard():
    # Static, so it runs in CI without QtQuick: all three chart views (Week, Day, Month)
    # must route hover/exit/focus/activate/copy through ChartBucketMouse (inheriting
    # ActivateArea) and chartArea's shared helpers, keeping the hoverKey exit guard,
    # split tip position/content updates, and non-empty baseText guards in one place.
    src = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    inline_comp = re.search(r"component\s+ChartBucketMouse\s*:\s*ActivateArea\s*\{(.*?)\n    \}", src, re.S)
    assert inline_comp, "ChartBucketMouse inline component not found in CostPopout.qml"
    comp_body = inline_comp.group(1)
    assert "chartHost.exitBucket(" in comp_body
    assert "chartHost.enterBucket(" in comp_body
    assert "chartHost.updateBucketTipPosition(" in comp_body
    assert "chartHost.updateBucketTipContent(" in comp_body
    assert "chartHost.focusBucket(" in comp_body
    assert "chartHost.blurBucket(" in comp_body
    assert "chartHost.activateBucket(" in comp_body
    assert "chartHost.copyBucket(" in comp_body
    assert "Accessible.role: bucketMouse.interactive ? Accessible.Button : Accessible.NoRole" in comp_body
    assert "Accessible.name:" in comp_body

    exit_fn = re.search(r"function\s+exitBucket\s*\(\s*(\w+)\s*\)\s*\{(.*?)\n                    \}", src, re.S)
    assert exit_fn, "chartArea.exitBucket helper not found"
    key_param, exit_body = exit_fn.group(1), exit_fn.group(2)
    assert re.search(rf"if\s*\(\s*chartArea\.hoverKey\s*!==\s*{re.escape(key_param)}\s*\)\s*return\s*;", exit_body), (
        "exitBucket must guard teardown on chartArea.hoverKey !== key"
    )

    activate_fn = re.search(r"function\s+activateBucket\s*\([^)]*\)\s*\{(.*?)\n                    \}", src, re.S)
    assert activate_fn, "chartArea.activateBucket helper not found"
    assert "base.length === 0" in activate_fn.group(1)

    copy_fn = re.search(r"function\s+copyBucket\s*\([^)]*\)\s*\{(.*?)\n                    \}", src, re.S)
    assert copy_fn, "chartArea.copyBucket helper not found"
    assert "base.length > 0" in copy_fn.group(1)

    for mouse_id in ("weekBarMouse", "hourBarMouse", "monthCellMouse"):
        m = re.search(rf"ChartBucketMouse\s*\{{[^{{}}]*\bid\s*:\s*{mouse_id}\b([^{{}}]*)\}}", src, re.S)
        assert m, f"{mouse_id} must be a ChartBucketMouse instance"
        assert "chartHost: chartArea" in m.group(1), f"{mouse_id} must pass chartHost: chartArea"
        if mouse_id == "monthCellMouse":
            assert "inMonth === true" in m.group(1), "monthCellMouse must gate interactive on inMonth === true"
            assert "interactive: inMonthCell" in m.group(1)


def test_cost_popout_tooltip_wrapping_copy_feedback_and_baseline_rule():
    src = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    # Tooltip caps width to chartArea.width + 20 without a chartTip <-> chartTipLabel width loop.
    assert "chartArea.width + 20" in src
    assert "width: chartTipLabel.implicitWidth + 16" not in src
    assert "wrapMode: Text.WrapAtWordBoundaryOrAnywhere" in src
    assert "width: Math.max(0, chartTip.width - 16)" in src
    assert "y: Math.max(-6, Math.min(chartArea.height - height + 10," in src
    # Right-click copy drives a transient i18n("Copied") overlay badge.
    assert 'text: i18n("Copied")' in src
    assert "copiedTimer.restart()" in src
    # Chart baseline rule anchors to parent.bottom (not barBase.top) and month fillFraction stays 0.96.
    assert "anchors.bottom: barBase.top" not in src
    assert 'anchors.bottomMargin: root.scaledPx(root.costGraphMode === "day" ? 19 : 21)' in src
    assert "readonly property real fillFraction: 0.96" in src


def test_settings_popout_has_overlay_scrollbar_and_clamped_anchor():
    scrollbar = (UI / "components" / "OverlayScrollBar.qml").read_text(encoding="utf-8")
    assert "required property Flickable flickable" in scrollbar
    assert "property real restingOpacity: 0" in scrollbar
    assert "property bool siblingOfFlickable: true" in scrollbar
    assert "visible: bar.flickable.interactive" in scrollbar
    assert "bar.flickable.visibleArea.yPosition" in scrollbar
    assert "bar.flickable.visibleArea.heightRatio" in scrollbar
    assert "opacity: bar.active ? 0.85 : bar.restingOpacity" in scrollbar
    assert "Easing.OutCubic" in scrollbar

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "HoverHandler {" in settings
    settings_sb = _qml_block(settings, r"OverlayScrollBar\s*\{")
    assert "flickable: settingsScroller" in settings_sb
    assert "hovered: settingsHover.hovered" in settings_sb
    assert "restingOpacity: 0.35" in settings_sb
    assert "id: clipboardHelper" not in settings
    assert "root.copyToClipboard(" in settings
    assert not re.search(r"\bMouseArea\s*\{", settings)

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    cost_sb = _qml_block(cost, r"OverlayScrollBar\s*\{")
    assert "flickable: costScroller" in cost_sb
    assert "hovered: costHover.hovered" in cost_sb
    assert "restingOpacity: 0" in cost_sb
    assert "id: clipboardHelper" not in cost
    assert "root.copyToClipboard(" in cost

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    full_sb = _qml_block(full, r"OverlayScrollBar\s*\{")
    assert "flickable: metricsScroller" in full_sb
    assert "hovered: metricsHover.hovered" in full_sb
    assert "restingOpacity: 0" in full_sb
    assert "siblingOfFlickable: false" in full_sb
    flyout = re.search(r"id:\s*flyoutAnchor(.*?)\n    \}", full, re.S)
    anchor = re.search(r"id:\s*settingsAnchor(.*?)\n    \}", full, re.S)
    assert flyout and "anchors.verticalCenterOffset: 160" in flyout.group(1)
    assert anchor and "Math.min(240, Math.max(0, parent.height / 2 - 24))" in anchor.group(1)


def test_usage_limit_card_elision_priority():
    src = (UI / "components" / "UsageLimitCard.qml").read_text(encoding="utf-8")
    label = re.search(r"id:\s*label\b(.*?)\n    \}", src, re.S)
    reset = re.search(r"id:\s*resetText\b(.*?)\n    \}", src, re.S)
    detail_right = re.search(r"id:\s*detailRightText\b(.*?)\n    \}", src, re.S)
    assert label and "width: Math.min(implicitWidth, parent.width)" in label.group(1)
    assert "sublabel.implicitWidth" not in label.group(1)
    assert reset and "parent.width / 2" in reset.group(1) and "elide: Text.ElideRight" in reset.group(1)
    assert detail_right and "parent.width / 2" in detail_right.group(1) and "elide: Text.ElideRight" in detail_right.group(1)


def test_cost_section_collapses_hidden_week_line_spacing():
    src = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    assert "anchors.top: todayText.bottom" in src
    assert "anchors.top: weekText.visible ? weekText.bottom : todayText.bottom" in src
    assert "anchors.top: monthText.visible ? monthText.bottom : (weekText.visible ? weekText.bottom : todayText.bottom)" in src
    assert "anchors.top: breakdownText.visible ? breakdownText.bottom : (monthText.visible ? monthText.bottom : (weekText.visible ? weekText.bottom : todayText.bottom))" in src


def test_overview_provider_row_uses_provider_accent_and_emits_provider_requested():
    row = (UI / "components" / "OverviewProviderRow.qml").read_text(encoding="utf-8")
    assert "UsageProgressBar {" in row
    assert re.search(
        r"fillColor:\s*\(root && root\.tabAccentColor\) \? root\.tabAccentColor\(row\.providerKey\) : \"#[0-9a-fA-F]+\"",
        row,
    )
    assert "pulseEnabled: row.hasLimit && !row.muted" in row
    assert "root.providerRequested(row.providerKey)" in row
    assert "root.overviewRowHeight" in row
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "readonly property int overviewRowHeight:" in full
    assert "count * root.overviewRowHeight + (count - 1) * 8" in full


def test_settings_has_reorder_controls_and_all_opens_on_chip():
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "root.moveProvider(" in settings
    assert 'i18n("Move %1 left"' in settings
    assert 'i18n("Move %1 right"' in settings
    assert "root.openOnProviderKeys()" in settings
    assert '["all"].concat(' in full
    assert 'i18n("Open on All")' in settings


def test_provider_header_refresh_button_is_accessible_and_elides_text():
    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    assert "anchors.right: refreshProviderButton.left" in header
    assert not re.search(r"\bMouseArea\s*\{", header)
    assert re.search(r"ActivateArea\s*\{\s*id:\s*refreshProviderMouse\b", header)
    assert "busy: root.loading" in header
    assert "enabled: !root.loading" not in header
    assert "Accessible.role: Accessible.Button" in header
    assert "PlainToolTip" in header


def test_accessible_text_field_and_budget_field_semantics():
    field = (UI / "components" / "AccessibleTextField.qml").read_text(encoding="utf-8")
    assert 'property string errorText: ""' in field
    assert "Accessible.role: Accessible.EditableText" in field
    assert "Accessible.name: field.accessibleName" in field
    assert re.search(
        r"Accessible\.description:\s*field\.errorText\.length\s*>\s*0.*?field\.accessibleDescription",
        field,
        re.S,
    )
    assert "border.width: 2" in field
    assert "Qt.rgba(1, 1, 1, 0.9)" in field

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    budget = re.search(r"AccessibleTextField\s*\{\s*id:\s*budgetField\b(.*?)\n                \}", settings, re.S)
    assert budget, "budgetField must use AccessibleTextField"
    body = budget.group(1)
    assert re.search(r"accessibleName:\s*i18n\(", body)
    assert re.search(r"accessibleDescription:\s*i18n\(", body)
    assert "errorText: settingsPopout.budgetError" in body


def test_accessible_tab_buttons_expose_page_tab_and_checked_state():
    tab = (UI / "components" / "AccessibleTabButton.qml").read_text(encoding="utf-8")
    assert re.search(r"\bActivateArea\s*\{", tab)
    assert "Accessible.role: Accessible.PageTab" in tab
    assert "Accessible.checkable: true" in tab
    assert re.search(r"Accessible\.checked:\s*\w+\.selected\b", tab)

    provider_tabs = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", provider_tabs)
    pt_block = re.search(r"AccessibleTabButton\s*\{\s*id:\s*tabMouse\b(.*?)\n                \}", provider_tabs, re.S)
    assert pt_block and "selected: providerTab.selected" in pt_block.group(1)

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    gm_block = re.search(r"AccessibleTabButton\s*\{\s*id:\s*graphModeMouse\b(.*?)\n                                \}", cost, re.S)
    assert gm_block and "selected: parent.selected" in gm_block.group(1)


def test_disclosure_toggles_expose_checkable_and_checked_state():
    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    all_ai = _object_block_for_id(footer, "allAiMouse")
    assert "Accessible.checkable: true" in all_ai
    assert "Accessible.checked: root.allAiExpanded" in all_ai

    quick_action = _object_block_for_id(footer, "quickActionMouse")
    assert 'Accessible.checkable: quickAction.action.command === "settings"' in quick_action
    assert 'Accessible.checked: quickAction.action.command === "settings" && root.settingsDrawerOpen' in quick_action

    cost_section = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    cost_mouse = _object_block_for_id(cost_section, "costMouse")
    assert "Accessible.checkable: true" in cost_mouse
    assert "Accessible.checked: root.costDrawerOpen" in cost_mouse


def test_accessible_alert_text_and_live_status_semantics():
    alert = (UI / "components" / "AccessibleAlertText.qml").read_text(encoding="utf-8")
    assert re.search(r"\bText\s*\{", alert)
    assert 'property string announceText: ""' in alert
    assert "property bool hideWhenInactive: true" in alert
    assert re.search(r"property int politeness:.*Accessible\.Polite", alert)
    assert "textFormat: Text.PlainText" in alert
    assert "Accessible.role: Accessible.AlertMessage" in alert
    assert "Accessible.name: alertText.accessibleName.length > 0 ? alertText.accessibleName : alertText.text" in alert
    assert "Accessible.ignored: alertText.hideWhenInactive && !alertText.alertActive" in alert
    assert "alertText.visible && alertText.text.length > 0" in alert
    assert 'typeof Accessible.announce === "function"' in alert
    assert "Accessible.announce(msg, alertText.politeness)" in alert
    assert "onAnnounceTextChanged: alertText.announceIfActive()" in alert

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    saving_label = _qml_block(settings, r"AccessibleAlertText\s*\{\s*id:\s*savingLabel\b")
    assert "visible: root.configSaving" in saving_label
    assert "active: root.configSaving && settingsPopout.visible" in saving_label
    assert 'text: i18n("Saving…")' in saving_label

    config_err = _qml_block(settings, r"AccessibleAlertText\s*\{\s*id:\s*configErrorDetail\b")
    assert "Accessible.StaticText" not in config_err
    assert 'accessibleName: i18n("Save failed: %1", root.configError)' in config_err

    notify_err = _qml_block(settings, r"AccessibleAlertText\s*\{\s*id:\s*notifyErrorText\b")
    assert "visible: root.notifyError.length > 0" in notify_err
    assert "text: root.notifyError" in notify_err

    budget_err = _qml_block(settings, r"AccessibleAlertText\s*\{\s*id:\s*budgetErrorText\b")
    assert "visible: settingsPopout.budgetEditing && settingsPopout.budgetError.length > 0" in budget_err
    assert "text: settingsPopout.budgetError" in budget_err

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    cost_subtitle = _qml_block(cost, r"AccessibleAlertText\s*\{\s*id:\s*costSubtitleLabel\b")
    assert 'text: costPopout.visible ? root.costGraphSubtitle() : ""' in cost_subtitle
    assert "hideWhenInactive: false" in cost_subtitle
    assert "active: root.drawerExpanded" in cost_subtitle

    badge = _object_block_for_id(cost, "copiedBadge")
    assert "AccessibleAlertText {" in badge
    copied_label = _qml_block(badge, r"AccessibleAlertText\s*\{\s*id:\s*copiedLabel\b")
    assert 'text: i18n("Copied")' in copied_label
    assert "active: tokenCard.copiedVisible" in copied_label

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    incident_banner = _object_block_for_id(full, "incidentBanner")
    incident_label = _qml_block(incident_banner, r"AccessibleAlertText\s*\{\s*id:\s*incidentBannerLabel\b")
    assert "text: root.incidentBannerText()" in incident_label
    assert 'accessibleName: i18n("Service incident: %1", root.incidentBannerText())' in incident_label
    assert "active: root.hostExpanded" in incident_label
    assert "Accessible.role: Accessible.Link" in incident_banner

    degraded_banner = _object_block_for_id(full, "degradedBanner")
    degraded_label = _qml_block(degraded_banner, r"AccessibleAlertText\s*\{\s*id:\s*degradedBannerLabel\b")
    assert "text: root.degradedText()" in degraded_label
    assert "active: root.hostExpanded" in degraded_label

    status_fn = _qml_block(full, r"function\s+providerStatusAnnouncement\s*\(\)")
    assert 'i18n("Refreshing")' in status_fn
    assert "nowTick" not in status_fn
    assert "snapshotAgeSeconds" not in status_fn
    assert "stalenessLevel" not in status_fn

    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    provider_subtitle = _qml_block(header, r"AccessibleAlertText\s*\{\s*id:\s*providerSubtitleLabel\b")
    assert "text: root.providerSubtitleText()" in provider_subtitle
    assert "announceText: root.providerStatusAnnouncement()" in provider_subtitle
    assert "hideWhenInactive: false" in provider_subtitle
    assert "active: root.hostExpanded" in provider_subtitle


def test_month_calendar_padding_cells_are_ignored_for_accessibility():
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    comp = re.search(r"component\s+ChartBucketMouse\s*:\s*ActivateArea\s*\{(.*?)\n    \}", cost, re.S)
    assert comp, "ChartBucketMouse inline component not found"
    comp_body = comp.group(1)
    assert "enabled: bucketMouse.interactive" in comp_body
    assert "Accessible.ignored: !bucketMouse.interactive" in comp_body
    assert "Accessible.role: bucketMouse.interactive ? Accessible.Button : Accessible.NoRole" in comp_body

    cell = re.search(r"ChartBucketMouse\s*\{\s*id:\s*monthCellMouse\b(.*?)\n                                        \}", cost, re.S)
    assert cell, "monthCellMouse block not found"
    body = cell.group(1)
    assert "monthCell.bucket.inMonth === true" in body
    assert "interactive: inMonthCell" in body


def test_warning_pulses_respect_reduced_motion_and_settings_toggle():
    # Static checks (run in CI as well as locally): both infinite pulse animations must gate
    # on Plasma's animation speed (Kirigami.Units.longDuration > 0) and warningPulseEnabled,
    # and reset opacity to 1.0 immediately when pulsing stops.
    bar = (UI / "components" / "UsageProgressBar.qml").read_text(encoding="utf-8")
    assert "import org.kde.kirigami as Kirigami" in bar
    assert re.search(
        r"readonly property bool pulseActive:.*bar\.warning.*Kirigami\.Units\.longDuration\s*>\s*0.*warningPulseEnabledValue",
        bar,
        re.S,
    )
    assert re.search(
        r"id:\s*rowPulseAnim\b.*?running:\s*!!\(root && root\.visible && root\.hostExpanded && bar\.pulseActive\)",
        bar,
        re.S,
    )
    assert re.search(
        r"id:\s*rowPulseAnim\b.*?onRunningChanged:\s*\{\s*if\s*\(\s*!running\s*\)\s*bar\.pulse\s*=\s*1\.0\s*;",
        bar,
        re.S,
    )
    for comp in ("UsageLimitCard.qml", "OverviewProviderRow.qml"):
        src = (UI / "components" / comp).read_text(encoding="utf-8")
        assert "UsageProgressBar {" in src, f"{comp} must use UsageProgressBar"
        assert "rowPulseAnim" not in src, f"{comp} must not duplicate rowPulseAnim"

    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    assert "import org.kde.kirigami as Kirigami" in compact
    assert re.search(r"function warningPulseEnabled\(\)\s*\{.*?warningPulseEnabled\s*!==\s*false", compact, re.S)
    assert re.search(
        r"readonly property bool pulseActive:\s*root\.warning\s*&&\s*Kirigami\.Units\.longDuration\s*>\s*0\s*&&\s*root\.warningPulseEnabled\(\)",
        compact,
    )
    assert re.search(r"id:\s*pulseAnim\b.*?running:\s*root\.visible\s*&&\s*root\.pulseActive", compact, re.S)
    assert re.search(r"onPulseActiveChanged:\s*\{\s*if \(!pulseActive\)\s*\{\s*pulseAnim\.stop\(\);\s*warningPulse = 1\.0;", compact, re.S)

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert re.search(
        r'function warningPulseEnabledValue\(\)\s*\{\s*return root\.configValue\("warningPulseEnabled",\s*true\)\s*!==\s*false;',
        full,
        re.S,
    )

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    toggle = _qml_block(settings, r"ToggleRow\s*\{\s*id:\s*pulseToggle\b")
    assert "checked: root.warningPulseEnabledValue()" in toggle
    assert 'label: i18n("Warning pulse animation")' in toggle
    assert '"warningPulseEnabled": !pulseToggle.checked' in toggle

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    assert "import org.kde.kirigami as Kirigami" in cost
    loading_dot = _object_block_for_id(cost, "historyLoadingDot")
    assert "opacity: 1.0" in loading_dot
    assert re.search(
        r"readonly property bool pulseActive:.*costPopout\.visible.*historyLoadingOverlay\.visible.*Kirigami\.Units\.longDuration\s*>\s*0.*warningPulseEnabledValue",
        loading_dot,
        re.S,
    )
    assert re.search(
        r"SequentialAnimation\s+on\s+opacity\s*\{.*?running:\s*historyLoadingDot\.pulseActive",
        loading_dot,
        re.S,
    )
    assert re.search(
        r"onRunningChanged:\s*\{\s*if\s*\(\s*!running\s*\)\s*historyLoadingDot\.opacity\s*=\s*1\.0\s*;",
        loading_dot,
        re.S,
    )


def test_usage_limit_card_gates_pulse_animation_on_host_expanded():
    # Static, so it runs in CI (which has no QtQuick modules).
    # In Plasma 6, closing the popup leaves root.visible true while hostExpanded goes false;
    # gating rowPulseAnim on hostExpanded prevents 60 FPS background animation while closed.
    bar = (UI / "components" / "UsageProgressBar.qml").read_text(encoding="utf-8")
    anim = re.search(r"SequentialAnimation\s*\{\s*id:\s*rowPulseAnim\b(.*?)\n    \}", bar, re.S)
    assert anim, "rowPulseAnim SequentialAnimation not found in UsageProgressBar.qml"
    body = anim.group(1)
    assert re.search(r"running\s*:[^\n]*root\.visible[^\n]*root\.hostExpanded[^\n]*bar\.pulseActive", body), body
    assert re.search(r"onRunningChanged\s*:\s*\{\s*if\s*\(\s*!running\s*\)\s*bar\.pulse\s*=\s*1\.0\s*;", body, re.S), body
    assert "rowPulseAnim.stop()" not in bar
    for comp in ("UsageLimitCard.qml", "OverviewProviderRow.qml"):
        src = (UI / "components" / comp).read_text(encoding="utf-8")
        assert "UsageProgressBar {" in src, f"{comp} must use UsageProgressBar"
        assert "rowPulseAnim" not in src, f"{comp} must not duplicate rowPulseAnim"


def test_every_cost_popout_control_is_keyboard_reachable():
    # Mirrors test_every_settings_control_is_keyboard_reachable: zero bare MouseArea in
    # CostPopout, ActivateArea extended with gridColumns + StandardKey.Copy, roving Tab stop
    # per chart, padding cells disabled, and opener focus restoration in FullRepresentation.
    src = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", src), "bare MouseArea found in CostPopout.qml"
    assert (
        src.count("ActivateArea {")
        + src.count("AccessibleTabButton {")
        + src.count("CostControlButton {")
    ) >= 5
    assert "property bool keyNavigating: false" in src
    assert "Qt.callLater(costPopout.focusSelectedTab)" in src
    assert "AccessibleTabButton {" in src
    assert "gridColumns: 7" in src
    assert "Accessible.ignored: !bucketMouse.interactive" in src
    assert "component ChartBucketMouse: ActivateArea" in src
    assert "component CostControlButton: Rectangle" in src
    assert "component UsageChartBar: Rectangle" in src
    assert "onCopyRequested:" in src
    assert src.count("ChartBucketMouse {") == 3
    assert src.count("CostControlButton {") == 8
    assert src.count("UsageChartBar {") == 2
    assert src.count("activeFocusOnTab:") == 5

    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property int gridColumns: 0" in area
    assert "signal copyRequested()" in area
    assert "StandardKey.Copy" in area
    assert "Qt.Key_Up" in area and "Qt.Key_Down" in area

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "property Item costOpener: null" in full
    assert "function captureOpener(" in full
    assert "root.costOpener = captured.opener;" in full


def test_cost_popout_keyboard_navigation_and_copy(tmp_path):
    # Opens on Week tab -> Tab to Month tab -> Tab to the previous-period button -> Tab to Copy CSV
    # (Current and next are disabled on the current period) -> Tab once into week chart (single
    # roving Tab stop) -> Right to next bar -> Space expands breakdown -> Copy populates clipboard -> Tab leaves chart
    # straight to the close button.
    _, err = _render(
        tmp_path,
        "cost-keys",
        "component=CostPopout",
        "graphMode=week",
        "keys=Tab,Tab,Tab,Tab,ReportCost,Right,Space,Copy,ReportCost,Tab,ReportCost",
        strict=True,
    )
    states = [line.split(" ", 2)[2] for line in err.splitlines() if line.startswith("qml: costState ")]
    clips = [line.split(" ", 2)[2] for line in err.splitlines() if line.startswith("qml: clipboard ")]
    focus = [line.rsplit(" ", 1)[1] for line in err.splitlines() if line.startswith("qml: focus ")]
    assert len(states) == 3 and len(focus) == 3, err[-600:]
    # First ReportCost: landed on first week bar (collapsed, tipShown=true, keyNavigating=true).
    assert states[0] == "week||true|true", err[-600:]
    # Second ReportCost: moved right, Space expanded breakdown, Copy filled clipboardHelper.
    mode, expanded, tip_shown, key_nav = states[1].split("|")
    assert mode == "week" and expanded.startswith("w:") and tip_shown == "true" and key_nav == "true", err[-600:]
    assert len(clips) >= 2 and len(clips[1].strip()) > 0, err[-600:]
    # Third ReportCost: single Tab exited the 7-bar chart directly to the close button (different row).
    assert focus[2] != focus[1], err[-600:]


def test_cost_popout_month_grid_keyboard_navigation(tmp_path):
    # Month tab: Tab passes the previous-period and Copy CSV buttons, then enters the first
    # in-month cell; arrows move in 2D
    # across in-month cells skipping padding cells, Return toggles breakdown.
    _, err = _render(
        tmp_path,
        "cost-month-keys",
        "component=CostPopout",
        "graphMode=month",
        "keys=Tab,Tab,Tab,ReportCost,Right,Down,Return,ReportCost",
        strict=True,
    )
    states = [line.split(" ", 2)[2] for line in err.splitlines() if line.startswith("qml: costState ")]
    focus = [line.rsplit(" ", 1)[1] for line in err.splitlines() if line.startswith("qml: focus ")]
    assert len(states) == 2 and len(focus) == 2, err[-600:]
    assert states[0] == "month||true|true", err[-600:]
    mode, expanded, tip_shown, key_nav = states[1].split("|")
    assert mode == "month" and expanded.startswith("m:") and tip_shown == "true" and key_nav == "true", err[-600:]
    assert focus[1] != focus[0], err[-600:]


def test_cost_popout_escape_closes_the_flyout(tmp_path):
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen render test skipped")
    out = tmp_path / "cost-esc.png"
    proc = subprocess.run([qml6, "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}",
                           "component=CostPopout", "keys=Tab,Escape", f"out={out}"],
                          cwd=REPO, env=dict(os.environ, **SHOT_ENV), capture_output=True, text=True, timeout=120)
    if re.search(r"Could not load the Qt platform plugin|module \"QtTest\" is not installed", proc.stderr):
        pytest.skip(f"offscreen render unavailable here: {proc.stderr[-200:]}")
    assert "costDrawerOpen false" in proc.stderr, proc.stderr[-600:]
    assert not out.exists()


def test_month_calendar_labels_day_numbers_and_today_ring():
    """Static guard for Month tab header, day numbers, today ring, future dimming, and height mirror."""
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # Single-sourced costMonthHeaderHeight mirrored in both drawerHeightFor() and chartArea.
    assert re.search(r"readonly property int costMonthHeaderHeight\s*:\s*(?:root\.scaledPx\()?\d+\)?", full)
    drawer_fn = re.search(r"function drawerHeightFor\(\)\s*\{.*?\n    \}", full, re.S).group(0)
    assert 'root.costGraphMode === "month"' in drawer_fn and "root.costMonthHeaderHeight" in drawer_fn
    assert 'root.costGraphMode === "month" ? root.costMonthHeaderHeight : 0' in cost

    # Locale-aware month subtitle and cached localTodayIso evaluation (no direct nowTick in todayIsoDate).
    assert 'toLocaleDateString(Qt.locale(), "MMMM")' in full
    assert 'i18n("%1 · %2 tokens", monthName, total)' in full
    assert "property string localTodayIso: UIHelpers.localIsoDate(Date.now())" in full
    today_fn = re.search(r"function todayIsoDate\(\)\s*\{.*?\n    \}", full, re.S).group(0)
    assert "root.localTodayIso" in today_fn and "root.nowTick" not in today_fn

    # Past idle vs future differentiation in color, opacity, and tooltip text.
    assert 'i18n("Upcoming")' in full and 'i18n("No usage")' in full
    assert "root.neutralUsageColor(0.06)" in full and "root.neutralUsageColor(0.16)" in full

    # Sunday-first narrow weekday header aligned to monthCalendar width/cellW/spacing at fillFraction 0.96.
    assert "Locale.Sunday, Locale.Monday, Locale.Tuesday, Locale.Wednesday, Locale.Thursday, Locale.Friday, Locale.Saturday" in cost
    assert "Qt.locale().dayName(modelData, Locale.NarrowFormat)" in cost
    assert "readonly property real fillFraction: 0.96" in cost

    # Day numbers and 1.5px light border ring for today, with 700ms tooltip timer preserved.
    assert "root.monthCellDayText(monthCell.bucket)" in cost
    assert "root.monthCellIsToday(bucket)" in cost
    assert "border.width: 1.5" in cost
    assert "interval: 700" in cost


def _object_block_for_id(src: str, item_id: str) -> str:
    """Return the brace-delimited QML object block declaring ``id: <item_id>``."""
    m = re.search(rf"\bid\s*:\s*{re.escape(item_id)}\b", src)
    assert m, f"id: {item_id} not found"
    depth, open_brace = 0, m.start()
    while open_brace >= 0:
        ch = src[open_brace]
        if ch == "}":
            depth += 1
        elif ch == "{":
            if depth == 0:
                break
            depth -= 1
        open_brace -= 1
    assert open_brace >= 0, f"no enclosing block for id: {item_id}"
    depth, i = 1, open_brace + 1
    while i < len(src) and depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return src[open_brace + 1:i - 1]


def _layout_int(block: str, prop: str) -> int:
    m = re.search(rf"\bLayout\.{re.escape(prop)}\s*:\s*(?:[\w.]*scaledPx\()?(\d+)\)?\b", block)
    assert m, f"Layout.{prop} integer binding not found in block"
    return int(m.group(1))


def test_popout_close_buttons_and_toggles_meet_minimum_target_size():
    """WCAG 2.2 SC 2.5.8: interactive pointer targets must be at least 24x24 px with synced height mirrors."""
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    tab_bar = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    step_btn_path = UI / "components" / "StepTargetButton.qml"
    assert step_btn_path.is_file(), "StepTargetButton.qml must exist under ui/components/"
    step_btn = step_btn_path.read_text(encoding="utf-8")

    # Shared minimum pointer target constant in FullRepresentation.qml.
    min_target_m = re.search(r"readonly\s+property\s+int\s+minPointerTargetSize\s*:\s*(\d+)", full)
    assert min_target_m, "FullRepresentation.qml must define readonly property int minPointerTargetSize"
    min_target = int(min_target_m.group(1))
    assert min_target >= 24, f"minPointerTargetSize ({min_target}) < 24"

    # Close buttons: shared PopoutCloseButton component owns the 24x24 minimum size
    # and is used by both CostPopout and SettingsPopout.
    close_btn_path = UI / "components" / "PopoutCloseButton.qml"
    assert close_btn_path.is_file(), "PopoutCloseButton.qml must exist under ui/components/"
    close_btn = close_btn_path.read_text(encoding="utf-8")
    assert _layout_int(close_btn, "preferredWidth") >= min_target, f"PopoutCloseButton width < {min_target}"
    assert _layout_int(close_btn, "preferredHeight") >= min_target, f"PopoutCloseButton height < {min_target}"
    for name, src, btn_id in [
        ("CostPopout close button", cost, "closeCostDrawerButton"),
        ("SettingsPopout close button", settings, "closeSettingsButton"),
    ]:
        assert re.search(rf"PopoutCloseButton\s*\{{\s*id\s*:\s*{btn_id}\b", src), (
            f"{name}: PopoutCloseButton ({btn_id}) missing"
        )

    # Shared ToggleSwitch component enforces 24 px defaults and Layout minimums.
    toggle_comp = _qml_block(settings, r"component\s+ToggleSwitch\s*:\s*Rectangle")
    impl_w = re.search(r"\bimplicitWidth\s*:\s*(\d+)\b", toggle_comp)
    assert impl_w and int(impl_w.group(1)) >= min_target, "ToggleSwitch implicitWidth must be >= 24"
    assert re.search(r"\bimplicitHeight\s*:\s*settingsPopout\.root\.minPointerTargetSize\b", toggle_comp)
    assert re.search(r"\bLayout\.minimumWidth\s*:\s*settingsPopout\.root\.minPointerTargetSize\b", toggle_comp)
    assert re.search(r"\bLayout\.minimumHeight\s*:\s*settingsPopout\.root\.minPointerTargetSize\b", toggle_comp)

    # SettingsPopout toggles: ToggleRow must size its ToggleSwitch to at least 24x24 px,
    # and notifToggle, resetAlertsToggle, pulseToggle, and signInToggle must all use ToggleRow without shrinking below 24 px.
    _, _, toggle_row_body = _inline_component_block(settings, "ToggleRow")
    switch_block = _qml_block(toggle_row_body, r"ToggleSwitch\s*\{")
    assert _layout_int(toggle_row_body, "preferredHeight") >= min_target, f"ToggleRow height < {min_target}"
    assert _layout_int(switch_block, "preferredWidth") >= min_target, f"ToggleRow ToggleSwitch width < {min_target}"
    assert _layout_int(switch_block, "preferredHeight") >= min_target, f"ToggleRow ToggleSwitch height < {min_target}"

    for toggle_id in ("notifToggle", "resetAlertsToggle", "pulseToggle", "signInToggle"):
        block = _qml_block(settings, rf"ToggleRow\s*\{{\s*id:\s*{re.escape(toggle_id)}\b")
        for height in re.findall(r"\b(?:Layout\.preferredHeight|implicitHeight|height)\s*:\s*(\d+)\b", block):
            assert int(height) >= min_target, f"{toggle_id} shrinks height to {height} (< {min_target})"

    # Shared StepTargetButton component enforces 24 px minimum dimensions (Technique C42)
    # and wraps ActivateArea with Accessible.Button semantics.
    assert re.search(r"\bimplicitWidth\s*:\s*root\.minPointerTargetSize\b", step_btn)
    assert re.search(r"\bimplicitHeight\s*:\s*root\.minPointerTargetSize\b", step_btn)
    assert re.search(r"\bLayout\.minimumWidth\s*:\s*root\.minPointerTargetSize\b", step_btn)
    assert re.search(r"\bLayout\.minimumHeight\s*:\s*root\.minPointerTargetSize\b", step_btn)
    assert "ActivateArea {" in step_btn, "StepTargetButton must wrap ActivateArea"
    assert "Accessible.role: Accessible.Button" in step_btn
    assert "Accessible.name: btn.accessibleName" in step_btn

    # Provider reorder buttons in SettingsPopout.qml: paired StepTargetButton controls inside
    # the 4-column Flow tile (showProvidersRepeater), each >= 24x24 px with 3 px spacing.
    show_m = re.search(r"id\s*:\s*showProvidersRepeater\b", settings)
    assert show_m, "showProvidersRepeater not found in SettingsPopout.qml"
    container_matches = list(re.finditer(r"\b(Row|Flow)\s*\{", settings[:show_m.start()]))
    assert container_matches and container_matches[-1].group(1) == "Flow", (
        "provider tiles must sit in a 4-column Flow container"
    )
    prov_tile = _object_block_for_id(settings, "provTile")
    assert re.search(r"\bwidth\s*:\s*settingsPopout\.chipWidth\(\s*4\s*,\s*\d+\s*,\s*6\s*\)", prov_tile), (
        "provTile must size via settingsPopout.chipWidth(4, ..., 6)"
    )
    pair_row = _object_block_for_id(prov_tile, "reorderPairRow")
    assert re.search(r"\bvisible\s*:\s*provTile\.showReorderPair\b", pair_row)
    assert re.search(r"\bspacing\s*:\s*3\b", pair_row)
    for btn_id in ("moveLeftBtn", "moveRightBtn"):
        assert re.search(rf"\bStepTargetButton\s*\{{\s*id:\s*{btn_id}\b", pair_row), (
            f"{btn_id} must be a StepTargetButton inside reorderPairRow"
        )
        btn_block = _object_block_for_id(pair_row, btn_id)
        assert re.search(r"\bwidth\s*:\s*\(provTile\.width\s*-\s*3\)\s*/\s*2\b", btn_block)
        assert re.search(r"\bheight\s*:\s*root\.minPointerTargetSize\b", btn_block)
    settings_w_m = re.search(r"readonly\s+property\s+real\s+settingsWidth\s*:[^\n]*\b(?:scaledPx\()?(\d+)\)?", full)
    assert settings_w_m
    settings_w = int(settings_w_m.group(1))
    tile_w = (settings_w - 28 - 6 * 3) / 4
    reorder_w = (tile_w - 3) / 2
    assert reorder_w >= min_target, f"provider reorder button width ({reorder_w:.2f}) < {min_target}"
    # Also holds at the 300px compact card floor (63.5px tile -> 30.25px per arrow).
    compact_reorder_w = ((300 - 28 - 6 * 3) / 4 - 3) / 2
    assert compact_reorder_w >= min_target

    # ProviderTabBar.qml overflow scroll chevrons: docked StepTargetButton controls (>= 24x24 px)
    # in a horizontal RowLayout outside tabFlickable with 4 px spacing and zero z: 2 overlay.
    assert "z: 2" not in tab_bar, "ProviderTabBar chevrons must not overlay tabFlickable with z: 2"
    dock_layout = _object_block_for_id(tab_bar, "dockLayout")
    assert re.search(r"\bRowLayout\s*\{\s*id:\s*dockLayout\b", tab_bar)
    assert re.search(r"\bspacing\s*:\s*providerDock\.overflows\s*\?\s*4\s*:\s*0\b", dock_layout)
    assert "root.switcherOuterPadding()" in dock_layout
    left_pos = dock_layout.index("id: leftChevron")
    flick_pos = dock_layout.index("id: tabFlickable")
    right_pos = dock_layout.index("id: rightChevron")
    assert left_pos < flick_pos < right_pos, "chevrons must flank tabFlickable in dockLayout"
    for chevron_id, can_scroll_prop in (("leftChevron", "canScrollLeft"), ("rightChevron", "canScrollRight")):
        assert re.search(rf"\bStepTargetButton\s*\{{\s*id:\s*{chevron_id}\b", dock_layout), (
            f"{chevron_id} must be a StepTargetButton inside dockLayout"
        )
        ch_block = _object_block_for_id(dock_layout, chevron_id)
        assert re.search(
            r"\bLayout\.preferredWidth\s*:\s*Math\.max\(\s*root\.minPointerTargetSize\s*,\s*root\.scaledPx\(\s*24\s*\)\s*\)",
            ch_block,
        )
        assert _layout_int(ch_block, "preferredHeight") >= min_target
        assert re.search(r"\bvisible\s*:\s*providerDock\.overflows\b", ch_block)
        assert re.search(rf"\bcontrolEnabled\s*:\s*providerDock\.{can_scroll_prop}\b", ch_block)
    flick_block = _object_block_for_id(dock_layout, "tabFlickable")
    assert "Layout.fillWidth: true" in flick_block
    assert "clip: true" in flick_block

    # Degraded banner strip + degradedActionButton target size and popupChromeHeight mirror.
    strip_m = re.search(r"readonly\s+property\s+int\s+degradedBannerStripHeight\s*:\s*(?:root\.scaledPx\()?(\d+)\)?", full)
    assert strip_m and int(strip_m.group(1)) >= min_target + 8, (
        "degradedBannerStripHeight must be >= 32 px to pad the 24 px action pill"
    )
    assert re.search(
        r"readonly\s+property\s+int\s+degradedBannerHeight\s*:\s*\(root\.degradedBannerExpanded\s*\?\s*root\.degradedBannerExpandedHeight\s*:\s*root\.degradedBannerStripHeight\)\s*\+\s*8\b",
        full,
    ), "degradedBannerHeight must bind root.degradedBannerStripHeight (when collapsed) + 8"
    assert re.search(
        r"readonly\s+property\s+real\s+popupChromeHeight\s*:[^\n]*root\.actionFooterHeight\(\)[^\n]*root\.degradedText\(\)\.length\s*>\s*0\s*\?\s*root\.degradedBannerHeight\s*:\s*0",
        full,
    ), "popupChromeHeight must mirror actionFooterHeight() and degradedBannerHeight"
    degraded_banner = _object_block_for_id(full, "degradedBanner")
    assert re.search(
        r"Layout\.preferredHeight\s*:\s*visible\s*\?\s*\(root\.degradedBannerExpanded\s*\?\s*root\.degradedBannerExpandedHeight\s*:\s*root\.degradedBannerStripHeight\)\s*:\s*0\b",
        degraded_banner,
    ), "degradedBanner Layout.preferredHeight must bind root.degradedBannerStripHeight when collapsed"
    degraded_btn = _object_block_for_id(full, "degradedActionButton")
    assert re.search(r"Layout\.preferredHeight\s*:\s*(?:root\.scaledPx\()?\broot\.minPointerTargetSize\b\)?", degraded_btn)
    assert re.search(
        r"Layout\.preferredWidth\s*:\s*Math\.max\(\s*(?:root\.scaledPx\()?\broot\.minPointerTargetSize\b\)?\s*,\s*degradedActionText\.implicitWidth\s*\+\s*16\s*\)",
        degraded_btn,
    )
    assert re.search(r"\bradius\s*:\s*12\b", degraded_btn)

    # All-AI breakdown rows: >= 24 px height mirrored through allAiBreakdownHeight() and actionFooterHeight().
    row_h_m = re.search(
        r"readonly\s+property\s+int\s+allAiBreakdownRowHeight\s*:\s*(?:root\.scaledPx\()?(root\.minPointerTargetSize|\d+)\)?\b",
        full,
    )
    assert row_h_m, "allAiBreakdownRowHeight not found in FullRepresentation.qml"
    row_h = min_target if row_h_m.group(1) == "root.minPointerTargetSize" else int(row_h_m.group(1))
    assert row_h >= min_target, f"allAiBreakdownRowHeight ({row_h}) < {min_target}"
    entry_row = _object_block_for_id(footer, "entryRow")
    assert re.search(r"\bheight\s*:\s*actionFooter\.root\.allAiBreakdownRowHeight\b", entry_row)
    breakdown_fn = re.search(r"function\s+allAiBreakdownHeight\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert breakdown_fn and "entries.length * root.allAiBreakdownRowHeight + root.allAiBreakdownPadding" in breakdown_fn.group(1)
    footer_fn = re.search(r"function\s+actionFooterHeight\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert footer_fn and "root.allAiSectionHeight()" in footer_fn.group(1)


def test_day_mode_hour_stepper_targets_and_height_mirror():
    """Day mode provides 24px+ equivalent stepper controls and mirrors their height in drawerHeightFor()."""
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    assert 'import "components"' in cost

    stepper = _object_block_for_id(cost, "hourStepperRow")
    assert 'visible: root.costGraphMode === "day"' in stepper
    assert "Layout.preferredHeight: root.costHourControlHeight" in stepper

    control_comp = re.search(r"component\s+CostControlButton\s*:\s*Rectangle\s*\{(.*?)\n    \}", cost, re.S)
    assert control_comp, "CostControlButton inline component not found in CostPopout.qml"
    control_body = control_comp.group(1)
    assert _layout_int(control_body, "preferredHeight") >= 24, "CostControlButton height < 24"
    default_w_m = re.search(r"\bproperty\s+int\s+minButtonWidth\s*:\s*(\d+)\b", control_body)
    assert default_w_m and int(default_w_m.group(1)) >= 24, "CostControlButton default minButtonWidth < 24"
    assert "ActivateArea {" in control_body, "CostControlButton must use ActivateArea"
    assert "Accessible.role: Accessible.Button" in control_body, "CostControlButton missing Accessible.role"
    assert "Accessible.name:" in control_body, "CostControlButton missing Accessible.name"
    assert "Accessible.description:" in control_body, "CostControlButton missing Accessible.description"
    assert "textFormat: Text.PlainText" in control_body, "CostControlButton Text must pin textFormat: Text.PlainText"

    default_btn_w = int(default_w_m.group(1))
    for btn_id in ("prevHourButton", "inspectHourButton", "nextHourButton", "copyHourButton"):
        assert re.search(rf"CostControlButton\s*\{{[^{{}}]*\bid\s*:\s*{btn_id}\b", stepper, re.S), (
            f"{btn_id} must be a CostControlButton instance"
        )
        btn = _object_block_for_id(cost, btn_id)
        min_w_m = re.search(r"\bminButtonWidth\s*:\s*(\d+)\b", btn)
        btn_w = int(min_w_m.group(1)) if min_w_m else default_btn_w
        assert btn_w >= 24, f"{btn_id} width ({btn_w}) < 24"
        assert "accessibleName:" in btn, f"{btn_id} missing accessibleName"
        assert "accessibleDescription:" in btn, f"{btn_id} missing accessibleDescription"

    inspect_btn = _object_block_for_id(cost, "inspectHourButton")
    assert "Layout.fillWidth: true" in inspect_btn
    assert _layout_int(inspect_btn, "minimumWidth") >= 24
    assert "elideLabel: true" in inspect_btn

    # Tab-switch cleanup prevents a Day-mode stepper tooltip from lingering on Week/Month tabs.
    mode_changed = re.search(r"function\s+onCostGraphModeChanged\s*\(\)\s*\{([^}]*)\}", cost, re.S)
    assert mode_changed, "CostPopout must handle onCostGraphModeChanged"
    assert "chartArea.clearTip()" in mode_changed.group(1)
    clear_tip = re.search(r"function\s+clearTip\s*\(\)\s*\{([^}]*)\}", cost, re.S)
    assert clear_tip and "chartArea.tipShown = false" in clear_tip.group(1)
    assert 'chartArea.expandedKey = ""' in clear_tip.group(1)

    # FullRepresentation height mirror must include costHourControlHeight in Day mode.
    prop = re.search(r"readonly\s+property\s+int\s+costHourControlHeight\s*:\s*(?:root\.scaledPx\()?(\d+)\)?", full)
    assert prop and int(prop.group(1)) >= 24, "FullRepresentation must define costHourControlHeight >= 24"
    drawer_fn = re.search(r"function\s+drawerHeightFor\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert drawer_fn, "drawerHeightFor() not found"
    assert re.search(
        r'if\s*\(\s*root\.costGraphMode\s*===\s*"day"\s*\)\s*h\s*\+=\s*root\.costHourControlHeight\s*\+\s*10\s*;',
        drawer_fn.group(1),
    ), "drawerHeightFor() must add root.costHourControlHeight + 10 in Day mode"



def _qml_block(src: str, marker: str) -> str:
    m = re.search(marker, src)
    assert m, f"block not found for {marker}"
    brace = src.index("{", m.start())
    depth, i = 1, brace + 1
    while i < len(src) and depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return src[brace:i]


def test_custom_budget_editor_morphs_in_place_and_validates():
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    chip = _qml_block(src, r"OptionChip\s*\{\s*id:\s*customBudgetChip\b")
    editor = _qml_block(src, r"RowLayout\s*\{\s*id:\s*budgetEditorRow\b")
    field = _qml_block(src, r"AccessibleTextField\s*\{\s*id:\s*budgetField\b")
    err_text = _qml_block(src, r"Text\s*\{\s*id:\s*budgetErrorText\b")

    assert "visible: !settingsPopout.budgetEditing" in chip
    assert "visible: settingsPopout.budgetEditing" in editor
    assert "budgetEditing || settingsPopout.budgetIsCustom" not in src

    assert not re.search(r"^\s*text\s*:", field, re.M), "budgetField must not bind text declaratively"
    assert "onActiveFocusChanged" not in field, "focus loss must not auto-commit partial input"
    assert "Keys.onEscapePressed" in field and "cancelBudgetEdit()" in field and "event.accepted = true" in field
    assert "onTextEdited: settingsPopout.budgetError = \"\"" in field
    assert "UIHelpers.parseLocaleAmount" in field
    assert "settingsPopout.budgetError = i18n(" in field

    assert "function startBudgetEdit()" in src
    assert "function cancelBudgetEdit()" in src
    assert "customBudgetChip.takeFocus()" in _qml_block(src, r"function\s+cancelBudgetEdit\s*\(\)")
    assert "settingsPopout.budgetError = \"\"" in _qml_block(src, r"onVisibleChanged\s*:")
    assert "textFormat: Text.PlainText" in err_text and "root.dangerColor()" in err_text


def test_custom_budget_editor_controls_have_accessibility_metadata():
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    field = _qml_block(src, r"AccessibleTextField\s*\{\s*id:\s*budgetField\b")
    apply_btn = _qml_block(src, r"OptionChip\s*\{\s*id:\s*budgetApplyButton\b")
    cancel_btn = _qml_block(src, r"OptionChip\s*\{\s*id:\s*budgetCancelButton\b")
    chip = _qml_block(src, r"component\s+OptionChip\s*:")

    assert "accessibleName: i18n(" in field
    assert "accessibleDescription: i18n(" in field
    assert "placeholderText: i18n(" in field
    assert "Accessible.description: chip.accessibleDescription" in chip

    for block in (apply_btn, cancel_btn):
        assert "accessibleRole: Accessible.Button" in block
        assert "accessibleName: i18n(" in block
        assert "accessibleDescription: i18n(" in block


def test_activate_area_supports_panel_safe_options():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property bool stepWithArrows: true" in area
    assert "property bool focusOnPress: true" in area
    assert "property bool keyboardOnlyRing: false" in area
    assert "if (area.focusOnPress)" in area
    assert "area.stepWithArrows &&" in area
    assert "mouse.button === Qt.LeftButton" in area


def test_compact_representation_uses_activate_area_for_keyboard_and_a11y():
    src = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    assert 'import "components"' in src
    assert not re.search(r"\bMouseArea\s*\{", src)
    assert src.count("ActivateArea {") == 1
    assert "stepWithArrows: false" in src
    assert "focusOnPress: false" in src
    assert "keyboardOnlyRing: true" in src
    assert "acceptedButtons: Qt.LeftButton | Qt.MiddleButton" in src
    assert "onActivated: root.toggleRequested()" in src
    assert "Qt.Key_PageUp" in src and "Qt.Key_Up" in src
    assert "Qt.Key_PageDown" in src and "Qt.Key_Down" in src
    assert "!root.vertical" in src
    assert "root.cycleModeRequested(1)" in src and "root.cycleModeRequested(-1)" in src
    # Accessible.* must live on the focusable ActivateArea, not on the non-focusable root Item.
    before_area, after_area = src.split("ActivateArea {", 1)
    assert "Accessible.role:" not in before_area
    assert "Accessible.role: Accessible.Button" in after_area
    assert "Accessible.name:" in after_area
    assert "Accessible.description:" in after_area
    assert "root.panelModeLabel()" in after_area


def test_empty_state_section_uses_activate_area_for_link_and_buttons():
    src = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:HoverHandler|TapHandler)\s*\{", src)
    for area_id in ("emptyStateLinkArea", "actionMouse", "compactHideTabMouse", "fullHideTabMouse"):
        assert re.search(rf"ActivateArea\s*\{{\s*id:\s*{area_id}\b", src), area_id
    assert "enabled: emptyStateText.isLink" in src
    assert "visible: emptyStateText.isLink" in src
    assert "activeFocusOnTab: emptyStateText.isLink" in src
    assert "emptyStateLinkArea.containsMouse || emptyStateLinkArea.keyboardFocused" in src
    assert "onActivated: root.openExternalUrlSafe(emptyStateText.actionUrl)" in src
    assert "Accessible.role: Accessible.Link" in src
    assert "Accessible.role: Accessible.StaticText" in src
    assert "root.triggerRecoveryAction(actionButton.modelData)" in src
    assert "Qt.openUrlExternally" not in src


def test_empty_state_link_is_always_underlined_at_rest():
    """WCAG 2.2 SC 1.4.1 / F73 / G182: sign-in links must be underlined at rest, not only on hover/focus."""
    src = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    text_block = _qml_block(src, r"Text\s*\{\s*id:\s*emptyStateText\b")
    underline_lines = [
        line.strip()
        for line in text_block.splitlines()
        if "font.underline:" in line.split("//", 1)[0]
    ]
    assert underline_lines == ["font.underline: isLink"], underline_lines
    assert "containsMouse" not in underline_lines[0]
    assert "keyboardFocused" not in underline_lines[0]
    assert (
        "font.weight: isLink && (emptyStateLinkArea.containsMouse || emptyStateLinkArea.keyboardFocused)"
        " ? Font.Medium : Font.Normal"
    ) in text_block


def test_action_footer_uses_activate_area_for_all_controls():
    src = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", src)
    assert src.count("ActivateArea {") == 4
    for area_id in ("allAiMouse", "entryMouse", "quickActionMouse", "actionMouse"):
        assert re.search(rf"ActivateArea\s*\{{\s*id:\s*{area_id}\b", src), area_id
    assert src.count("stepWithArrows: false") == 3
    assert src.count("focusOnPress: false") == 4
    assert src.count("keyboardOnlyRing: true") == 4
    assert src.count("coordinator: root.tooltipCoordinator") == 2
    assert "Qt.Key_Escape" not in src


def _run_qml_probe(tmp_path, name, qml_source):
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen QML test skipped")
    script = tmp_path / f"{name}.qml"
    script.write_text(qml_source, encoding="utf-8")
    # Fail fast when a probe throws an uncaught QML JS exception: Qt keeps the event loop
    # alive after an unhandled Timer error instead of exiting, which otherwise stalls until
    # pytest's 30 s timeout kills the worker.
    proc = subprocess.Popen(
        [qml6, str(script)],
        cwd=REPO,
        env=dict(os.environ, **SHOT_ENV),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    lines: list[str] = []
    timed_out = False

    def _kill_on_timeout():
        nonlocal timed_out
        timed_out = True
        if proc.poll() is None:
            proc.kill()

    watchdog = threading.Timer(60.0, _kill_on_timeout)
    watchdog.daemon = True
    watchdog.start()
    assert proc.stderr is not None
    try:
        for line in proc.stderr:
            lines.append(line)
            if "TypeError" in line or "ReferenceError" in line:
                proc.terminate()
                break
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        try:
            lines.append(proc.stderr.read())
        except Exception:
            pass
        try:
            proc.stderr.close()
        except Exception:
            pass
    if timed_out:
        raise subprocess.TimeoutExpired(proc.args, 60.0, stderr="".join(lines))
    stderr = "".join(lines)
    if re.search(r"Could not load the Qt platform plugin|module \"QtTest\" is not installed", stderr):
        pytest.skip(f"offscreen QtTest unavailable here: {stderr[-200:]}")
    assert "TypeError" not in stderr and "ReferenceError" not in stderr, stderr[-800:]
    assert proc.returncode == 0, stderr[-800:]
    return stderr


def test_compact_representation_keyboard_activation_and_mode_cycling(tmp_path):
    ui_url = UI.resolve().as_uri()
    err = _run_qml_probe(tmp_path, "compact_keys", f"""
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.core as PlasmaCore
import "{ui_url}" as UI

Window {{
    id: win
    width: 120; height: 60; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}
    TestEvent {{ id: ev }}

    Item {{
        id: panelHost
        anchors.fill: parent
        Keys.onPressed: (event) => {{
            console.log("parentKey " + event.key);
            event.accepted = true;
        }}
        UI.CompactRepresentation {{
            id: compact
            anchors.centerIn: parent
            width: 36; height: 24
            selectedProvider: "claude"
            telemetry: ({{
                "config": {{ "panelDisplayMode": "percent" }},
                "providers": {{ "claude": {{ "label": "Claude", "status": "ok", "limits": [{{ "percent": 42 }}] }} }}
            }})
            onToggleRequested: console.log("toggleRequested")
            onCycleModeRequested: (dir) => console.log("cycleModeRequested " + dir)
        }}
    }}

    Timer {{
        interval: 200; running: true; repeat: false
        onTriggered: {{
            let area = null;
            for (let i = 0; i < compact.children.length; ++i) {{
                if (compact.children[i].ringShown !== undefined)
                    area = compact.children[i];
            }}
            ev.mouseClick(compact, compact.width / 2, compact.height / 2, Qt.LeftButton, Qt.NoModifier, 0);
            console.log("afterClick ringShown=" + area.ringShown + " focus=" + area.activeFocus);
            area.forceActiveFocus(Qt.TabFocusReason);
            console.log("afterTab ringShown=" + area.ringShown + " focus=" + area.activeFocus);
            ev.keyClick(Qt.Key_Return, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Up, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_PageUp, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Down, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_PageDown, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Left, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Right, Qt.NoModifier, 0);
            compact.vertical = true;
            ev.keyClick(Qt.Key_Up, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Down, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_PageUp, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_PageDown, Qt.NoModifier, 0);
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "afterClick ringShown=false focus=false" in err, err
    assert "afterTab ringShown=true focus=true" in err, err
    assert err.count("toggleRequested") == 3, err
    cycles = [line.rsplit(" ", 1)[1] for line in err.splitlines() if "cycleModeRequested " in line]
    # Horizontal panels cycle on Up/PageUp/Down/PageDown; a vertical panel always shows bars, so
    # those keys go to the panel along with Left/Right.
    assert cycles == ["1", "1", "-1", "-1"], err
    parent_keys = [line.rsplit(" ", 1)[1] for line in err.splitlines() if "parentKey " in line]
    assert len(parent_keys) == 6, err


def test_empty_state_link_keyboard_activation_and_non_link_skip(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "empty_state_keys", f"""
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.core as PlasmaCore
import "{comp_url}" as Comp

Window {{
    id: win
    width: 320; height: 200; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}
    TestEvent {{ id: ev }}

    QtObject {{
        id: stubRoot
        property string actionUrl: "https://example.com/signin"
        property string uiFont: "sans-serif"
        property string selectedProvider: "gemini"
        function emptyStateMode() {{ return "full"; }}
        function emptyStateCompactHeight() {{ return 50; }}
        function providerActionUrl() {{ return actionUrl; }}
        function accentColor() {{ return "#4285f4"; }}
        function mutedTextColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function overlayColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function buttonFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function selectedFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function warningColor() {{ return "#e0a23c"; }}
        function dangerColor() {{ return "#ff665d"; }}
        function primaryTextColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function emptyStateHint() {{ return ""; }}
        function emptyStateMessage() {{ return "Sign in to Gemini"; }}
        function emptyStateShowsSignIn() {{ return false; }}
        function emptyStateRecoveryActions() {{ return []; }}
        function emptyStateShowsChangeProfile() {{ return false; }}
        function emptyStateShowsHideTab() {{ return false; }}
        function emptyStateShowsStatusLineSetup() {{ return false; }}
        function emptyStateActionLabel() {{ return ""; }}
        function emptyStateActionAccessibleName() {{ return ""; }}
        function triggerRecoveryAction() {{}}
        function accentTextColor() {{ return "#4285f4"; }}
        function tabLabel(key) {{ return key; }}
        property bool loading: false
        function providerLoginSite() {{ return "gemini.google.com"; }}
        function providerLoginUrl() {{ return "https://gemini.google.com"; }}
        function openExternalUrlSafe(url) {{ console.log("openExternalUrlSafe " + url); }}
        function unlockWalletRequested() {{}}
    }}

    Comp.EmptyStateSection {{
        id: section
        anchors.fill: parent
        root: stubRoot
        availableHeight: 180
    }}

    Timer {{
        interval: 200; running: true; repeat: false
        onTriggered: {{
            const txt = section.children[0];
            let linkArea = null;
            for (let i = 0; i < txt.children.length; ++i) {{
                if (txt.children[i].ringShown !== undefined)
                    linkArea = txt.children[i];
            }}
            linkArea.forceActiveFocus(Qt.TabFocusReason);
            console.log("linkFocus ring=" + linkArea.ringShown + " underline=" + txt.font.underline
                        + " role=" + (linkArea.Accessible.role === Accessible.Link));
            ev.keyClick(Qt.Key_Return, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            // Qt refuses activeFocusOnTab=false on the item that holds active focus.
            linkArea.focus = false;
            stubRoot.actionUrl = "";
            console.log("noLink tab=" + linkArea.activeFocusOnTab + " visible=" + linkArea.visible
                        + " staticRole=" + (txt.Accessible.role === Accessible.StaticText));
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "linkFocus ring=true underline=true role=true" in err, err
    assert err.count("openExternalUrlSafe https://example.com/signin") == 2, err
    assert "noLink tab=false visible=false staticRole=true" in err, err


def test_no_unscaled_font_pixel_size_literals_in_ui():
    """WCAG 2.2 SC 1.4.4: every QML font size under contents/ui/ must scale with system font."""
    offenders = []
    pattern = re.compile(r"\b(?:font\.pixelSize|fontPixelSize|labelPixelSize)\s*:\s*\d+\b")
    for path in sorted(UI.rglob("*.qml")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.split("//", 1)[0]
            if pattern.search(stripped):
                offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()}")
    assert not offenders, (
        "Hardcoded pixel font sizes ignore Plasma system font scaling; wrap in scaledPx():\n"
        + "\n".join(offenders)
    )


def test_no_unscaled_chip_height_literals_in_ui():
    """WCAG 2.2 SC 1.4.4: every QML chipHeight under contents/ui/ must scale with system font."""
    offenders = []
    pattern = re.compile(r"\bchipHeight\s*:\s*\d+\b")
    for path in sorted(UI.rglob("*.qml")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.split("//", 1)[0]
            if pattern.search(stripped):
                offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()}")
    assert not offenders, (
        "Hardcoded chipHeight literals ignore Plasma system font scaling; wrap in scaledPx():\n"
        + "\n".join(offenders)
    )


def test_format_text_scale_and_scaled_px():
    """Unit-test Fmt.textScale() and Fmt.scaledPx() clamping, fallback, and 100% identity."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    fmt_js = (UI / "lib" / "format.js").read_text(encoding="utf-8")
    # Strip QML-only `.pragma library` directive before evaluating in Node.
    cleaned = "\n".join(line for line in fmt_js.splitlines() if not line.strip().startswith(".pragma"))
    script = cleaned + """
const assert = require("assert");
// Baseline 10pt -> 1.0
assert.strictEqual(textScale(10, 0), 1.0);
// 15pt -> 1.5, 20pt -> 2.0
assert.strictEqual(textScale(15, 0), 1.5);
assert.strictEqual(textScale(20, 0), 2.0);
// Clamped to [1.0, 2.0]
assert.strictEqual(textScale(6, 0), 1.0);
assert.strictEqual(textScale(25, 0), 2.0);
// Pixel-size fallback when pointSize <= 0 (13.333px baseline -> 1.0, 26.666px -> 2.0)
assert.strictEqual(textScale(0, 13.333333), 1.0);
assert.ok(Math.abs(textScale(-1, 20.0) - 1.5) < 0.01);
assert.strictEqual(textScale(0, 40), 2.0);
// Invalid / missing values fall back safely to 1.0
assert.strictEqual(textScale(NaN, NaN), 1.0);
assert.strictEqual(textScale(undefined, undefined), 1.0);
assert.strictEqual(textScale(0, 0), 1.0);
// scaledPx preserves exact integers at 1.0 and scales proportionally up to 2.0
assert.strictEqual(scaledPx(12, 1.0), 12);
assert.strictEqual(scaledPx(11, 1.0), 11);
assert.strictEqual(scaledPx(12, 1.5), 18);
assert.strictEqual(scaledPx(11, 1.5), 17);
assert.strictEqual(scaledPx(12, 2.0), 24);
assert.strictEqual(scaledPx(10, 2.5), 20);
assert.strictEqual(scaledPx(10, 0.5), 10);
assert.strictEqual(scaledPx(0, 2.0), 0);
console.log("OK");
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "OK"


def test_system_font_scaling_static_invariants():
    """Verify reactive textScale wiring, responsive chip wrapping, and CostPopout scroll fallback."""
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    field = (UI / "components" / "AccessibleTextField.qml").read_text(encoding="utf-8")

    for name, src in (("FullRepresentation.qml", full), ("CompactRepresentation.qml", compact)):
        assert "FontMetrics {" in src, f"{name} missing FontMetrics fallback"
        assert "Qt.application.font.pointSize" in src, f"{name} must react to Qt.application.font.pointSize"
        assert "readonly property real textScale:" in src, f"{name} missing textScale property"
        assert "function scaledPx(" in src, f"{name} missing scaledPx() helper"

    # SettingsPopout wraps multi-chip rows with Flow + chipWidth() and scales AccessibleTextField.
    assert "function chipWidth(" in settings
    assert "Flow {" in settings
    assert "textScale: root.textScale" in settings

    # OptionChip defaults to elision with horizontal padding and tooltip on truncation.
    option_chip = _qml_block(settings, r"component\s+OptionChip\s*:\s*Rectangle\s*\{")
    assert "property bool elideLabel: true" in option_chip
    assert "Math.max(0, parent.width - 8)" in option_chip
    assert "PlainToolTip {" in option_chip
    assert "chipLabel.truncated" in option_chip
    assert "coordinator: settingsPopout.tooltipCoordinator" in option_chip

    # provTile, browserProfileProviderRow, and manualCookieActionsRow wrap responsively.
    prov_tile = _object_block_for_id(settings, "provTile")
    assert "settingsPopout.chipWidth(" in prov_tile

    bp_prov_row = _qml_block(settings, r"Flow\s*\{\s*id:\s*browserProfileProviderRow\b")
    assert "delegate: OptionChip {" in bp_prov_row
    assert "settingsPopout.chipWidth(" in bp_prov_row

    cookie_actions = _qml_block(settings, r"Flow\s*\{\s*id:\s*manualCookieActionsRow\b")
    assert "id: manualCookieSaveButton" in cookie_actions
    assert "id: manualCookieCancelButton" in cookie_actions
    assert "id: manualCookieClearButton" in cookie_actions

    # CostPopout caps height to available screen height, wraps content in a Flickable,
    # and wraps breakdownHeaderRow in a Flow whose height follows implicitHeight.
    assert "id: costScroller" in cost
    assert "Screen.desktopAvailableHeight" in cost
    assert "OverlayScrollBar {" in cost
    assert "flickable: costScroller" in cost
    breakdown_flow = _qml_block(cost, r"Flow\s*\{\s*id:\s*breakdownHeaderRow\b")
    assert "Layout.preferredHeight: Math.max(root.costModelHeaderHeight, implicitHeight)" in breakdown_flow

    # AccessibleTextField scales typography, inner padding, and implicitHeight with textScale.
    assert "property real textScale: 1.0" in field
    assert "Fmt.scaledPx(" in field


def test_offscreen_render_at_200_percent_font_scale(tmp_path):
    """Render FullRepresentation, CompactRepresentation, CostPopout, and SettingsPopout at 20pt (200%)."""
    qml6 = shutil.which("qml6")
    if qml6 is None or os.environ.get("CI"):
        pytest.skip("qml6/QtQuick not available; offscreen render test skipped")

    xdg_200 = tmp_path / "xdg-config-200"
    xdg_200.mkdir()
    base_kdeglobals = (REPO / "tools" / "preview" / "xdg-config" / "kdeglobals").read_text(encoding="utf-8")
    scaled_kdeglobals = re.sub(
        r"^font=Noto Sans,10,",
        "font=Noto Sans,20,",
        base_kdeglobals,
        flags=re.M,
    )
    assert "font=Noto Sans,20," in scaled_kdeglobals
    (xdg_200 / "kdeglobals").write_text(scaled_kdeglobals, encoding="utf-8")

    env = dict(os.environ, **SHOT_ENV)
    env["XDG_CONFIG_HOME"] = str(xdg_200)

    cases = [
        ("widget-claude-200", ["provider=claude"]),
        ("panel-cost-200", ["component=CompactRepresentation", "panelMode=cost"]),
        ("cost-week-200", ["component=CostPopout", "graphMode=week"]),
        ("settings-200", ["component=SettingsPopout"]),
    ]

    def _run_case(case):
        name, extra_args = case
        out = tmp_path / f"{name}.png"
        proc = subprocess.run(
            [qml6, "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}", *extra_args, f"out={out}"],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=25,
        )
        return name, out, proc

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cases)) as pool:
        results = list(pool.map(_run_case, cases))

    for name, out, proc in results:
        if not out.is_file():
            pytest.skip(f"offscreen render unavailable here: {proc.stderr[-200:]}")
        assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
        assert out.stat().st_size > 0, f"{name}.png is empty"


def test_settings_popout_tabs_mute_scope_and_rest_scrollbar():
    """SettingsPopout organizes controls into Display, Alerts & Budget, and Advanced tabs,
    binds MUTE ALERTS to visible providers in custom order with scope copy, and keeps the
    overlay scrollbar visible at rest when interactive."""
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")

    assert 'property string activeTab: "display"' in src
    assert "function selectTab(tabId)" in src

    tab_bar = _qml_block(src, r"Rectangle\s*\{\s*id:\s*settingsTabBar\b")
    assert 'i18n("Display")' in tab_bar
    assert 'i18n("Alerts & Budget")' in tab_bar
    assert 'i18n("Advanced")' in tab_bar
    assert "AccessibleTabButton {" in tab_bar
    assert "Layout.preferredWidth: Math.ceil(tabLabel.implicitWidth)" in tab_bar

    display_sec = _qml_block(src, r"ColumnLayout\s*\{\s*id:\s*displayTabSection\b")
    assert 'visible: settingsPopout.activeTab === "display"' in display_sec
    for header in ("PANEL ICON SHOWS", "PANEL TRACKS", "QUOTA DISPLAY", "REFRESH EVERY", "SHOW PROVIDERS", "OPENS ON"):
        assert f'i18n("{header}")' in display_sec, f"{header} missing from Display tab"

    alerts_sec = _qml_block(src, r"ColumnLayout\s*\{\s*id:\s*alertsTabSection\b")
    assert 'visible: settingsPopout.activeTab === "alerts"' in alerts_sec
    for label in (
        'i18n("Usage notifications")',
        'i18n("Test")',
        'i18n("ALERT WHEN USAGE PASSES")',
        'i18n("Quota reset alerts")',
        'i18n("MUTE ALERTS")',
        'i18n("Warning pulse animation")',
        'i18n("MONTHLY BUDGET")',
        'i18n("Custom…")',
    ):
        assert label in alerts_sec, f"{label} missing from Alerts & Budget tab"

    mute_row = _qml_block(src, r"Flow\s*\{\s*id:\s*muteAlertsRow\b")
    assert "model: settingsCard.muteProviderKeys.length" in mute_row
    assert "root.providersValue()" in src
    assert "model: root.allProviderKeys" not in mute_row

    mute_helper = _qml_block(src, r"Text\s*\{\s*id:\s*muteScopeHelper\b")
    assert "textFormat: Text.PlainText" in mute_helper
    assert "All-AI totals" in mute_helper and "monthly budgets" in mute_helper

    advanced_sec = _qml_block(src, r"ColumnLayout\s*\{\s*id:\s*advancedTabSection\b")
    assert 'visible: settingsPopout.activeTab === "advanced"' in advanced_sec
    assert 'i18n("ACCOUNTS")' in advanced_sec
    assert 'i18n("Claude Code sign-in fallback")' in advanced_sec
    assert 'i18n("DIAGNOSTICS")' in advanced_sec

    settings_sb = _qml_block(src, r"OverlayScrollBar\s*\{")
    assert "flickable: settingsScroller" in settings_sb
    assert "hovered: settingsHover.hovered" in settings_sb
    assert "restingOpacity: 0.35" in settings_sb


def test_plain_tooltip_hover_persistence_and_host_escape_dismissal(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "plain_tooltip_registry", f"""
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.core as PlasmaCore
import "{comp_url}" as Comp

Window {{
    id: win
    width: 320; height: 160; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}
    TestEvent {{ id: ev }}

    Item {{
        id: outerShell
        anchors.fill: parent
        property int outerEscapes: 0

        Keys.onEscapePressed: (event) => {{
            outerShell.outerEscapes += 1;
            event.accepted = true;
        }}

        Item {{
            id: host
            anchors.fill: parent
            focus: true
            readonly property alias tooltipCoordinator: tooltipRegistry

            Comp.TooltipCoordinator {{
                id: tooltipRegistry
            }}

            Keys.onEscapePressed: (event) => {{
                // onEscapePressed accepts the event unless told otherwise.
                event.accepted = host.tooltipCoordinator.dismissActiveTooltips();
            }}

            Item {{
                id: trigger
                width: 80; height: 28
                property bool hovered: false

                Comp.PlainToolTip {{
                    id: tip
                    parent: trigger
                    delay: 0
                    text: "Full diagnostic detail"
                    coordinator: host.tooltipCoordinator
                    enabledCondition: true
                    triggerHovered: trigger.hovered
                    triggerFocused: false
                }}
            }}

            Item {{
                id: otherControl
                width: 80; height: 28
                activeFocusOnTab: true
            }}
        }}
    }}

    Timer {{
        interval: 200; running: true; repeat: false
        onTriggered: {{
            console.log("registered=" + host.tooltipCoordinator._tooltips.length);
            trigger.hovered = true;
            console.log("hoverShow visible=" + tip.visible + " shouldShow=" + tip.shouldShow + " latched=" + tip.hoverLatched);
            // Pointer leaves trigger toward tooltip: hoverLatched keeps it open across the gap.
            trigger.hovered = false;
            console.log("afterGap visible=" + tip.visible + " latched=" + tip.hoverLatched);
            // Hover again while focus sits on a completely different control.
            otherControl.forceActiveFocus(Qt.TabFocusReason);
            trigger.hovered = true;
            ev.keyClick(Qt.Key_Escape, Qt.NoModifier, 0);
            console.log("afterEsc1 visible=" + tip.visible + " shouldShow=" + tip.shouldShow
                        + " otherFocus=" + otherControl.activeFocus + " outerEsc=" + outerShell.outerEscapes);
            // Second Escape with no active tooltip bubbles to outerShell.
            ev.keyClick(Qt.Key_Escape, Qt.NoModifier, 0);
            console.log("afterEsc2 outerEsc=" + outerShell.outerEscapes);
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "registered=1" in err, err
    assert "hoverShow visible=true shouldShow=true latched=true" in err, err
    assert "afterGap visible=true latched=true" in err, err
    assert "afterEsc1 visible=false shouldShow=false otherFocus=true outerEsc=0" in err, err
    assert "afterEsc2 outerEsc=1" in err, err


def test_quota_reset_alerts_toggle_and_notification_formatter():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert re.search(
        r'function resetAlertsEnabledValue\(\)\s*\{\s*return root\.configValue\("resetAlertsEnabled",\s*true\)\s*!==\s*false;',
        full,
        re.S,
    )

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    toggle_comp = _inline_component_block(settings, "ToggleSwitch")[2]
    assert "property bool controlEnabled: true" in toggle_comp
    assert "enabled: toggle.controlEnabled" in toggle_comp

    toggle_row_comp = _inline_component_block(settings, "ToggleRow")[2]
    assert "property bool controlEnabled: true" in toggle_row_comp
    assert "controlEnabled: toggleRow.controlEnabled" in toggle_row_comp

    toggle = _qml_block(settings, r"ToggleRow\s*\{\s*id:\s*resetAlertsToggle\b")
    assert "opacity: root.notificationsEnabledValue() ? 1.0 : 0.4" in toggle
    assert 'label: i18n("Quota reset alerts")' in toggle
    assert "checked: root.resetAlertsEnabledValue()" in toggle
    assert "controlEnabled: root.notificationsEnabledValue()" in toggle
    assert '"resetAlertsEnabled": !resetAlertsToggle.checked' in toggle

    main = (UI / "main.qml").read_text(encoding="utf-8")
    assert 'if (kind === "quota-reset")' in main
    assert 'i18n("%1: %2 quota reset", plabel, label)' in main
    assert 'i18n("%1 usage reset (%2% used) — ready to resume.", label, pct)' in main


def test_popout_keyboard_modality_propagation_and_pointer_open_ring_suppression():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property bool lastActivatedByKeyboard: false" in area
    assert "area.lastActivatedByKeyboard = false;" in area
    assert "area.lastActivatedByKeyboard = true;" in area

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "property bool settingsOpenedByKeyboard: false" in full
    assert "property bool costOpenedByKeyboard: false" in full
    assert "function toggleCostPopout(fromKeyboard)" in full
    assert "function toggleSettingsPopout(fromKeyboard)" in full
    assert "root.settingsOpenedByKeyboard = false;" in full

    helpers = (UI / "lib" / "popout_helpers.js").read_text(encoding="utf-8")
    assert "popout.keyNavigating = fromKeyboard;" in helpers
    assert "root[keyboardFlagProp] = false;" in helpers

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert 'PopoutHelpers.handoffPopoutOpen(settingsPopout, root, "settingsOpenedByKeyboard")' in settings

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    assert 'PopoutHelpers.handoffPopoutOpen(costPopout, root, "costOpenedByKeyboard")' in cost

    cost_sec = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    assert "root.toggleCostPopout(costMouse.lastActivatedByKeyboard)" in cost_sec

    tab_bar = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert "root.toggleSettingsPopout(addMouse.lastActivatedByKeyboard)" in tab_bar

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert "root.triggerAction(quickAction.action, quickActionMouse.lastActivatedByKeyboard)" in footer


def test_activate_area_soft_busy_and_settings_save_focus_continuity():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property bool busy: false" in area
    assert "cursorShape: area.busy ? Qt.ArrowCursor : area.idleCursorShape" in area
    assert "if (area.busy)" in area
    assert "!event.isAutoRepeat && !area.busy" in area

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    col = _object_block_for_id(settings, "settingsColumn")
    assert "enabled: !root.configSaving" not in col
    assert "opacity: root.configSaving ? 0.55 : 1.0" in col
    assert "property bool busy: settingsPopout.root.configSaving" in settings
    assert settings.count("busy: root.configSaving") >= 3

    commit_fn = _qml_block(settings, r"function\s+commit\s*\(\)")
    assert "if (root.configSaving)" in commit_fn
    assert "customBudgetChip.takeFocus()" in commit_fn


def test_settings_provider_repeaters_use_stable_count_models_and_reorder_focus():
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "model: root.orderedProviderKeys()" not in settings
    assert 'model: ["all"].concat(root.orderedProviderKeys())' not in settings

    assert "model: settingsCard.orderedKeys.length" in settings
    assert "model: settingsCard.openOnKeys.length" in settings
    assert "readonly property var openOnKeys: settingsPopout.visible ? root.openOnProviderKeys() : []" in settings
    assert 'String(settingsCard.openOnKeys[index] || "all")' not in settings
    assert 'String(settingsCard.openOnKeys[index] || "")' in settings
    assert "function focusMovedProviderButton()" in settings
    assert "showProvidersRepeater.itemAt(i)" in settings
    assert "function onTelemetryChanged()" in settings
    assert "settingsPopout.pendingReorderFocusKey = provTile.providerKey;" in settings


def test_safe_opener_restoration_and_view_switch_focus_handoff():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "function isItemFocusable(item)" in full
    assert "function restoreFocusOrFallback(preferredItem)" in full
    assert "function focusAfterProviderSwitch()" in full
    assert "providerDock.focusSelectedTab()" in full
    assert "heroPanel.focusRefreshButton()" in full

    helpers = (UI / "lib" / "popout_helpers.js").read_text(encoding="utf-8")
    assert "root.restoreFocusOrFallback(opener)" in helpers

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert 'PopoutHelpers.restorePopoutOpener(root, "settingsOpener"' in settings

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    assert 'PopoutHelpers.restorePopoutOpener(root, "costOpener"' in cost

    tab_bar = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert "function focusSelectedTab()" in tab_bar

    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    assert "function focusRefreshButton()" in header

    overview_row = (UI / "components" / "OverviewProviderRow.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", overview_row)
    assert re.search(r"ActivateArea\s*\{\s*id:\s*rowMouse\b", overview_row)
    assert "Qt.callLater(root.focusAfterProviderSwitch)" in overview_row

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert re.search(r"ActivateArea\s*\{\s*id:\s*entryMouse\b", footer)
    assert "Qt.callLater(actionFooter.root.focusAfterProviderSwitch)" in footer

    empty = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", empty)
    assert re.search(r"ActivateArea\s*\{\s*id:\s*compactHideTabMouse\b", empty)
    assert re.search(r"ActivateArea\s*\{\s*id:\s*fullHideTabMouse\b", empty)
    assert "Qt.callLater(root.focusAfterProviderSwitch)" in empty


def test_busy_triggers_use_activate_area_without_dropping_focus():
    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    refresh_block = _object_block_for_id(header, "refreshProviderMouse")
    assert "busy: root.loading" in refresh_block
    assert 'i18n("Refreshing…")' in refresh_block
    assert "enabled: !root.loading" not in refresh_block

    empty = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    action_block = _object_block_for_id(empty, "actionMouse")
    assert "busy: actionButton.isBusy" in action_block
    assert 'i18n("Refreshing…")' in action_block
    assert "enabled: !actionButton.isBusy" not in action_block
    assert "activeFocusOnTab: !actionButton.isBusy" not in action_block

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    qa_block = _object_block_for_id(footer, "quickActionMouse")
    assert "busy: quickAction.isBusy" in qa_block
    assert 'i18n("Refreshing…")' in qa_block
    assert "enabled: !quickAction.isBusy" not in qa_block
    assert "activeFocusOnTab: !quickAction.isBusy" not in qa_block

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    for mouse_id, btn_id in (("degradedActionMouse", "degradedActionButton"), ("bannerRetryMouse", "bannerActionButton")):
        deg_block = _object_block_for_id(full, mouse_id)
        assert f"busy: {btn_id}.actionBusy" in deg_block
        assert f"root.degradedActionBusyLabel({btn_id}.actionKind)" in deg_block
        assert "enabled: !root.loading" not in deg_block
        assert "activeFocusOnTab: !root.loading" not in deg_block
        assert f"enabled: !{btn_id}.actionBusy" not in deg_block
        assert f"activeFocusOnTab: !{btn_id}.actionBusy" not in deg_block


def test_activate_area_soft_busy_and_modality_qml_probe(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "activate_busy", f"""
import QtQuick
import QtQuick.Window
import QtTest
import "{comp_url}" as Comp

Window {{
    id: win
    width: 160; height: 80; visible: true
    property bool keyNavigating: false
    TestEvent {{ id: ev }}

    Comp.ActivateArea {{
        id: btn
        anchors.centerIn: parent
        width: 80; height: 32
        property int activations: 0
        onActivated: activations += 1
    }}

    Timer {{
        interval: 150; running: true; repeat: false
        onTriggered: {{
            ev.mouseClick(btn, btn.width / 2, btn.height / 2, Qt.LeftButton, Qt.NoModifier, 0);
            console.log("click act=" + btn.activations + " kb=" + btn.lastActivatedByKeyboard + " nav=" + win.keyNavigating);
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            console.log("space act=" + btn.activations + " kb=" + btn.lastActivatedByKeyboard + " nav=" + win.keyNavigating + " ring=" + btn.ringShown);
            btn.busy = true;
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            ev.mouseClick(btn, btn.width / 2, btn.height / 2, Qt.LeftButton, Qt.NoModifier, 0);
            console.log("busy act=" + btn.activations + " focus=" + btn.activeFocus + " arrow=" + (btn.cursorShape === Qt.ArrowCursor));
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "click act=1 kb=false nav=false" in err, err
    assert "space act=2 kb=true nav=true ring=true" in err, err
    assert "busy act=2 focus=true arrow=true" in err, err


def test_overview_provider_row_accessible_description_probe(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "overview_row_a11y", f"""
import QtQuick
import QtQuick.Window
import org.kde.plasma.core as PlasmaCore
import "{comp_url}" as Comp

Window {{
    width: 320; height: 100; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}

    QtObject {{
        id: stubRoot
        property bool visible: true
        property bool hostExpanded: true
        property string uiFont: "sans-serif"
        property real overviewRowHeight: 62
        property var telemetry: ({{
            "providers": {{
                "claude": {{
                    "label": "Claude",
                    "status": "unauthorized",
                    "limits": [{{ "label": "Session", "percent": 42, "reset": "Resets in 2h", "pacePercent": 60 }}]
                }}
            }}
        }})
        function overviewProviders() {{ return ["claude"]; }}
        function overviewPrimaryLimit() {{ return telemetry.providers.claude.limits[0]; }}
        function safePercent(v) {{ return Number(v || 0); }}
        function showRemainingUsage() {{ return false; }}
        function providerMuted() {{ return true; }}
        function tabStatusBad() {{ return true; }}
        function tabLabel() {{ return "Claude"; }}
        function overviewStatusCue() {{ return "Sign-in needed"; }}
        function limitResetText(l) {{ return l.reset; }}
        function metricPacePercent(l) {{ return l.pacePercent; }}
        function tabStatusMessage() {{ return "Sign in to Claude"; }}
        function switcherIconSource() {{ return ""; }}
        function primaryTextColor(a) {{ return Qt.rgba(1, 1, 1, a || 1); }}
        function mutedTextColor(a) {{ return Qt.rgba(1, 1, 1, a || 0.7); }}
        function overlayColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function buttonFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function selectedFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function warningColor() {{ return "#e0a23c"; }}
        function dangerColor() {{ return "#ff665d"; }}
        function neutralUsageColor(a) {{ return Qt.rgba(1, 1, 1, a || 0.2); }}
        function tabAccentColor() {{ return "#d97757"; }}
        function usageOpacityFromPercent() {{ return 0.9; }}
    }}

    Comp.OverviewProviderRow {{
        id: row
        width: 300
        root: stubRoot
        index: 0
    }}

    Timer {{
        interval: 100; running: true; repeat: false
        onTriggered: {{
            console.log("DESC " + row.accessibleDescription());
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "Session · 42% used" in err, err
    assert "Resets in 2h" in err, err
    assert "Pace 60%" in err, err
    assert "Warning: Sign in to Claude" in err, err
    assert "Muted" in err, err
    assert "Open Claude details" in err, err


def test_compact_representation_all_mode_status_and_text_mode_probe(tmp_path):
    ui_url = UI.resolve().as_uri()
    err = _run_qml_probe(tmp_path, "compact_a11y", f"""
import QtQuick
import QtQuick.Window
import org.kde.plasma.core as PlasmaCore
import "{ui_url}" as UI

Window {{
    width: 120; height: 60; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}

    UI.CompactRepresentation {{
        id: compact
        width: 48; height: 24
        liveLoaded: true
        selectedProvider: "all"
        telemetry: ({{
            "config": {{ "panelDisplayMode": "percent", "providers": ["claude", "gemini", "grok"] }},
            "providers": {{
                "claude": {{ "label": "Claude", "status": "ok", "limits": [{{ "label": "Session", "percent": 75, "reset": "2h 10m" }}], "costSummary": {{ "costToday": 12 }} }},
                "gemini": {{ "label": "Gemini", "status": "unauthorized", "limits": [] }},
                "grok": {{ "label": "Grok", "status": "ok", "limits": [{{ "label": "Session", "percent": 10 }}] }}
            }}
        }})
    }}

    Timer {{
        interval: 100; running: true; repeat: false
        onTriggered: {{
            let area = null;
            for (let i = 0; i < compact.children.length; ++i) {{
                if (compact.children[i].ringShown !== undefined)
                    area = compact.children[i];
            }}
            console.log("ONE_BAD " + area.Accessible.description);
            compact.telemetry = ({{
                "config": {{ "panelDisplayMode": "percent", "providers": ["claude", "gemini", "grok"] }},
                "providers": {{
                    "claude": {{ "label": "Claude", "status": "ok", "limits": [{{ "label": "Session", "percent": 75 }}] }},
                    "gemini": {{ "label": "Gemini", "status": "unauthorized", "limits": [] }},
                    "grok": {{ "label": "Grok", "status": "timeout", "limits": [] }}
                }}
            }});
            console.log("TWO_BAD " + area.Accessible.description);
            compact.telemetry = ({{
                "config": {{ "panelDisplayMode": "cost", "providers": ["claude"] }},
                "providers": {{
                    "claude": {{ "label": "Claude", "status": "ok", "limits": [{{ "label": "Session", "percent": 75 }}], "costSummary": {{ "costToday": 12 }} }}
                }}
            }});
            console.log("COST_MODE " + area.Accessible.description);
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "ONE_BAD Gemini — sign-in needed, display mode: Bars" in err, err
    assert "TWO_BAD All providers — 2 providers need attention, display mode: Bars" in err, err
    assert "COST_MODE Claude $12, display mode: Cost" in err, err


def test_popup_keyboard_shortcuts_and_arrow_navigation_static():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    root_head = re.search(r"Item\s*\{\s*id:\s*root\b(.*?)\n    property var telemetry:", full, re.S)
    assert root_head and "focus: true" in root_head.group(1)

    expanded = re.search(r"onHostExpandedChanged:\s*\{(.*?)\n    \}", full, re.S)
    assert expanded and "root.forceActiveFocus(Qt.PopupFocusReason)" in expanded.group(1)

    esc = re.search(r"Keys\.onEscapePressed:\s*\(event\)\s*=>\s*\{(.*?)\n    \}", full, re.S)
    assert esc, "FullRepresentation must handle Keys.onEscapePressed"
    esc_body = esc.group(1)
    assert "event.isAutoRepeat" in esc_body
    assert esc_body.index("root.settingsDrawerOpen") < esc_body.index("root.closeRequested()")
    assert esc_body.index("root.costDrawerOpen") < esc_body.index("root.closeRequested()")

    keys = re.search(r"Keys\.onPressed:\s*\(event\)\s*=>\s*\{(.*?)\n    \}", full, re.S)
    assert keys, "FullRepresentation must handle Keys.onPressed"
    keys_body = keys.group(1)
    assert "root.keyNavigating = true;" in keys_body
    assert "root.handlePopupShortcut(event, root);" in keys_body

    dispatcher = re.search(r"function handlePopupShortcut\(event, sourceWindow\)\s*\{(.*?)\n    \}", full, re.S)
    assert dispatcher, "FullRepresentation must define handlePopupShortcut(event, sourceWindow)"
    disp_body = dispatcher.group(1)
    assert "root.isTextInputFocused(sourceWindow)" in disp_body
    assert "StandardKey.Refresh" in disp_body
    assert "Qt.NoModifier" not in disp_body
    assert "Qt.ShiftModifier" not in disp_body
    assert "Qt.Key_R && event.modifiers === Qt.ControlModifier" in disp_body
    assert "!root.loading" in disp_body and "root.refreshRequested()" in disp_body
    assert "StandardKey.Preferences" in disp_body and "root.toggleSettingsPopout(true)" in disp_body
    assert "root.keyNavigating = true;" in disp_body
    assert "Qt.AltModifier" in disp_body and "Qt.ControlModifier" in disp_body
    assert "Qt.Key_1" in disp_body and "Qt.Key_9" in disp_body
    assert "root.switcherTabs()" in disp_body and "root.providerRequested(" in disp_body
    assert "root.pendingTabFocusFromShortcut" in disp_body
    assert "root.focusSelectedTabFromShortcut()" in disp_body
    assert "event.isAutoRepeat" in disp_body

    text_guard = re.search(r"function isTextInputFocused\(sourceWindow\)\s*\{(.*?)\n    \}", full, re.S)
    assert text_guard, "FullRepresentation must define isTextInputFocused(sourceWindow)"
    assert "settingsPopout.budgetEditing" in text_guard.group(1)
    assert "TextInput" in text_guard.group(1)

    sel_changed = re.search(r"onSelectedProviderChanged:\s*\{(.*?)\n    \}", full, re.S)
    assert sel_changed and "pendingTabFocusFromShortcut" in sel_changed.group(1)
    assert "focusSelectedTabFromShortcut" in sel_changed.group(1)

    settings_src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert "root.handlePopupShortcut(event, settingsPopout)" in settings_src
    cost_src = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    assert "root.handlePopupShortcut(event, costPopout)" in cost_src

    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property bool activateOnArrowStep: false" in area
    step_by = re.search(r"function stepBy\(delta\)\s*\{(.*?)\n    \}", area, re.S)
    assert step_by and "if (cand.activateOnArrowStep)" in step_by.group(1) and "cand.activated();" in step_by.group(1)

    tabs = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    tab_btn = _qml_block(tabs, r"AccessibleTabButton\s*\{\s*id:\s*tabMouse\b")
    assert "activateOnArrowStep: true" in tab_btn
    add_btn = _qml_block(tabs, r"ActivateArea\s*\{\s*id:\s*addMouse\b")
    assert "activateOnArrowStep: true" not in add_btn

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    qa_body = _qml_block(footer, r"ActivateArea\s*\{\s*id:\s*quickActionMouse\b")
    assert "ringRadius: 8" in qa_body
    assert "ringColor: root.accentColor()" in qa_body
    assert "keyboardOnlyRing: true" in qa_body
    assert "stepWithArrows: false" not in qa_body
    assert "onActivated:" in qa_body
    assert "Qt.Key_Escape" not in qa_body
    assert "coordinator: root.tooltipCoordinator" in footer


def test_popup_keyboard_shortcuts_and_escape_order(tmp_path):
    ui_url = UI.resolve().as_uri()
    err = _run_qml_probe(tmp_path, "popup_keys", f"""
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.core as PlasmaCore
import "{ui_url}" as UI

Window {{
    id: win
    width: 400; height: 600; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}
    TestEvent {{ id: ev }}

    UI.FullRepresentation {{
        id: popup
        anchors.fill: parent
        hostExpanded: false
        tabs: ["codex", "claude"]
        selectedProvider: "claude"
        telemetry: ({{
            "providers": {{
                "codex": {{ "label": "Codex", "status": "ok", "limits": [] }},
                "claude": {{ "label": "Claude", "status": "ok", "limits": [] }}
            }}
        }})
        onRefreshRequested: console.log("refreshRequested")
        onProviderRequested: (p) => {{
            console.log("providerRequested " + p);
            popup.selectedProvider = p;
        }}
        onCloseRequested: console.log("closeRequested")
    }}

    property int step: 0
    Timer {{
        id: stepTimer
        // Not repeating: a synthetic key press runs the event loop, so a repeating timer would
        // fire again in the middle of a step.
        interval: 60; running: true; repeat: false
        onTriggered: {{
            if (win.step === 0) {{
                popup.hostExpanded = true;
                console.log("expandedFocus=" + popup.activeFocus);
                ev.keyClick(Qt.Key_R, Qt.NoModifier, 0);
                ev.keyClick(Qt.Key_R, Qt.ShiftModifier, 0);
                ev.keyClick(Qt.Key_R, Qt.ControlModifier, 0);
                ev.keyClick(Qt.Key_F5, Qt.NoModifier, 0);
                popup.loading = true;
                ev.keyClick(Qt.Key_R, Qt.ControlModifier, 0);
                ev.keyClick(Qt.Key_F5, Qt.NoModifier, 0);
                popup.loading = false;
                ev.keyClick(Qt.Key_1, Qt.NoModifier, 0);
                ev.keyClick(Qt.Key_2, Qt.NoModifier, 0);
                ev.keyClick(Qt.Key_1, Qt.ShiftModifier, 0);
                ev.keyClick(Qt.Key_1, Qt.AltModifier, 0);
                ev.keyClick(Qt.Key_2, Qt.AltModifier, 0);
                ev.keyClick(Qt.Key_3, Qt.AltModifier, 0);
                ev.keyClick(Qt.Key_9, Qt.AltModifier, 0);
                ev.keyClick(Qt.Key_1, Qt.ControlModifier, 0);
                ev.keyClick(Qt.Key_2, Qt.ControlModifier, 0);
                ev.keyClick(Qt.Key_3, Qt.ControlModifier, 0);
                ev.keyClick(Qt.Key_9, Qt.ControlModifier, 0);
                ev.keyClick(Qt.Key_Comma, Qt.ControlModifier, 0);
                console.log("afterPrefs settings=" + popup.settingsDrawerOpen);
                win.requestActivate();
                popup.forceActiveFocus(Qt.PopupFocusReason);
            }} else if (win.step === 1) {{
                ev.keyClick(Qt.Key_Escape, Qt.NoModifier, 0);
                console.log("afterEsc1 settings=" + popup.settingsDrawerOpen + " cost=" + popup.costDrawerOpen);
                popup.costDrawerOpen = true;
                win.requestActivate();
                popup.forceActiveFocus(Qt.PopupFocusReason);
            }} else if (win.step === 2) {{
                ev.keyClick(Qt.Key_1, Qt.NoModifier, 0);
                ev.keyClick(Qt.Key_1, Qt.ShiftModifier, 0);
                console.log("afterBareDigit cost=" + popup.costDrawerOpen);
                ev.keyClick(Qt.Key_Escape, Qt.NoModifier, 0);
                console.log("afterEsc2 settings=" + popup.settingsDrawerOpen + " cost=" + popup.costDrawerOpen);
                ev.keyClick(Qt.Key_Escape, Qt.NoModifier, 0);
                Qt.exit(0);
                return;
            }}
            win.step += 1;
            stepTimer.start();
        }}
    }}
}}
""")
    assert "expandedFocus=true" in err, err
    assert err.count("refreshRequested") == 2, err
    providers = [line.rsplit(" ", 1)[1] for line in err.splitlines() if "providerRequested " in line]
    assert providers == ["all", "codex", "claude", "all", "codex", "claude"], err
    assert "afterPrefs settings=true" in err, err
    assert "afterEsc1 settings=false cost=false" in err, err
    assert "afterBareDigit cost=true" in err, err
    assert "afterEsc2 settings=false cost=false" in err, err
    assert err.count("closeRequested") == 1, err


def test_provider_tab_bar_arrow_activation_and_add_button_focus(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "tab_arrows", f"""
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.core as PlasmaCore
import "{comp_url}" as Comp

Window {{
    id: win
    width: 380; height: 80; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}
    TestEvent {{ id: ev }}

    QtObject {{
        id: stubRoot
        property var telemetry: ({{ "providers": {{}} }})
        property string selectedProvider: "codex"
        property bool costDrawerOpen: false
        property bool keyNavigating: false
        property string uiFont: "sans-serif"
        readonly property int switcherAddButtonWidth: 34
        readonly property int minPointerTargetSize: 24
        readonly property int providerTabBarHeight: 58
        function accentColor() {{ return "#4285f4"; }}
        function scaledPx(px) {{ return px; }}
        function switcherTabs() {{ return ["codex", "claude"]; }}
        function switcherShowsAddButton() {{ return true; }}
        function switcherOuterPadding() {{ return 6; }}
        function switcherComputedGap() {{ return 6; }}
        function switcherTabWidth() {{ return 56; }}
        function providerSessionPercent() {{ return 20; }}
        function showRemainingUsage() {{ return false; }}
        function providerHasUsageLimit() {{ return true; }}
        function tabStatusBad(k) {{ return k === "codex"; }}
        function providerMuted() {{ return false; }}
        function tabStatusMessage() {{ return "Timeout"; }}
        function neutralUsageColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function tabUsageColor() {{ return "#4285f4"; }}
        function logoPixelSize() {{ return 16; }}
        function switcherIconSource() {{ return ""; }}
        function primaryTextColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function mutedTextColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function overlayColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function buttonFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function selectedFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function warningColor() {{ return "#e0a23c"; }}
        function dangerColor() {{ return "#ff665d"; }}
        function providerTabFontSize() {{ return 11; }}
        function tabLabel(k) {{ return k; }}
        readonly property var tooltipCoordinator: Comp.TooltipCoordinator {{}}
        function providerRequested(k) {{
            selectedProvider = k;
            console.log("providerRequested " + k);
        }}
        function toggleSettingsPopout() {{ console.log("toggleSettingsPopout"); }}
    }}

    Item {{
        anchors.fill: parent
        // As in FullRepresentation: Escape dismisses an open tooltip before anything else.
        Keys.onEscapePressed: (event) => {{
            if (!stubRoot.tooltipCoordinator.dismissActiveTooltips())
                console.log("parentEscape");
        }}
        Comp.ProviderTabBar {{
            id: bar
            anchors.fill: parent
            root: stubRoot
        }}
    }}

    Timer {{
        interval: 200; running: true; repeat: false
        onTriggered: {{
            // The bar lays out a chevron, the scrolling tab strip and the other chevron.
            const kids = bar.children[0].children;
            let flick = null;
            for (let i = 0; i < kids.length; ++i) {{
                if (kids[i].flickableDirection !== undefined)
                    flick = kids[i];
            }}
            const row = flick.contentItem.children[0];
            const areas = [];
            for (let i = 0; i < row.children.length; ++i) {{
                const slot = row.children[i];
                if (!slot || !slot.children) continue;
                for (let j = 0; j < slot.children.length; ++j) {{
                    if (slot.children[j] && slot.children[j].isActivateArea)
                        areas.push(slot.children[j]);
                }}
            }}
            areas[0].forceActiveFocus(Qt.TabFocusReason);
            ev.keyClick(Qt.Key_Escape, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Escape, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Right, Qt.NoModifier, 0);
            console.log("secondFocused=" + areas[1].activeFocus);
            ev.keyClick(Qt.Key_Right, Qt.NoModifier, 0);
            console.log("addFocused=" + areas[2].activeFocus);
            ev.keyClick(Qt.Key_Left, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Left, Qt.NoModifier, 0);
            Qt.exit(0);
        }}
    }}
}}
""")
    providers = [line.rsplit(" ", 1)[1] for line in err.splitlines() if "providerRequested " in line]
    # Arrows switch provider as they step; the add button only takes focus, it does not open.
    assert providers == ["claude", "claude", "codex"], err
    assert "secondFocused=true" in err, err
    assert "addFocused=true" in err, err
    assert "toggleSettingsPopout" not in err, err
    assert err.count("parentEscape") == 1, err


def test_action_footer_quick_action_arrow_stepping_skips_busy(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "footer_arrows", f"""
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.core as PlasmaCore
import "{comp_url}" as Comp

Window {{
    id: win
    width: 360; height: 120; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}
    TestEvent {{ id: ev }}

    QtObject {{
        id: stubRoot
        property bool loading: true
        property bool allAiExpanded: false
        property bool costDrawerOpen: false
        property bool settingsDrawerOpen: false
        property bool keyNavigating: false
        property string uiFont: "sans-serif"
        readonly property int allAiRowBaseHeight: 28
        readonly property int allAiBreakdownRowHeight: 22
        readonly property int quickActionStripHeight: 44
        function scaledPx(px) {{ return px; }}
        function actionFooterHeight() {{ return 46; }}
        function allAiSectionHeight() {{ return 0; }}
        function allAiHeaderHeight() {{ return 0; }}
        function allAiBreakdownHeight() {{ return 0; }}
        function allAiTotals() {{ return ({{ "has": false, "mtd": 0, "m30": 0, "entries": [] }}); }}
        function monthlyBudgetValue() {{ return 0; }}
        function separatorColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function accentColor() {{ return "#4285f4"; }}
        function primaryTextColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function mutedTextColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function overlayColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function buttonFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function selectedFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function warningColor() {{ return "#e0a23c"; }}
        function dangerColor() {{ return "#ff665d"; }}
        function neutralUsageColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function compactUsd(v) {{ return "$" + v; }}
        function quickActionRows() {{
            return [
                {{ "command": "dashboard", "label": "Dashboard", "icon": "globe" }},
                {{ "command": "refresh", "label": "Refresh", "icon": "view-refresh" }},
                {{ "command": "settings", "label": "Settings", "icon": "configure" }}
            ];
        }}
        function systemActionRows() {{ return []; }}
        function actionRowHeight() {{ return 0; }}
        function triggerAction(action) {{ console.log("triggerAction " + action.command); }}
    }}

    Comp.ActionFooter {{
        id: footer
        anchors.fill: parent
        root: stubRoot
    }}

    Timer {{
        interval: 200; running: true; repeat: false
        onTriggered: {{
            const strip = footer.children[2];
            const row = strip.children[0];
            const areas = [];
            for (let i = 0; i < row.children.length; ++i) {{
                const slot = row.children[i];
                if (!slot || !slot.children) continue;
                for (let j = 0; j < slot.children.length; ++j) {{
                    if (slot.children[j] && slot.children[j].isActivateArea)
                        areas.push(slot.children[j]);
                }}
            }}
            areas[0].forceActiveFocus(Qt.TabFocusReason);
            ev.keyClick(Qt.Key_Right, Qt.NoModifier, 0);
            console.log("skippedBusy=" + areas[2].activeFocus);
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            ev.keyClick(Qt.Key_Left, Qt.NoModifier, 0);
            console.log("backToFirst=" + areas[0].activeFocus);
            stubRoot.loading = false;
            ev.keyClick(Qt.Key_Right, Qt.NoModifier, 0);
            console.log("landedRefresh=" + areas[1].activeFocus);
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "skippedBusy=true" in err, err
    assert "triggerAction settings" in err, err
    assert "backToFirst=true" in err, err
    assert "landedRefresh=true" in err, err


def test_activate_area_derives_accessible_checkable_from_role():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    m = re.search(r"Accessible\.checkable\s*:\s*([^\n]+(?:\n\s+\|\|[^\n]+)*)", area)
    assert m, "ActivateArea.qml must define a default Accessible.checkable binding"
    expr = m.group(1)
    for role in ("Accessible.CheckBox", "Accessible.RadioButton", "Accessible.PageTab"):
        assert f"Accessible.role === {role}" in expr, f"ActivateArea Accessible.checkable default must include {role}"


def _strip_nested_braces(body: str) -> str:
    """Remove nested brace blocks so only direct bindings of an object remain."""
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


def test_no_qml_control_sets_accessible_checked_without_checkable_semantics():
    """Every QML control that binds Accessible.checked must also expose checkable semantics."""
    checkable_roles = {"Accessible.CheckBox", "Accessible.RadioButton", "Accessible.PageTab"}
    offenders = []
    checked_count = 0

    for path in sorted(UI.rglob("*.qml")):
        src = path.read_text(encoding="utf-8")
        src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
        src = re.sub(r"//[^\n]*", "", src)
        for m in re.finditer(r"\bAccessible\.checked\s*:", src):
            checked_count += 1
            depth, open_brace = 0, m.start() - 1
            while open_brace >= 0:
                ch = src[open_brace]
                if ch == "}":
                    depth += 1
                elif ch == "{":
                    if depth == 0:
                        break
                    depth -= 1
                open_brace -= 1
            assert open_brace >= 0, f"{path.relative_to(REPO)}: unclosed block around Accessible.checked"
            type_match = re.search(r"([A-Za-z_][\w.]*)\s*$", src[:open_brace])
            obj_type = type_match.group(1) if type_match else ""
            depth, i = 1, open_brace + 1
            while i < len(src) and depth:
                depth += {"{": 1, "}": -1}.get(src[i], 0)
                i += 1
            direct = _strip_nested_braces(src[open_brace + 1:i - 1])
            has_explicit_checkable = bool(re.search(r"\bAccessible\.checkable\s*:", direct))
            role_match = re.search(r"\bAccessible\.role\s*:\s*(Accessible\.\w+)", direct)
            inherits_checkable = obj_type == "ActivateArea" and role_match is not None and role_match.group(1) in checkable_roles
            if not (has_explicit_checkable or inherits_checkable):
                offenders.append(f"{path.relative_to(REPO)}: {obj_type or '<unknown>'} sets Accessible.checked without checkable semantics")

    assert checked_count >= 5, f"expected at least 5 Accessible.checked bindings, found {checked_count}"
    assert not offenders, "Accessible.checked without checkable semantics:\n" + "\n".join(offenders)


def test_settings_option_chips_quota_display_and_custom_budget_a11y():
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")

    # OptionChip derives accessibleCheckable from CheckBox/RadioButton and binds it on chipArea.
    _, _, option_chip = _inline_component_block(settings, "OptionChip")
    checkable_prop = re.search(r"property\s+bool\s+accessibleCheckable\s*:\s*([^\n]+(?:\n\s+\|\|[^\n]+)*)", option_chip)
    assert checkable_prop, "OptionChip must define property bool accessibleCheckable"
    assert "chip.accessibleRole === Accessible.CheckBox" in checkable_prop.group(1)
    assert "chip.accessibleRole === Accessible.RadioButton" in checkable_prop.group(1)
    chip_area = _qml_block(option_chip, r"ActivateArea\s*\{\s*id:\s*chipArea\b")
    assert "Accessible.checkable: chip.accessibleCheckable" in chip_area

    # Non-checkable action chips stay non-checkable.
    for btn_id in ("budgetApplyButton", "budgetCancelButton"):
        btn = _qml_block(settings, rf"OptionChip\s*\{{\s*id:\s*{btn_id}\b")
        assert "accessibleRole: Accessible.Button" in btn
        assert "accessibleCheckable: true" not in btn

    # Quota Display uses OptionChip instead of the inline Rectangle/udMouse delegate.
    assert "udMouse" not in settings
    quota_chip = _qml_block(settings, r"delegate:\s*OptionChip\s*\{[^}]*usageDisplayModeValue\(\)")
    assert "selected: root.usageDisplayModeValue() === modelData.m" in quota_chip
    assert "accessibleRole: Accessible.RadioButton" in quota_chip
    assert 'accessibleName: i18n("Quota display %1", modelData.l)' in quota_chip

    # customBudgetChip exposes dynamic name with dollar amount, checkable, checked, and editor description.
    custom = _qml_block(settings, r"OptionChip\s*\{\s*id:\s*customBudgetChip\b")
    assert "accessibleRole: Accessible.Button" in custom
    assert "accessibleCheckable: true" in custom
    assert "accessibleChecked: settingsPopout.budgetIsCustom" in custom
    assert re.search(r"accessibleName\s*:\s*settingsPopout\.budgetIsCustom\b", custom)
    assert '"$" + root.monthlyBudgetValue()' in custom
    assert 'i18n("Set a custom monthly budget")' in custom
    assert re.search(r'accessibleName\s*:.*i18n\([^)]*"\$"\s*\+\s*root\.monthlyBudgetValue\(\)', custom, re.S)
    assert re.search(r"accessibleDescription\s*:\s*i18n\(", custom)

    # Refresh interval, alert threshold, monthly budget preset, and integration copy chips
    # must start accessibleName with their visible label (WCAG 2.5.3 Label in Name) and
    # preserve full context in accessibleDescription.
    refresh_chip = _qml_block(settings, r"delegate:\s*OptionChip\s*\{\s*id:\s*refreshChip\b")
    assert 'accessibleName: i18nc("accessible refresh interval", "%1, refresh interval", refreshChip.label)' in refresh_chip
    assert 'accessibleDescription: i18np("Refresh every %1 minute", "Refresh every %1 minutes", modelData)' in refresh_chip

    th_chip = _qml_block(settings, r"delegate:\s*OptionChip\s*\{\s*id:\s*thChip\b")
    assert 'accessibleName: i18n("%1, alert threshold", thChip.label)' in th_chip
    assert 'accessibleDescription: i18n("Alert at %1 percent usage", modelData)' in th_chip

    budget_chip = _qml_block(settings, r"delegate:\s*OptionChip\s*\{[^}]*monthlyBudgetValue\(\)")
    assert 'accessibleName: i18n("%1, monthly budget", modelData.l)' in budget_chip
    assert 'accessibleDescription: modelData.v === 0 ? i18n("No monthly budget") : ""' in budget_chip

    copy_chip = _qml_block(settings, r"OptionChip\s*\{\s*id:\s*copySnippetChip\b")
    assert 'accessibleName: i18n("%1, %2", copySnippetChip.label, hookCard.modelData.title)' in copy_chip
    assert 'accessibleDescription: i18n("Copy %1 setup snippet", hookCard.modelData.title)' in copy_chip


def test_settings_manual_cookie_editor_toggles_validates_and_never_passes_argv_secrets():
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    text_field = (UI / "components" / "AccessibleTextField.qml").read_text(encoding="utf-8")

    # Save must never stage plaintext secrets through the desktop clipboard.
    assert "copyPlaintextToClipboard" not in text_field
    assert "copyPlaintextToClipboard" not in settings

    # BROWSER PROFILES includes a Manual cookie chip alongside Auto.
    assert 'i18n("Manual cookie")' in settings
    assert "settingsPopout.startManualCookieEdit()" in settings

    # Auto chip switches to "auto" without deleting saved manual cookies.
    auto_branch = _qml_block(settings, r"else\s+if\s*\(\s*entry\.auto\s*\)")
    assert 'settingsPopout.setSelectedAccountSource("auto", "", "")' in auto_branch
    assert "manualCookieClearRequested" not in auto_branch

    # Inline editor toggles visibility, displays non-secret saved status, and masks input.
    editor = _qml_block(settings, r"ColumnLayout\s*\{\s*id:\s*manualCookieEditor\b")
    assert "settingsPopout.manualCookieEditing" in editor
    assert 'settingsPopout.selectedAccount().sourceMode === "manual"' in editor

    status_txt = _qml_block(settings, r"Text\s*\{\s*id:\s*manualCookieStatusText\b")
    assert "textFormat: Text.PlainText" in status_txt
    assert "settingsPopout.manualCookieStatusLabel()" in status_txt

    field = _qml_block(settings, r"AccessibleTextField\s*\{\s*id:\s*manualCookieField\b")
    assert "echoMode: TextInput.Password" in field
    assert not re.search(r"^\s*text\s*:", field, re.M), "manualCookieField must not bind text declaratively"
    assert "errorText: settingsPopout.manualCookieError" in field
    assert 'onTextEdited: settingsPopout.manualCookieError = ""' in field
    assert "accessibleName:" in field
    assert "accessibleDescription:" in field
    assert "settingsPopout.cancelManualCookieEdit(true)" in field
    assert "event.accepted = false" in field

    # Validation and backend error alert text is wired inline with PlainText and Retry.
    err_txt = _qml_block(settings, r"AccessibleAlertText\s*\{\s*id:\s*manualCookieErrorText\b")
    assert "textFormat: Text.PlainText" in err_txt
    assert "text: settingsPopout.manualCookieError" in err_txt
    assert "UIHelpers.validateManualCookieHeader(manualCookieField.text)" in settings
    assert "function onManualCookieErrorChanged()" in settings
    assert "function onManualCookieSuccessSeqChanged()" in settings

    # Action buttons use OptionChip (ActivateArea) with accessible metadata.
    for btn_id, expected_label in (
        ("manualCookieImportButton", 'i18n("Import from clipboard")'),
        ("manualCookieSaveButton", 'i18n("Save")'),
        ("manualCookieCancelButton", 'i18n("Cancel")'),
        ("manualCookieClearButton", 'i18n("Clear")'),
        ("manualCookieRetryButton", 'i18n("Retry")'),
    ):
        btn = _qml_block(settings, rf"OptionChip\s*\{{\s*id:\s*{btn_id}\b")
        assert expected_label in btn
        assert "accessibleRole: Accessible.Button" in btn
        assert "accessibleName:" in btn

    # Popout close clears any typed secret and error state.
    vis_block = _qml_block(settings, r"onVisibleChanged\s*:")
    assert "settingsPopout.resetManualCookieState(" in vis_block
    reset_block = _qml_block(settings, r"function\s+resetManualCookieState\s*\(")
    assert "settingsPopout.manualCookieEditing = false" in reset_block
    assert 'settingsPopout.manualCookieError = ""' in reset_block
    assert 'settingsPopout.lastManualCookieAction = ""' in reset_block
    assert 'manualCookieField.text = ""' in reset_block
    assert "root.clearManualCookieError()" in reset_block

    # main.qml uses private handoff for Save, --from-clipboard only for Import, and routes errors inline.
    assert "--prepare-manual-cookie-handoff" in main_qml
    assert "--from-file " in main_qml
    assert "--set-manual-cookie --provider " in main_qml
    assert "--from-clipboard" in main_qml
    assert "--clear-manual-cookie --provider " in main_qml
    assert "onManualCookieSaveRequested" in main_qml
    assert "onManualCookieImportRequested" in main_qml
    assert "onManualCookieClearRequested" in main_qml
    assert "root.manualCookieError" in main_qml


def test_metrics_scroller_focus_reveal_keyboard_scroll_and_overview_focus_ring():
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # Focus-reveal helpers and window activeFocusItem tracking.
    helpers = (UI / "lib" / "popout_helpers.js").read_text(encoding="utf-8")
    assert "function inMetricsContent(item)" in full
    assert "function revealMetricsItem(item)" in full
    assert "PopoutHelpers.isDescendantOf(item, metricsContent)" in full
    assert "PopoutHelpers.revealItemInFlickable(metricsScroller, item, 8, 8)" in full
    assert "view.height <= 0 || !view.interactive" in helpers
    assert "top - pad" in helpers
    assert "top + itemHeight - view.height + pad" in helpers
    assert re.search(
        r"Connections\s*\{[^}]*target:\s*root\.Window\.window[^}]*function\s+onActiveFocusItemChanged\s*\(\)",
        full,
        re.S,
    )
    assert "root.revealMetricsItem(item)" in full
    assert "metricsScroller.contentY = 0;" in full

    # metricsScroller accessibility, Tab focusability, keyboard scroll keys, and focus ring.
    scroller = re.search(r"Flickable\s*\{\s*id:\s*metricsScroller\b(.*?)\n        \}\n\n        ActionFooter", full, re.S)
    assert scroller, "metricsScroller block not found"
    body = scroller.group(1)
    assert "activeFocusOnTab: metricsScroller.interactive" in body
    assert "Accessible.role: Accessible.Pane" in body
    assert re.search(r"Accessible\.name:\s*i18n\(", body)
    for key in ("Qt.Key_Up", "Qt.Key_Down", "Qt.Key_PageUp", "Qt.Key_PageDown", "Qt.Key_Home", "Qt.Key_End"):
        assert key in body, f"metricsScroller missing {key} handler"
    assert "Math.max(0, metricsScroller.contentHeight - metricsScroller.height)" in body
    assert "border.width: 2" in body
    assert "border.color: root.accentColor()" in body
    assert "visible: metricsScroller.activeFocus" in body

    # OverviewProviderRow keeps rowSurface hover bleed while anchoring rowMouse (and its
    # ActivateArea focus ring) to parent so metricsScroller does not clip the side borders.
    row = (UI / "components" / "OverviewProviderRow.qml").read_text(encoding="utf-8")
    assert "anchors.leftMargin: -6" in row
    assert "anchors.rightMargin: -6" in row
    row_mouse = re.search(
        r"ActivateArea\s*\{\s*id:\s*rowMouse\b(.*?)\n    \}",
        row,
        re.S,
    )
    assert row_mouse, "OverviewProviderRow ActivateArea rowMouse not found"
    assert "anchors.fill: parent" in row_mouse.group(1)
    assert "anchors.fill: rowSurface" not in row_mouse.group(1)


def test_cost_scroller_keyboard_scroll_and_focusable_breakdown_tooltips():
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # costScroller accessibility, Tab focusability, contentY clamping, keyboard scroll keys, and focus ring.
    scroller = re.search(
        r"Flickable\s*\{\s*id:\s*costScroller\b(.*?)\n        \}\n\n        // A sibling of the Flickable",
        cost,
        re.S,
    )
    assert scroller, "costScroller block not found"
    body = scroller.group(1)
    assert "activeFocusOnTab: costScroller.interactive" in body
    assert "flickableDirection: Flickable.VerticalFlick" in body
    assert "Accessible.role: Accessible.Pane" in body
    assert 'Accessible.name: i18n("Token usage details")' in body
    assert "onContentHeightChanged:" in body
    assert "onHeightChanged:" in body
    for key in ("Qt.Key_Up", "Qt.Key_Down", "Qt.Key_PageUp", "Qt.Key_PageDown", "Qt.Key_Home", "Qt.Key_End"):
        assert key in body, f"costScroller missing {key} handler"
    assert "Math.max(0, costScroller.contentHeight - costScroller.height)" in body
    assert "border.width: 2" in body
    assert "border.color: root.accentColor()" in body
    assert "visible: costScroller.activeFocus" in body

    # modelRow wraps its RowLayout inside a delegate Item with a sibling ActivateArea and focusable PlainToolTip.
    model_row = _qml_block(cost, r"delegate:\s*Item\s*\{\s*id:\s*modelRow\b")
    assert "RowLayout {" in model_row
    assert "anchors.fill: parent" in model_row
    row_area = _qml_block(model_row, r"ActivateArea\s*\{\s*id:\s*breakdownRowArea\b")
    assert "enabled: modelRow.tipText.length > 0" in row_area
    assert "activeFocusOnTab: modelRow.tipText.length > 0" in row_area
    assert "idleCursorShape: Qt.ArrowCursor" in row_area
    assert "stepRow: false" in row_area
    assert "focusOnPress: false" in row_area
    assert "Accessible.name:" in row_area
    assert "Accessible.description:" in row_area

    row_tip = _qml_block(model_row, r"PlainToolTip\s*\{\s*id:\s*breakdownRowTip\b")
    assert "triggerHovered: breakdownRowArea.containsMouse" in row_tip
    assert "triggerFocused: breakdownRowArea.keyboardFocused" in row_tip
    assert "triggerFocused: false" not in row_tip
    assert "coordinator: costPopout.tooltipCoordinator" in row_tip
    assert "enabledCondition: modelRow.tipText.length > 0" in row_tip


def test_usage_progress_bar_uses_qqc2_progress_bar_and_is_reused():
    bar = (UI / "components" / "UsageProgressBar.qml").read_text(encoding="utf-8")
    assert "import QtQuick.Controls as QQC2" in bar
    assert re.search(r"\bQQC2\.ProgressBar\s*\{", bar)
    assert "from: 0" in bar
    assert "to: 100" in bar
    assert "value: bar.barPct" in bar
    assert "padding: 0" in bar
    assert "property real barHeight:" in bar
    assert 'property string accessibleName: ""' in bar
    assert 'property string accessibleDescription: ""' in bar
    assert "Accessible.role: Accessible.ProgressBar" in bar
    assert "Accessible.name: bar.accessibleName" in bar
    assert "Accessible.description: bar.accessibleDescription" in bar
    assert "background: Rectangle {" in bar
    assert "contentItem: Item {" in bar

    for rel_path, bar_id in (
        ("components/UsageLimitCard.qml", "track"),
        ("components/OverviewProviderRow.qml", "track"),
        ("components/ExtraUsageSection.qml", "extraTrack"),
        ("components/ActionFooter.qml", "budgetTrack"),
    ):
        src = (UI / rel_path).read_text(encoding="utf-8")
        block = _qml_block(src, rf"UsageProgressBar\s*\{{\s*id:\s*{bar_id}\b")
        assert "accessibleName:" in block, f"{rel_path}:{bar_id} missing accessibleName"
        assert "accessibleDescription:" in block, f"{rel_path}:{bar_id} missing accessibleDescription"
        if bar_id in ("extraTrack", "budgetTrack"):
            assert "pulseEnabled: false" in block, f"{rel_path}:{bar_id} must set pulseEnabled: false"
            assert not re.search(rf"Rectangle\s*\{{\s*id:\s*{bar_id}\b", src)


def test_tab_strips_expose_page_tab_list_and_provider_tab_session_usage():
    provider_tabs = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    tab_row = _object_block_for_id(provider_tabs, "tabRow")
    assert "Accessible.role: Accessible.PageTabList" in tab_row
    assert re.search(r"Accessible\.name:\s*i18n\(", tab_row)

    # Decorative 2px mini session bar is ignored for accessibility.
    mini_bar = re.search(r"Rectangle\s*\{[^{}]*height:\s*2\b[^{}]*radius:\s*height / 2", provider_tabs, re.S)
    assert mini_bar and "Accessible.ignored: true" in mini_bar.group(0)

    # Provider tabs surface formatted session usage percentage in tabMouse.accessibleDescription.
    assert "UIHelpers.displayQuotaPercent(" in provider_tabs
    assert "root.providerHasUsageLimit" in provider_tabs
    assert 'i18n("%1% used"' in provider_tabs
    assert 'i18n("%1% left"' in provider_tabs
    tab_mouse = _qml_block(provider_tabs, r"AccessibleTabButton\s*\{\s*id:\s*tabMouse\b")
    assert "providerTab.sessionUsageText" in tab_mouse

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    period_row = _object_block_for_id(cost, "periodTabRow")
    assert "Accessible.role: Accessible.PageTabList" in period_row
    assert re.search(r"Accessible\.name:\s*i18n\(", period_row)

    breakdown_row = _object_block_for_id(cost, "breakdownHeaderRow")
    assert "Accessible.role: Accessible.PageTabList" in breakdown_row
    assert re.search(r"Accessible\.name:\s*i18n\(", breakdown_row)


def test_accessible_heading_component_and_all_headings():
    heading = (UI / "components" / "AccessibleHeading.qml").read_text(encoding="utf-8")
    assert re.search(r"\bText\s*\{", heading)
    assert "textFormat: Text.PlainText" in heading
    assert "Accessible.role: Accessible.Heading" in heading
    assert "Accessible.name: text" in heading

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert re.search(r"\bcomponent\s+SectionHeader\s*:\s*AccessibleHeading\s*\{", settings)
    section_headers = re.findall(r"\bSectionHeader\s*\{", settings)
    assert len(section_headers) == 15, f"expected 15 SectionHeader uses in SettingsPopout.qml, got {len(section_headers)}"
    for expected in (
        'i18n("PANEL TRACKS")',
        'i18n("QUOTA DISPLAY")',
        'i18n("CLAUDE CODE STATUSLINE")',
        'i18n("ACCOUNTS")',
        'i18n("KEYBOARD SHORTCUTS")',
    ):
        assert re.search(rf"SectionHeader\s*\{{[^}}]*text:\s*{re.escape(expected)}\s*\}}", settings, re.S)
    assert settings.index('i18n("KEYBOARD SHORTCUTS")') < settings.index('i18n("DIAGNOSTICS")')
    for shortcut_key in ('i18n("Alt+1-9")', 'i18n("Left / Right")', 'i18n("Ctrl+R / F5")', 'i18n("Ctrl+,")', 'i18n("Esc")'):
        assert shortcut_key in settings
    settings_direct_headings = re.findall(r"(?<!:\s)\bAccessibleHeading\s*\{", settings)
    assert len(settings_direct_headings) == 1
    assert re.search(r'AccessibleHeading\s*\{[^}]*text:\s*i18n\("Settings"\)', settings, re.S)

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    cost_headings = re.findall(r"\bAccessibleHeading\s*\{", cost)
    assert len(cost_headings) == 3, f"expected 3 AccessibleHeading uses in CostPopout.qml, got {len(cost_headings)}"
    assert re.search(r'AccessibleHeading\s*\{[^}]*text:\s*i18n\("Token usage"\)', cost, re.S)
    assert re.search(r'AccessibleHeading\s*\{[^}]*i18n\("BY TYPE · TODAY"\)', cost, re.S)
    assert re.search(r"AccessibleHeading\s*\{[^}]*text:\s*root\.costModelBreakdownHeader\(\)", cost, re.S)

    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    provider_headings = re.findall(r"\bAccessibleHeading\s*\{", header)
    assert len(provider_headings) == 1
    assert re.search(r"AccessibleHeading\s*\{[^}]*text:\s*root\.headerTitleText\(\)", header, re.S)

    for rel_path, title_id in (
        ("components/UsageLimitCard.qml", "label"),
        ("components/ExtraUsageSection.qml", "extraTitle"),
        ("components/CostSection.qml", "costTitle"),
    ):
        card = (UI / rel_path).read_text(encoding="utf-8")
        card_headings = re.findall(r"\bAccessibleHeading\s*\{", card)
        assert len(card_headings) == 1, f"expected 1 AccessibleHeading in {rel_path}, got {len(card_headings)}"
        assert re.search(rf"AccessibleHeading\s*\{{\s*id:\s*{title_id}\b", card), (
            f"{rel_path} must use AccessibleHeading for id: {title_id}"
        )
        assert not re.search(rf"\bText\s*\{{\s*id:\s*{title_id}\b", card), (
            f"{rel_path} must not use plain Text for id: {title_id}"
        )


def test_accessible_radio_group_component_and_settings_groups():
    group_comp = (UI / "components" / "AccessibleRadioGroup.qml").read_text(encoding="utf-8")
    assert re.search(r"\bColumnLayout\s*\{", group_comp)
    assert "required property string accessibleName" in group_comp
    assert "Layout.fillWidth: true" in group_comp
    assert "spacing: 0" in group_comp
    assert "Accessible.role: Accessible.Grouping" in group_comp
    assert "Accessible.name: accessibleName" in group_comp

    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")

    # Collect every AccessibleRadioGroup { ... } block in SettingsPopout.qml.
    blocks = []
    for m in re.finditer(r"\bAccessibleRadioGroup\s*\{", settings):
        brace = settings.index("{", m.start())
        depth, i = 1, brace + 1
        while i < len(settings) and depth:
            depth += {"{": 1, "}": -1}.get(settings[i], 0)
            i += 1
        blocks.append(settings[brace:i])

    assert len(blocks) == 13, f"expected 13 AccessibleRadioGroup blocks in SettingsPopout.qml, got {len(blocks)}"

    found_names = []
    for block in blocks:
        name_match = re.search(r'accessibleName:\s*i18n\("([^"]+)"\)', block)
        assert name_match and name_match.group(1).strip(), f"AccessibleRadioGroup missing non-empty i18n accessibleName:\n{block[:200]}"
        found_names.append(name_match.group(1))
        child_match = re.search(r"\b([A-Z][A-Za-z0-9_]*)\s*\{", block[1:])
        assert child_match and child_match.group(1) in {"Flow", "Grid", "Row", "ColumnLayout"}, (
            f"AccessibleRadioGroup direct child must be Flow/Grid/Row/ColumnLayout for ActivateArea.siblingAreas(), got {child_match.group(1) if child_match else None}"
        )
        assert re.search(r"(?:accessibleRole|Accessible\.role):\s*Accessible\.RadioButton\b", block), (
            f"AccessibleRadioGroup '{name_match.group(1)}' must contain an Accessible.RadioButton"
        )
        assert "showProvidersRepeater" not in block, "Show providers CheckBox group must not be wrapped in AccessibleRadioGroup"

    expected_names = [
        "Panel icon shows",
        "Panel tracks",
        "Quota display",
        "Refresh every",
        "Opens on",
        "Monthly budget",
        "Claude data source",
        "Codex data source",
        "Grok data source",
        "Default browser profile",
        "Browser profile provider",
        "Provider accounts",
        "Browser profile selection",
    ]
    assert found_names == expected_names

    # Every RadioButton group usage in SettingsPopout.qml must be accounted for by the 13 wrappers.
    radio_usages = re.findall(r"^\s*(?:accessibleRole|Accessible\.role):\s*Accessible\.RadioButton\b", settings, re.M)
    assert len(radio_usages) == 13, f"expected 13 RadioButton group usages in SettingsPopout.qml, got {len(radio_usages)}"


def test_provider_tab_bar_inline_add_button_chevron_gutters_and_focus_reveal():
    """addProviderButton sits inside tabRow, chevrons occupy 24px gutters with tooltips, and focus reveals items."""
    tab_bar = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # addProviderButton must be positioned inside tabRow (never orphaned at (0, 0) in tabFlickable).
    tab_row = _object_block_for_id(tab_bar, "tabRow")
    assert re.search(r"\bid\s*:\s*addProviderButton\b", tab_row), "addProviderButton must live inside tabRow"

    # overflows must not depend on tabFlickable.width to avoid a binding loop with chevron gutter margins.
    overflows_line = re.search(r"readonly\s+property\s+bool\s+overflows\s*:\s*([^\n]+)", tab_bar)
    assert overflows_line and "tabFlickable.width" not in overflows_line.group(1)

    # dockLayout reserves dedicated StepTargetButton chevron gutters flanking tabFlickable when overflowing.
    dock_layout = _object_block_for_id(tab_bar, "dockLayout")
    assert "anchors.leftMargin: providerDock.overflows ? 0 : root.switcherOuterPadding()" in dock_layout
    assert "anchors.rightMargin: providerDock.overflows ? 0 : root.switcherOuterPadding()" in dock_layout
    flick = _object_block_for_id(tab_bar, "tabFlickable")
    assert "Layout.fillWidth: true" in flick

    # Both scroll chevrons meet the 24px minPointerTargetSize floor and expose PlainToolTip wired to root coordinator.
    for chevron_id, tip_id, label in [
        ("leftChevron", "leftChevronTip", "Scroll provider tabs left"),
        ("rightChevron", "rightChevronTip", "Scroll provider tabs right"),
    ]:
        block = _object_block_for_id(tab_bar, chevron_id)
        assert "Layout.preferredWidth: Math.max(root.minPointerTargetSize, root.scaledPx(24))" in block
        assert "PlainToolTip {" in block
        assert f"id: {tip_id}" in block
        assert f'i18n("{label}")' in block
        assert "coordinator: root.tooltipCoordinator" in block
        assert f"triggerHovered: {chevron_id}.hovered" in block
        assert f"triggerFocused: {chevron_id}.keyboardFocused" in block
        assert "Qt.Key_Escape" not in block

    # Horizontal focus-reveal helper in ProviderTabBar.qml wired to tabMouse and addMouse.
    ensure_fn = _qml_block(tab_bar, r"function\s+ensureItemVisible\s*\(\s*item\s*\)")
    assert "tabFlickable.contentX" in ensure_fn
    assert "12" in ensure_fn
    tab_mouse = _object_block_for_id(tab_bar, "tabMouse")
    assert "onActiveFocusChanged:" in tab_mouse and "providerDock.ensureItemVisible(providerTab)" in tab_mouse
    add_mouse = _object_block_for_id(tab_bar, "addMouse")
    assert "onActiveFocusChanged:" in add_mouse and "providerDock.ensureItemVisible(addProviderButton)" in add_mouse

    # Vertical focus-reveal helper in FullRepresentation.qml wired to Window.activeFocusItemChanged.
    helpers = (UI / "lib" / "popout_helpers.js").read_text(encoding="utf-8")
    in_metrics = _qml_block(full, r"function\s+inMetricsContent\s*\(\s*item\s*\)")
    assert "PopoutHelpers.isDescendantOf(item, metricsContent)" in in_metrics
    reveal_metrics = _qml_block(full, r"function\s+revealMetricsItem\s*\(\s*item\s*\)")
    assert "PopoutHelpers.revealItemInFlickable(metricsScroller, item, 8, 8)" in reveal_metrics
    assert "view.contentItem" in helpers
    assert "view.contentY" in helpers
    assert "target: root.Window.window" in full
    assert "function onActiveFocusItemChanged()" in full
    assert "root.inMetricsContent(item)" in full
    assert "root.revealMetricsItem(item)" in full


def test_provider_tab_bar_keeps_add_button_inline_and_reveals_focused_items():
    """Static guard: addProviderButton sits inside tabRow and focus changes scroll items clear of chevrons."""
    tabs = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")

    tab_row = _object_block_for_id(tabs, "tabRow")
    assert "id: providerTabRepeater" in tab_row
    assert "id: addProviderButton" in tab_row
    assert tab_row.index("id: providerTabRepeater") < tab_row.index("id: addProviderButton")

    add_btn = _object_block_for_id(tab_row, "addProviderButton")
    assert "visible: root.switcherShowsAddButton()" in add_btn
    assert "height: parent.height" in add_btn

    ensure_item = _qml_block(tabs, r"function\s+ensureItemVisible\s*\(\s*item\s*\)")
    assert "tabRow.x + item.x" in ensure_item
    assert "itemLeft + item.width" in ensure_item
    assert "const clearance = 12;" in ensure_item
    assert "tabFlickable.contentX = Math.max(0, itemLeft - clearance);" in ensure_item
    assert "tabFlickable.contentX = Math.min(maxX, itemRight - tabFlickable.width + clearance);" in ensure_item

    ensure_sel = _qml_block(tabs, r"function\s+ensureSelectedVisible\s*\(\s*\)")
    assert "providerTabRepeater.itemAt(idx)" in ensure_sel
    assert "providerDock.ensureItemVisible(item);" in ensure_sel

    tab_mouse = _object_block_for_id(tabs, "tabMouse")
    assert re.search(
        r"onActiveFocusChanged\s*:\s*\{\s*if\s*\(\s*tabMouse\.activeFocus\s*\)\s*providerDock\.ensureItemVisible\(\s*providerTab\s*\)\s*;",
        tab_mouse,
        re.S,
    )

    add_mouse = _object_block_for_id(tabs, "addMouse")
    assert re.search(
        r"onActiveFocusChanged\s*:\s*\{\s*if\s*\(\s*addMouse\.activeFocus\s*\)\s*providerDock\.ensureItemVisible\(\s*addProviderButton\s*\)\s*;",
        add_mouse,
        re.S,
    )


def test_provider_tab_bar_arrow_stepping_and_focus_scroll_probe(tmp_path):
    """Offscreen probe: Right-arrow stepping reaches addMouse and scrolls off-screen focused items into view."""
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "provider_tab_bar_focus_scroll", f"""
import QtQuick
import QtQuick.Window
import QtTest
import org.kde.plasma.core as PlasmaCore
import "{comp_url}" as Comp

Window {{
    id: win
    width: 240; height: 80; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}
    TestEvent {{ id: ev }}

    QtObject {{
        id: stubRoot
        property bool keyNavigating: false
        property bool costDrawerOpen: false
        property string uiFont: "sans-serif"
        property string selectedProvider: "all"
        property int switcherAddButtonWidth: 34
        property int minPointerTargetSize: 24
        property int providerTabBarHeight: 58
        property var telemetry: ({{ "providers": {{}} }})
        readonly property var tabsList: ["all", "claude", "codex", "gemini", "antigravity", "grok"]
        function scaledPx(px) {{ return px; }}
        function switcherTabs() {{ return tabsList; }}
        function switcherShowsAddButton() {{ return true; }}
        function switcherOuterPadding() {{ return 16; }}
        function switcherTabWidth(provider) {{
            if (provider === "claude" || provider === "gemini") return 56;
            if (provider === "antigravity") return 66;
            return 54;
        }}
        function switcherComputedGap(containerWidth) {{ return 4; }}
        function providerSessionPercent() {{ return 25; }}
        function showRemainingUsage() {{ return false; }}
        function providerHasUsageLimit() {{ return true; }}
        function tabStatusBad() {{ return false; }}
        function providerMuted() {{ return false; }}
        function tabStatusMessage() {{ return ""; }}
        function neutralUsageColor(a) {{ return Qt.rgba(1, 1, 1, a || 0.2); }}
        function tabUsageColor() {{ return "#4285f4"; }}
        function logoPixelSize(p, base) {{ return base; }}
        function switcherIconSource() {{ return ""; }}
        function primaryTextColor(a) {{ return Qt.rgba(1, 1, 1, a || 1); }}
        function mutedTextColor(a) {{ return Qt.rgba(1, 1, 1, a || 0.7); }}
        function overlayColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function buttonFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function selectedFillColor(a) {{ return Qt.rgba(1, 1, 1, a); }}
        function warningColor() {{ return "#e0a23c"; }}
        function dangerColor() {{ return "#ff665d"; }}
        function providerTabFontSize() {{ return 11; }}
        function tabLabel(p) {{ return p; }}
        function accentColor() {{ return "#4285f4"; }}
        function providerRequested(p) {{ selectedProvider = p; }}
        function toggleSettingsPopout() {{}}
    }}

    Comp.ProviderTabBar {{
        id: dock
        width: 240
        height: 58
        root: stubRoot
    }}

    property var flick: null
    property var row: null
    property var addBtn: null
    property var addArea: null

    Timer {{
        id: stepRightTimer
        interval: 150; running: true; repeat: false
        onTriggered: {{
            function findFlickable(node) {{
                if (!node || !node.children)
                    return null;
                for (let i = 0; i < node.children.length; ++i) {{
                    const child = node.children[i];
                    if (child.flickableDirection !== undefined)
                        return child;
                    const nested = findFlickable(child);
                    if (nested)
                        return nested;
                }}
                return null;
            }}
            win.flick = findFlickable(dock);
            const contentKids = win.flick.contentItem.children;
            for (let i = 0; i < contentKids.length; ++i) {{
                if (contentKids[i].spacing !== undefined)
                    win.row = contentKids[i];
            }}
            const rowKids = win.row.children;
            let tabCount = 0;
            let lastTabRight = 0;
            for (let i = 0; i < rowKids.length; ++i) {{
                const child = rowKids[i];
                if (child.providerKey !== undefined) {{
                    tabCount += 1;
                    lastTabRight = Math.max(lastTabRight, child.x + child.width);
                }} else if (child.width === stubRoot.switcherAddButtonWidth) {{
                    win.addBtn = child;
                }}
            }}
            for (let i = 0; i < win.addBtn.children.length; ++i) {{
                if (win.addBtn.children[i].isActivateArea === true)
                    win.addArea = win.addBtn.children[i];
            }}
            console.log("LAYOUT overflows=" + dock.overflows
                        + " inline=" + (win.addBtn.parent === win.row)
                        + " noOverlap=" + (win.addBtn.x >= lastTabRight)
                        + " tabs=" + tabCount);
            dock.focusSelectedTab();
            for (let i = 0; i < stubRoot.tabsList.length; ++i)
                ev.keyClick(Qt.Key_Right, Qt.NoModifier, 0);
            console.log("RIGHT_FOCUS onAdd=" + (win.activeFocusItem === win.addArea));
            checkRightScrollTimer.start();
        }}
    }}

    Timer {{
        id: checkRightScrollTimer
        interval: 260; running: false; repeat: false
        onTriggered: {{
            const addLeft = win.row.x + win.addBtn.x;
            const addRight = addLeft + win.addBtn.width;
            const visible = addLeft >= win.flick.contentX && addRight <= win.flick.contentX + win.flick.width + 0.5;
            console.log("RIGHT_SCROLL contentX=" + Math.round(win.flick.contentX) + " visible=" + visible);
            for (let i = 0; i < stubRoot.tabsList.length; ++i)
                ev.keyClick(Qt.Key_Left, Qt.NoModifier, 0);
            checkLeftScrollTimer.start();
        }}
    }}

    Timer {{
        id: checkLeftScrollTimer
        interval: 260; running: false; repeat: false
        onTriggered: {{
            console.log("LEFT_SCROLL contentX=" + Math.round(win.flick.contentX));
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "LAYOUT overflows=true inline=true noOverlap=true tabs=6" in err, err
    assert "RIGHT_FOCUS onAdd=true" in err, err
    assert "RIGHT_SCROLL " in err and "visible=true" in err, err
    m = re.search(r"RIGHT_SCROLL contentX=(\d+)", err)
    assert m and int(m.group(1)) > 0, err
    assert "LEFT_SCROLL contentX=0" in err, err


def test_provider_tab_bar_opens_scrolled_to_the_selected_tab(tmp_path):
    """A popup that opens on a provider past the edge of the tab strip shows that tab."""
    ui_url = UI.resolve().as_uri()
    mock = (REPO / "tools" / "preview" / "mock-telemetry.json").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "tab_bar_open", f"""
import QtQuick
import QtQuick.Window
import org.kde.plasma.core as PlasmaCore
import "{ui_url}" as UI

Window {{
    id: win
    width: 380; height: 620; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}

    property var snapshot: {{
        const req = new XMLHttpRequest();
        req.open("GET", "{mock}", false);
        req.send();
        return JSON.parse(req.responseText);
    }}

    UI.FullRepresentation {{
        id: popup
        anchors.fill: parent
        telemetry: win.snapshot
        tabs: ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor"]
        selectedProvider: "cursor"
        liveLoaded: true
        hostExpanded: true
    }}

    function find(node, pred) {{
        for (let i = 0; i < node.children.length; ++i) {{
            const child = node.children[i];
            const hit = pred(child) ? child : win.find(child, pred);
            if (hit)
                return hit;
        }}
        return null;
    }}

    // Longer than the strip's 160 ms scroll animation.
    Timer {{
        interval: 600; running: true; repeat: false
        onTriggered: {{
            const strip = win.find(popup, (it) => it.flickableDirection === Flickable.HorizontalFlick);
            const tab = win.find(strip, (it) => it.providerKey === "cursor");
            const x = tab.mapToItem(strip, 0, 0).x;
            console.log("OPEN overflow=" + strip.interactive + " visible=" + (x >= 0 && x + tab.width <= strip.width));
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "OPEN overflow=true visible=true" in err, err


def test_cost_popout_empty_chart_states_and_budget_pace_alignment():
    """Empty Day/Week/Month charts render centered plain-text copy and Budget pace matches sibling rows."""
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # chartArea computes isEmptyChart across all three modes, mutually exclusive with inline history states.
    assert re.search(
        r'readonly\s+property\s+bool\s+isEmptyChart\s*:\s*!hasInlineState\s*&&\s*\(.*root\.costGraphMode === "day" && hourHistory\.length === 0'
        r'.*root\.costGraphMode === "week" && weekHistory\.length === 0'
        r'.*root\.costGraphMode === "month" && monthHistory\.length === 0',
        cost,
        re.S,
    )

    # Baseline rule and month weekday header hide when the active chart is empty or showing an inline state.
    assert 'visible: !chartArea.hasInlineState && root.costGraphMode !== "month" && !chartArea.isEmptyChart' in cost
    month_hdr = _object_block_for_id(cost, "monthWeekdayHeader")
    assert "visible: !chartArea.isEmptyChart" in month_hdr

    # Centered plain-text empty-state label with mode-specific i18n() copy.
    empty_txt = _object_block_for_id(cost, "emptyChartText")
    assert "visible: chartArea.isEmptyChart" in empty_txt
    assert "anchors.centerIn: parent" in empty_txt
    assert "horizontalAlignment: Text.AlignHCenter" in empty_txt
    assert "textFormat: Text.PlainText" in empty_txt
    assert 'i18n("No hourly usage recorded yet")' in empty_txt
    assert 'i18n("No usage recorded in the last 7 days")' in empty_txt
    assert 'i18n("No usage recorded this month")' in empty_txt

    # Budget pace row aligns with sibling footer rows (Today / Last 7 days / Last 30 days / Burn rate).
    pace = _object_block_for_id(cost, "budgetPaceRow")
    assert "Layout.minimumWidth: root.scaledPx(64)" in pace
    assert "Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))" in pace
    assert "Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.52)" in pace
    assert "Layout.minimumWidth: root.scaledPx(80)" in pace
    assert "font.pixelSize: root.scaledPx(13)" in pace
    assert "font.pixelSize: root.scaledPx(12)" not in pace
    assert "font.pixelSize: 12" not in pace
    assert "textFormat: Text.PlainText" in pace


def test_cost_popout_history_scoping_subtitle_footer_header_and_height_mirror():
    """Static contract for history-scoped subtitle, footer summary/provenance, TOP MODELS header, and height mirror."""
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # Single-sourced footer row and provenance note heights mirrored in drawerHeightFor().
    assert re.search(r"readonly\s+property\s+int\s+costSummaryRowHeight\s*:\s*root\.scaledPx\(\s*18\s*\)", full)
    assert re.search(r"readonly\s+property\s+int\s+costHistoryNoteHeight\s*:\s*root\.scaledPx\(\s*14\s*\)", full)
    drawer_fn = re.search(r"function\s+drawerHeightFor\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert drawer_fn, "drawerHeightFor() not found"
    drawer_body = drawer_fn.group(1)
    assert "if (root.isViewingHistory())" in drawer_body
    assert "2 * (root.costSummaryRowHeight + root.costFooterSpacing)" in drawer_body
    assert "root.costHistoryProvenanceNote().length > 0" in drawer_body
    assert "root.costHistoryNoteHeight + root.costFooterSpacing" in drawer_body

    # costGraphSubtitle() formats match.totalCost via root.compactUsd() for historical day/week/month.
    subtitle_fn = re.search(r"function\s+costGraphSubtitle\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert subtitle_fn, "costGraphSubtitle() not found"
    subtitle_body = subtitle_fn.group(1)
    assert "match.totalCost" in subtitle_body
    assert "root.compactUsd(totalCost)" in subtitle_body
    assert 'i18n("%1 · %2 · %3 tok", label, costText, total)' in subtitle_body
    assert 'i18n("%1 · %2 · %3 tok · partial", label, costText, total)' in subtitle_body
    assert 'i18n("%1 – %2 · %3 · %4 tok", startLabel, endLabel, costText, total)' in subtitle_body

    # History period label, summary value, provenance note, and model header helpers.
    period_fn = re.search(r"function\s+costHistoryPeriodLabel\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert period_fn, "costHistoryPeriodLabel() not found"
    assert "root.shortMonthDate(" in period_fn.group(1)
    assert "root.monthGraphNameWithYear(" in period_fn.group(1)

    summary_fn = re.search(r"function\s+costHistorySummaryValue\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert summary_fn, "costHistorySummaryValue() not found"
    assert "root.compactUsd(totalCost)" in summary_fn.group(1)
    assert "Fmt.compactCount(totalTokens)" in summary_fn.group(1)

    prov_fn = re.search(r"function\s+costHistoryProvenanceNote\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert prov_fn, "costHistoryProvenanceNote() not found"
    assert "match.fromArchive === true" in prov_fn.group(1)
    assert "match.partial === true" in prov_fn.group(1)

    header_fn = re.search(r"function\s+costModelBreakdownHeader\s*\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert header_fn, "costModelBreakdownHeader() not found"
    header_body = header_fn.group(1)
    assert "if (root.isViewingHistory())" in header_body
    assert "label.toLocaleUpperCase()" in header_body
    assert 'i18n("TOP MODELS · %1"' in header_body
    assert 'i18n("TOP MODELS · TODAY")' in header_body
    assert 'i18n("TOP MODELS · 7 DAYS")' in header_body
    assert 'i18n("TOP MODELS · 30 DAYS")' in header_body

    # CostPopout.qml gates live rolling rows + BY TYPE in liveFooterSection and shows historyFooterSection in history mode.
    live_section = _object_block_for_id(cost, "liveFooterSection")
    assert "visible: !root.isViewingHistory()" in live_section
    for live_label in ('i18n("Today")', 'i18n("Last 7 days")', 'i18n("Last 30 days")', 'i18n("Burn rate")', 'i18n("Budget pace")', 'i18n("BY TYPE · TODAY")'):
        assert live_label in live_section, f"{live_label} must be inside liveFooterSection"

    hist_section = _object_block_for_id(cost, "historyFooterSection")
    assert "visible: root.isViewingHistory()" in hist_section
    assert "id: historySummaryRow" in hist_section
    assert "Layout.preferredHeight: root.costSummaryRowHeight" in hist_section
    assert "text: root.costHistoryPeriodLabel()" in hist_section
    assert "text: root.costHistorySummaryValue()" in hist_section
    assert "id: historyProvenanceNote" in hist_section
    assert "Layout.preferredHeight: root.costHistoryNoteHeight" in hist_section
    assert "root.costHistoryProvenanceNote()" in hist_section

    # TOP MODELS header delegates to root.costModelBreakdownHeader().
    assert "text: root.costModelBreakdownHeader()" in cost
    assert 'i18n("TOP MODELS · TODAY")' not in cost


def test_cost_popout_history_scoping_runtime_probe(tmp_path):
    """Runtime probe verifying history subtitle, summary, provenance, TOP MODELS header, and height mirror."""
    ui_url = UI.resolve().as_uri()
    err = _run_qml_probe(tmp_path, "cost_history_scoping", f"""
import QtQuick
import QtQuick.Window
import org.kde.plasma.core as PlasmaCore
import "{ui_url}" as UI

Window {{
    width: 400; height: 700; visible: true
    PlasmaCore.PopupPlasmaWindow {{ visible: false }}

    UI.FullRepresentation {{
        id: full
        anchors.fill: parent
        selectedProvider: "claude"
        todayOverride: "2026-04-10"
        telemetry: ({{
            "config": {{ "monthlyBudget": 100, "providers": ["claude"] }},
            "providers": {{
                "claude": {{
                    "label": "Claude",
                    "status": "ok",
                    "limits": [],
                    "costSummary": {{
                        "costToday": 5.25, "tokensToday": 120000, "today": "$5.25 · 120K tok",
                        "cost7d": 22.5, "tokens7d": 600000, "last7Days": "$22.50 · 600K tok",
                        "cost30d": 65.0, "tokens30d": 1800000, "last30Days": "$65.00 · 1.8M tok",
                        "burnRatePerDay": 3.2, "projectedMonthlyCost": 96.0,
                        "typeBreakdown": {{
                            "today": {{ "input": {{ "tokens": 80000, "cost": 3.0 }}, "output": {{ "tokens": 40000, "cost": 2.25 }} }},
                            "7d": {{ "input": {{ "tokens": 400000, "cost": 15.0 }}, "output": {{ "tokens": 200000, "cost": 7.5 }} }},
                            "30d": {{ "input": {{ "tokens": 1200000, "cost": 40.0 }}, "output": {{ "tokens": 600000, "cost": 25.0 }} }}
                        }},
                        "modelBreakdown1d": [{{ "model": "claude-sonnet-4-5", "cost": 5.25, "tokens": 120000 }}],
                        "modelBreakdown7d": [{{ "model": "claude-sonnet-4-5", "cost": 22.5, "tokens": 600000 }}],
                        "modelBreakdown": [{{ "model": "claude-sonnet-4-5", "cost": 65.0, "tokens": 1800000 }}]
                    }}
                }}
            }}
        }})
    }}

    Timer {{
        interval: 150; running: true; repeat: false
        onTriggered: {{
            // Live mode baseline
            full.costGraphMode = "day";
            const liveDayH = full.drawerHeightFor();
            const liveDayHdr = full.costModelBreakdownHeader();

            // Historical day
            full.costHistoryDate = "2026-04-03";
            full.costHistoryData = ({{
                "ok": true, "provider": "claude", "mode": "day", "date": "2026-04-03",
                "periodStart": "2026-04-03", "periodEnd": "2026-04-03",
                "totalTokens": 50000, "totalCost": 4.5, "buckets": [],
                "models": [{{ "model": "claude-opus-4-6", "cost": 4.5, "tokens": 50000 }}],
                "fromArchive": false, "partial": false
            }});
            console.log("HIST_DAY_SUB " + full.costGraphSubtitle());
            console.log("HIST_DAY_HDR " + full.costModelBreakdownHeader());
            console.log("HIST_DAY_SUM " + full.costHistorySummaryValue());
            console.log("HIST_DAY_PROV " + full.costHistoryProvenanceNote());
            const histDayH = full.drawerHeightFor();

            // Historical week
            full.costGraphMode = "week";
            full.costHistoryData = ({{
                "ok": true, "provider": "claude", "mode": "week", "date": "2026-04-03",
                "periodStart": "2026-03-28", "periodEnd": "2026-04-03",
                "totalTokens": 84000, "totalCost": 12.4, "buckets": [],
                "models": [{{ "model": "claude-opus-4-6", "cost": 12.4, "tokens": 84000 }}],
                "fromArchive": false, "partial": false
            }});
            console.log("HIST_WEEK_SUB " + full.costGraphSubtitle());
            console.log("HIST_WEEK_HDR " + full.costModelBreakdownHeader());

            // Historical archived + partial month
            full.costGraphMode = "month";
            full.costHistoryDate = "2026-03-01";
            full.costHistoryData = ({{
                "ok": true, "provider": "claude", "mode": "month", "date": "2026-03-01",
                "periodStart": "2026-03-01", "periodEnd": "2026-03-31",
                "totalTokens": 1200000, "totalCost": 48.75, "buckets": [],
                "models": [{{ "model": "claude-opus-4-6", "cost": 48.75, "tokens": 1200000 }}],
                "fromArchive": true, "partial": true
            }});
            console.log("HIST_MONTH_SUB " + full.costGraphSubtitle());
            console.log("HIST_MONTH_HDR " + full.costModelBreakdownHeader());
            console.log("HIST_MONTH_PROV " + full.costHistoryProvenanceNote());
            const histMonthWithProvH = full.drawerHeightFor();

            full.costHistoryData = Object.assign({{}}, full.costHistoryData, {{ "fromArchive": false, "partial": false }});
            const histMonthNoProvH = full.drawerHeightFor();

            // Return to current
            full.costHistoryDate = "";
            full.costGraphMode = "day";
            console.log("LIVE_RESTORED_HDR " + full.costModelBreakdownHeader());
            console.log("HEIGHTS " + liveDayH + "|" + histDayH + "|" + (histMonthWithProvH - histMonthNoProvH) + "|" + (full.drawerHeightFor() === liveDayH) + "|" + liveDayHdr);
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "$4.50" in err and "50K tok" in err, err
    assert "HIST_DAY_HDR TOP MODELS · " in err and "TODAY" not in next(l for l in err.splitlines() if "HIST_DAY_HDR " in l), err
    assert "HIST_DAY_SUM $4.50 · 50K tok" in err, err
    assert "HIST_WEEK_SUB " in err and "$12.40" in err and "84K tok" in err, err
    assert "HIST_WEEK_HDR TOP MODELS · " in err and "7 DAYS" not in next(l for l in err.splitlines() if "HIST_WEEK_HDR " in l), err
    assert "HIST_MONTH_SUB " in err and "$48.75" in err and "1.2M tok" in err and "partial" in err, err
    assert "HIST_MONTH_HDR TOP MODELS · " in err and "30 DAYS" not in next(l for l in err.splitlines() if "HIST_MONTH_HDR " in l), err
    assert "HIST_MONTH_PROV Archived history · partial coverage" in err, err
    assert "LIVE_RESTORED_HDR TOP MODELS · TODAY" in err, err
    heights_line = next(l for l in err.splitlines() if "HEIGHTS " in l)
    live_h, hist_h, prov_delta, restored_eq, live_hdr = heights_line.split("HEIGHTS ", 1)[1].split("|")
    assert int(hist_h) < int(live_h), f"history height ({hist_h}) should be smaller than live height ({live_h})"
    assert int(prov_delta) == 19, f"expected provenance note height delta 19 (14 + 5), got {prov_delta}"
    assert restored_eq == "true", "returning to live mode must restore exact drawerHeightFor()"
    assert live_hdr == "TOP MODELS · TODAY"


def test_activate_area_focus_handoff_and_dynamic_control_bindings():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property Item focusFallback: null" in area
    assert "function isItemFocusable(item)" in area
    assert "function isContainerFocusFallback(item)" in area
    assert "function handoffFocus()" in area
    assert "Qt.callLater(area.handoffFocus)" in area
    assert "area.focusFallback.forceActiveFocus(Qt.OtherFocusReason)" in area
    assert "host.restoreFocusOrFallback(null)" in area

    handoff_m = re.search(r"function\s+handoffFocus\s*\(\)\s*\{(.*?)\n    \}", area, re.S)
    assert handoff_m, "handoffFocus() body not found in ActivateArea.qml"
    handoff_body = handoff_m.group(1)
    assert "area.isItemFocusable(area)" in handoff_body
    assert "win.visible" in handoff_body
    assert "win.active === false" in handoff_body
    assert "isContainerFocusFallback" in handoff_body
    # Pointer clicks must never reveal focus rings via handoffFocus().
    assert "keyNavigating" not in handoff_body
    assert "noteKeyboard" not in handoff_body

    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    toggle_block = _object_block_for_id(full, "degradedBannerToggle")
    assert "keyNavHost: root" in toggle_block
    assert "focusFallback: degradedBannerCollapse" in toggle_block

    collapse_block = _object_block_for_id(full, "degradedBannerCollapse")
    assert "keyNavHost: root" in collapse_block
    assert "focusFallback: degradedBannerToggle" in collapse_block
    assert "onActivated: root.degradedBannerExpanded = false" in collapse_block

    for banner_ctrl in ("degradedActionMouse", "bannerRetryMouse", "bannerCopyMouse"):
        assert "keyNavHost: root" in _object_block_for_id(full, banner_ctrl)

    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    assert "function restoreFocusOrFallback(preferredItem)" in cost
    restore_m = re.search(r"function\s+restoreFocusOrFallback\s*\(preferredItem\)\s*\{(.*?)\n    \}", cost, re.S)
    assert restore_m, "restoreFocusOrFallback() body not found in CostPopout.qml"
    restore_body = restore_m.group(1)
    assert "root.isItemFocusable(preferredItem)" in restore_body
    assert "root.isItemFocusable(prevPeriodButton.focusTarget)" in restore_body
    assert "costPopout.focusSelectedTab()" in restore_body

    control_comp = re.search(r"component\s+CostControlButton\s*:\s*Rectangle\s*\{(.*?)\n    \}", cost, re.S)
    assert control_comp, "CostControlButton not found in CostPopout.qml"
    control_body = control_comp.group(1)
    assert "property Item focusFallback: null" in control_body
    assert "readonly property alias focusTarget: controlArea" in control_body
    assert "focusFallback: controlBtn.focusFallback" in control_body

    for btn_id in ("currentPeriodButton", "nextPeriodButton", "retryHistoryMouse"):
        block = _object_block_for_id(cost, btn_id)
        assert "focusFallback: prevPeriodButton.focusTarget" in block


def test_activate_area_focus_handoff_qml_probe(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "activate_handoff", f"""
import QtQuick
import QtQuick.Window
import QtTest
import "{comp_url}" as Comp

Window {{
    id: win
    width: 320; height: 200; visible: true
    property bool keyNavigating: false
    property int hostFallbacks: 0
    TestEvent {{ id: ev }}

    function restoreFocusOrFallback(preferred) {{
        win.hostFallbacks += 1;
        safeFallback.forceActiveFocus(Qt.OtherFocusReason);
        return true;
    }}

    Item {{
        id: cardRoot
        anchors.fill: parent
        focus: true

        property bool bannerShown: true
        property bool bannerExpanded: false
        property bool periodActive: true
        property bool editActive: false

        Comp.ActivateArea {{
            id: safeFallback
            x: 10; y: 10; width: 60; height: 24
        }}

        Item {{
            id: banner
            visible: cardRoot.bannerShown
            x: 10; y: 44; width: 200; height: 32

            Comp.ActivateArea {{
                id: toggleBtn
                visible: !cardRoot.bannerExpanded
                width: 90; height: 24
                focusFallback: collapseBtn
                onActivated: cardRoot.bannerExpanded = true
            }}

            Comp.ActivateArea {{
                id: collapseBtn
                visible: cardRoot.bannerExpanded
                x: 100; width: 90; height: 24
                focusFallback: toggleBtn
                onActivated: cardRoot.bannerExpanded = false
            }}
        }}

        Comp.ActivateArea {{
            id: prevBtn
            x: 10; y: 90; width: 60; height: 24
        }}

        Comp.ActivateArea {{
            id: nextBtn
            x: 80; y: 90; width: 60; height: 24
            enabled: cardRoot.periodActive
            focusFallback: prevBtn
            onActivated: cardRoot.periodActive = false
        }}

        Comp.ActivateArea {{
            id: editChip
            x: 10; y: 130; width: 60; height: 24
            visible: !cardRoot.editActive
            focusFallback: prevBtn
            onActivated: {{
                cardRoot.editActive = true;
                editInput.forceActiveFocus(Qt.OtherFocusReason);
            }}
        }}

        TextInput {{
            id: editInput
            x: 80; y: 130; width: 100; height: 24
            visible: cardRoot.editActive
        }}
    }}

    Timer {{
        id: step1
        interval: 80; running: true; repeat: false
        onTriggered: {{
            // 1. Keyboard expand banner -> collapseBtn gets focus with ring
            toggleBtn.forceActiveFocus(Qt.TabFocusReason);
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            step2.start();
        }}
    }}

    Timer {{
        id: step2
        interval: 40; running: false; repeat: false
        onTriggered: {{
            console.log("EXPAND focus=" + collapseBtn.activeFocus + " ring=" + collapseBtn.ringShown + " nav=" + win.keyNavigating);
            // 2. Keyboard collapse banner -> toggleBtn gets focus with ring
            ev.keyClick(Qt.Key_Return, Qt.NoModifier, 0);
            step3.start();
        }}
    }}

    Timer {{
        id: step3
        interval: 40; running: false; repeat: false
        onTriggered: {{
            console.log("COLLAPSE focus=" + toggleBtn.activeFocus + " ring=" + toggleBtn.ringShown);
            // 3. Mouse click expand -> collapseBtn gets focus WITHOUT ring
            ev.mouseClick(toggleBtn, toggleBtn.width / 2, toggleBtn.height / 2, Qt.LeftButton, Qt.NoModifier, 0);
            step4.start();
        }}
    }}

    Timer {{
        id: step4
        interval: 40; running: false; repeat: false
        onTriggered: {{
            console.log("MOUSE focus=" + collapseBtn.activeFocus + " ring=" + collapseBtn.ringShown + " nav=" + win.keyNavigating);
            // 4. Ancestor banner hidden while focused -> host restoreFocusOrFallback
            cardRoot.bannerShown = false;
            step5.start();
        }}
    }}

    Timer {{
        id: step5
        interval: 40; running: false; repeat: false
        onTriggered: {{
            console.log("DISMISS focus=" + safeFallback.activeFocus + " fallbacks=" + win.hostFallbacks);
            // 5. Disabling nextBtn -> prevBtn gets focus
            nextBtn.forceActiveFocus(Qt.TabFocusReason);
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            step6.start();
        }}
    }}

    Timer {{
        id: step6
        interval: 40; running: false; repeat: false
        onTriggered: {{
            console.log("DISABLE focus=" + prevBtn.activeFocus + " ring=" + prevBtn.ringShown);
            // 6. Programmatic focus transfer (like startBudgetEdit) is not overridden
            editChip.forceActiveFocus(Qt.TabFocusReason);
            ev.keyClick(Qt.Key_Space, Qt.NoModifier, 0);
            step7.start();
        }}
    }}

    Timer {{
        id: step7
        interval: 40; running: false; repeat: false
        onTriggered: {{
            console.log("PROGRAMMATIC input=" + editInput.activeFocus + " prev=" + prevBtn.activeFocus);
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "EXPAND focus=true ring=true nav=true" in err, err
    assert "COLLAPSE focus=true ring=true" in err, err
    assert "MOUSE focus=true ring=false nav=false" in err, err
    assert "DISMISS focus=true fallbacks=1" in err, err
    assert "DISABLE focus=true ring=true" in err, err
    assert "PROGRAMMATIC input=true prev=false" in err, err


def test_popup_chrome_controls_scale_and_cost_popout_targets_and_tooltips():
    """Verify scaled chrome controls, single-sourced strip height mirror, 24px breakdown tabs,
    burn-rate line clearance, and budget pace hover tooltip."""
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    header = (UI / "components" / "ProviderHeader.qml").read_text(encoding="utf-8")
    tab_bar = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # ProviderHeader.qml: refresh button and icon scale with root.scaledPx().
    refresh_btn = _object_block_for_id(header, "refreshProviderButton")
    assert "width: root.scaledPx(26)" in refresh_btn
    assert "height: root.scaledPx(26)" in refresh_btn
    assert "width: root.scaledPx(14)" in refresh_btn
    assert "height: root.scaledPx(14)" in refresh_btn

    # ProviderTabBar.qml + FullRepresentation.qml: add button, chevrons, and scrollBy step scale.
    assert "readonly property int switcherAddButtonWidth: root.scaledPx(34)" in full
    add_surface = _object_block_for_id(tab_bar, "addSurface")
    assert "width: root.scaledPx(34)" in add_surface
    assert "height: root.scaledPx(34)" in add_surface
    assert "width: root.scaledPx(16)" in add_surface
    assert "height: root.scaledPx(16)" in add_surface

    left_ch = _object_block_for_id(tab_bar, "leftChevron")
    right_ch = _object_block_for_id(tab_bar, "rightChevron")
    for ch, sign in ((left_ch, "-"), (right_ch, "")):
        assert "Layout.preferredWidth: Math.max(root.minPointerTargetSize, root.scaledPx(24))" in ch
        assert "Layout.preferredHeight: root.scaledPx(36)" in ch
        assert f"providerDock.scrollBy({sign}root.scaledPx(64))" in ch

    # ActionFooter.qml + FullRepresentation.qml: quickActionStripHeight single-sourced and scaled.
    assert "readonly property int quickActionStripHeight: root.scaledPx(44)" in full
    footer_fn = _qml_block(full, r"function\s+actionFooterHeight\s*\(\)")
    assert "root.quickActionStripHeight" in footer_fn

    strip = _object_block_for_id(footer, "quickActionStrip")
    assert "Layout.preferredHeight: root.quickActionStripHeight" in strip
    assert "height: root.scaledPx(34)" in strip
    assert "width: root.scaledPx(38)" in strip
    assert "width: root.scaledPx(16)" in strip
    assert "height: root.scaledPx(16)" in strip

    action_row = _object_block_for_id(footer, "actionRow")
    assert "Layout.preferredWidth: visible ? root.scaledPx(18) : 0" in action_row
    assert "Layout.preferredHeight: root.scaledPx(18)" in action_row

    # CostPopout.qml + FullRepresentation.qml: breakdown tabs >= 24px inside PageTabList.
    assert "readonly property int costModelHeaderHeight: Math.max(root.minPointerTargetSize, root.scaledPx(24))" in full
    breakdown_row = _object_block_for_id(cost, "breakdownHeaderRow")
    assert "Accessible.role: Accessible.PageTabList" in breakdown_row
    assert re.search(r"Accessible\.name:\s*i18n\(", breakdown_row)
    for tab_id in ("breakdownModelsTab", "breakdownProjectsTab", "breakdownSessionsTab"):
        tab_block = _object_block_for_id(cost, tab_id)
        assert "height: root.costModelHeaderHeight" in tab_block
        assert "root.minPointerTargetSize" in tab_block

    # Active block burn-rate line-box clearance mirrored in costActiveBlockRowHeight.
    assert "readonly property int costActiveBlockRowHeight: root.scaledPx(47)" in full
    active_block = _object_block_for_id(cost, "activeBlockSection")
    assert "Layout.preferredHeight: root.scaledPx(16)" in active_block
    assert "Layout.preferredHeight: root.scaledPx(13)" not in active_block

    # Budget pace row splits compact projection + reserved-width status badge and opens
    # multi-line calendar-month breakdown tooltip on hover or keyboard focus.
    pace_row = _object_block_for_id(cost, "budgetPaceRow")
    assert "PlainToolTip {" in pace_row
    assert "id: budgetPaceTip" in pace_row
    assert "parent: budgetPaceRow" in pace_row
    assert "coordinator: costPopout.tooltipCoordinator" in pace_row
    assert "root.budgetPaceTooltipText()" in pace_row
    assert "triggerHovered: budgetPaceMouse.containsMouse" in pace_row
    assert "triggerFocused: budgetPaceMouse.keyboardFocused" in pace_row
    assert "ActivateArea {" in pace_row
    assert "id: budgetPaceMouse" in pace_row
    assert "Accessible.name:" in pace_row
    assert "Accessible.description:" in pace_row
    assert "root.budgetPaceText()" in pace_row
    assert "id: budgetPaceStatusBadge" in pace_row
    assert "Layout.fillWidth: false" in pace_row
    assert "Layout.minimumWidth: implicitWidth" in pace_row
    assert "root.budgetPaceStatusText()" in pace_row
    badge_block = _object_block_for_id(cost, "budgetPaceStatusBadge")
    assert "elide:" not in badge_block


def test_toggleable_state_api_across_disclosure_controls():
    """Shared ActivateArea toggleable/checked API wires statusLineConfigureChip,
    inspectHourButton, and compactArea without affecting non-toggle buttons."""
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    settings = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    cost = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    compact = (UI / "CompactRepresentation.qml").read_text(encoding="utf-8")
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")

    # 1. ActivateArea defines optional toggleable/checked properties and binds them to Accessible.
    assert "property bool toggleable: false" in area
    assert "property bool checked: false" in area
    m = re.search(r"Accessible\.checkable\s*:\s*([^\n]+(?:\n\s+\|\|[^\n]+)*)", area)
    assert m and "area.toggleable" in m.group(1)
    assert "Accessible.checked: area.checked" in area

    # 2. OptionChip forwards toggleable/checked and statusLineConfigureChip tracks statusLineConfirming.
    _, _, option_chip = _inline_component_block(settings, "OptionChip")
    chip_area = _qml_block(option_chip, r"ActivateArea\s*\{\s*id:\s*chipArea\b")
    assert "toggleable: chip.accessibleCheckable" in chip_area
    assert "checked: chip.accessibleChecked" in chip_area

    status_chip = _qml_block(settings, r"OptionChip\s*\{\s*id:\s*statusLineConfigureChip\b")
    assert "accessibleRole: Accessible.Button" in status_chip
    assert "accessibleCheckable: true" in status_chip
    assert "accessibleChecked: settingsPopout.statusLineConfirming" in status_chip
    for btn_id in ("statusLineCopyChip", "statusLineApplyChip", "statusLineCancelChip"):
        btn = _qml_block(settings, rf"OptionChip\s*\{{\s*id:\s*{btn_id}\b")
        assert "accessibleRole: Accessible.Button" in btn
        assert "accessibleCheckable: true" not in btn

    # 3. CostControlButton forwards toggleable/checked and inspectHourButton tracks activeHourExpanded.
    _, _, control_btn = _inline_component_block(cost, "CostControlButton")
    assert "property bool toggleable: false" in control_btn
    assert "property bool checked: false" in control_btn
    control_area = _qml_block(control_btn, r"ActivateArea\s*\{\s*id:\s*controlArea\b")
    assert "toggleable: controlBtn.toggleable" in control_area
    assert "checked: controlBtn.checked" in control_area

    stepper = _object_block_for_id(cost, "hourStepperRow")
    assert re.search(
        r'readonly\s+property\s+bool\s+activeHourExpanded\s*:\s*hourStepperRow\.hasHours\s*'
        r'&&\s*Boolean\(hourStepperRow\.activeBucket\)\s*'
        r'&&\s*chartArea\.expandedKey\s*===\s*\("h:"\s*\+\s*String\(hourStepperRow\.activeBucket\.hour\)\)',
        stepper,
    ), "hourStepperRow must compute activeHourExpanded from hasHours, activeBucket, and expandedKey"

    inspect_btn = _object_block_for_id(cost, "inspectHourButton")
    assert "toggleable: hourStepperRow.hasHours" in inspect_btn
    assert "checked: hourStepperRow.activeHourExpanded" in inspect_btn
    for btn_id in ("prevHourButton", "nextHourButton", "copyHourButton"):
        btn = _object_block_for_id(cost, btn_id)
        assert "toggleable:" not in btn

    # 4. CompactRepresentation exposes expanded and wires compactArea; main.qml binds root.expanded.
    assert "property bool expanded: false" in compact
    compact_area = _object_block_for_id(compact, "compactArea")
    assert "toggleable: true" in compact_area
    assert "checked: root.expanded" in compact_area
    compact_inst = _qml_block(main_qml, r"compactRepresentation:\s*CompactRepresentation\s*\{")
    assert "expanded: root.expanded" in compact_inst

    # 5. Existing direct Accessible.checkable/checked bindings remain intact.
    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    cost_section = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    all_ai = _object_block_for_id(footer, "allAiMouse")
    assert "Accessible.checkable: true" in all_ai
    assert "Accessible.checked: root.allAiExpanded" in all_ai
    cost_mouse = _object_block_for_id(cost_section, "costMouse")
    assert "Accessible.checkable: true" in cost_mouse
    assert "Accessible.checked: root.costDrawerOpen" in cost_mouse
    _, _, bucket_mouse = _inline_component_block(cost, "ChartBucketMouse")
    assert "Accessible.checkable: bucketMouse.interactive" in bucket_mouse
    assert "Accessible.checked: bucketMouse.interactive && bucketMouse.chartHost.expandedKey === bucketMouse.bucketKey" in bucket_mouse


def test_activate_area_toggleable_state_and_override_qml_probe(tmp_path):
    comp_url = (UI / "components").resolve().as_uri()
    err = _run_qml_probe(tmp_path, "activate_toggleable", f"""
import QtQuick
import QtQuick.Window
import "{comp_url}" as Comp

Window {{
    id: win
    width: 240; height: 120; visible: true
    property bool expandedState: false
    property bool overrideChecked: false

    Comp.ActivateArea {{
        id: plainBtn
        width: 40; height: 24
        Accessible.role: Accessible.Button
        Accessible.name: "Plain"
    }}

    Comp.ActivateArea {{
        id: toggleBtn
        width: 40; height: 24
        toggleable: true
        checked: win.expandedState
        Accessible.role: Accessible.Button
        Accessible.name: "Toggle"
    }}

    Comp.ActivateArea {{
        id: overrideBtn
        width: 40; height: 24
        Accessible.role: Accessible.Button
        Accessible.name: "Override"
        Accessible.checkable: true
        Accessible.checked: win.overrideChecked
    }}

    Timer {{
        interval: 80; running: true; repeat: false
        onTriggered: {{
            console.log("PLAIN " + plainBtn.Accessible.checkable + " " + plainBtn.Accessible.checked);
            console.log("TOGGLE_OFF " + toggleBtn.Accessible.checkable + " " + toggleBtn.Accessible.checked);
            win.expandedState = true;
            console.log("TOGGLE_ON " + toggleBtn.Accessible.checkable + " " + toggleBtn.Accessible.checked);
            toggleBtn.toggleable = false;
            win.expandedState = false;
            console.log("TOGGLE_DISABLED " + toggleBtn.Accessible.checkable + " " + toggleBtn.Accessible.checked);
            console.log("OVERRIDE_OFF " + overrideBtn.Accessible.checkable + " " + overrideBtn.Accessible.checked);
            win.overrideChecked = true;
            console.log("OVERRIDE_ON " + overrideBtn.Accessible.checkable + " " + overrideBtn.Accessible.checked);
            Qt.exit(0);
        }}
    }}
}}
""")
    assert "PLAIN false false" in err, err
    assert "TOGGLE_OFF true false" in err, err
    assert "TOGGLE_ON true true" in err, err
    assert "TOGGLE_DISABLED false false" in err, err
    assert "OVERRIDE_OFF true false" in err, err
    assert "OVERRIDE_ON true true" in err, err



