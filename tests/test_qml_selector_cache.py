"""Regression guards for reactive QML readonly property selector caches and JS helper memoization."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"
FULL_REP = UI / "FullRepresentation.qml"
COMPACT_REP = UI / "CompactRepresentation.qml"
PROVIDER_TAB_BAR = UI / "components" / "ProviderTabBar.qml"
UI_HELPERS_JS = UI / "lib" / "ui_helpers.js"
FORMAT_JS = UI / "lib" / "format.js"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def _extract_block(src: str, start_brace: int) -> str:
    depth, i = 1, start_brace + 1
    while i < len(src) and depth:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
    return src[start_brace + 1:i - 1]


def _function_body(src: str, name: str) -> str:
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", src)
    assert m, f"function {name}() not found"
    return _extract_block(src, m.end() - 1)


def test_full_representation_caches_derived_selectors_in_readonly_properties():
    code = _strip_comments(FULL_REP.read_text(encoding="utf-8"))

    for prop_type, prop_name in (
        ("var", "cachedAllAiTotals"),
        ("var", "cachedSwitcherTabs"),
        ("string", "highestPressureKey"),
        ("string", "currentAccentColor"),
        ("var", "cachedUsageLimits"),
        ("var", "cachedTabStatusBad"),
    ):
        assert re.search(rf"readonly\s+property\s+{prop_type}\s+{prop_name}\s*:", code), (
            f"FullRepresentation.qml missing `readonly property {prop_type} {prop_name}` cache"
        )

    # Wrapper methods route through cached properties in O(1).
    assert "return root.cachedAllAiTotals;" in _function_body(code, "allAiTotals")
    assert "return root.cachedSwitcherTabs;" in _function_body(code, "switcherTabs")
    assert "return root.cachedUsageLimits;" in _function_body(code, "usageLimits")
    assert "return root.currentAccentColor;" in _function_body(code, "accentColor")
    assert "root.cachedTabStatusBad" in _function_body(code, "tabStatusBad")

    # Expensive helpers are only invoked once inside their readonly property caches.
    assert code.count("UIHelpers.allAiTotals(") == 1
    assert code.count("UIHelpers.highestPressureProviderKey(") == 1

    # Integer Repeater model for usage limits is preserved.
    assert "model: root.isAllView() ? 0 : root.usageLimits().length" in code


def test_compact_representation_promotes_selectors_and_gates_panel_label_color():
    code = _strip_comments(COMPACT_REP.read_text(encoding="utf-8"))

    for prop_type, prop_name in (
        ("string", "effectiveProviderKey"),
        ("var", "currentProviderData"),
        ("var", "currentUsageRows"),
        ("string", "currentAccentColor"),
    ):
        assert re.search(rf"readonly\s+property\s+{prop_type}\s+{prop_name}\s*:", code), (
            f"CompactRepresentation.qml missing `readonly property {prop_type} {prop_name}`"
        )

    # Wrapper methods delegate to the cached properties.
    assert "return root.currentProviderData;" in _function_body(code, "providerData")
    assert "return root.currentUsageRows;" in _function_body(code, "usageRows")
    assert "return root.currentAccentColor;" in _function_body(code, "accentColor")

    # highestPressureProviderKey() and usageLimits() are only called once in their readonly properties.
    assert code.count("UIHelpers.highestPressureProviderKey(") == 1
    assert code.count("UIHelpers.usageLimits(") == 1
    assert "UIHelpers.providerWorstPercent(" not in code

    # panelLabel skips accentTextColor() while textMode is false.
    assert re.search(r"id:\s*panelLabel[\s\S]*?color:\s*root\.textMode\s*\?\s*root\.accentTextColor\(\)", code)


def test_provider_tab_bar_hoists_switcher_tabs_and_delegate_status_calls():
    code = _strip_comments(PROVIDER_TAB_BAR.read_text(encoding="utf-8"))

    assert re.search(r"readonly\s+property\s+var\s+tabsList\s*:\s*root\s*\?\s*root\.switcherTabs\(\)\s*:\s*\[\]", code)
    assert code.count("root.switcherTabs(") == 1, (
        "ProviderTabBar.qml should call root.switcherTabs() only once via providerDock.tabsList"
    )
    assert "model: Math.max(1, providerDock.tabsList.length)" in code

    assert re.search(r"readonly\s+property\s+bool\s+statusBad\s*:\s*root\.tabStatusBad\(providerTab\.providerKey\)", code)
    assert code.count("root.tabStatusBad(") == 1, (
        "ProviderTabBar.qml should call root.tabStatusBad() only once per delegate via providerTab.statusBad"
    )
    assert re.search(r"readonly\s+property\s+bool\s+muted\s*:\s*root\.providerMuted\(providerTab\.providerKey\)", code)
    assert code.count("root.providerMuted(") == 1, (
        "ProviderTabBar.qml should call root.providerMuted() only once per delegate via providerTab.muted"
    )


def test_highest_pressure_provider_key_scans_usage_limits_once_per_provider():
    src = _strip_comments(UI_HELPERS_JS.read_text(encoding="utf-8"))
    body = _function_body(src, "highestPressureProviderKey")
    assert body.count("usageLimits(") == 1
    assert "providerWorstPercent(" not in body

    # Ensure no .pragma library was added (would break Node.js require() parity tests).
    assert ".pragma library" not in UI_HELPERS_JS.read_text(encoding="utf-8")
    assert ".pragma library" not in FORMAT_JS.read_text(encoding="utf-8")

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    script = """
    const H = require(process.argv[1]);
    const providers = {
        claude: { status: "ok", limits: [{ percent: 45 }, { percent: 99, isExtraUsage: true }] },
        codex: { status: "ok", limits: [{ percent: 72 }, { percent: 15, idle: true }] },
        gemini: { status: "ok", limits: [{ percent: 88 }] },
        grok: { status: "timeout", limits: [] },
    };
    const r1 = H.highestPressureProviderKey(providers, ["claude", "codex", "gemini", "grok"], []);
    const r2 = H.highestPressureProviderKey(providers, ["claude", "codex", "gemini", "grok"], ["gemini"]);
    const r3 = H.highestPressureProviderKey(
        { a: { status: "ok", limits: [] }, b: { status: "timeout", limits: [] } },
        ["a", "b"],
        []
    );
    const r4 = H.highestPressureProviderKey(
        { a: { status: "ok", limits: [{ percent: 10 }] } },
        ["a"],
        ["a"]
    );
    console.log(JSON.stringify({ r1, r2, r3, r4 }));
    """
    proc = subprocess.run([node, "-e", script, str(UI_HELPERS_JS)], capture_output=True, text=True, check=True, timeout=15)
    out = json.loads(proc.stdout)
    assert out == {"r1": "gemini", "r2": "codex", "r3": "b", "r4": "a"}


def test_format_js_caches_accent_text_color_by_hex_and_target():
    src = _strip_comments(FORMAT_JS.read_text(encoding="utf-8"))
    assert "_accentTextColorCache" in src

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    script = """
    const F = require(process.argv[1]);
    const a1 = F.accentTextColor("#d97757");
    const a2 = F.accentTextColor("#D97757");
    const a3 = F.accentTextColor(" #d97757 ", 6.2);
    const a4 = F.accentTextColor("#d97757", 4.5);
    const inv = F.accentTextColor("not-a-hex");
    const nonStr = F.accentTextColor(null);
    console.log(JSON.stringify({ a1, a2, a3, a4, inv, nonStr }));
    """
    proc = subprocess.run([node, "-e", script, str(FORMAT_JS)], capture_output=True, text=True, check=True, timeout=15)
    out = json.loads(proc.stdout)
    assert out["a1"] == out["a2"] == out["a3"]
    assert out["a1"].startswith("#") and len(out["a1"]) == 7
    assert out["a4"].startswith("#") and len(out["a4"]) == 7
    assert out["inv"] == "not-a-hex"
    assert out["nonStr"] is None


def test_format_js_normalizes_invalid_surface_and_evicts_cache_at_256():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    script = """
    const fs = require("fs");
    const vm = require("vm");
    const src = fs.readFileSync(process.argv[1], "utf8");
    const api = vm.runInNewContext(
        src + "\\n({ accentTextColor, accentFillColor, _accentTextColorCache, getSize: () => _accentTextColorCacheSize });",
        {}
    );

    const tDefault = api.accentTextColor("#d97757");
    const tEmpty = api.accentTextColor("#d97757", undefined, "");
    const tInv1 = api.accentTextColor("#d97757", undefined, "not-a-color");
    const tInv2 = api.accentTextColor("#d97757", undefined, "garbage-surface");
    const tNullHex = api.accentTextColor(null, undefined, "not-a-color");
    const tBadHex = api.accentTextColor("not-a-hex", undefined, "not-a-color");
    const keysAfterInvalidSurface = Object.keys(api._accentTextColorCache);
    const sizeAfterInvalidSurface = api.getSize();

    const fDefault = api.accentFillColor("#2f74f5", "#232629", 3.0, 0.62);
    const fInv1 = api.accentFillColor("#2f74f5", "not-a-color", 3.0, 0.62);
    const fInv2 = api.accentFillColor("#2f74f5", "still-invalid", 3.0, 0.62);
    const sizeAfterFillInvalid = api.getSize();

    // Fill remaining slots up to 256 entries.
    for (let i = 0; i < 254; ++i) {
        const hex = "#" + i.toString(16).padStart(6, "0");
        api.accentTextColor(hex);
    }
    const sizeAt256 = api.getSize();
    const keyCountAt256 = Object.keys(api._accentTextColorCache).length;

    // 257th distinct entry triggers full eviction before inserting the new entry.
    const evictedResult = api.accentTextColor("#abcdef");
    const sizeAfterEviction = api.getSize();
    const keyCountAfterEviction = Object.keys(api._accentTextColorCache).length;

    console.log(JSON.stringify({
        tDefault, tEmpty, tInv1, tInv2, tNullHex, tBadHex,
        keysAfterInvalidSurface, sizeAfterInvalidSurface,
        fDefault, fInv1, fInv2, sizeAfterFillInvalid,
        sizeAt256, keyCountAt256,
        evictedResult, sizeAfterEviction, keyCountAfterEviction,
    }));
    """
    proc = subprocess.run([node, "-e", script, str(FORMAT_JS)], capture_output=True, text=True, check=True, timeout=15)
    out = json.loads(proc.stdout)

    assert out["tDefault"] == out["tEmpty"] == out["tInv1"] == out["tInv2"]
    assert out["tNullHex"] is None
    assert out["tBadHex"] == "not-a-hex"
    assert out["sizeAfterInvalidSurface"] == 1
    assert len(out["keysAfterInvalidSurface"]) == 1
    assert "#232629" in out["keysAfterInvalidSurface"][0]

    assert out["fDefault"] == out["fInv1"] == out["fInv2"]
    assert out["sizeAfterFillInvalid"] == 2

    assert out["sizeAt256"] == 256
    assert out["keyCountAt256"] == 256
    assert out["evictedResult"].startswith("#") and len(out["evictedResult"]) == 7
    assert out["sizeAfterEviction"] == 1
    assert out["keyCountAfterEviction"] == 1
