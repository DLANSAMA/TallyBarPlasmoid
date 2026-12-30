"""The popup and its flyouts follow the Plasma colour scheme: light surfaces get dark ink."""
import json
import os
import re
import shutil
import subprocess

import _node_runner
import pytest
from test_enforced_rules import _composite, _contrast_ratio, _hex_to_rgb, _strip_qml_comments
from test_qml_render import REPO, SHOT_DAY, SHOT_ENV, SHOTS, UI

LIGHT_ENV = dict(SHOT_ENV, XDG_ICON_THEME="breeze",
                 XDG_CONFIG_HOME=str(REPO / "tools" / "preview" / "xdg-config-light"))
BREEZE_LIGHT = _hex_to_rgb("#eff0f1")
PROVIDERS = ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode"]
qml_only = pytest.mark.skipif(shutil.which("qml6") is None or bool(os.environ.get("CI")),
                              reason="qml6/QtQuick not available")


def _rgba(text):
    """(rgb, alpha) of a QML colour string: #rrggbb or #aarrggbb."""
    digits = text.lstrip("#")
    alpha = int(digits[:2], 16) / 255 if len(digits) == 8 else 1.0
    return _hex_to_rgb("#" + digits[-6:]), alpha


def _over(text, surface):
    rgb, alpha = _rgba(text)
    return _composite(rgb, surface, alpha)


def _probe_colours(tmp_path, env, exprs, telemetry=None):
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps(telemetry or json.loads(
        (REPO / "tools" / "preview" / "mock-telemetry.json").read_text())))
    proc = subprocess.run(["qml6", "tools/preview/probe.qml", "--", f"snapshot={snap}",
                           "expr=" + json.dumps(list(exprs.values()))],
                          cwd=REPO, env=dict(os.environ, **env), capture_output=True, text=True, timeout=60)
    found = re.search(r"PROBE (\[.*\])", proc.stderr + proc.stdout)
    assert found, proc.stderr[-800:]
    return dict(zip(exprs, json.loads(found.group(1)), strict=True))


@qml_only
def test_light_palette_meets_wcag_contrast(tmp_path):
    text = {f"primary {a}": f"String(item.primaryTextColor({a}))" for a in (0.3, 0.6, 0.82, 0.96)}
    text |= {f"muted {a}": f"String(item.mutedTextColor({a}))" for a in (0.55, 0.68, 0.8)}
    text |= {"warning": "String(item.warningColor())", "danger": "String(item.dangerColor())",
             "accent text": "String(item.accentTextColor())"}
    solid = {"border": "String(item.controlBorderColor())", "ring": "String(item.focusRingColor())"}
    solid |= {f"accent {p}": f"String(item.tabAccentColor('{p}'))" for p in PROVIDERS}
    fills = {"button": "String(item.buttonFillColor(0.04))", "hover": "String(item.overlayColor(0.08))",
             "field": "String(item.fieldFillColor())", "selected": "String(item.selectedFillColor(0.18))"}
    got = _probe_colours(tmp_path, LIGHT_ENV, {"light": "item.lightTheme", "banner": "String(item.bannerTextColor(0.72))",
                                               **text, **solid, **fills})
    assert got["light"] is True
    surfaces = {"window": BREEZE_LIGHT, **{k: _over(got[k], BREEZE_LIGHT) for k in fills}}
    for where, surface in surfaces.items():
        for name in text:
            assert _contrast_ratio(_over(got[name], surface), surface) >= 4.5, f"{name} on {where}"
    for name in solid:
        assert _contrast_ratio(_over(got[name], BREEZE_LIGHT), BREEZE_LIGHT) >= 3.0, name
    for amber in ("#fdeecf", "#fde3b0"):
        assert _contrast_ratio(_over(got["banner"], _hex_to_rgb(amber)), _hex_to_rgb(amber)) >= 4.5


@qml_only
def test_dark_theme_keeps_the_dark_palette(tmp_path):
    got = _probe_colours(tmp_path, SHOT_ENV, {
        "light": "item.lightTheme",
        "same": "Qt.colorEqual(item.primaryTextColor(), Qt.rgba(0.96, 0.97, 1, 0.96))"
                " && Qt.colorEqual(item.mutedTextColor(0.7), Qt.rgba(0.86, 0.9, 1, 0.7))"
                " && Qt.colorEqual(item.overlayColor(0.08), Qt.rgba(1, 1, 1, 0.08))"
                " && Qt.colorEqual(item.buttonFillColor(0.04), Qt.rgba(1, 1, 1, 0.04))",
    })
    assert got == {"light": False, "same": True}


@qml_only
@pytest.mark.parametrize("name,args", [
    ("light-widget-claude", ["provider=claude"]),
    ("light-widget-all", ["provider=all"]),
    ("light-cost-month", ["component=CostPopout", "graphMode=month"]),
    ("light-settings-alerts", ["component=SettingsPopout", "keys=Right,Space"]),
])
def test_light_render_matches_committed_screenshot(name, args, tmp_path):
    out = tmp_path / f"{name}.png"
    proc = subprocess.run(["qml6", "tools/preview/screenshot.qml", "--", f"today={SHOT_DAY}", "theme=light", *args,
                           f"out={out}"],
                          cwd=REPO, env=dict(os.environ, **LIGHT_ENV), capture_output=True, text=True, timeout=120)
    assert out.is_file(), proc.stderr[-600:]
    assert "TypeError" not in proc.stderr and "ReferenceError" not in proc.stderr, proc.stderr[-600:]
    assert out.read_bytes() == (SHOTS / f"{name}.png").read_bytes(), (
        f"render '{name}' no longer matches its baseline. Open BOTH images and compare before regenerating.")


def test_makefile_light_env_matches():
    mk = (REPO / "Makefile").read_text()
    assert "XDG_CONFIG_HOME=$(CURDIR)/tools/preview/xdg-config-light" in mk
    assert "BackgroundNormal=239,240,241" in (REPO / "tools/preview/xdg-config-light/kdeglobals").read_text()


def test_popup_colours_go_through_the_palette():
    """A bare white literal in the popup or a flyout vanishes on a light surface."""
    bad = []
    for path in [UI / "CostPopout.qml", UI / "SettingsPopout.qml", *sorted((UI / "components").glob("*.qml"))]:
        for n, line in enumerate(_strip_qml_comments(path.read_text()).splitlines(), 1):
            if (re.search(r"Qt\.rgba\(1, 1, 1,", line)
                    and not re.search(r"\.tone\(|lightTheme|\broot && btn\.root\.\w+ \?", line)
                    and path.name not in ("AccessibleTextField.qml", "ActivateArea.qml")):
                bad.append(f"{path.name}:{n}: {line.strip()}")
    assert not bad, "\n".join(bad)
    # AccessibleTextField's defaults are for dark surfaces, so every use sets its own colours.
    settings = (UI / "SettingsPopout.qml").read_text()
    uses = settings.count("AccessibleTextField {")
    assert uses and settings.count("fillColor: root.fieldFillColor()") == uses
    assert settings.count("ringColor: root.focusRingColor()") == uses


def test_every_provider_has_a_light_selected_icon():
    icons = UI.parent / "images" / "tallybar-provider-icons"
    for dark in icons.glob("*-selected.svg"):
        light = icons / dark.name.replace("-selected", "-selected-light")
        assert light.is_file(), light.name
        assert "white" not in light.read_text(), light.name


def test_is_light_surface():
    if not _node_runner.node_available():
        pytest.skip("node not available")
    got = _node_runner.eval_js(
        "const f = require(process.argv[1]);"
        "console.log(JSON.stringify(['#eff0f1', '#ffffff', '#202326', '#1c1c1e', '', 'nope', null].map(f.isLightSurface)));",
        str(UI / "lib" / "format.js"))
    assert got == [True, True, False, False, False, False, False]
