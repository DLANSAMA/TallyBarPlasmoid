"""Source-scanning guards for rules CLAUDE.md states in prose."""

import json
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
APPLET = REPO / "io.github.dlansama.tallybar" / "contents"
CODE_DIR = APPLET / "code"
UI = APPLET / "ui"
sys.path.insert(0, str(CODE_DIR))

import pricing_data  # noqa: E402


def _strip_qml_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def _function_body(src: str, name: str) -> str:
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", src)
    assert m, f"function {name} not found"
    depth, i = 1, m.end()
    while depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return src[m.end():i - 1]


# 1 -------------------------------------------------------------------------
def test_no_plasma5_theme_or_plasmoid_enum_constants_in_ui():
    bad = []
    for f in UI.rglob("*"):
        if f.suffix not in (".qml", ".js"):
            continue
        code = _strip_qml_comments(f.read_text())
        for m in re.finditer(r"\bPlasmaCore\.Theme\b|\bPlasmoid\.[A-Z]\w*", code):
            bad.append(f"{f.relative_to(REPO)}: {m.group(0)}")
        # Fixed-dark popup surfaces must not use Kirigami.Theme; only the frameless
        # CompactRepresentation (NoBackground) adapts to the Plasma panel theme.
        if f.name != "CompactRepresentation.qml":
            for m in re.finditer(r"\bKirigami\.Theme\b", code):
                bad.append(f"{f.relative_to(REPO)}: {m.group(0)}")
    assert not bad, "Plasma 6 API traps (use PlasmaCore.Types / the fixed palette): " + ", ".join(bad)


# 2 -------------------------------------------------------------------------
def test_usage_bars_never_recolour_by_percentage():
    compact = _strip_qml_comments((UI / "CompactRepresentation.qml").read_text())
    full = _strip_qml_comments((UI / "FullRepresentation.qml").read_text())
    for src, name, target in ((compact, "compactFillColor", "accentColor()"),
                              (full, "tabUsageColor", "tabAccentColor(")):
        body = _function_body(src, name)
        assert target in body, f"{name} must resolve to the provider accent"
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|Qt\.rgba|\"(?:red|orange|amber|yellow)\"|\?|\bif\b|warning|critical",
                             body, re.I), f"{name} must not recolour by percentage"
    bar = _strip_qml_comments((UI / "components" / "UsageProgressBar.qml").read_text())
    assert re.search(r"\bcolor:\s*bar\.fillColor\b", bar), \
        "UsageProgressBar fill must bind directly to bar.fillColor"
    assert not re.search(r"\bcolor:.*\b(?:warning|critical)\b", bar), \
        "UsageProgressBar must not recolour by percentage"
    assert "root.usageOpacityFromPercent(bar.pct," in bar, \
        "UsageProgressBar opacity must use bar.pct (not barPct)"

    card = _strip_qml_comments((UI / "components" / "UsageLimitCard.qml").read_text())
    assert "UsageProgressBar {" in card, "UsageLimitCard must instantiate UsageProgressBar"
    assert re.search(r"fillColor:\s*\(root && root\.accentColor\) \? root\.accentColor\(\) : \"#[0-9a-fA-F]+\"", card), \
        "metric bar fill must bind to root.accentColor()"

    overview = _strip_qml_comments((UI / "components" / "OverviewProviderRow.qml").read_text())
    assert "UsageProgressBar {" in overview, "OverviewProviderRow must instantiate UsageProgressBar"
    assert re.search(
        r"fillColor:\s*\(root && root\.tabAccentColor\) \? root\.tabAccentColor\(row\.providerKey\) : \"#[0-9a-fA-F]+\"",
        overview,
    ), "overview bar fill must bind to root.tabAccentColor(row.providerKey)"


# 3 -------------------------------------------------------------------------
def test_qml_provider_accents_match_backend():
    body = _function_body((UI / "lib" / "format.js").read_text(), "providerAccent")
    qml = dict(re.findall(r'providerKey === "(\w+)"\) return "(#[0-9a-fA-F]{6})"', body))
    qml["codex"] = re.findall(r'return "(#[0-9a-fA-F]{6})";', body)[-1]  # the default row is Codex's
    backend = dict(re.findall(r'"(\w+)": \{\*\*default_provider\([^)]*\), "accentColor": "(#[0-9a-fA-F]{6})"\}',
                              (CODE_DIR / "backend.py").read_text()))
    assert qml == backend, f"Fmt.providerAccent and backend accents differ: {qml} vs {backend}"


# 4 -------------------------------------------------------------------------
def test_python_exec_is_a_constant():
    src = (UI / "main.qml").read_text()
    m = re.search(r"property\s+string\s+pythonExec\s*:\s*(.+)", src)
    assert m
    assert re.fullmatch(r'"[^"$`]*"', m.group(1).strip()), "pythonExec must be a plain string literal"


# 7 -------------------------------------------------------------------------
@pytest.mark.parametrize("model", sorted(pricing_data.LIST_RATE_FROM))
def test_every_scheduled_list_rate_has_an_intro_row(model):
    assert any(k == model for k, _ in pricing_data._FALLBACK_PRICING), f"{model} row missing"
    date.fromisoformat(pricing_data.LIST_RATE_FROM[model][0])


# 8 -------------------------------------------------------------------------
def test_legacy_model_strings_never_map_gemini_3_1_pro():
    from providers import cost
    assert "gemini-3.1-pro" not in cost._LEGACY_MODEL_STRINGS


# 14 ------------------------------------------------------------------------
def test_qml_render_reads_shot_env_from_makefile():
    src = (REPO / "tests" / "test_qml_render.py").read_text()
    assert "SHOT_ENV := " in src, "tests/test_qml_render.py must read SHOT_ENV from the Makefile"
    assert not re.search(r"SHOT_ENV\s*=\s*dict\(", src), "SHOT_ENV must not be a hand-copied literal"


# 16 ------------------------------------------------------------------------
def test_atomic_write_recipe_lives_only_in_io_helpers():
    bad = []
    for f in CODE_DIR.rglob("*.py"):
        if f.name == "io_helpers.py":
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if re.search(r"\bos\.fsync\b|\bmkstemp\s*\(", line.split("#")[0]):
                bad.append(f"{f.relative_to(REPO)}:{n}")
    assert not bad, "use io_helpers.atomic_write_text: " + ", ".join(bad)


# 17 ------------------------------------------------------------------------
_DARK_SURFACES = {
    "#1c1c1e": (0x1C, 0x1C, 0x1E),
    "#141416": (0x14, 0x14, 0x16),
    "#232629": (0x23, 0x26, 0x29),
}


def _srgb_channel_to_linear(c8: float) -> float:
    c = c8 / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rel_luminance(rgb: tuple[float, float, float]) -> float:
    return (
        0.2126 * _srgb_channel_to_linear(rgb[0])
        + 0.7152 * _srgb_channel_to_linear(rgb[1])
        + 0.0722 * _srgb_channel_to_linear(rgb[2])
    )


def _contrast_ratio(fg: tuple[float, float, float], bg: tuple[float, float, float]) -> float:
    l1, l2 = _rel_luminance(fg), _rel_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _composite(fg: tuple[float, float, float], bg: tuple[float, float, float], alpha: float) -> tuple[float, float, float]:
    return (
        fg[0] * alpha + bg[0] * (1.0 - alpha),
        fg[1] * alpha + bg[1] * (1.0 - alpha),
        fg[2] * alpha + bg[2] * (1.0 - alpha),
    )


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", hex_color), f"expected 6-digit hex, got {hex_color!r}"
    return int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)


def test_accent_text_color_meets_wcag_contrast():
    """Run lib/format.js under node and verify Fmt.accentTextColor meets WCAG 2.2 SC 1.4.3
    (>= 4.5:1) on #1c1c1e, #141416, and #232629 at both 1.0 and 0.82 opacity for every
    provider in Fmt.providerAccent as well as arbitrary dark hex inputs."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; Fmt.accentTextColor not checked")

    format_js = UI / "lib" / "format.js"
    providers = ["codex", "claude", "gemini", "antigravity", "grok", "openrouter", "opencode"]
    all_providers = ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode"]
    arbitrary_dark = ["#000000", "#1a1a2e", "#333333", "#800000", "#004400", "#000080", "#2f74f5"]
    arbitrary_light = ["#ffffff", "#f5f5f5", "#ffeeaa", "#80ff80", "#c07f63", "#2f74f5", "#30b795"]
    breeze_light = (0xEF, 0xF0, 0xF1)
    script = (
        "const f = require(process.argv[1]);"
        "const providers = JSON.parse(process.argv[2]);"
        "const dark = JSON.parse(process.argv[3]);"
        "const allProviders = JSON.parse(process.argv[4]);"
        "const light = JSON.parse(process.argv[5]);"
        "const out = {"
        "  providers: Object.fromEntries(providers.map(p => [p, {raw: f.providerAccent(p), text: f.accentTextColor(f.providerAccent(p))}])),"
        "  lightProviders: Object.fromEntries(allProviders.map(p => [p, {raw: f.providerAccent(p), text: f.accentTextColor(f.providerAccent(p), undefined, '#eff0f1')}])),"
        "  dark: Object.fromEntries(dark.map(h => [h, f.accentTextColor(h)])),"
        "  light: Object.fromEntries(light.map(h => [h, f.accentTextColor(h, undefined, '#eff0f1')])),"
        "  lightArgbSurface: f.accentTextColor(f.providerAccent('claude'), undefined, '#ffeff0f1'),"
        "  darkArgbSurface: f.accentTextColor(f.providerAccent('gemini'), undefined, '#ff232629'),"
        "  bright: f.accentTextColor('#ffffff'),"
        "  custom: f.accentTextColor('#2f74f5', 7.0),"
        "  shortHex: f.accentTextColor('#00f'),"
        "  passthrough: f.accentTextColor('not-a-hex')"
        "};"
        "console.log(JSON.stringify(out));"
    )
    proc = subprocess.run(
        [node, "-e", script, str(format_js), json.dumps(providers), json.dumps(arbitrary_dark),
         json.dumps(all_providers), json.dumps(arbitrary_light)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    data = json.loads(proc.stdout)

    assert data["providers"]["gemini"]["text"] == "#79a5f9"
    assert data["darkArgbSurface"] == "#79a5f9"
    assert data["bright"] == "#ffffff"
    assert data["passthrough"] == "not-a-hex"
    assert _contrast_ratio(_hex_to_rgb(data["custom"]), _DARK_SURFACES["#232629"]) >= 7.0
    assert _contrast_ratio(_hex_to_rgb(data["shortHex"]), _DARK_SURFACES["#232629"]) >= 6.2
    assert _contrast_ratio(_hex_to_rgb(data["lightArgbSurface"]), breeze_light) >= 6.2

    for provider, pair in data["providers"].items():
        rgb = _hex_to_rgb(pair["text"])
        assert _contrast_ratio(rgb, _DARK_SURFACES["#232629"]) >= 6.2, f"{provider} ({pair['text']}) < 6.2 on #232629"
        for surface_hex, bg in _DARK_SURFACES.items():
            assert _contrast_ratio(rgb, bg) >= 4.5, f"{provider} ({pair['text']}) < 4.5 at 1.0 on {surface_hex}"
            assert _contrast_ratio(_composite(rgb, bg, 0.82), bg) >= 4.5, (
                f"{provider} ({pair['text']}) < 4.5 at 0.82 on {surface_hex}"
            )
        assert round(_contrast_ratio(_composite(rgb, _DARK_SURFACES["#232629"], 0.82), _DARK_SURFACES["#232629"]), 2) >= 4.64
        assert round(_contrast_ratio(_composite(rgb, _DARK_SURFACES["#1c1c1e"], 0.82), _DARK_SURFACES["#1c1c1e"]), 2) >= 5.08
        assert round(_contrast_ratio(_composite(rgb, _DARK_SURFACES["#141416"], 0.82), _DARK_SURFACES["#141416"]), 2) >= 5.39

    for provider, pair in data["lightProviders"].items():
        rgb = _hex_to_rgb(pair["text"])
        raw_rgb = _hex_to_rgb(pair["raw"])
        assert _rel_luminance(rgb) <= _rel_luminance(raw_rgb), f"{provider} should darken on Breeze Light"
        assert _contrast_ratio(rgb, breeze_light) >= 6.2, f"{provider} ({pair['text']}) < 6.2 on #eff0f1"
        assert _contrast_ratio(rgb, breeze_light) >= 4.5, f"{provider} ({pair['text']}) < 4.5 at 1.0 on #eff0f1"
        assert _contrast_ratio(_composite(rgb, breeze_light, 0.82), breeze_light) >= 4.5, (
            f"{provider} ({pair['text']}) < 4.5 at 0.82 on #eff0f1"
        )

    for hex_in, hex_out in data["dark"].items():
        rgb = _hex_to_rgb(hex_out)
        for surface_hex, bg in _DARK_SURFACES.items():
            assert _contrast_ratio(rgb, bg) >= 4.5, f"{hex_in} -> {hex_out} < 4.5 at 1.0 on {surface_hex}"
            assert _contrast_ratio(_composite(rgb, bg, 0.82), bg) >= 4.5, (
                f"{hex_in} -> {hex_out} < 4.5 at 0.82 on {surface_hex}"
            )

    for hex_in, hex_out in data["light"].items():
        rgb = _hex_to_rgb(hex_out)
        assert _contrast_ratio(rgb, breeze_light) >= 4.5, f"{hex_in} -> {hex_out} < 4.5 at 1.0 on #eff0f1"
        assert _contrast_ratio(_composite(rgb, breeze_light, 0.82), breeze_light) >= 4.5, (
            f"{hex_in} -> {hex_out} < 4.5 at 0.82 on #eff0f1"
        )


def test_muted_text_color_floor_and_accent_text_bindings():
    """Guard the 0.55 mutedTextColor alpha floor and accentTextColor() bindings on dark surfaces."""
    # Verify Qt.rgba(0.86, 0.9, 1, 0.55) meets >= 4.5:1 on every supported dark surface.
    muted_rgb = (0.86 * 255.0, 0.9 * 255.0, 1.0 * 255.0)
    for surface_hex, bg in _DARK_SURFACES.items():
        assert _contrast_ratio(_composite(muted_rgb, bg, 0.55), bg) >= 4.5, f"mutedTextColor(0.55) fails on {surface_hex}"

    full = _strip_qml_comments((UI / "FullRepresentation.qml").read_text())
    muted_body = _function_body(full, "mutedTextColor")
    assert "0.55" in muted_body and "Math.max" in muted_body, "mutedTextColor must enforce a 0.55 alpha floor"

    sub_floor = []
    for f in sorted(UI.rglob("*.qml")):
        code = _strip_qml_comments(f.read_text())
        for m in re.finditer(r"mutedTextColor\(\s*([0-9]*\.?[0-9]+)\s*\)", code):
            if float(m.group(1)) < 0.55:
                sub_floor.append(f"{f.relative_to(REPO)}:{m.group(0)}")
    assert not sub_floor, "mutedTextColor() called below 0.55 alpha floor: " + ", ".join(sub_floor)

    compact = _strip_qml_comments((UI / "CompactRepresentation.qml").read_text())
    assert "Fmt.accentTextColor(root.accentColor(), minContrast)" in _function_body(full, "accentTextColor")
    compact_accent_body = _function_body(compact, "accentTextColor")
    assert "Fmt.accentTextColor(root.accentColor(), undefined, String(Kirigami.Theme.backgroundColor))" in compact_accent_body
    primary_track = _qml_block_by_id(compact, "primaryTrack")
    secondary_track = _qml_block_by_id(compact, "secondaryTrack")
    assert "Kirigami.Theme.textColor" in primary_track and "0.30 : 0.18" in primary_track
    assert "Kirigami.Theme.textColor" in secondary_track and "0.22 : 0.13" in secondary_track
    assert "Qt.rgba(1, 1, 1," not in primary_track and "Qt.rgba(1, 1, 1," not in secondary_track
    assert re.search(r"id:\s*panelLabel[\s\S]*?color:\s*root\.textMode\s*\?\s*root\.accentTextColor\(\)", compact), (
        "CompactRepresentation panelLabel must bind color to root.accentTextColor() when textMode is active"
    )
    empty_state = _strip_qml_comments((UI / "components" / "EmptyStateSection.qml").read_text())
    assert "isLink ? root.accentTextColor()" in empty_state, (
        "EmptyStateSection link must bind color to root.accentTextColor()"
    )
    cost_popout = _strip_qml_comments((UI / "CostPopout.qml").read_text())
    assert "color: costPopout.visible ? root.accentTextColor()" in cost_popout, (
        "CostPopout burn rate must bind color to root.accentTextColor() when visible"
    )
    settings_popout = _strip_qml_comments((UI / "SettingsPopout.qml").read_text())
    assert 'import "lib/format.js" as Fmt' in settings_popout, (
        "SettingsPopout must import lib/format.js as Fmt"
    )
    status_color_body = _function_body(settings_popout, "integrationStatusColor")
    assert 'Fmt.accentTextColor("#2f74f5")' in status_color_body, (
        "SettingsPopout integrationStatusColor must lift configured-waiting via Fmt.accentTextColor"
    )
    assert 'root.copiedFeedbackKey === "diagnostics" ? root.accentTextColor(6.6)' in settings_popout, (
        "SettingsPopout Diagnostics Copied label must bind color to root.accentTextColor(6.6)"
    )

    node = shutil.which("node")
    if node is not None:
        format_js = UI / "lib" / "format.js"
        all_providers = ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode"]
        script = (
            "const f = require(process.argv[1]);"
            "const providers = JSON.parse(process.argv[2]);"
            "const out = {"
            "  waiting: f.accentTextColor('#2f74f5'),"
            "  copied: Object.fromEntries(providers.map(p => [p, f.accentTextColor(f.providerAccent(p), 6.6)]))"
            "};"
            "console.log(JSON.stringify(out));"
        )
        proc = subprocess.run(
            [node, "-e", script, str(format_js), json.dumps(all_providers)],
            capture_output=True, text=True, timeout=20, check=True,
        )
        data = json.loads(proc.stdout)

        waiting_rgb = _hex_to_rgb(data["waiting"])
        assert data["waiting"] == "#79a5f9"
        for surface_hex, bg in _DARK_SURFACES.items():
            card_bg = _composite((255.0, 255.0, 255.0), bg, 0.04)
            assert _contrast_ratio(waiting_rgb, card_bg) >= 4.5, (
                f"Waiting ({data['waiting']}) < 4.5 on +4% white over {surface_hex}"
            )

        for provider, hex_color in data["copied"].items():
            rgb = _hex_to_rgb(hex_color)
            for surface_hex, bg in _DARK_SURFACES.items():
                for alpha in (0.04, 0.06, 0.12):
                    overlay_bg = _composite((255.0, 255.0, 255.0), bg, alpha)
                    assert _contrast_ratio(rgb, overlay_bg) >= 4.5, (
                        f"{provider} ({hex_color}) < 4.5 on +{int(alpha * 100)}% white over {surface_hex}"
                    )


def test_contrast_text_color_meets_wcag_contrast():
    """Run lib/format.js under node and verify Fmt.contrastTextColor meets WCAG 2.2 SC 1.4.3
    (>= 4.5:1) across all five provider accents, opacities 0.00..1.00, arbitrary hex inputs,
    and dark surfaces (#1c1c1e, #141416, #232629), and verify monthCellTextColor delegates to it."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; Fmt.contrastTextColor not checked")

    format_js = UI / "lib" / "format.js"
    providers = ["codex", "claude", "gemini", "antigravity", "grok"]
    opacities = [round(i / 20.0, 2) for i in range(21)] + [0.28, 0.92]
    arbitrary_hex = [
        "#000000", "#ffffff", "#ff0000", "#00ff00", "#0000ff",
        "#ffff00", "#808080", "#30b795", "#c07f63", "#0f0", "#f0f",
    ]
    surfaces = list(_DARK_SURFACES.keys())
    script = (
        "const f = require(process.argv[1]);"
        "const providers = JSON.parse(process.argv[2]);"
        "const opacities = JSON.parse(process.argv[3]);"
        "const arbitrary = JSON.parse(process.argv[4]);"
        "const surfaces = JSON.parse(process.argv[5]);"
        "const provResults = [];"
        "for (const p of providers) {"
        "  const hex = f.providerAccent(p);"
        "  for (const s of surfaces) {"
        "    for (const a of opacities) {"
        "      provResults.push({provider: p, hex, surface: s, alpha: a, fg: f.contrastTextColor(hex, a, s)});"
        "    }"
        "  }"
        "}"
        "const arbResults = [];"
        "for (const hex of arbitrary) {"
        "  for (const s of surfaces) {"
        "    for (const a of [0.0, 0.28, 0.5, 0.92, 1.0]) {"
        "      arbResults.push({hex, surface: s, alpha: a, fg: f.contrastTextColor(hex, a, s)});"
        "    }"
        "  }"
        "}"
        "const out = {"
        "  providers: provResults,"
        "  arbitrary: arbResults,"
        "  defaultSurfaceWhite: f.contrastTextColor('#ffffff', 1.0),"
        "  defaultSurfaceDark: f.contrastTextColor('#30b795', 0.0),"
        "  antigravityPeak: f.contrastTextColor(f.providerAccent('antigravity'), 0.92),"
        "  antigravityHover: f.contrastTextColor(f.providerAccent('antigravity'), 1.0),"
        "  invalidHex: f.contrastTextColor('not-a-hex', 0.9),"
        "  nullHex: f.contrastTextColor(null, 0.9),"
        "  missingAlphaWhite: f.contrastTextColor('#ffffff'),"
        "  nanAlphaWhite: f.contrastTextColor('#ffffff', Number.NaN),"
        "  clampedLow: f.contrastTextColor('#ffffff', -0.5),"
        "  clampedHigh: f.contrastTextColor('#ffffff', 1.5)"
        "};"
        "console.log(JSON.stringify(out));"
    )
    proc = subprocess.run(
        [node, "-e", script, str(format_js), json.dumps(providers), json.dumps(opacities),
         json.dumps(arbitrary_hex), json.dumps(surfaces)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    data = json.loads(proc.stdout)

    assert data["defaultSurfaceWhite"] == "#000000"
    assert data["defaultSurfaceDark"] == "#ffffff"
    assert data["antigravityPeak"] == "#000000"
    assert data["antigravityHover"] == "#000000"
    assert data["invalidHex"] == "#ffffff"
    assert data["nullHex"] == "#ffffff"
    assert data["missingAlphaWhite"] == "#000000"
    assert data["nanAlphaWhite"] == "#000000"
    assert data["clampedLow"] == "#ffffff"
    assert data["clampedHigh"] == "#000000"

    def _expand_hex(h: str) -> tuple[int, int, int]:
        if len(h) == 4:
            h = "#" + h[1] * 2 + h[2] * 2 + h[3] * 2
        return _hex_to_rgb(h)

    for row in data["providers"]:
        assert row["fg"] in ("#ffffff", "#000000"), f"unexpected fg {row['fg']!r}"
        bg = _composite(_expand_hex(row["hex"]), _DARK_SURFACES[row["surface"]], row["alpha"])
        ratio = _contrast_ratio(_hex_to_rgb(row["fg"]), bg)
        assert ratio >= 4.5, (
            f"{row['provider']} ({row['hex']}) at alpha={row['alpha']} on {row['surface']} "
            f"returned {row['fg']} with contrast {ratio:.2f}:1 (< 4.5)"
        )

    for row in data["arbitrary"]:
        assert row["fg"] in ("#ffffff", "#000000"), f"unexpected fg {row['fg']!r}"
        bg = _composite(_expand_hex(row["hex"]), _DARK_SURFACES[row["surface"]], row["alpha"])
        ratio = _contrast_ratio(_hex_to_rgb(row["fg"]), bg)
        assert ratio >= 4.5, (
            f"{row['hex']} at alpha={row['alpha']} on {row['surface']} "
            f"returned {row['fg']} with contrast {ratio:.2f}:1 (< 4.5)"
        )

    full = _strip_qml_comments((UI / "FullRepresentation.qml").read_text())
    month_body = _function_body(full, "monthCellTextColor")
    assert "Fmt.contrastTextColor(root.accentColor()," in month_body, (
        "monthCellTextColor must delegate active cells to Fmt.contrastTextColor"
    )
    assert month_body.index("tokens > 0") < month_body.index('state === "today"'), (
        "monthCellTextColor must check tokens > 0 before the today branch"
    )
    cost_popout = _strip_qml_comments((UI / "CostPopout.qml").read_text())
    assert "color: root.monthCellTextColor(monthCell.bucket, monthCell.fillOpacity)" in cost_popout, (
        "CostPopout monthCell Text must pass monthCell.fillOpacity to root.monthCellTextColor"
    )


def _qml_block_by_id(src: str, item_id: str) -> str:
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


def test_control_borders_placeholders_and_banner_focus_rings_meet_wcag_contrast():
    """Guard WCAG 2.2 SC 1.4.11 (>= 3.0:1) non-text contrast for control borders and amber
    banner focus rings, and SC 1.4.3 (>= 4.5:1) placeholder contrast across dark surfaces."""
    white = (255.0, 255.0, 255.0)
    muted_rgb = (0.86 * 255.0, 0.9 * 255.0, 1.0 * 255.0)
    knob_rgb = _hex_to_rgb("#f5f6f8")
    incident_amber = (0.92 * 255.0, 0.6 * 255.0, 0.2 * 255.0)
    action_amber = (0.98 * 255.0, 0.78 * 255.0, 0.36 * 255.0)

    for surface_hex, bg in _DARK_SURFACES.items():
        # 1. controlBorderColor(0.48) vs dark surface, ToggleSwitch unchecked fill, and TextField fill.
        border_on_bg = _composite(white, bg, 0.48)
        toggle_fill = _composite(white, bg, 0.12)
        field_fill = _composite(white, bg, 0.06)

        assert _contrast_ratio(border_on_bg, bg) >= 3.0, f"controlBorderColor(0.48) < 3.0 on {surface_hex}"
        assert _contrast_ratio(border_on_bg, toggle_fill) >= 3.0, (
            f"ToggleSwitch border vs unchecked fill < 3.0 on {surface_hex}"
        )
        assert _contrast_ratio(knob_rgb, toggle_fill) >= 3.0, (
            f"ToggleSwitch knob vs unchecked fill < 3.0 on {surface_hex}"
        )
        assert _contrast_ratio(border_on_bg, field_fill) >= 3.0, (
            f"AccessibleTextField border vs fillColor < 3.0 on {surface_hex}"
        )

        # 2. AccessibleTextField default placeholderColor (0.55 white) and budgetField (mutedTextColor 0.60).
        default_ph = _composite(white, field_fill, 0.55)
        budget_ph = _composite(muted_rgb, field_fill, 0.60)
        assert _contrast_ratio(default_ph, field_fill) >= 4.5, (
            f"AccessibleTextField default placeholderColor < 4.5 on {surface_hex}"
        )
        assert _contrast_ratio(budget_ph, field_fill) >= 4.5, (
            f"budgetField placeholderColor < 4.5 on {surface_hex}"
        )

        # 3. ActivateArea 2px Qt.rgba(1, 1, 1, 0.9) focus ring on incidentBanner & degradedActionButton.
        for label, alpha in (("idle", 0.16), ("hover", 0.24)):
            incident_fill = _composite(incident_amber, bg, alpha)
            ring_on_incident = _composite(white, incident_fill, 0.9)
            assert _contrast_ratio(ring_on_incident, incident_fill) >= 3.0, (
                f"incidentBanner {label} focus ring < 3.0 on {surface_hex}"
            )

        degraded_fill = _composite(incident_amber, bg, 0.16)
        for label, alpha in (("idle", 0.20), ("hover", 0.30)):
            action_fill = _composite(action_amber, degraded_fill, alpha)
            ring_on_action = _composite(white, action_fill, 0.9)
            assert _contrast_ratio(ring_on_action, action_fill) >= 3.0, (
                f"degradedActionButton {label} focus ring vs pill fill < 3.0 on {surface_hex}"
            )
            assert _contrast_ratio(ring_on_action, degraded_fill) >= 3.0, (
                f"degradedActionButton {label} focus ring vs degradedBanner fill < 3.0 on {surface_hex}"
            )

    # Source-scanning guards: controlBorderColor floor & call sites.
    full = _strip_qml_comments((UI / "FullRepresentation.qml").read_text())
    border_body = _function_body(full, "controlBorderColor")
    assert "0.48" in border_body and "Math.max" in border_body, (
        "controlBorderColor must enforce a 0.48 alpha floor"
    )

    sub_floor = []
    for f in sorted(UI.rglob("*.qml")):
        code = _strip_qml_comments(f.read_text())
        for m in re.finditer(r"controlBorderColor\(\s*([0-9]*\.?[0-9]+)\s*\)", code):
            if float(m.group(1)) < 0.48:
                sub_floor.append(f"{f.relative_to(REPO)}:{m.group(0)}")
    assert not sub_floor, "controlBorderColor() called below 0.48 alpha floor: " + ", ".join(sub_floor)

    # Source-scanning guards: AccessibleTextField defaults.
    text_field = _strip_qml_comments((UI / "components" / "AccessibleTextField.qml").read_text())
    assert re.search(r"property\s+color\s+placeholderColor\s*:\s*Qt\.rgba\(\s*1\s*,\s*1\s*,\s*1\s*,\s*0\.55\s*\)", text_field), (
        "AccessibleTextField default placeholderColor must be Qt.rgba(1, 1, 1, 0.55)"
    )
    assert re.search(r"property\s+color\s+borderColor\s*:\s*Qt\.rgba\(\s*1\s*,\s*1\s*,\s*1\s*,\s*0\.48\s*\)", text_field), (
        "AccessibleTextField default borderColor must be Qt.rgba(1, 1, 1, 0.48)"
    )

    # Source-scanning guards: ToggleSwitch unchecked border & budgetField bindings.
    settings = _strip_qml_comments((UI / "SettingsPopout.qml").read_text())
    toggle_block = _qml_block_by_id(settings, "toggle")
    assert "border.width: toggle.checked ? 0 : 1" in toggle_block, (
        "ToggleSwitch must draw a 1px border when unchecked"
    )
    assert 'border.color: toggle.checked ? "transparent" : settingsPopout.root.controlBorderColor()' in toggle_block, (
        "ToggleSwitch unchecked border must bind to settingsPopout.root.controlBorderColor()"
    )

    budget_block = _qml_block_by_id(settings, "budgetField")
    assert "root.controlBorderColor()" in budget_block, (
        "budgetField borderColor must bind to root.controlBorderColor()"
    )
    assert "Qt.rgba(1, 1, 1, 0.14)" not in budget_block, (
        "budgetField must not use low-contrast 0.14 borderColor"
    )
    assert "placeholderColor: root.mutedTextColor(0.55)" not in budget_block, (
        "budgetField must not use 0.55 mutedTextColor placeholderColor"
    )

    # Source-scanning guards: incidentBanner & degradedActionButton use ActivateArea, not accentColor().
    incident_block = _qml_block_by_id(full, "incidentBanner")
    assert "ActivateArea {" in incident_block, "incidentBanner must use ActivateArea"
    assert "MouseArea {" not in incident_block, "incidentBanner must not use raw MouseArea"
    assert "ringRadius: incidentBanner.radius" in incident_block
    assert "stepWithArrows: false" in incident_block
    assert "root.accentColor()" not in incident_block, (
        "incidentBanner must not bind focus border to root.accentColor()"
    )

    degraded_btn_block = _qml_block_by_id(full, "degradedActionButton")
    assert "ActivateArea {" in degraded_btn_block, "degradedActionButton must use ActivateArea"
    assert "MouseArea {" not in degraded_btn_block, "degradedActionButton must not use raw MouseArea"
    assert "ringRadius: degradedActionButton.radius" in degraded_btn_block
    assert "stepWithArrows: false" in degraded_btn_block
    assert "root.accentColor()" not in degraded_btn_block, (
        "degradedActionButton must not bind focus ring to root.accentColor()"
    )


def test_accent_fill_color_meets_wcag_nontext_contrast():
    """Run lib/format.js under node and verify Fmt.accentFillColor meets WCAG 2.2 SC 1.4.11
    (>= 3.0:1) on Breeze Light (#eff0f1) and Breeze Dark (#232629) at 0.95, 0.72, and 0.62
    opacity for all 7 providers plus #e0a23c at 1.0, and guard CompactRepresentation.qml bindings."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; Fmt.accentFillColor not checked")

    format_js = UI / "lib" / "format.js"
    all_providers = ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode"]
    breeze_light = (0xEF, 0xF0, 0xF1)
    breeze_dark = _DARK_SURFACES["#232629"]
    script = (
        "const f = require(process.argv[1]);"
        "const allProviders = JSON.parse(process.argv[2]);"
        "const out = {"
        "  lightProviders: Object.fromEntries(allProviders.map(p => [p, {raw: f.providerAccent(p), fill: f.accentFillColor(f.providerAccent(p), '#eff0f1', 3.0, 0.62)}])),"
        "  darkProviders: Object.fromEntries(allProviders.map(p => [p, {raw: f.providerAccent(p), fill: f.accentFillColor(f.providerAccent(p), '#232629', 3.0, 0.62)}])),"
        "  badgeLight: f.accentFillColor('#e0a23c', '#eff0f1', 3.0, 1.0),"
        "  badgeDark: f.accentFillColor('#e0a23c', '#232629', 3.0, 1.0),"
        "  lightArgbSurface: f.accentFillColor(f.providerAccent('claude'), '#ffeff0f1', 3.0, 0.62),"
        "  darkArgbSurface: f.accentFillColor(f.providerAccent('gemini'), '#ff232629', 3.0, 0.62),"
        "  emptySurface: f.accentFillColor(f.providerAccent('gemini'), '', 3.0, 0.62),"
        "  invalidSurface: f.accentFillColor(f.providerAccent('gemini'), 'not-a-color', 3.0, 0.62),"
        "  missingAlpha: f.accentFillColor('#e0a23c', '#eff0f1', 3.0),"
        "  zeroAlpha: f.accentFillColor('#e0a23c', '#eff0f1', 3.0, 0),"
        "  negAlpha: f.accentFillColor('#e0a23c', '#eff0f1', 3.0, -0.5),"
        "  nanAlpha: f.accentFillColor('#e0a23c', '#eff0f1', 3.0, Number.NaN),"
        "  highAlpha: f.accentFillColor('#e0a23c', '#eff0f1', 3.0, 1.5),"
        "  shortHex: f.accentFillColor('#ff0', '#eff0f1', 3.0, 0.62),"
        "  passthrough: f.accentFillColor('not-a-hex', '#eff0f1', 3.0, 0.62),"
        "  nullHex: f.accentFillColor(null, '#eff0f1', 3.0, 0.62)"
        "};"
        "console.log(JSON.stringify(out));"
    )
    proc = subprocess.run(
        [node, "-e", script, str(format_js), json.dumps(all_providers)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    data = json.loads(proc.stdout)

    for provider, pair in data["lightProviders"].items():
        rgb = _hex_to_rgb(pair["fill"])
        raw_rgb = _hex_to_rgb(pair["raw"])
        assert _rel_luminance(rgb) <= _rel_luminance(raw_rgb), f"{provider} should darken on Breeze Light"
        for alpha in (0.95, 0.72, 0.62):
            ratio = _contrast_ratio(_composite(rgb, breeze_light, alpha), breeze_light)
            assert ratio >= 3.0, (
                f"{provider} ({pair['fill']}) at alpha={alpha} on #eff0f1 has contrast {ratio:.2f}:1 (< 3.0)"
            )

    for provider, pair in data["darkProviders"].items():
        rgb = _hex_to_rgb(pair["fill"])
        for alpha in (0.95, 0.72, 0.62):
            ratio = _contrast_ratio(_composite(rgb, breeze_dark, alpha), breeze_dark)
            assert ratio >= 3.0, (
                f"{provider} ({pair['fill']}) at alpha={alpha} on #232629 has contrast {ratio:.2f}:1 (< 3.0)"
            )

    for provider in ("antigravity", "copilot", "cursor"):
        pair = data["darkProviders"][provider]
        assert pair["fill"] == pair["raw"], (
            f"already-compliant {provider} on #232629 should return unchanged ({pair['raw']} vs {pair['fill']})"
        )

    badge_light_rgb = _hex_to_rgb(data["badgeLight"])
    assert _rel_luminance(badge_light_rgb) < _rel_luminance(_hex_to_rgb("#e0a23c"))
    assert _contrast_ratio(badge_light_rgb, breeze_light) >= 3.0
    assert data["badgeDark"] == "#e0a23c"
    assert _contrast_ratio(_hex_to_rgb(data["badgeDark"]), breeze_dark) >= 3.0

    assert data["lightArgbSurface"] == data["lightProviders"]["claude"]["fill"]
    assert data["darkArgbSurface"] == data["darkProviders"]["gemini"]["fill"]
    assert data["emptySurface"] == data["darkProviders"]["gemini"]["fill"]
    assert data["invalidSurface"] == data["darkProviders"]["gemini"]["fill"]

    for key in ("missingAlpha", "zeroAlpha", "negAlpha", "nanAlpha", "highAlpha"):
        assert data[key] == data["badgeLight"], f"{key} should clamp/default to alpha=1.0"
    assert _contrast_ratio(_composite(_hex_to_rgb(data["shortHex"]), breeze_light, 0.62), breeze_light) >= 3.0
    assert data["passthrough"] == "not-a-hex"
    assert data["nullHex"] is None

    compact = _strip_qml_comments((UI / "CompactRepresentation.qml").read_text())
    fill_body = _function_body(compact, "compactFillColor")
    assert "Fmt.accentFillColor(root.accentColor(), String(Kirigami.Theme.backgroundColor), 3.0, 0.62)" in fill_body
    status_body = _function_body(compact, "statusIndicatorColor")
    assert 'Fmt.accentFillColor("#e0a23c", String(Kirigami.Theme.backgroundColor), 3.0, 1.0)' in status_body

    primary_fill = _qml_block_by_id(compact, "primaryFill")
    secondary_fill = _qml_block_by_id(compact, "secondaryFill")
    assert "color: root.compactFillColor()" in primary_fill
    assert "color: root.compactFillColor()" in secondary_fill

    status_bad_badge = _qml_block_by_id(compact, "statusBadBadge")
    reading_stale_badge = _qml_block_by_id(compact, "readingStaleBadge")
    assert "color: root.statusIndicatorColor()" in status_bad_badge
    assert "#e0a23c" not in status_bad_badge
    assert "border.color: root.statusIndicatorColor()" in reading_stale_badge
    assert "#e0a23c" not in reading_stale_badge


