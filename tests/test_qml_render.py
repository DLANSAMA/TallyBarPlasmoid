"""Guards against the FullRepresentation component split silently emptying the UI.

Regression: ``delegate: UsageLimitCard { root: root }``. A Repeater delegate is its own
component scope, so the right-hand ``root`` resolved to the card's OWN ``root`` property
(undefined) instead of the outer ``id: root``. Every binding in the card is guarded with
``(root && ...) ? ... : default``, so nothing errored — the limit cards just rendered as
collapsed "Usage" rows, and the README screenshots were regenerated from that.
"""

import os
import re
import shutil
import subprocess
import sys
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
    """The render must not depend on the day or the developer's desktop icon theme."""
    kdeglobals = REPO / "tools" / "preview" / "xdg-config" / "kdeglobals"
    assert "Theme=breeze-dark" in kdeglobals.read_text()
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
    ("settings-focus", ["component=SettingsPopout", "keys=Tab,Right"]),
    ("panel-reset", ["component=CompactRepresentation", "panelMode=reset"]),
    ("panel-cost", ["component=CompactRepresentation", "panelMode=cost"]),
    ("panel-pace", ["component=CompactRepresentation", "panelMode=pace"]),
])
def test_settings_and_panel_text_modes_match_committed_render(name, args, tmp_path):
    # settings-focus is the card after Tab + Right: the focus ring sits on the third chip.
    out, _ = _render(tmp_path, name, *args)
    assert out.read_bytes() == (SHOTS / f"{name}.png").read_bytes(), (
        f"render '{name}' no longer matches tests/render-baselines/{name}.png. "
        "Open BOTH images and compare before regenerating."
    )


def test_settings_keys_activate_the_focused_control(tmp_path):
    # Opening focuses the first chip (Bars); Tab, Right lands on Cost; Space and Return both save it.
    _, err = _render(tmp_path, "keys", "component=SettingsPopout", "keys=Tab,Right,Space,Return", strict=True)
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


def test_every_settings_control_is_keyboard_reachable():
    # A bare MouseArea takes no Tab focus and has no focus ring; ActivateArea has both.
    # Static, so it runs in CI.
    src = (UI / "SettingsPopout.qml").read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", src)
    assert src.count("ActivateArea {") >= 12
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
    # configSaving disables the column (dropping focus); the control that held focus gets it back.
    _, err = _render(tmp_path, "restore", "component=SettingsPopout",
                     "keys=Tab,Right,Report,Saving,Report,Saved,Report", strict=True)
    focus = [line.rsplit(" ", 1)[1] for line in err.splitlines() if line.startswith("qml: focus ")]
    assert len(focus) == 3 and focus[0] != "none" and focus[1] == "0,0" and focus[2] == focus[0], err[-600:]


def test_a_mouse_click_moves_focus_to_the_clicked_control(tmp_path):
    # A click must move keyboard focus to the control, so the next key acts on it.
    _, err = _render(tmp_path, "click", "component=SettingsPopout", "keys=ClickNext,Report", strict=True)
    clicked = [line.rsplit(" ", 1)[1] for line in err.splitlines() if line.startswith("qml: clicked ")]
    focus = [line.rsplit(" ", 1)[1] for line in err.splitlines() if line.startswith("qml: focus ")]
    assert clicked and clicked == focus, err[-600:]


def test_activate_area_takes_focus_on_press():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "area.forceActiveFocus(Qt.MouseFocusReason)" in area


def test_activate_area_exposes_extended_keyboard_controls():
    area = (UI / "components" / "ActivateArea.qml").read_text(encoding="utf-8")
    assert "property bool stepRow: true" in area
    assert "property int gridColumns: 0" in area
    assert "readonly property bool keyboardFocused:" in area
    assert "signal copyRequested()" in area
    assert "Qt.ControlModifier" in area and "Qt.Key_C" in area
    assert "Qt.Key_Up" in area and "Qt.Key_Down" in area


@pytest.mark.parametrize("rel_path,min_controls", [
    ("CostPopout.qml", 5),
    ("components/EmptyStateSection.qml", 3),
    ("components/ProviderTabBar.qml", 1),
    ("components/ActionFooter.qml", 2),
    ("components/CostSection.qml", 1),
])
def test_every_audited_control_uses_activate_area_with_accessibility(rel_path, min_controls):
    # Static, so it runs in CI without QtQuick.
    src = (UI / rel_path).read_text(encoding="utf-8")
    assert not re.search(r"\bMouseArea\s*\{", src), f"bare MouseArea remains in {rel_path}"
    assert src.count("ActivateArea {") >= min_controls, f"expected >= {min_controls} ActivateArea in {rel_path}"
    # Every ActivateArea block must declare Accessible.role and Accessible.name.
    for m in re.finditer(r"\bActivateArea\s*\{", src):
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        body = src[m.end():i - 1]
        assert "Accessible.role:" in body and "Accessible.name:" in body, (
            f"ActivateArea missing Accessible.role/name in {rel_path}"
        )


def test_cost_popout_focus_lifecycle_and_checked_tabs():
    popout = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "property Item costOpener: null" in full
    assert "root.costOpener = win ? win.activeFocusItem : null" in full
    assert "property bool keyNavigating: false" in full
    assert "property bool keyNavigating: false" in popout
    assert "Qt.callLater(costPopout.focusFirstControl)" in popout
    assert "const opener = root.costOpener;" in popout
    assert "Accessible.checked: parent.selected" in popout
    assert "gridColumns: 7" in popout
    assert "enabled: Boolean(modelData && modelData.inMonth === true)" in popout
    assert "activeFocusOnTab: Boolean(modelData && modelData.inMonth === true)" in popout
    assert "onCopyRequested:" in popout
    assert "if (chartArea.hoverKey !== tipKey()) return;" in popout


def test_empty_state_and_popup_components_keyboard_contracts():
    empty = (UI / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    assert "HoverHandler" not in empty and "TapHandler" not in empty
    assert "activeFocusOnTab: emptyStateText.isLink" in empty
    assert "enabled: emptyStateText.isLink" in empty
    assert "emptyStateLinkArea.keyboardFocused" in empty

    tabs = (UI / "components" / "ProviderTabBar.qml").read_text(encoding="utf-8")
    assert "Accessible.checked: providerTab.selected" in tabs
    assert "tabMouse.containsMouse || tabMouse.keyboardFocused" in tabs

    footer = (UI / "components" / "ActionFooter.qml").read_text(encoding="utf-8")
    assert "quickActionMouse.containsMouse || quickActionMouse.keyboardFocused" in footer

    cost = (UI / "components" / "CostSection.qml").read_text(encoding="utf-8")
    assert 'property string focusedWindow: "30d"' in cost
    assert "costMouse.containsMouse || costMouse.keyboardFocused" in cost
    assert "Keys.onUpPressed" in cost and "Keys.onDownPressed" in cost


def test_cost_popout_keyboard_switches_mode_and_steps_buckets(tmp_path):
    # Opening focuses Day tab; Right lands on Week, Right lands on Month, Space switches to month.
    _, err = _render(tmp_path, "cost-keys", "component=CostPopout", "graphMode=week",
                     "keys=Right,Right,Space,Tab,Right,Space,Copy", strict=True)
    assert "costGraphMode month" in err, err[-600:]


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

