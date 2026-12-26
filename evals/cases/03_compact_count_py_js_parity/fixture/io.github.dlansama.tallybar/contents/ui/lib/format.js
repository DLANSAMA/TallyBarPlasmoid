// Shared QML compact token-count formatter (fixture).

function trimDecimals(str) {
    return str.indexOf(".") === -1 ? str : str.replace(/\.0$/, "");
}

function compactCount(n) {
    const value = Math.max(0, Math.round(Number(n || 0)));
    if (!isFinite(value)) return "0";
    if (value >= 1e6) {
        const scaled = Math.round((value / 1e6) * 10) / 10;
        return trimDecimals(scaled.toFixed(1)) + "M";
    }
    if (value >= 1e3) {
        const scaled = Math.round((value / 1e3) * 10) / 10;
        if (scaled >= 1000) {
            return trimDecimals((Math.round((scaled / 1000) * 10) / 10).toFixed(1)) + "M";
        }
        return trimDecimals(scaled.toFixed(1)) + "K";
    }
    return String(value);
}

if (typeof module !== "undefined") {
    module.exports = { compactCount };
}
