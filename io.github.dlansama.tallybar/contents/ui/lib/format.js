// Shared compact token-count formatter — the SINGLE source for the "13.4M tok" style strings.
//
// Must match accounting.compact_token_count (Python), which prints the same strings on the
// backend cost lines: carry at the 1000-of-a-unit boundary (999.5K -> 1M), trim trailing
// zeros, half-up rounding (Math.round, matching Python int(x + 0.5)).
// → tests/test_compact_count_parity.py
//
// The trailing CommonJS export exists only so the node parity test can require() this file;
// QML ignores it (`module` is undefined there, so `typeof module` evaluates to "undefined").

function trimDecimals(str) {
    if (str.indexOf('.') === -1)
        return str;
    return str.replace(/0+$/, "").replace(/\.$/, "");
}

// amount / div to `decimals` places with ties rounded up, in integer arithmetic: toFixed
// misreads a decimal tie that has no exact binary form (1005000 / 1e6 is 1.00499...).
function fixedHalfUp(amount, div, decimals) {
    const scale = Math.pow(10, decimals);
    const whole0 = Math.floor(amount / div);
    const rest = amount - whole0 * div;
    const scaled = whole0 * scale + Math.floor((rest * scale * 2 + div) / (2 * div));
    const whole = Math.floor(scaled / scale);
    let frac = String(scaled - whole * scale);
    while (frac.length < decimals) frac = "0" + frac;
    return whole + "." + frac;
}

function compactCount(value) {
    let amount = Math.max(0, Math.round(Number(value || 0)));
    if (!isFinite(amount)) return "0";
    const units = [
        { div: 1e12, suffix: "T" },
        { div: 1e9, suffix: "B" },
        { div: 1e6, suffix: "M" },
        { div: 1e3, suffix: "K" }
    ];
    for (let i = 0; i < units.length; ++i) {
        const u = units[i];
        if (amount >= u.div) {
            const n = amount / u.div;
            // The top tier has nowhere to carry to: "1000T" stays "1000T".
            const top = i === 0;

            if (u.suffix === "K") {
                let rounded = Math.round(n);
                if (rounded >= 1000) {
                    amount = Math.round(amount / 1000) * 1000;
                    return compactCount(amount);
                }
                return rounded.toString() + "K";
            }

            if (n >= 100) {
                let rounded = Math.round(n);
                if (rounded >= 1000 && !top) {
                    amount = Math.round(amount / u.div) * u.div;
                    return compactCount(amount);
                }
                return rounded.toString() + u.suffix;
            }

            if (n >= 10) {
                let formatted = trimDecimals(fixedHalfUp(amount, u.div, 1));
                if (Number(formatted) >= 100 && !top) {
                    amount = Math.round(amount / u.div) * u.div;
                    return compactCount(amount);
                }
                return formatted + u.suffix;
            }

            let formatted = trimDecimals(fixedHalfUp(amount, u.div, 2));
            if (Number(formatted) >= 10 && !top) {
                amount = Math.round(amount / u.div) * u.div;
                return compactCount(amount);
            }
            return formatted + u.suffix;
        }
    }
    return amount.toString();
}

// Per-provider accent fallback for before telemetry arrives / a missing accentColor.
// Must match the backend accents. → tests/test_enforced_rules.py::test_qml_provider_accents_match_backend
function providerAccent(providerKey) {
    if (providerKey === "claude") return "#c07f63";
    if (providerKey === "gemini") return "#2f74f5";
    if (providerKey === "antigravity") return "#30b795";
    if (providerKey === "grok") return "#1d9bf0";
    if (providerKey === "copilot") return "#a78bfa";
    if (providerKey === "cursor") return "#38bdf8";
    if (providerKey === "openrouter") return "#2dd4bf";
    if (providerKey === "opencode") return "#8b5cf6";
    return "#218df4";
}

// Resolve the first installed family from an Apple-first preference list (both
// representations share the same list so the panel and popup can't pick different fonts).
// Returns "" — Qt's default application font — when none are installed.
function pickFont(availableFonts, prefs) {
    for (var i = 0; i < prefs.length; ++i) {
        if (availableFonts.indexOf(prefs[i]) >= 0)
            return prefs[i];
    }
    return "";
}

function _srgbChannelToLinear(c8) {
    const c = c8 / 255.0;
    return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

function _relativeLuminance(r, g, b) {
    return 0.2126 * _srgbChannelToLinear(r)
        + 0.7152 * _srgbChannelToLinear(g)
        + 0.0722 * _srgbChannelToLinear(b);
}

function _contrastRatio(l1, l2) {
    const hi = Math.max(l1, l2);
    const lo = Math.min(l1, l2);
    return (hi + 0.05) / (lo + 0.05);
}

function _parseHexRgb(hexColor) {
    if (hexColor === null || hexColor === undefined) return null;
    const trimmed = String(hexColor).trim();
    const m6 = trimmed.match(/^#([0-9a-fA-F]{6})$/);
    if (m6) {
        const h = m6[1];
        return [
            parseInt(h.substring(0, 2), 16),
            parseInt(h.substring(2, 4), 16),
            parseInt(h.substring(4, 6), 16)
        ];
    }
    const m8 = trimmed.match(/^#([0-9a-fA-F]{8})$/);
    if (m8) {
        const h = m8[1];
        return [
            parseInt(h.substring(2, 4), 16),
            parseInt(h.substring(4, 6), 16),
            parseInt(h.substring(6, 8), 16)
        ];
    }
    const m3 = trimmed.match(/^#([0-9a-fA-F]{3})$/);
    if (m3) {
        const h = m3[1];
        return [
            parseInt(h.charAt(0) + h.charAt(0), 16),
            parseInt(h.charAt(1) + h.charAt(1), 16),
            parseInt(h.charAt(2) + h.charAt(2), 16)
        ];
    }
    return null;
}

function _rgbToHex(r, g, b) {
    const parts = [r, g, b];
    let out = "#";
    for (let i = 0; i < 3; ++i) {
        const v = Math.max(0, Math.min(255, Math.round(parts[i])));
        out += (v < 16 ? "0" : "") + v.toString(16);
    }
    return out;
}

const _accentTextColorCache = {};
let _accentTextColorCacheSize = 0;

// Adjust an accent hex color toward #ffffff (dark surfaces) or #000000 (light surfaces,
// luminance > 0.5) until it reaches minContrast against surfaceHex (default #232629,
// Breeze Dark) so normal-size accent text stays WCAG AA legible at 1.0 and 0.82 opacity.
// → tests/test_enforced_rules.py::test_accent_text_color_meets_wcag_contrast
function accentTextColor(hexColor, minContrast, surfaceHex) {
    if (typeof hexColor !== "string") return hexColor;
    const surfaceKey = (typeof surfaceHex === "string"
        ? surfaceHex.trim().toLowerCase()
        : (surfaceHex !== undefined && surfaceHex !== null ? String(surfaceHex).trim().toLowerCase() : "")) || "#232629";
    const surfaceRgb = _parseHexRgb(surfaceKey) || [0x23, 0x26, 0x29];
    const bgLum = _relativeLuminance(surfaceRgb[0], surfaceRgb[1], surfaceRgb[2]);
    const defaultTarget = bgLum > 0.5 ? 7.0 : 6.2;
    const rawTarget = Number(minContrast);
    const target = (minContrast !== undefined && minContrast !== null && minContrast !== "" && isFinite(rawTarget) && rawTarget > 0)
        ? rawTarget : defaultTarget;
    const cacheKey = hexColor.trim().toLowerCase() + "|" + target + "|" + surfaceKey;
    if (Object.prototype.hasOwnProperty.call(_accentTextColorCache, cacheKey))
        return _accentTextColorCache[cacheKey];

    const rgb = _parseHexRgb(hexColor);
    if (!rgb) return hexColor;
    let result;
    if (_contrastRatio(_relativeLuminance(rgb[0], rgb[1], rgb[2]), bgLum) >= target) {
        result = _rgbToHex(rgb[0], rgb[1], rgb[2]);
    } else {
        const goal = bgLum > 0.5 ? 0 : 255;
        let lo = 0.0;
        let hi = 1.0;
        for (let i = 0; i < 24; ++i) {
            const mid = (lo + hi) / 2.0;
            const r = Math.round(rgb[0] + (goal - rgb[0]) * mid);
            const g = Math.round(rgb[1] + (goal - rgb[1]) * mid);
            const b = Math.round(rgb[2] + (goal - rgb[2]) * mid);
            if (_contrastRatio(_relativeLuminance(r, g, b), bgLum) >= target)
                hi = mid;
            else
                lo = mid;
        }
        result = _rgbToHex(
            Math.round(rgb[0] + (goal - rgb[0]) * hi),
            Math.round(rgb[1] + (goal - rgb[1]) * hi),
            Math.round(rgb[2] + (goal - rgb[2]) * hi)
        );
    }

    if (_accentTextColorCacheSize >= 256) {
        for (const k in _accentTextColorCache) {
            if (Object.prototype.hasOwnProperty.call(_accentTextColorCache, k))
                delete _accentTextColorCache[k];
        }
        _accentTextColorCacheSize = 0;
    }
    _accentTextColorCache[cacheKey] = result;
    _accentTextColorCacheSize += 1;
    return result;
}

function _compositeRgb(fgR, fgG, fgB, bgRgb, alpha) {
    const inv = 1.0 - alpha;
    return [
        fgR * alpha + bgRgb[0] * inv,
        fgG * alpha + bgRgb[1] * inv,
        fgB * alpha + bgRgb[2] * inv
    ];
}

// Adjust a fill hex color toward #ffffff (dark surfaces) or #000000 (light surfaces,
// luminance > 0.5) until alpha-composited over surfaceHex at alpha it reaches minContrast
// (default 3.0 for WCAG 2.2 SC 1.4.11 non-text contrast).
// → tests/test_enforced_rules.py::test_accent_fill_color_meets_wcag_nontext_contrast
function accentFillColor(hexColor, surfaceHex, minContrast, alpha) {
    if (typeof hexColor !== "string") return hexColor;
    const rawSurface = (typeof surfaceHex === "string"
        ? surfaceHex.trim().toLowerCase()
        : (surfaceHex !== undefined && surfaceHex !== null ? String(surfaceHex).trim().toLowerCase() : ""));
    const parsedSurface = _parseHexRgb(rawSurface);
    const surfaceRgb = parsedSurface || [0x23, 0x26, 0x29];
    const surfaceKey = parsedSurface ? rawSurface : "#232629";
    const bgLum = _relativeLuminance(surfaceRgb[0], surfaceRgb[1], surfaceRgb[2]);
    const rawTarget = Number(minContrast);
    const target = (minContrast !== undefined && minContrast !== null && minContrast !== "" && isFinite(rawTarget) && rawTarget > 0)
        ? rawTarget : 3.0;
    const rawAlpha = Number(alpha);
    const effectiveAlpha = (alpha === undefined || alpha === null || alpha === "" || !isFinite(rawAlpha) || rawAlpha <= 0)
        ? 1.0 : Math.min(1.0, rawAlpha);
    const cacheKey = "fill|" + hexColor.trim().toLowerCase() + "|" + target + "|" + surfaceKey + "|" + effectiveAlpha;
    if (Object.prototype.hasOwnProperty.call(_accentTextColorCache, cacheKey))
        return _accentTextColorCache[cacheKey];

    const rgb = _parseHexRgb(hexColor);
    if (!rgb) return hexColor;
    let result;
    const initComp = _compositeRgb(rgb[0], rgb[1], rgb[2], surfaceRgb, effectiveAlpha);
    if (_contrastRatio(_relativeLuminance(initComp[0], initComp[1], initComp[2]), bgLum) >= target) {
        result = _rgbToHex(rgb[0], rgb[1], rgb[2]);
    } else {
        const goal = bgLum > 0.5 ? 0 : 255;
        let lo = 0.0;
        let hi = 1.0;
        for (let i = 0; i < 24; ++i) {
            const mid = (lo + hi) / 2.0;
            const r = Math.round(rgb[0] + (goal - rgb[0]) * mid);
            const g = Math.round(rgb[1] + (goal - rgb[1]) * mid);
            const b = Math.round(rgb[2] + (goal - rgb[2]) * mid);
            const comp = _compositeRgb(r, g, b, surfaceRgb, effectiveAlpha);
            if (_contrastRatio(_relativeLuminance(comp[0], comp[1], comp[2]), bgLum) >= target)
                hi = mid;
            else
                lo = mid;
        }
        result = _rgbToHex(
            Math.round(rgb[0] + (goal - rgb[0]) * hi),
            Math.round(rgb[1] + (goal - rgb[1]) * hi),
            Math.round(rgb[2] + (goal - rgb[2]) * hi)
        );
    }

    if (_accentTextColorCacheSize >= 256) {
        for (const k in _accentTextColorCache) {
            if (Object.prototype.hasOwnProperty.call(_accentTextColorCache, k))
                delete _accentTextColorCache[k];
        }
        _accentTextColorCacheSize = 0;
    }
    _accentTextColorCache[cacheKey] = result;
    _accentTextColorCacheSize += 1;
    return result;
}

// Pick #ffffff or #000000 for higher WCAG contrast against fillHex alpha-composited
// over surfaceHex (default #1c1c1e). → tests/test_enforced_rules.py::test_contrast_text_color_meets_wcag_contrast
function contrastTextColor(fillHex, fillAlpha, surfaceHex) {
    const fillRgb = _parseHexRgb(fillHex);
    if (!fillRgb) return "#ffffff";
    const surfaceRgb = _parseHexRgb(surfaceHex) || [0x1c, 0x1c, 0x1e];
    const rawAlpha = Number(fillAlpha);
    const alpha = (fillAlpha === undefined || fillAlpha === null || fillAlpha === "" || !isFinite(rawAlpha))
        ? 1.0
        : Math.max(0.0, Math.min(1.0, rawAlpha));
    const r = fillRgb[0] * alpha + surfaceRgb[0] * (1.0 - alpha);
    const g = fillRgb[1] * alpha + surfaceRgb[1] * (1.0 - alpha);
    const b = fillRgb[2] * alpha + surfaceRgb[2] * (1.0 - alpha);
    const bgLum = _relativeLuminance(r, g, b);
    return _contrastRatio(1.0, bgLum) >= _contrastRatio(0.0, bgLum) ? "#ffffff" : "#000000";
}

// Compute a clamped system font scale factor [1.0, 2.0] relative to KDE Plasma's 10pt
// baseline (13.333px at 96 DPI when pointSize is unset). Follows WCAG Technique G142.
function textScale(pointSize, fallbackPixelSize) {
    const pt = Number(pointSize);
    let raw = 1.0;
    if (isFinite(pt) && pt > 0) {
        raw = pt / 10.0;
    } else {
        const px = Number(fallbackPixelSize);
        if (isFinite(px) && px > 0)
            raw = px / (10.0 * 96.0 / 72.0);
    }
    return Math.max(1.0, Math.min(2.0, raw));
}

function scaledPx(basePx, scale) {
    const base = Number(basePx);
    if (!isFinite(base))
        return 0;
    const s = Number(scale);
    const factor = (isFinite(s) && s > 0) ? Math.max(1.0, Math.min(2.0, s)) : 1.0;
    return Math.round(base * factor);
}

if (typeof module !== 'undefined') {
    module.exports = { compactCount: compactCount, trimDecimals: trimDecimals,
                       providerAccent: providerAccent, pickFont: pickFont,
                       accentTextColor: accentTextColor,
                       accentFillColor: accentFillColor,
                       contrastTextColor: contrastTextColor,
                       textScale: textScale, scaledPx: scaledPx };
}
