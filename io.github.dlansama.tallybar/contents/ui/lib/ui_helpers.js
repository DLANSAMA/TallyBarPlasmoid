// Pure UI formatting and URL helper functions for TallyBar.
//
// Imported by FullRepresentation.qml (`import "lib/ui_helpers.js" as UIHelpers`).

const CANONICAL_LABEL_KEYS = ["session", "weekly", "plan", "credits", "on-demand"];
const ALL_PROVIDER_KEYS = ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode"];
// What a setup with no saved choice shows: every provider but backend.py's OPT_IN_PROVIDERS.
const DEFAULT_PROVIDER_KEYS = ALL_PROVIDER_KEYS.filter((k) => k !== "copilot" && k !== "cursor");

function isRemainingUsageMode(telemetry) {
    const cfg = telemetry && telemetry.config;
    return !!(cfg && String(cfg.usageDisplayMode || "used") === "remaining");
}

function mutedProviders(telemetry) {
    const cfg = telemetry && telemetry.config;
    return cfg && Array.isArray(cfg.mutedProviders) ? cfg.mutedProviders : [];
}

function neverWorkedProviders(telemetry) {
    const d = telemetry && telemetry.diagnostics;
    const list = d && d.neverWorked;
    const out = [];
    if (list) {
        for (let i = 0; i < list.length; ++i)
            out.push(list[i]);
    }
    return out;
}

function isProviderNeverWorked(telemetry, providerKey) {
    const d = telemetry && telemetry.diagnostics;
    const list = d && d.neverWorked;
    if (!list)
        return false;
    for (let i = 0; i < list.length; ++i) {
        if (list[i] === providerKey)
            return true;
    }
    return false;
}

// Canonical label key ("session", "weekly", "plan", "credits", "on-demand") from a limit
// object or (labelKey, fallbackLabel) pair, or "" for brand/model labels left untranslated.
function canonicalLabelKey(limitOrKey, fallbackLabel) {
    let key = "";
    let rawLabel = "";
    if (limitOrKey && typeof limitOrKey === "object") {
        key = String(limitOrKey.labelKey || "").trim().toLowerCase();
        rawLabel = String(limitOrKey.label || "").trim().toLowerCase();
    } else {
        key = String(limitOrKey || "").trim().toLowerCase();
        rawLabel = String(fallbackLabel || "").trim().toLowerCase();
    }
    if (CANONICAL_LABEL_KEYS.indexOf(key) >= 0)
        return key;
    if (CANONICAL_LABEL_KEYS.indexOf(rawLabel) >= 0)
        return rawLabel;
    return "";
}

function tabLabel(provider) {
    if (provider === "all") return "All";
    if (provider === "gemini") return "Gemini";
    if (provider === "antigravity") return "Antigravity";
    if (provider === "codex") return "Codex";
    if (provider === "claude") return "Claude";
    if (provider === "grok") return "Grok";
    if (provider === "copilot") return "Copilot";
    if (provider === "cursor") return "Cursor";
    if (provider === "openrouter") return "OpenRouter";
    if (provider === "opencode") return "OpenCode";
    return "Codex";
}

function providerShortLabel(key) {
    if (key === "all") return "All";
    if (key === "codex") return "Codex";
    if (key === "claude") return "Claude";
    if (key === "gemini") return "Gemini";
    if (key === "antigravity") return "Antigr.";
    if (key === "grok") return "Grok";
    if (key === "copilot") return "Copilot";
    if (key === "cursor") return "Cursor";
    if (key === "openrouter") return "OpenRouter";
    if (key === "opencode") return "OpenCode";
    return key;
}

function providerLoginSite(providerKey) {
    switch (providerKey) {
    case "claude": return "claude.ai";
    case "codex": return "chatgpt.com";
    case "gemini": return "gemini.google.com";
    case "antigravity": return "antigravity";
    case "copilot": return "github.com";
    case "cursor": return "cursor.com";
    case "openrouter": return "openrouter.ai";
    case "opencode": return "opencode.ai";
    default: return providerKey;
    }
}

function providerLoginUrl(providerKey) {
    switch (providerKey) {
    case "claude": return "https://claude.ai/login";
    case "codex": return "https://chatgpt.com/";
    case "gemini": return "https://gemini.google.com/";
    default: return "";
    }
}

function dashboardUrl(providerKey) {
    if (providerKey === "gemini")
        return "https://gemini.google.com/usage";
    if (providerKey === "antigravity")
        return "https://gemini.google.com/usage";
    if (providerKey === "codex")
        return "https://chatgpt.com/codex/settings/usage";
    if (providerKey === "claude")
        return "https://claude.ai/settings/usage";
    if (providerKey === "grok")
        return "https://grok.com/?_s=usage";
    if (providerKey === "copilot")
        return "https://github.com/settings/copilot";
    if (providerKey === "cursor")
        return "https://www.cursor.com/settings";
    if (providerKey === "openrouter")
        return "https://openrouter.ai/activity";
    if (providerKey === "opencode")
        return "https://opencode.ai/";
    return "https://chatgpt.com/codex/settings/usage";
}

function statusUrl(providerKey) {
    if (providerKey === "gemini" || providerKey === "antigravity")
        return "https://www.google.com/appsstatus/dashboard/products/npdyhgECDJ6tB66MxXyo/history";
    if (providerKey === "codex")
        return "https://status.openai.com/";
    if (providerKey === "claude")
        return "https://status.claude.com/";
    if (providerKey === "grok")
        return "https://status.x.ai/";
    if (providerKey === "copilot")
        return "https://www.githubstatus.com/";
    if (providerKey === "cursor")
        return "https://status.cursor.com/";
    if (providerKey === "openrouter")
        return "https://status.openrouter.ai/";
    if (providerKey === "opencode")
        return "https://opencode.ai/";
    return "https://status.openai.com/";
}

function statusAllowedHosts(providerKey) {
    if (providerKey === "gemini" || providerKey === "antigravity")
        return ["www.google.com"];
    if (providerKey === "codex")
        return ["status.openai.com", "stspg.io"];
    if (providerKey === "claude")
        return ["status.claude.com", "stspg.io"];
    if (providerKey === "grok")
        return ["status.x.ai"];
    if (providerKey === "copilot")
        return ["www.githubstatus.com", "stspg.io"];
    if (providerKey === "cursor")
        return ["status.cursor.com", "stspg.io"];
    if (providerKey === "openrouter")
        return ["status.openrouter.ai", "openrouter.ai"];
    if (providerKey === "opencode")
        return ["opencode.ai"];
    return ["status.openai.com", "stspg.io"];
}

// Defense-in-depth incident URL host allowlist check mirroring provider_status._safe_https_url.
// Uses pure regex/string parsing so it runs identically in Qt6 QJSEngine and Node.
function safeIncidentUrl(candidate, providerKey) {
    const fallback = statusUrl(providerKey);
    if (typeof candidate !== "string")
        return fallback;
    if (/[\u0000-\u001f\u007f]/.test(candidate))
        return fallback;
    const url = candidate.trim();
    if (url.length === 0 || /\s/.test(url))
        return fallback;
    const m = /^https:\/\/([^\/?#\\]+)(?:[\/?#]|$)/i.exec(url);
    if (!m)
        return fallback;
    const authority = m[1];
    if (authority.indexOf("@") >= 0)
        return fallback;
    let host = authority;
    if (authority.indexOf(":") >= 0) {
        const portMatch = /^([^:]+):(\d+)$/.exec(authority);
        if (!portMatch || portMatch[2] !== "443")
            return fallback;
        host = portMatch[1];
    }
    const allowed = statusAllowedHosts(providerKey);
    if (allowed.indexOf(host.toLowerCase()) < 0)
        return fallback;
    return url;
}

// The ONE bad-status set: the tab warning glyph, the panel badge and the empty-state link all
// read it. ok / loading / idle / cookies-ready are healthy or still in progress.
function statusIsBad(status) {
    switch (status) {
    case "missing-cookies":
    case "cookie-decrypt-failed":
    case "missing-cli":
    case "missing-dependency":
    case "unauthorized":
    case "api-error":
    case "api-empty":
    case "partial":
    case "error":
    case "timeout":
    case "wallet-locked":
    case "wallet-state-unknown":
    case "not-running":
    case "no-port":
    case "missing-oauth":
    case "oauth-expired":
    case "oauth-unavailable":
        return true;
    default:
        return false;
    }
}

// Structured localization key for every bad status in statusIsBad(), so QML surfaces
// render localized i18n() copy instead of raw status slugs. Healthy / unknown statuses
// return "" so they never render as "Claude: ok".
function statusLabelKey(status) {
    switch (String(status || "")) {
    case "missing-cookies":
    case "unauthorized":
    case "missing-oauth":
    case "oauth-expired":
        return "sign-in";
    case "cookie-decrypt-failed":
        return "cookie-error";
    case "missing-cli":
        return "not-installed";
    case "missing-dependency":
        return "missing-dependency";
    case "wallet-locked":
    case "wallet-state-unknown":
        return "wallet-locked";
    case "not-running":
    case "no-port":
        return "not-running";
    case "timeout":
        return "timed-out";
    case "partial":
        return "partial";
    case "api-error":
    case "api-empty":
    case "error":
    case "oauth-unavailable":
        return "unavailable";
    default:
        return "";
    }
}

// Non-empty trimmed incident title for a provider, or "" when no active incident is present.
function activeIncidentTitle(provider) {
    if (!provider || !provider.incident || typeof provider.incident !== "object")
        return "";
    return String(provider.incident.title || "").trim();
}

// True when a provider has an active service incident (a non-empty incident.title).
function hasActiveIncident(provider) {
    return activeIncidentTitle(provider).length > 0;
}

// Single-provider attention classification separating unreachable status from active incidents
// while honoring muted and never-worked suppression.
function providerAttentionState(provider, muted, neverWorked) {
    if (!provider || typeof provider !== "object" || muted || neverWorked) {
        return {
            unreachable: false,
            hasIncident: false,
            incidentTitle: "",
            needsAttention: false
        };
    }
    const unreachable = statusIsBad(String(provider.status || ""));
    const incidentTitle = activeIncidentTitle(provider);
    const hasIncident = incidentTitle.length > 0;
    return {
        unreachable: unreachable,
        hasIncident: hasIncident,
        incidentTitle: incidentTitle,
        needsAttention: unreachable || hasIncident
    };
}

// Shell command copied by the "Copy install command" inline recovery action.
function installCommandFor(status, providerKey) {
    const s = String(status || "");
    const p = String(providerKey || "");
    if (s === "missing-dependency")
        return "sudo pacman -S python-gobject  # Arch | sudo apt install python3-gi  # Debian/Ubuntu | sudo dnf install python3-gobject  # Fedora";
    if (s === "missing-cli") {
        if (p === "codex")
            return "npm install -g @openai/codex && codex login";
        if (p === "grok")
            return "grok";
        if (p === "antigravity")
            return "agy";
        return "";
    }
    if (s === "unauthorized" && p === "codex")
        return "codex login";
    return "";
}

// Data-driven recovery actions for every status in statusIsBad. Returns an ordered array of
// action IDs (primary first, optional secondary second) from:
// "unlock", "signin", "retry", "copy-install", "status-page", "settings".
function recoveryActionsFor(status, providerKey, signInHint, source, cookieMode) {
    const s = String(status || "");
    if (!statusIsBad(s))
        return [];
    const p = String(providerKey || "");
    const src = String(source || "");
    const mode = String(cookieMode || "");
    const terminalSignIn = String(signInHint || "") === "terminal";
    const hasBrowserLogin = !terminalSignIn && providerLoginUrl(p).length > 0;

    switch (s) {
    case "wallet-locked":
    case "wallet-state-unknown":
        return ["unlock", "retry"];
    case "missing-cookies":
        if (mode === "manual")
            return ["settings", "retry"];
        return hasBrowserLogin ? ["signin", "retry"] : ["retry", "settings"];
    case "unauthorized":
        if (mode === "manual")
            return ["settings", "retry"];
        if (hasBrowserLogin)
            return ["signin", "retry"];
        if (installCommandFor(s, p).length > 0)
            return ["copy-install", "retry"];
        return ["retry", "settings"];
    case "missing-dependency":
        return ["copy-install", "retry"];
    case "missing-cli":
        return installCommandFor(s, p).length > 0 ? ["copy-install", "retry"] : ["retry", "settings"];
    case "cookie-decrypt-failed":
    case "not-running":
    case "no-port":
    case "missing-oauth":
    case "oauth-expired":
    case "oauth-unavailable":
        return ["retry", "settings"];
    case "api-empty":
        return src === "claude-statusline" ? ["retry", "settings"] : ["retry", "status-page"];
    case "timeout":
    case "api-error":
    case "partial":
    case "error":
        return ["retry", "status-page"];
    default:
        return ["retry"];
    }
}

// Build a credential-scrubbed diagnostics payload for bug reports from the current widget state.
// Only includes already-scrubbed backend diagnostics and safe per-provider status metadata.
function buildDiagnosticsPayload(telemetry, lastError, configError, selectedProvider) {
    const snap = telemetry && typeof telemetry === "object" ? telemetry : {};
    const rawProviders = snap.providers && typeof snap.providers === "object" ? snap.providers : {};
    const providers = {};
    for (const key in rawProviders) {
        if (!Object.prototype.hasOwnProperty.call(rawProviders, key))
            continue;
        const p = rawProviders[key];
        if (!p || typeof p !== "object")
            continue;
        providers[key] = {
            "status": String(p.status || ""),
            "source": String(p.source || ""),
            "message": String(p.message || ""),
            "stale": p.stale === true,
            "fetchedAt": p.fetchedAt ? String(p.fetchedAt) : "",
            "staleAsOf": p.staleAsOf ? String(p.staleAsOf) : "",
            "tier": p.tier ? String(p.tier) : "",
            "limitCount": p.limits && p.limits.length ? Number(p.limits.length) : 0
        };
    }
    return {
        "ok": Boolean(snap.ok),
        "timestamp": String(snap.timestamp || ""),
        "selectedProvider": String(selectedProvider || ""),
        "lastError": String(lastError || ""),
        "configError": String(configError || ""),
        "diagnostics": snap.diagnostics && typeof snap.diagnostics === "object" ? snap.diagnostics : {},
        "providers": providers
    };
}

// The limit rows that are real capacity windows — everything except the extra-usage /
// credit / spend rows the backend flags isExtraUsage (Claude overage, Codex/Antigravity
// credit pools). Badges, pulses and panel bars key off these only, matching the backend's
// notifications, which skip isExtraUsage rows too. An idle window (a Claude session not
// yet started) is left out as well, so the panel shows the next window that has a reading.
// Loops on .length (not Array.isArray) so a QVariantList that crossed a Repeater boundary
// still works.
function usageLimits(limits) {
    const out = [];
    const src = limits || [];
    for (let i = 0; i < src.length; ++i) {
        if (src[i] && !src[i].isExtraUsage && !src[i].idle)
            out.push(src[i]);
    }
    return out;
}

// The statuses that need the user to act (sign in / unlock the wallet). Deliberately NOT
// transient timeout/api-error, which would flap the tray badge.
const ATTENTION_STATUSES = ["missing-cookies", "missing-dependency", "unauthorized", "wallet-locked", "wallet-state-unknown"];

// True when a monthly budget is configured (> 0) and month-to-date spend has reached
// or exceeded it (100%+), matching backend._BUDGET_THRESHOLDS's overrun tier.
function budgetOverrun(mtd, budget) {
    const cap = Number(budget);
    const spent = Number(mtd);
    return isFinite(cap) && cap > 0 && isFinite(spent) && spent >= cap;
}

// Whether the panel should raise NeedsAttention: a cross-provider monthly budget overrun
// (even when the selected provider tab is muted), or for an unmuted provider an actionable
// status or a capacity window at >= 90%. Extra-usage rows never count. A provider that has
// never worked on this machine does not raise attention on its unconfigured status
// (matching backend.compute_notifications).
function needsAttention(provider, muted, isBudgetOverrun, neverWorked) {
    if (isBudgetOverrun)
        return true;
    if (muted || !provider)
        return false;
    if (!neverWorked && ATTENTION_STATUSES.indexOf(String(provider.status || "")) >= 0)
        return true;
    const rows = usageLimits(provider.limits);
    for (let i = 0; i < rows.length; ++i) {
        if (Number(rows[i].percent || 0) >= 90)
            return true;
    }
    return false;
}

// Primary capacity window for a provider: a Session-labelled window if present, else the
// first non-extra-usage, non-idle window. Returns null when the provider has no capacity rows.
function providerPrimaryLimit(provider) {
    const rows = usageLimits(provider && provider.limits);
    if (rows.length === 0)
        return null;
    for (let i = 0; i < rows.length; ++i) {
        if (String(rows[i].label || "").toLowerCase().indexOf("session") >= 0)
            return rows[i];
    }
    return rows[0];
}

function _worstPercentFromRows(rows) {
    let worst = 0;
    for (let i = 0; i < rows.length; ++i) {
        const pct = Number(rows[i].percent || 0);
        if (isFinite(pct))
            worst = Math.max(worst, Math.max(0, Math.min(100, pct)));
    }
    return worst;
}

// Highest clamped capacity percentage across all non-extra-usage, non-idle windows.
function providerWorstPercent(provider) {
    return _worstPercentFromRows(usageLimits(provider && provider.limits));
}

// Pick the enabled, non-muted provider with the highest quota pressure (breaking ties by
// enabledKeys order). When all non-muted providers are at 0%, prefers one that has limits
// or a bad status. Falls back to the first enabled provider if every enabled provider is muted.
function highestPressureProviderKey(providers, enabledKeys, mutedKeys) {
    const map = providers || {};
    const keys = enabledKeys || [];
    const muted = mutedKeys || [];
    let bestKey = "";
    let bestPct = -1;
    let bestHasData = false;
    for (let i = 0; i < keys.length; ++i) {
        const key = keys[i];
        if (!key || muted.indexOf(key) >= 0)
            continue;
        const p = map[key] || {};
        const rows = usageLimits(p.limits);
        const pct = _worstPercentFromRows(rows);
        const hasData = rows.length > 0 || statusIsBad(String(p.status || ""));
        if (bestKey === "" || pct > bestPct || (pct === bestPct && hasData && !bestHasData)) {
            bestKey = key;
            bestPct = pct;
            bestHasData = hasData;
        }
    }
    if (bestKey !== "")
        return bestKey;
    return keys.length > 0 ? String(keys[0] || "") : "";
}

// True when a cross-provider monthly budget overrun is active or any enabled, non-muted
// provider needs attention (>= 90% or actionable status).
function anyNeedsAttention(providers, enabledKeys, mutedKeys, isBudgetOverrun, neverWorkedKeys) {
    if (isBudgetOverrun)
        return true;
    const map = providers || {};
    const keys = enabledKeys || [];
    const muted = mutedKeys || [];
    const never = neverWorkedKeys || [];
    for (let i = 0; i < keys.length; ++i) {
        const key = keys[i];
        if (!key || muted.indexOf(key) >= 0)
            continue;
        if (needsAttention(map[key], false, false, never.indexOf(key) >= 0))
            return true;
    }
    return false;
}

// Shared attention classifier for pinned ("claude", ...) and combined ("all") surfaces.
// Keeps unreachable provider status separate from active service incidents while honoring
// mutedProviders and neverWorkedProviders.
function panelAttentionState(providers, selectedProvider, enabledKeys, mutedKeys, neverWorkedKeys) {
    const map = providers || {};
    const muted = mutedKeys || [];
    const never = neverWorkedKeys || [];
    const unreachableKeys = [];
    const incidentKeys = [];
    const attentionKeys = [];
    const keys = selectedProvider === "all"
        ? (enabledKeys || [])
        : (selectedProvider ? [selectedProvider] : []);
    for (let i = 0; i < keys.length; ++i) {
        const key = keys[i];
        if (!key)
            continue;
        const state = providerAttentionState(
            map[key],
            muted.indexOf(key) >= 0,
            never.indexOf(key) >= 0
        );
        if (state.unreachable)
            unreachableKeys.push(key);
        if (state.hasIncident)
            incidentKeys.push(key);
        if (state.needsAttention)
            attentionKeys.push(key);
    }
    return {
        unreachableKeys: unreachableKeys,
        incidentKeys: incidentKeys,
        attentionKeys: attentionKeys,
        unreachable: unreachableKeys.length > 0,
        hasIncident: incidentKeys.length > 0,
        needsAttention: attentionKeys.length > 0
    };
}

// Enabled, non-muted providers that have ever worked and are currently in a bad status
// or have an active service incident, preserving enabledKeys order.
function badStatusProviderKeys(providers, enabledKeys, mutedKeys, neverWorkedKeys) {
    return panelAttentionState(providers, "all", enabledKeys, mutedKeys, neverWorkedKeys).attentionKeys;
}

// True when any enabled, non-muted provider that has ever worked is in a bad status
// or has an active service incident.
function anyStatusBad(providers, enabledKeys, mutedKeys, neverWorkedKeys) {
    return badStatusProviderKeys(providers, enabledKeys, mutedKeys, neverWorkedKeys).length > 0;
}

// Canonical panel health and staleness state shared by CompactRepresentation and
// main.qml's tooltipText(). Returns one state ("refresh-failed", "status-bad", "stale",
// or "healthy") plus stale-age metadata.
function panelHealthState(opts) {
    const o = opts || {};
    const telemetry = o.telemetry && typeof o.telemetry === "object" ? o.telemetry : {};
    const providers = telemetry.providers && typeof telemetry.providers === "object" ? telemetry.providers : {};
    const cfg = telemetry.config && typeof telemetry.config === "object" ? telemetry.config : null;
    const diag = telemetry.diagnostics && typeof telemetry.diagnostics === "object" ? telemetry.diagnostics : null;
    const selected = String(o.selectedProvider || "all");
    const loading = Boolean(o.loading);
    const liveLoaded = o.liveLoaded !== false;
    const nowMs = (typeof o.nowMs === "number" && isFinite(o.nowMs)) ? o.nowMs : Date.now();
    const snapshotTimestamp = String(telemetry.timestamp || "").trim();

    let enabled = Array.isArray(o.enabledProviders) && o.enabledProviders.length > 0
        ? o.enabledProviders
        : (cfg && Array.isArray(cfg.providers) && cfg.providers.length > 0
            ? cfg.providers
            : Object.keys(providers));
    if (!enabled || enabled.length === 0)
        enabled = DEFAULT_PROVIDER_KEYS;

    const muted = Array.isArray(o.mutedProviders) ? o.mutedProviders : mutedProviders(telemetry);
    const neverWorked = Array.isArray(o.neverWorkedProviders) ? o.neverWorkedProviders : neverWorkedProviders(telemetry);

    const rawMinutes = cfg ? Number(cfg.refreshIntervalMinutes) : 0;
    const refreshMinutes = (isFinite(rawMinutes) && rawMinutes > 0) ? rawMinutes : 5;
    const staleThresholdSeconds = refreshMinutes * 2 * 60;

    const lastError = String(o.lastError || "").trim();
    const diagError = diag ? String(diag.fatal || diag.post_snapshot_error || "").trim() : "";
    const refreshError = lastError.length > 0 ? lastError : diagError;
    const refreshFailed = refreshError.length > 0;
    const isTimeoutError = refreshFailed && refreshError.indexOf("Backend did not respond") >= 0;

    const attention = panelAttentionState(providers, selected, enabled, muted, neverWorked);
    const badStatusKeys = attention.attentionKeys;

    const staleProviderKeys = [];
    let hasCachedData = snapshotTimestamp.length > 0;
    let ageSeconds = -1;

    if (selected === "all") {
        let maxStaleAge = -1;
        let maxAnyAge = -1;
        for (let i = 0; i < enabled.length; ++i) {
            const key = enabled[i];
            if (!key || muted.indexOf(key) >= 0)
                continue;
            const p = providers[key];
            if (!p)
                continue;
            if ((Array.isArray(p.limits) && p.limits.length > 0) || p.fetchedAt || p.stale === true)
                hasCachedData = true;
            const age = readingAgeSeconds(p, snapshotTimestamp, nowMs);
            if (age >= 0 && age > maxAnyAge)
                maxAnyAge = age;
            if (p.stale === true) {
                staleProviderKeys.push(key);
                if (age >= 0 && age > maxStaleAge)
                    maxStaleAge = age;
            }
        }
        if (staleProviderKeys.length > 0)
            ageSeconds = maxStaleAge >= 0 ? maxStaleAge : readingAgeSeconds(null, snapshotTimestamp, nowMs);
        else
            ageSeconds = maxAnyAge >= 0 ? maxAnyAge : readingAgeSeconds(null, snapshotTimestamp, nowMs);
    } else {
        const p = providers[selected] || null;
        if (p) {
            if ((Array.isArray(p.limits) && p.limits.length > 0) || p.fetchedAt || p.stale === true)
                hasCachedData = true;
            if (p.stale === true)
                staleProviderKeys.push(selected);
        }
        ageSeconds = readingAgeSeconds(p, snapshotTimestamp, nowMs);
    }

    const coldCache = !liveLoaded && hasCachedData;
    const agedStale = !loading && ageSeconds >= 0 && ageSeconds > staleThresholdSeconds;
    const isStale = coldCache || staleProviderKeys.length > 0 || agedStale;

    let state = "healthy";
    if (refreshFailed)
        state = "refresh-failed";
    else if (badStatusKeys.length > 0)
        state = "status-bad";
    else if (isStale)
        state = "stale";

    return {
        "state": state,
        "statusBad": state === "status-bad" || state === "refresh-failed",
        "statusUnreachable": state === "refresh-failed" || attention.unreachable,
        "hasActiveIncident": attention.hasIncident,
        "attention": attention,
        "readingStale": state === "stale",
        "refreshFailed": state === "refresh-failed",
        "isTimeoutError": isTimeoutError,
        "refreshError": refreshError,
        "badStatusKeys": badStatusKeys,
        "staleProviderKeys": staleProviderKeys,
        "coldCache": coldCache,
        "agedStale": agedStale,
        "ageSeconds": ageSeconds,
        "staleThresholdSeconds": staleThresholdSeconds
    };
}

// Escape text for a desktop-notification BODY. The freedesktop Notifications spec treats
// the body as markup (<b>, <a href>, <img>) and Plasma renders it, while the summary is
// plain text — so only the body is escaped. Bodies carry provider/API error messages
// (e.g. a Codex app-server error string), which must render literally: a "<" or "&" would
// otherwise garble the text, and an <a href>/<img> from a response would become a live
// link or a remote image fetch in the notification.
function escapeNotificationMarkup(text) {
    return String(text === undefined || text === null ? "" : text)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function normalizedCostLine(value, label) {
    const text = String(value || "").trim();
    if (text.length === 0)
        return "";

    const lower = text.toLowerCase();
    const lowerLabel = String(label || "").toLowerCase();
    if (lower.indexOf(lowerLabel + ":") === 0)
        return text;

    if (label === "Today" && lower.endsWith(" today")) {
        const amount = text.slice(0, text.length - " today".length).trim();
        return amount.length > 0 ? "Today: " + amount : text;
    }
    if (label === "Last 30 days" && lower.endsWith(" last 30 days")) {
        const amount = text.slice(0, text.length - " last 30 days".length).trim();
        return amount.length > 0 ? "Last 30 days: " + amount : text;
    }
    return text;
}

function costLineValue(text, label) {
    const value = String(text || "").trim();
    const prefix = String(label || "") + ":";
    if (value.toLowerCase().indexOf(prefix.toLowerCase()) === 0)
        return value.slice(prefix.length).trim();

    return value;
}

function compactUsd(value) {
    const v = Number(value || 0);
    // Thresholds apply after rounding, so $999.50 carries to "$1K" the way $1000 does.
    if (Math.round(v) >= 1000)
        return "$" + (v / 1000).toFixed(1).replace(/\.0$/, "") + "K";
    if (Math.round(v) >= 100)
        return "$" + Math.round(v);
    if (v > 0 && v < 0.01)
        return "<$0.01";
    return "$" + v.toFixed(2);
}

function formatLocaleUsd(value, decimals, locale) {
    const n = Number(value || 0);
    const amount = isFinite(n) ? Math.max(0, n) : 0;
    const d = (decimals === undefined || decimals === null) ? 2 : Math.max(0, Math.floor(Number(decimals) || 0));
    if (locale && typeof locale === "object")
        return "$" + amount.toLocaleString(locale, "f", d);
    if (typeof locale === "string" && locale.length > 0)
        return "$" + amount.toLocaleString(locale, { "minimumFractionDigits": d, "maximumFractionDigits": d });
    return "$" + amount.toFixed(d);
}

// A percent the UI rounds itself: never "100" for a value below 100 (99.6 reads 99, as in the
// backend's text), so a bar that is not full never claims it is. No upper clamp, so a budget
// percent over 100 stays as it is.
function displayPercent(value) {
    const n = Number(value);
    if (!isFinite(n))
        return 0;
    const rounded = Math.round(n);
    return (n < 100 && rounded >= 100) ? 99 : rounded;
}

// Same half-up rounding as displayPercent, optionally inverted to remaining capacity.
// In remaining mode, a non-exhausted window (< 100% used) never reads 0% left and a
// started window (> 0% used) never reads 100% left.
function displayQuotaPercent(usedValue, showRemaining) {
    if (!showRemaining)
        return displayPercent(usedValue);
    const n = Number(usedValue);
    if (!isFinite(n))
        return 0;
    const used = Math.max(0, Math.min(100, n));
    const rounded = Math.round(100 - used);
    if (used < 100 && rounded <= 0)
        return 1;
    if (used > 0 && rounded >= 100)
        return 99;
    return rounded;
}

// Exact parity with accounting/limits.py:_format_percent_text: tenths for (0, 10)
// with "<0.1" floor and never rounding values < 100 up to 100.
function formatQuotaPercent(usedValue, showRemaining) {
    const n = Number(usedValue);
    const pct = isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
    let val = pct;
    if (showRemaining) {
        val = Math.round((100 - pct) * 1e6) / 1e6;
        if (pct < 100 && val === 0)
            val = 100 - pct;
    }
    val = Math.max(0, Math.min(100, val));
    if (val > 0 && val < 10) {
        const tenths = Math.floor(val * 10 + 0.5);
        if (tenths < 100) {
            if (tenths === 0)
                return "<0.1";
            if (tenths % 10 === 0)
                return String(tenths / 10);
            return (tenths / 10).toFixed(1);
        }
    }
    const whole = val < 100 ? Math.min(99, Math.floor(val + 0.5)) : 100;
    return String(whole);
}

// Epoch ms of an ISO-8601 timestamp, NaN when unparseable. A string without an offset is UTC,
// as in the backend's parsers.relative_reset (Date.parse would read it as local time), and
// fraction digits beyond milliseconds are dropped (the QML JS engine rejects them).
function parseIsoMs(value) {
    const text = String(value === undefined || value === null ? "" : value);
    const m = /^\s*(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2})(?::(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?)?\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?\s*$/.exec(text);
    if (!m)
        return NaN;
    const year = Number(m[1]), month = Number(m[2]), day = Number(m[3]);
    const hour = m[4] ? Number(m[4]) : 0, minute = m[5] ? Number(m[5]) : 0;
    const second = m[6] ? Number(m[6]) : 0;
    const millis = m[7] ? Number((m[7] + "00").slice(0, 3)) : 0;
    if (month < 1 || month > 12 || hour > 23 || minute > 59 || second > 59)
        return NaN;
    const utc = Date.UTC(year, month - 1, day, hour, minute, second, millis);
    if (new Date(utc).getUTCDate() !== day)
        return NaN;
    let offsetMinutes = 0;
    if (m[8] && m[8].toUpperCase() !== "Z") {
        const digits = m[8].replace(":", "");
        offsetMinutes = (digits.charAt(0) === "-" ? -1 : 1)
            * (Number(digits.slice(1, 3)) * 60 + (digits.length > 3 ? Number(digits.slice(3, 5)) : 0));
    }
    return utc - offsetMinutes * 60000;
}

// "Resets in 2h 5m" counted from an ISO reset time against nowMs, word for word what the
// backend's parsers.relative_reset bakes at fetch time; `fallback` (the baked string) when the
// timestamp is missing or unparseable. → tests/test_frontend_display_state.py::test_relative_reset_js_matches_python_word_for_word
function relativeReset(resetAt, nowMs, fallback) {
    const at = parseIsoMs(resetAt);
    if (isNaN(at))
        return String(fallback || "");
    const diff = (at - nowMs) / 1000;
    const seconds = diff < 0 ? Math.ceil(diff) : Math.floor(diff);
    if (seconds <= 0)
        return "Reset due";
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (days)
        return "Resets in " + days + "d " + hours + "h";
    if (hours)
        return "Resets in " + hours + "h " + minutes + "m";
    return "Resets in " + minutes + "m";
}

function isActiveBlockCurrent(block, nowMs) {
    if (!block || typeof block !== "object")
        return false;
    const hasUsage = Number(block.tokens || 0) > 0 || Number(block.cost || 0) > 0;
    if (!hasUsage)
        return false;
    const endMs = parseIsoMs(block.endTime);
    if (!isNaN(endMs) && typeof nowMs === "number" && isFinite(nowMs))
        return endMs > nowMs;
    const fallback = Number(block.remainingMinutes);
    return isFinite(fallback) && fallback > 0;
}

function activeBlockRemainingMinutes(block, nowMs) {
    if (!block || typeof block !== "object")
        return 0;
    const endMs = parseIsoMs(block.endTime);
    if (!isNaN(endMs) && isFinite(nowMs)) {
        const diffSec = Math.max(0, Math.floor((endMs - nowMs) / 1000));
        return Math.floor(diffSec / 60);
    }
    const fallback = Number(block.remainingMinutes);
    return isFinite(fallback) ? Math.max(0, Math.floor(fallback)) : 0;
}

function activeBlockProgress(block, nowMs) {
    if (!block || typeof block !== "object")
        return 0;
    const startMs = parseIsoMs(block.startTime);
    const endMs = parseIsoMs(block.endTime);
    if (!isNaN(startMs) && !isNaN(endMs) && endMs > startMs && isFinite(nowMs)) {
        const ratio = (nowMs - startMs) / (endMs - startMs);
        return Math.max(0, Math.min(1, ratio));
    }
    const rem = activeBlockRemainingMinutes(block, nowMs);
    return Math.max(0, Math.min(1, 1 - rem / 300));
}

function activeBlockRemainingParts(block, nowMs) {
    const mins = activeBlockRemainingMinutes(block, nowMs);
    if (mins <= 0)
        return { "kind": "lt1m", "hours": 0, "minutes": 0 };
    const hours = Math.floor(mins / 60);
    const rem = mins % 60;
    if (hours > 0)
        return { "kind": "hm", "hours": hours, "minutes": rem };
    return { "kind": "m", "hours": 0, "minutes": rem };
}

// Structured reset countdown parts for QML i18n() formatting, mirroring ageParts.
// kind is one of: "empty", "raw", "due", "dh", "hm", "m".
function resetParts(limit, nowMs) {
    if (!limit)
        return { "kind": "empty", "days": 0, "hours": 0, "minutes": 0, "text": "" };
    const baked = String(limit.reset || "");
    if (!limit.resetAt)
        return baked.length > 0
            ? { "kind": "raw", "days": 0, "hours": 0, "minutes": 0, "text": baked }
            : { "kind": "empty", "days": 0, "hours": 0, "minutes": 0, "text": "" };
    if (baked.length > 0 && !/^(Resets in |Reset due$)/.test(baked))
        return { "kind": "raw", "days": 0, "hours": 0, "minutes": 0, "text": baked };
    const at = parseIsoMs(limit.resetAt);
    if (isNaN(at))
        return baked.length > 0
            ? { "kind": "raw", "days": 0, "hours": 0, "minutes": 0, "text": baked }
            : { "kind": "empty", "days": 0, "hours": 0, "minutes": 0, "text": "" };
    const diff = (at - nowMs) / 1000;
    const seconds = diff < 0 ? Math.ceil(diff) : Math.floor(diff);
    if (seconds <= 0)
        return { "kind": "due", "days": 0, "hours": 0, "minutes": 0, "text": "" };
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (days > 0)
        return { "kind": "dh", "days": days, "hours": hours, "minutes": minutes, "text": "" };
    if (hours > 0)
        return { "kind": "hm", "days": 0, "hours": hours, "minutes": minutes, "text": "" };
    return { "kind": "m", "days": 0, "hours": 0, "minutes": minutes, "text": "" };
}

// Fallback i18n formatter for Node tests; QML callers pass their native i18n().
function resolveI18n(i18n) {
    if (typeof i18n === "function")
        return i18n;
    return function(template) {
        let out = String(template || "");
        for (let i = 1; i < arguments.length; ++i)
            out = out.split("%" + i).join(String(arguments[i]));
        return out;
    };
}

// Localized reset countdown text using resetParts(limit, nowMs).
// Parameter is named `i18n` so `make pot` (xgettext) extracts all reset strings here.
function formatResetText(limit, nowMs, i18n) {
    i18n = resolveI18n(i18n);
    if (limit && String(limit.resetKey || "") === "monthly-credit-pool")
        return i18n("Monthly credit pool");
    const ts = (nowMs === undefined || nowMs === null) ? Date.now() : nowMs;
    const p = resetParts(limit, ts);
    if (p.kind === "due")
        return i18n("Reset due");
    if (p.kind === "dh")
        return i18n("Resets in %1d %2h", p.days, p.hours);
    if (p.kind === "hm")
        return i18n("Resets in %1h %2m", p.hours, p.minutes);
    if (p.kind === "m")
        return i18n("Resets in %1m", p.minutes);
    if (p.kind === "raw" && p.text.trim() === "Monthly credit pool")
        return i18n("Monthly credit pool");
    return p.text;
}

// Localized limit label for canonical limit keys, falling back to brand/custom labels.
// Parameter is named `i18n` so `make pot` (xgettext) extracts all limit label strings here.
function localizedLimitLabel(limitOrKey, fallbackLabel, i18n) {
    i18n = resolveI18n(i18n);
    const key = canonicalLabelKey(limitOrKey, fallbackLabel);
    switch (key) {
    case "session": return i18n("Session");
    case "weekly": return i18n("Weekly");
    case "plan": return i18n("Plan");
    case "credits": return i18n("Credits");
    case "on-demand": return i18n("On-demand");
    default:
        if (limitOrKey && typeof limitOrKey === "object")
            return String(limitOrKey.label || "").trim();
        if (fallbackLabel !== undefined && fallbackLabel !== null)
            return String(fallbackLabel).trim();
        return String(limitOrKey === undefined || limitOrKey === null ? "" : limitOrKey).trim();
    }
}

// Localized limit sublabel for canonical window sublabel keys, falling back to raw/custom sublabels.
// Parameter is named `i18n` so `make pot` (xgettext) extracts all sublabel strings here.
function localizedLimitSublabel(limitOrKey, fallbackSublabel, i18n) {
    i18n = resolveI18n(i18n);
    let key = "";
    if (limitOrKey && typeof limitOrKey === "object") {
        key = String(limitOrKey.sublabelKey || "").trim().toLowerCase();
        if (key.length === 0) {
            const raw = String(limitOrKey.sublabel || "").trim().toLowerCase();
            if (raw === "5-hour" || raw === "weekly")
                key = raw;
        }
    } else if (typeof limitOrKey === "string") {
        key = limitOrKey.trim().toLowerCase();
    }
    if (key.length === 0 && typeof fallbackSublabel === "string") {
        const rawFallback = fallbackSublabel.trim().toLowerCase();
        if (rawFallback === "5-hour" || rawFallback === "weekly")
            key = rawFallback;
    }
    switch (key) {
    case "5-hour": return i18n("5-hour");
    case "weekly": return i18n("Weekly");
    default:
        if (limitOrKey && typeof limitOrKey === "object")
            return String(limitOrKey.sublabel || "").trim();
        if (fallbackSublabel !== undefined && fallbackSublabel !== null)
            return String(fallbackSublabel).trim();
        return String(limitOrKey === undefined || limitOrKey === null ? "" : limitOrKey).trim();
    }
}

// Localized provider message for backend-emitted structured messageKey values.
// Parameter is named `i18n` so `make pot` (xgettext) extracts all message strings here.
function localizedMessageKey(providerKey, messageKey, plabel, i18n, options) {
    i18n = resolveI18n(i18n);
    const key = String(messageKey === undefined || messageKey === null ? "" : messageKey).trim();
    if (key.length === 0)
        return "";
    const label = String(plabel || tabLabel(providerKey));
    const secretService = Boolean(options && options.secretServiceKeyring);
    switch (key) {
    case "no-usage-data":
        return i18n("No usage data");
    case "missing-cookies":
        return i18n("No matching browser cookies");
    case "timeout":
        return i18n("%1 request timed out", label);
    case "unreachable":
        return i18n("Couldn't reach %1", label);
    case "unauthorized":
        return i18n("%1 session expired — sign in to %2 in your browser", label, providerLoginSite(providerKey));
    case "google-signed-out":
        return i18n("Google session signed out — sign in to %1 in your browser", providerLoginSite(providerKey));
    case "service-unavailable":
        return i18n("%1 usage service is temporarily unavailable", label);
    case "page-empty":
        return i18n("Couldn't read %1 usage from the page", label);
    case "parse-error":
        return i18n("Couldn't read %1 usage response", label);
    case "no-usage-limits":
        return i18n("%1 didn't return any usage limits", label);
    case "request-rejected":
        return i18n("%1 usage service rejected the request", label);
    case "wallet-locked":
        if (providerKey === "grok") {
            return secretService
                ? i18n("Desktop keyring is locked — unlock it to read the Grok Bot sign-in")
                : i18n("KWallet is locked — unlock it to read the Grok Bot sign-in");
        }
        return secretService
            ? i18n("Desktop keyring is locked — unlock it to read browser cookies")
            : i18n("KWallet is locked — unlock it to read browser cookies");
    case "wallet-state-unknown":
        if (providerKey === "grok") {
            return secretService
                ? i18n("Desktop keyring couldn't be checked, so the Grok Bot sign-in is unreadable")
                : i18n("KWallet couldn't be checked, so the Grok Bot sign-in is unreadable");
        }
        return secretService
            ? i18n("Desktop keyring couldn't be checked, so browser cookies are unreadable")
            : i18n("KWallet couldn't be checked, so browser cookies are unreadable");
    case "missing-dependency":
        if (providerKey === "grok")
            return i18n("System keyring tools aren't installed, so TallyBar can't read your Grok Bot sign-in.");
        return i18n("System keyring tools aren't installed, so TallyBar can't read your browser cookies.");
    case "cookie-decrypt-failed":
        return i18n("Browser cookies couldn't be decrypted — check your keyring and browser profile, then retry.");
    case "cookie-collection-timeout":
        return i18n("Browser cookie collection timed out — try again in a moment.");
    case "cookie-collection-error":
        return i18n("Browser cookies couldn't be read this refresh — try again in a moment.");
    case "network-skipped":
        return i18n("Network skipped (--no-network)");
    case "grok-not-set-up":
        return i18n("Grok Build isn't set up yet — install and sign in to Grok Build to see usage.");
    case "grok-not-authenticated":
        return i18n("Grok Build installed but not authenticated");
    case "grok-cli-expired":
        return i18n("Grok CLI sign-in expired — run grok in a terminal to renew it");
    case "grok-live-billing-error":
        return i18n("Couldn't read live Grok billing usage");
    case "grok-no-recent-usage":
        return i18n("No recent Grok Build usage yet.");
    case "grok-signed-in-no-usage":
        return i18n("Signed in to Grok Build, but no recent usage was found yet.");
    case "grok-sign-in-required":
        return i18n("Sign in to Grok Build to see your usage.");
    case "grok-unreadable-usage":
        return i18n("Couldn't read recent Grok Build usage — try again after your next session.");
    case "grok-bot-not-signed-in":
        return i18n("Open Grok Bot and sign in to see its weekly usage");
    case "grok-bot-sign-in-again":
        return i18n("Grok Bot rejected its saved sign-in — open Grok Bot and sign in again");
    case "grok-bot-undecryptable":
        return i18n("Couldn't decrypt the Grok Bot sign-in");
    case "grok-bot-store-error":
        return i18n("Couldn't read Grok Bot's sign-in store");
    case "grok-bot-pooled-allowance":
        return i18n("This account uses your team's pooled Grok Bot allowance");
    case "grok-bot-no-weekly":
        return i18n("Grok Bot reported no weekly usage figure for this account");
    case "rate-limited":
        return i18n("%1 API rate limited", label);
    case "no-local-credentials":
        return i18n("No local %1 credentials found", label);
    case "claude-oauth-expired":
        return i18n("Claude Code sign-in expired — open Claude Code to renew it");
    case "claude-statusline-missing":
        return i18n("No Claude Code statusLine capture found — configure the hook in Settings and run Claude Code.");
    case "claude-statusline-invalid-timestamp":
        return i18n("Claude Code statusLine capture has no valid timestamp — run Claude Code to refresh it.");
    case "claude-statusline-expired":
        return i18n("Claude Code statusLine capture has expired — run Claude Code to refresh it.");
    case "claude-statusline-reset":
        return i18n("Claude Code statusLine windows have reset — run Claude Code to refresh them.");
    case "codex-not-installed":
        return i18n("Codex CLI not installed — install it, then run codex login.");
    case "codex-signed-out":
        return i18n("Not signed in to Codex — run codex login in a terminal.");
    case "codex-api-key-sign-in":
        return i18n("Codex is signed in with an API key, which has no plan limits — run codex login in a terminal to sign in with ChatGPT.");
    case "codex-cli-error":
        return i18n("Couldn't read usage from Codex CLI");
    case "codex-cli-unreachable":
        return i18n("Couldn't reach Codex CLI");
    case "copilot-unauthorized":
        return i18n("GitHub Copilot sign-in was rejected — sign in again in your editor or run gh auth login.");
    case "cursor-unauthorized":
        return i18n("Cursor sign-in was rejected — open Cursor and sign in again.");
    case "openrouter-missing-key":
        return i18n("No OpenRouter API key configured — add one in Settings or set OPENROUTER_API_KEY.");
    case "openrouter-unauthorized":
        return i18n("OpenRouter API key was rejected — check or replace it in Settings.");
    case "antigravity-no-saved-sign-in":
        return i18n("No saved Antigravity sign-in found");
    case "antigravity-sign-in-incomplete":
        return i18n("Antigravity sign-in is incomplete — open Antigravity or sign in again.");
    case "antigravity-sign-in-expired":
        return i18n("Antigravity sign-in expired — open Antigravity or sign in again.");
    case "antigravity-unauthorized":
        return i18n("Antigravity sign-in was rejected — sign in again to restore usage.");
    case "antigravity-sign-in-unavailable":
        return i18n("Antigravity sign-in isn't available — sign in again to restore usage.");
    case "antigravity-partial-unavailable":
        return i18n("Full Antigravity session limits are temporarily unavailable — try again soon.");
    case "antigravity-not-installed":
        return i18n("Antigravity isn't installed — install the app or the agy CLI from antigravity.google.");
    case "antigravity-not-running":
        return i18n("Antigravity isn't running — open the app or run agy to read live usage.");
    case "antigravity-connecting":
        return i18n("Antigravity is running, but TallyBar couldn't connect to it yet. Wait a moment and retry.");
    case "antigravity-no-response":
        return i18n("Antigravity didn't respond with usage data. Try again in a moment.");
    default:
        return "";
    }
}

// Localized short status label shared across panel, overview, summary, and tooltip views.
// Parameter is named `i18n` so `make pot` (xgettext) extracts all status strings here.
function localizedStatusLabel(status, options, i18n) {
    i18n = resolveI18n(i18n);
    const opts = options && typeof options === "object" ? options : {};
    const lowercase = Boolean(opts.lowercase);
    const detailedCookieError = Boolean(opts.detailedCookieError);
    const keyringName = typeof opts.keyringName === "string" ? opts.keyringName.trim() : "";
    const secretService = Boolean(opts.secretServiceKeyring);
    switch (String(status || "")) {
    case "missing-cookies":
    case "unauthorized":
    case "missing-oauth":
    case "oauth-expired":
    case "oauth-unavailable":
        return lowercase ? i18n("sign-in needed") : i18n("Sign-in needed");
    case "wallet-locked":
    case "wallet-state-unknown":
        if (keyringName.length > 0)
            return i18n("%1 locked", keyringName);
        if (secretService)
            return lowercase ? i18n("keyring locked") : i18n("Keyring locked");
        return i18n("KWallet locked");
    case "cookie-decrypt-failed":
        if (detailedCookieError)
            return i18n("Cookie decrypt failed");
        return lowercase ? i18n("cookie error") : i18n("Cookie error");
    case "missing-dependency":
        return lowercase ? i18n("keyring tools missing") : i18n("Keyring tools missing");
    case "not-running":
    case "no-port":
        return lowercase ? i18n("not running") : i18n("Not running");
    case "missing-cli":
        return lowercase ? i18n("not installed") : i18n("Not installed");
    case "timeout":
        return lowercase ? i18n("timed out") : i18n("Timed out");
    case "api-error":
    case "error":
    case "partial":
        return lowercase ? i18n("unavailable") : i18n("Unavailable");
    case "api-empty":
    case "idle":
        return lowercase ? i18n("no usage data") : i18n("No usage data");
    default:
        return lowercase ? i18n("unavailable") : "";
    }
}

// Shared attention message formatter for panel, tooltip, and popup surfaces.
// Returns the active incident title, the localized bad-status label (or caller-provided
// statusDetail), or both joined with a middle dot. Never falls back to "unavailable" for
// healthy statuses. Parameter is named `i18n` so `make pot` (xgettext) extracts strings here.
function formatAttentionMessage(provider, options, i18n) {
    i18n = resolveI18n(i18n);
    if (!provider || typeof provider !== "object")
        return "";
    const opts = options && typeof options === "object" ? options : {};
    const incTitle = activeIncidentTitle(provider);
    const status = String(provider.status || "");
    let statusText = "";
    if (statusIsBad(status)) {
        const detail = typeof opts.statusDetail === "string" ? opts.statusDetail.trim() : "";
        statusText = detail.length > 0 ? detail : localizedStatusLabel(status, opts, i18n);
    }
    if (incTitle.length > 0 && statusText.length > 0)
        return i18n("%1 · %2", incTitle, statusText);
    if (incTitle.length > 0)
        return incTitle;
    return statusText;
}

// Structured short duration parts matching parsers.short_duration for QML i18n() formatting.
function durationParts(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds || 0)));
    if (total < 60)
        return { "kind": "now", "days": 0, "hours": 0, "minutes": 0 };
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    if (days > 0)
        return { "kind": "dh", "days": days, "hours": hours, "minutes": minutes };
    if (hours > 0)
        return { "kind": "hm", "days": 0, "hours": hours, "minutes": minutes };
    return { "kind": "m", "days": 0, "hours": 0, "minutes": minutes };
}

// A limit row's reset text, counted down live from `resetAt` when the row's baked `reset` is a
// countdown ("Resets in ..." / "Reset due") or empty; any other text ("Monthly credit pool")
// is the backend's own and stays.
function resetText(limit, nowMs) {
    const baked = String(limit && limit.reset ? limit.reset : "");
    if (!limit || !limit.resetAt)
        return baked;
    if (baked.length > 0 && !/^(Resets in |Reset due$)/.test(baked))
        return baked;
    return relativeReset(limit.resetAt, nowMs, baked);
}

// Epoch ms a STALE provider reading was actually fetched: staleAsOf (a carried reading), else
// fetchedAt (the Grok log, the Claude statusLine). NaN for a fresh reading or when neither
// parses, so the caller falls back to the snapshot's own timestamp.
function staleAsOfMs(provider) {
    if (!provider || provider.stale !== true)
        return NaN;
    const carried = parseIsoMs(provider.staleAsOf);
    return isNaN(carried) ? parseIsoMs(provider.fetchedAt) : carried;
}

// Age in seconds of the reading a provider shows: a stale provider from its staleAsOf/fetchedAt,
// a fresh provider from its own fetchedAt when present (e.g. after a single-provider refresh),
// otherwise from the snapshot timestamp. -1 when no usable timestamp exists.
function readingAgeSeconds(provider, snapshotTimestamp, nowMs) {
    let at = staleAsOfMs(provider);
    if (isNaN(at) && provider)
        at = parseIsoMs(provider.fetchedAt);
    if (isNaN(at))
        at = parseIsoMs(snapshotTimestamp);
    if (isNaN(at))
        return -1;
    return Math.max(0, (nowMs - at) / 1000);
}

// An age as {unit, n} in the units the "Updated ..." subtitle and the tooltip word: "now"
// under 45 s, then minutes, hours, days.
function ageParts(seconds) {
    if (seconds < 45)
        return { "unit": "now", "n": 0 };
    const mins = Math.round(seconds / 60);
    if (mins < 60)
        return { "unit": "m", "n": mins };
    const hrs = Math.round(mins / 60);
    if (hrs < 24)
        return { "unit": "h", "n": hrs };
    return { "unit": "d", "n": Math.round(hrs / 24) };
}

// Model names the backend priced at an inherited or default rate for one provider
// (diagnostics.unpriced_models[provider]), as a clean list of strings.
function unpricedModels(diagnostics, providerKey) {
    const map = diagnostics && diagnostics.unpriced_models;
    const list = map ? map[providerKey] : null;
    const out = [];
    for (let i = 0; list && i < list.length; ++i) {
        const name = String(list[i] || "").trim();
        if (name.length > 0)
            out.push(name);
    }
    return out;
}

// Parse a user-typed amount under the given locale's separators (Qt.locale().decimalPoint /
// .groupSeparator), returning NaN when it isn't a plain non-negative number.
//
// Group separators are removed, the locale's decimal point becomes ".", and a C-style "12.50" typed in a comma locale is still read as 12.5 (a lone
// group separator followed by 1-2 digits can only be a decimal point).
function parseLocaleAmount(text, decimalPoint, groupSeparator) {
    let t = String(text || "").replace(/[\s\u00a0\u202f]/g, "");
    const dp = String(decimalPoint || ".");
    const gs = String(groupSeparator || ",");
    if (t.length === 0)
        return NaN;
    if (t.indexOf(dp) < 0 && gs !== dp) {
        const parts = t.split(gs);
        if (parts.length === 2 && /^\d{1,2}$/.test(parts[1]))
            t = parts[0] + dp + parts[1];
    }
    if (gs !== dp)
        t = t.split(gs).join("");
    t = t.split(dp).join(".");
    if (!/^\d+(\.\d+)?$/.test(t))
        return NaN;
    return Number(t);
}

function prettyModelName(name) {
    let s = String(name || "").trim();
    if (s.length === 0 || s === "Unknown")
        return "Other";
    if (s.indexOf(" ") >= 0)
        return s;
    s = s.replace(/-\d{8}$/, "");
    s = s.replace(/-(\d)/g, " $1").replace(/-/g, " ");
    s = s.replace(/(\d) (\d)/g, "$1.$2");
    return s.replace(/\b\w/g, function(c) { return c.toUpperCase(); });
}

function cookieSourceForProvider(telemetry, providerKey) {
    const cfg = telemetry && telemetry.config ? telemetry.config : null;
    const sources = cfg && cfg.cookieSources ? cfg.cookieSources : null;
    const entry = sources ? sources[providerKey] : null;
    if (entry === "manual")
        return "manual";
    if (entry && typeof entry === "object" && !Array.isArray(entry)) {
        const browser = String(entry.browser || "").trim();
        const profile = String(entry.profile || "").trim();
        if (browser.length > 0 && profile.length > 0)
            return { "browser": browser, "profile": profile };
    }
    return "auto";
}

function manualCookieStatusForProvider(telemetry, providerKey) {
    const cfg = telemetry && telemetry.config ? telemetry.config : null;
    const map = cfg && cfg.manualCookieStatus ? cfg.manualCookieStatus : null;
    const entry = map ? map[providerKey] : null;
    if (entry && typeof entry === "object" && entry.configured === true) {
        return {
            "configured": true,
            "cookieCount": Math.max(0, Number(entry.cookieCount) || 0),
            "updatedAt": String(entry.updatedAt || "")
        };
    }
    return {
        "configured": false,
        "cookieCount": 0,
        "updatedAt": ""
    };
}

function utf8ByteLength(text) {
    let bytes = 0;
    for (let i = 0; i < text.length; ++i) {
        const code = text.charCodeAt(i);
        if (code <= 0x7f) {
            bytes += 1;
        } else if (code <= 0x7ff) {
            bytes += 2;
        } else if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
            bytes += 4;
            i += 1;
        } else {
            bytes += 3;
        }
    }
    return bytes;
}

// Mirrors backend.parse_manual_cookie_header so invalid input is rejected inline without
// invoking the backend or echoing raw cookie text in error messages.
function validateManualCookieHeader(raw) {
    if (typeof raw !== "string")
        return { "ok": false, "error": "empty" };
    if (utf8ByteLength(raw) > 32768)
        return { "ok": false, "error": "too-large" };
    for (let i = 0; i < raw.length; ++i) {
        const code = raw.charCodeAt(i);
        if (code < 0x20 || code === 0x7f)
            return { "ok": false, "error": "control-chars" };
    }
    const stripped = raw.replace(/^ +| +$/g, "").replace(/^cookie\s*:\s*/i, "").replace(/^ +| +$/g, "");
    if (stripped.length === 0)
        return { "ok": false, "error": "empty" };
    const nameRe = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
    const parts = stripped.split(";");
    let count = 0;
    for (let i = 0; i < parts.length; ++i) {
        const part = parts[i].replace(/^ +| +$/g, "");
        if (part.length === 0)
            continue;
        const eq = part.indexOf("=");
        if (eq < 0)
            return { "ok": false, "error": "malformed" };
        const name = part.substring(0, eq).replace(/^ +| +$/g, "");
        const value = part.substring(eq + 1).replace(/^ +| +$/g, "");
        if (!nameRe.test(name))
            return { "ok": false, "error": "malformed" };
        if (value.length > 0)
            count += 1;
    }
    if (count === 0)
        return { "ok": false, "error": "malformed" };
    return { "ok": true, "error": "", "cookieCount": count };
}

function normalizeCookieSourceKey(entry) {
    if (entry === "manual")
        return "manual";
    if (entry && typeof entry === "object" && !Array.isArray(entry)) {
        const browser = String(entry.browser || "").trim();
        const profile = String(entry.profile || "").trim();
        if (browser.length > 0 && profile.length > 0)
            return browser + "\0" + profile;
    }
    return "auto";
}

function changedCookieSourceProviders(prevConfig, nextConfig) {
    const prevSources = (prevConfig && prevConfig.cookieSources && typeof prevConfig.cookieSources === "object")
        ? prevConfig.cookieSources : ({});
    const nextSources = (nextConfig && nextConfig.cookieSources && typeof nextConfig.cookieSources === "object")
        ? nextConfig.cookieSources : ({});
    const keys = [];
    const seen = {};
    const prevKeys = Object.keys(prevSources);
    for (let i = 0; i < prevKeys.length; ++i) {
        if (!seen[prevKeys[i]]) {
            seen[prevKeys[i]] = true;
            keys.push(prevKeys[i]);
        }
    }
    const nextKeys = Object.keys(nextSources);
    for (let i = 0; i < nextKeys.length; ++i) {
        if (!seen[nextKeys[i]]) {
            seen[nextKeys[i]] = true;
            keys.push(nextKeys[i]);
        }
    }
    const changed = [];
    for (let i = 0; i < keys.length; ++i) {
        const key = keys[i];
        if (normalizeCookieSourceKey(prevSources[key]) !== normalizeCookieSourceKey(nextSources[key]))
            changed.push(key);
    }
    return changed;
}

function availableBrowserStores(telemetry) {
    const d = telemetry && telemetry.diagnostics ? telemetry.diagnostics : null;
    const browser = d && d.browser ? d.browser : null;
    const primary = browser && browser.availableStores && browser.availableStores.length > 0
        ? browser.availableStores
        : (browser && browser.stores ? browser.stores : []);
    const out = [];
    const seen = {};
    for (let i = 0; i < primary.length; ++i) {
        const s = primary[i];
        if (!s || !s.browser)
            continue;
        const b = String(s.browser).trim();
        const p = String(s.profile || "").trim();
        if (b.length === 0 || p.length === 0)
            continue;
        const key = b + "\0" + p;
        if (seen[key])
            continue;
        seen[key] = true;
        out.push({
            "browser": b,
            "profile": p,
            "displayName": String(s.displayName || p).trim() || p,
            "family": String(s.family || "")
        });
    }
    return out;
}

function formatBrowserProfile(browser, profile, displayName) {
    const b = String(browser || "").trim();
    const p = String(displayName || profile || "").trim();
    return p.length > 0 ? (b + " (" + p + ")") : b;
}

function formatBrowserChipLabel(browser, profile, displayName) {
    const b = String(browser || "").trim();
    const p = String(displayName || profile || "").trim();
    return p.length > 0 ? (b + " · " + p) : b;
}

function mostRecentlyActiveStore(stores) {
    if (!stores || stores.length === 0)
        return null;
    let best = null;
    let bestLast = -1;
    let bestDec = -1;
    let bestRows = -1;
    for (let i = 0; i < stores.length; ++i) {
        const s = stores[i];
        if (!s || !s.browser)
            continue;
        const last = Number(s.lastUsedUnix || 0);
        const dec = Number(s.decrypted || 0);
        const rows = Number(s.rows || 0);
        if (best === null
                || last > bestLast
                || (last === bestLast && dec > bestDec)
                || (last === bestLast && dec === bestDec && rows > bestRows)) {
            best = s;
            bestLast = last;
            bestDec = dec;
            bestRows = rows;
        }
    }
    return best;
}

function resolveCookieHintTarget(telemetry, providerKey) {
    const d = telemetry && telemetry.diagnostics ? telemetry.diagnostics : null;
    const browser = d && d.browser ? d.browser : null;
    const scanned = browser && browser.stores ? browser.stores : [];
    const available = availableBrowserStores(telemetry);
    const pin = cookieSourceForProvider(telemetry, providerKey);
    if (pin === "manual")
        return null;
    if (pin !== "auto") {
        let displayName = pin.profile;
        for (let i = 0; i < available.length; ++i) {
            if (available[i].browser === pin.browser && available[i].profile === pin.profile) {
                displayName = available[i].displayName || pin.profile;
                break;
            }
        }
        return {
            "pinned": true,
            "browser": pin.browser,
            "profile": pin.profile,
            "displayName": displayName,
            "label": formatBrowserProfile(pin.browser, pin.profile, displayName)
        };
    }
    const candidates = scanned.length > 0 ? scanned : available;
    const best = mostRecentlyActiveStore(candidates);
    if (!best)
        return null;
    const bestName = String(best.displayName || best.profile || "").trim();
    return {
        "pinned": false,
        "browser": String(best.browser),
        "profile": String(best.profile || ""),
        "displayName": bestName,
        "label": formatBrowserProfile(best.browser, best.profile, bestName)
    };
}

function formatBrowserProfileId(profileId) {
    const raw = String(profileId || "").trim();
    if (raw.length === 0)
        return "";
    const sep = raw.indexOf(":");
    if (sep > 0 && sep < raw.length - 1)
        return raw.slice(0, sep) + " · " + raw.slice(sep + 1);
    return raw;
}

// Resolve the effective cookie source for cookieHint() in strict precedence order:
// 1. per-provider manual cookie
// 2. per-provider cookieSources pin (via resolveCookieHintTarget)
// 3. global browserProfile default
// 4. most recently active Auto store (via resolveCookieHintTarget)
// 5. none (no stores discovered)
function resolveEffectiveCookieHintSource(telemetry, providerKey) {
    const source = cookieSourceForProvider(telemetry, providerKey);
    if (source === "manual")
        return { "mode": "manual", "label": "" };
    const target = resolveCookieHintTarget(telemetry, providerKey);
    if (target && target.pinned)
        return { "mode": "provider-pin", "label": String(target.label || "") };
    const cfg = telemetry && telemetry.config ? telemetry.config : null;
    const globalProfile = cfg && typeof cfg.browserProfile === "string" ? cfg.browserProfile.trim() : "";
    if (globalProfile.length > 0)
        return { "mode": "global-default", "label": formatBrowserProfileId(globalProfile) };
    if (target)
        return { "mode": "auto", "label": String(target.label || "") };
    return { "mode": "none", "label": "" };
}

// Local calendar YYYY-MM-DD for a JS epoch ms (defaults to now), matching the backend's
// local-date month buckets so midnight rollovers update without waiting for a fetch.
function localIsoDate(nowMs) {
    const d = (nowMs === undefined || nowMs === null) ? new Date() : new Date(nowMs);
    if (isNaN(d.getTime()))
        return "";
    const pad = function(n) { return n < 10 ? "0" + n : String(n); };
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
}

// Day-of-month numeral ("1".."31") parsed from an ISO date string, or "" if invalid.
function isoDayNumber(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
    if (!m)
        return "";
    const day = Number(m[3]);
    return (isFinite(day) && day >= 1 && day <= 31) ? String(day) : "";
}

// Classify a month-grid cell relative to todayIso ("YYYY-MM-DD"): "out", "past", "today", or "future".
function monthCellTemporalState(cell, todayIso) {
    if (!cell || cell.inMonth !== true)
        return "out";
    const dateStr = String(cell.date || "").slice(0, 10);
    const todayStr = String(todayIso || "").slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateStr) || !/^\d{4}-\d{2}-\d{2}$/.test(todayStr))
        return "past";
    if (dateStr === todayStr)
        return "today";
    return dateStr > todayStr ? "future" : "past";
}

// Whether a provider is in scope for All-AI totals and budget tracking: enabled in
// config.providers (muted visible providers remain included). Mirrors backend._hidden_providers.
function providerInBudgetScope(key, enabledProviders) {
    if (Array.isArray(enabledProviders) && enabledProviders.length > 0 && enabledProviders.indexOf(key) < 0)
        return false;
    return true;
}

// Scoped All-AI totals plus per-provider breakdown entries sorted by spend descending.
// Excludes hidden providers while keeping muted visible providers.
// Uses mtd (inMonth calendar buckets) when monthlyBudget > 0, else trailing 30-day cost30d.
function allAiTotals(providers, enabledProviders, budget, accentResolver) {
    const src = providers || ({});
    const budgetNum = Number(budget || 0);
    const hasBudget = isFinite(budgetNum) && budgetNum > 0;
    let m30 = 0;
    let mtd = 0;
    let any = false;
    const entries = [];
    for (const key in src) {
        if (!providerInBudgetScope(key, enabledProviders))
            continue;
        const p = src[key];
        const c = p ? p.costSummary : null;
        if (!c)
            continue;
        any = true;
        const p30 = Number(c.cost30d || 0);
        let pMtd = 0;
        if (typeof c.costMonthToDate === "number" && isFinite(c.costMonthToDate)) {
            pMtd = c.costMonthToDate;
        } else {
            const buckets = c.monthlyTokenUsage || [];
            for (let i = 0; i < buckets.length; ++i) {
                if (buckets[i] && buckets[i].inMonth)
                    pMtd += Number(buckets[i].cost || 0);
            }
        }
        m30 += p30;
        mtd += pMtd;
        const rawLabel = p && p.label ? String(p.label).trim() : "";
        const accent = (p && p.accentColor) ? String(p.accentColor)
            : (typeof accentResolver === "function" ? String(accentResolver(key) || "") : "");
        entries.push({
            "key": key,
            "label": rawLabel.length > 0 ? rawLabel : tabLabel(key),
            "accentColor": accent,
            "mtd": pMtd,
            "m30": p30,
            "sharePct": 0
        });
    }
    for (let i = 0; i < entries.length; ++i) {
        if (hasBudget)
            entries[i].sharePct = displayPercent((entries[i].mtd / budgetNum) * 100);
        else
            entries[i].sharePct = m30 > 0 ? displayPercent((entries[i].m30 / m30) * 100) : 0;
    }
    entries.sort(function(a, b) {
        const primary = hasBudget ? (b.mtd - a.mtd) : (b.m30 - a.m30);
        if (primary !== 0)
            return primary;
        const secondary = hasBudget ? (b.m30 - a.m30) : (b.mtd - a.mtd);
        if (secondary !== 0)
            return secondary;
        return a.key < b.key ? -1 : (a.key > b.key ? 1 : 0);
    });
    return { "has": any, "m30": m30, "mtd": mtd, "entries": entries };
}

// Budget emphasis tier for the All-AI budget row and CostPopout budget pace row:
// "over" (>= 100%), "near" (80%-99%), or "normal".
function allAiBudgetStatus(amount, budget) {
    const b = Number(budget || 0);
    if (!isFinite(b) || b <= 0)
        return "normal";
    const pct = (Number(amount || 0) / b) * 100;
    if (pct >= 100)
        return "over";
    if (pct >= 80)
        return "near";
    return "normal";
}

// Calendar-pace full-month projection mirroring backend.all_ai_projected_month_cost:
// mtd / dayOfMonth * daysInMonth, left at mtd before day 3 of the month.
function allAiProjectedMonthCost(mtd, nowDate) {
    const val = Number(mtd || 0);
    if (!isFinite(val))
        return 0;
    const d = nowDate instanceof Date ? nowDate : new Date();
    const dayOfMonth = d.getDate();
    if (dayOfMonth < 3)
        return val;
    const daysInMonth = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate();
    return val / dayOfMonth * daysInMonth;
}

// Collapse multi-line stderr (including Python tracebacks) into a single plain summary line.
function sanitizeStderr(stderr) {
    const raw = String(stderr || "");
    const parts = raw.split(/\r?\n/);
    const lines = [];
    for (let i = 0; i < parts.length; ++i) {
        const line = parts[i].trim();
        if (line.length > 0)
            lines.push(line);
    }
    if (lines.length === 0)
        return "";
    if (lines.length > 1 && lines[0].indexOf("Traceback (") === 0)
        return lines[lines.length - 1].replace(/\s+/g, " ");
    return lines.join(" ").replace(/\s+/g, " ");
}

// Step an ISO date ("YYYY-MM-DD") by `delta` periods in day, week, or month mode.
// Month steps anchor to day 1 so stepping from Jan 31 never skips February.
function stepPeriodDate(baseIso, mode, delta) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(baseIso || ""));
    if (!m)
        return "";
    const step = Number(delta || 0);
    const y = Number(m[1]);
    const mo = Number(m[2]) - 1;
    const d = Number(m[3]);
    let target;
    if (mode === "month")
        target = new Date(y, mo + step, 1);
    else if (mode === "week")
        target = new Date(y, mo, d + step * 7);
    else
        target = new Date(y, mo, d + step);
    const pad = function(n) { return n < 10 ? "0" + n : String(n); };
    return target.getFullYear() + "-" + pad(target.getMonth() + 1) + "-" + pad(target.getDate());
}

// True when `targetIso` is empty or represents the current (or a future) period relative
// to `todayIso` in the given mode.
function isPeriodCurrent(targetIso, todayIso, mode) {
    const t = String(targetIso || "").slice(0, 10);
    const today = String(todayIso || "").slice(0, 10);
    if (t.length === 0 || today.length === 0)
        return true;
    if (mode === "month")
        return t.slice(0, 7) >= today.slice(0, 7);
    return t >= today;
}

function costHistoryCacheKey(provider, mode, dateIso) {
    return String(provider || "") + "|" + String(mode || "") + "|" + String(dateIso || "");
}

function createCostHistoryCache(limit) {
    const cap = Number(limit || 32);
    return {
        "limit": (isFinite(cap) && cap >= 1) ? Math.floor(cap) : 32,
        "order": [],
        "entries": {}
    };
}

function costHistoryCacheDelete(cache, key) {
    if (!cache || !cache.entries || !cache.order)
        return false;
    const existed = Object.prototype.hasOwnProperty.call(cache.entries, key);
    if (existed)
        delete cache.entries[key];
    const idx = cache.order.indexOf(key);
    if (idx >= 0)
        cache.order.splice(idx, 1);
    return existed;
}

// Look up a completed past period in the bounded LRU cache. Current or in-progress
// periods are bypassed and evicted so midnight rollovers never serve stale entries.
function costHistoryCacheGet(cache, provider, mode, dateIso, todayIso) {
    if (!cache || !cache.entries || !cache.order)
        return null;
    const key = costHistoryCacheKey(provider, mode, dateIso);
    if (isPeriodCurrent(dateIso, todayIso, mode)) {
        costHistoryCacheDelete(cache, key);
        return null;
    }
    if (!Object.prototype.hasOwnProperty.call(cache.entries, key))
        return null;
    const idx = cache.order.indexOf(key);
    if (idx >= 0)
        cache.order.splice(idx, 1);
    cache.order.push(key);
    return cache.entries[key];
}

// Store a completed past period response in the bounded LRU cache, evicting the
// least recently used entry whenever capacity is exceeded.
function costHistoryCacheSet(cache, parsed, todayIso) {
    if (!cache || !cache.entries || !cache.order || !parsed || !parsed.ok)
        return false;
    const provider = String(parsed.provider || "");
    const mode = String(parsed.mode || "");
    const dateIso = String(parsed.date || "");
    if (provider.length === 0 || mode.length === 0 || dateIso.length === 0)
        return false;
    const key = costHistoryCacheKey(provider, mode, dateIso);
    if (isPeriodCurrent(dateIso, todayIso, mode)) {
        costHistoryCacheDelete(cache, key);
        return false;
    }
    const idx = cache.order.indexOf(key);
    if (idx >= 0)
        cache.order.splice(idx, 1);
    cache.order.push(key);
    cache.entries[key] = parsed;
    const limit = Math.max(1, Number(cache.limit || 32));
    while (cache.order.length > limit) {
        const oldest = cache.order.shift();
        if (oldest !== undefined)
            delete cache.entries[oldest];
    }
    return true;
}

function csvEscapeField(value) {
    const s = String(value === undefined || value === null ? "" : value);
    if (s.indexOf(",") >= 0 || s.indexOf("\"") >= 0 || s.indexOf("\n") >= 0 || s.indexOf("\r") >= 0)
        return "\"" + s.replace(/\"/g, "\"\"") + "\"";
    return s;
}

// Serialize the displayed CostPopout period buckets as RFC 4180 CSV with header
// `date,provider,tokens,cost_usd`. Returns "" when no data rows exist and no
// aggregate summary is provided. When `aggregateSummary` has non-zero totals
// (archived day or v1 month without per-bucket rows), emits one summary row.
function formatPeriodCsv(providerKey, mode, buckets, dateIso, aggregateSummary) {
    const prov = String(providerKey || "");
    const list = buckets || [];
    const lines = ["date,provider,tokens,cost_usd"];
    const dayPrefix = String(dateIso || "").slice(0, 10);
    if (aggregateSummary && typeof aggregateSummary === "object") {
        const rawTokens = aggregateSummary.totalTokens !== undefined
            ? aggregateSummary.totalTokens
            : aggregateSummary.tokens;
        const rawCost = aggregateSummary.totalCost !== undefined
            ? aggregateSummary.totalCost
            : aggregateSummary.cost;
        const aggTokens = Math.round(Number(rawTokens || 0));
        const aggCost = Number(rawCost || 0);
        const hasTokens = isFinite(aggTokens) && aggTokens > 0;
        const hasCost = isFinite(aggCost) && aggCost > 0;
        if (hasTokens || hasCost) {
            let aggDate = String(aggregateSummary.date || "");
            if (aggDate.length === 0)
                aggDate = mode === "month" ? dayPrefix.slice(0, 7) : dayPrefix;
            const costText = isFinite(aggCost) ? aggCost.toFixed(6) : "0.000000";
            lines.push([
                csvEscapeField(aggDate),
                csvEscapeField(prov),
                String(isFinite(aggTokens) ? aggTokens : 0),
                costText
            ].join(","));
            return lines.join("\r\n") + "\r\n";
        }
    }
    const pad = function(n) { return n < 10 ? "0" + n : String(n); };
    for (let i = 0; i < list.length; ++i) {
        const b = list[i];
        if (!b)
            continue;
        if (mode === "month" && b.inMonth !== true)
            continue;
        let dateVal = "";
        if (mode === "day") {
            const h = Math.max(0, Math.min(23, Number(b.hour || 0)));
            dateVal = (dayPrefix.length === 10 ? dayPrefix + "T" : "") + pad(h) + ":00";
        } else {
            dateVal = String(b.date || "");
        }
        const tokens = Math.round(Number(b.tokens || 0));
        const cost = Number(b.cost || 0);
        const costText = isFinite(cost) ? cost.toFixed(6) : "0.000000";
        lines.push([
            csvEscapeField(dateVal),
            csvEscapeField(prov),
            String(isFinite(tokens) ? tokens : 0),
            costText
        ].join(","));
    }
    if (lines.length <= 1)
        return "";
    return lines.join("\r\n") + "\r\n";
}

const MAX_ACCOUNTS_PER_PROVIDER = 5;

function providerAccounts(telemetry, providerKey) {
    const cfg = telemetry && telemetry.config ? telemetry.config : null;
    const cfgMap = cfg && cfg.accounts && typeof cfg.accounts === "object" ? cfg.accounts : null;
    const list = cfgMap && Array.isArray(cfgMap[providerKey]) ? cfgMap[providerKey] : null;
    if (list && list.length > 0)
        return list;
    const providers = telemetry && telemetry.providers ? telemetry.providers : null;
    const pdata = providers && providers[providerKey] ? providers[providerKey] : null;
    if (pdata && Array.isArray(pdata.accounts) && pdata.accounts.length > 0)
        return pdata.accounts;
    const legacy = cookieSourceForProvider(telemetry, providerKey);
    if (legacy === "manual")
        return [{ "id": "default", "label": "Default", "sourceMode": "manual" }];
    if (legacy && typeof legacy === "object" && legacy.browser && legacy.profile)
        return [{ "id": "default", "label": "Default", "sourceMode": "profile", "browser": legacy.browser, "profile": legacy.profile }];
    return [{ "id": "default", "label": "Default", "sourceMode": "auto" }];
}

function activeAccountIdForProvider(telemetry, providerKey) {
    const list = providerAccounts(telemetry, providerKey);
    const cfg = telemetry && telemetry.config ? telemetry.config : null;
    const activeMap = cfg && cfg.activeAccountId && typeof cfg.activeAccountId === "object" ? cfg.activeAccountId : null;
    let candidate = activeMap && typeof activeMap[providerKey] === "string" ? activeMap[providerKey] : "";
    if (!candidate) {
        const providers = telemetry && telemetry.providers ? telemetry.providers : null;
        const pdata = providers && providers[providerKey] ? providers[providerKey] : null;
        if (pdata && typeof pdata.activeAccountId === "string")
            candidate = pdata.activeAccountId;
    }
    for (let i = 0; i < list.length; ++i) {
        if (list[i] && list[i].id === candidate)
            return candidate;
    }
    return list.length > 0 && list[0] && list[0].id ? String(list[0].id) : "default";
}

function activeAccountData(telemetry, providerKey) {
    const list = providerAccounts(telemetry, providerKey);
    const activeId = activeAccountIdForProvider(telemetry, providerKey);
    for (let i = 0; i < list.length; ++i) {
        if (list[i] && list[i].id === activeId)
            return list[i];
    }
    return list.length > 0 ? list[0] : { "id": "default", "label": "Default", "sourceMode": "auto" };
}

function snapshotAccountsForProvider(telemetry, providerKey) {
    const configured = providerAccounts(telemetry, providerKey);
    const providers = telemetry && telemetry.providers ? telemetry.providers : null;
    const pdata = providers && providers[providerKey] ? providers[providerKey] : null;
    const snapList = pdata && Array.isArray(pdata.accounts) ? pdata.accounts : [];
    const byId = {};
    for (let i = 0; i < snapList.length; ++i) {
        if (snapList[i] && snapList[i].id)
            byId[String(snapList[i].id)] = snapList[i];
    }
    const out = [];
    for (let i = 0; i < configured.length; ++i) {
        const cfgAcct = configured[i];
        if (!cfgAcct || !cfgAcct.id)
            continue;
        const snap = byId[String(cfgAcct.id)] || null;
        out.push({
            "id": String(cfgAcct.id),
            "label": String(cfgAcct.label || cfgAcct.id),
            "sourceMode": String(cfgAcct.sourceMode || "auto"),
            "browser": cfgAcct.browser ? String(cfgAcct.browser) : "",
            "profile": cfgAcct.profile ? String(cfgAcct.profile) : "",
            "status": snap && snap.status ? String(snap.status) : "",
            "limits": snap && Array.isArray(snap.limits) ? snap.limits : []
        });
    }
    return out;
}

function accountPrimaryUsageText(accountReading, remainingMode) {
    if (!accountReading || !Array.isArray(accountReading.limits) || accountReading.limits.length === 0)
        return "";
    const primary = providerPrimaryLimit(accountReading);
    if (!primary || primary.percent === undefined || primary.percent === null)
        return "";
    const num = Number(primary.percent);
    if (!isFinite(num))
        return "";
    const shown = displayQuotaPercent(num, !!remainingMode);
    return remainingMode ? (shown + "% left") : (shown + "% used");
}

function manualCookieStatusForAccount(telemetry, providerKey, accountId) {
    const cfg = telemetry && telemetry.config ? telemetry.config : null;
    const statusMap = cfg && cfg.manualCookieStatus && typeof cfg.manualCookieStatus === "object"
        ? cfg.manualCookieStatus : null;
    const acct = String(accountId || "").trim() || "default";
    const key = String(providerKey || "") + ":" + acct;
    const entry = statusMap && statusMap[key] && typeof statusMap[key] === "object"
        ? statusMap[key]
        : (acct === "default" && statusMap && statusMap[providerKey] && typeof statusMap[providerKey] === "object"
            ? statusMap[providerKey] : null);
    return {
        "configured": !!(entry && entry.configured === true),
        "cookieCount": entry && isFinite(Number(entry.cookieCount)) ? Math.max(0, Math.round(Number(entry.cookieCount))) : 0,
        "updatedAt": entry && typeof entry.updatedAt === "string" ? entry.updatedAt : ""
    };
}

function _accountSourceSignature(list) {
    if (!Array.isArray(list))
        return "";
    const parts = [];
    for (let i = 0; i < list.length; ++i) {
        const a = list[i];
        if (!a || typeof a !== "object")
            continue;
        parts.push([
            String(a.id || ""),
            String(a.sourceMode || "auto"),
            String(a.browser || ""),
            String(a.profile || "")
        ].join("|"));
    }
    return parts.join(";");
}

function changedAccountProviders(prevConfig, nextConfig) {
    const prevMap = prevConfig && prevConfig.accounts && typeof prevConfig.accounts === "object"
        ? prevConfig.accounts : ({});
    const nextMap = nextConfig && nextConfig.accounts && typeof nextConfig.accounts === "object"
        ? nextConfig.accounts : ({});
    const providers = ["claude", "gemini", "codex"];
    const changed = [];
    for (let i = 0; i < providers.length; ++i) {
        const p = providers[i];
        if (_accountSourceSignature(prevMap[p]) !== _accountSourceSignature(nextMap[p]))
            changed.push(p);
    }
    return changed;
}

function slugifyAccountId(label, existingIds) {
    let base = String(label || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|[-_]+$/g, "");
    if (base.length === 0 || !/^[a-z0-9]/.test(base))
        base = "account";
    base = base.slice(0, 26);
    const taken = {};
    if (Array.isArray(existingIds)) {
        for (let i = 0; i < existingIds.length; ++i)
            taken[String(existingIds[i] || "").toLowerCase()] = true;
    }
    if (!taken[base])
        return base;
    for (let n = 2; n < 100; ++n) {
        const candidate = base.slice(0, 26) + "-" + n;
        if (!taken[candidate])
            return candidate;
    }
    return base.slice(0, 20) + "-" + String(Date.now()).slice(-6);
}

// Decide whether main.qml needs to run `backend.py --chart-history` for the target
// telemetry snapshot. Empty targetTimestamp falls through so cold-start drawer opens
// before the first snapshot still fetch any charts already on disk.
function shouldLoadChartHistory(targetTimestamp, loadedTimestamp, isLoading, hasLoadedCache) {
    if (isLoading)
        return false;
    const target = String(targetTimestamp || "").trim();
    const loaded = String(loadedTimestamp || "").trim();
    if (Boolean(hasLoadedCache) && target.length > 0 && loaded.length > 0 && target === loaded)
        return false;
    return true;
}

// Decide whether a completed telemetry refresh should trigger a live chart-history reload.
// Single-provider runs skip local cost scans, and degraded or skipped runs reprint a
// prior snapshot without updating charts on disk.
function shouldReloadChartHistoryAfterRefresh(drawerOpen, wasSingleProvider, degradedReason, refreshSkipped) {
    if (!drawerOpen || wasSingleProvider || refreshSkipped)
        return false;
    return String(degradedReason || "").trim().length === 0;
}

if (typeof module !== 'undefined') {
    module.exports = {
        ALL_PROVIDER_KEYS: ALL_PROVIDER_KEYS,
        DEFAULT_PROVIDER_KEYS: DEFAULT_PROVIDER_KEYS,
        MAX_ACCOUNTS_PER_PROVIDER: MAX_ACCOUNTS_PER_PROVIDER,
        isRemainingUsageMode: isRemainingUsageMode,
        mutedProviders: mutedProviders,
        neverWorkedProviders: neverWorkedProviders,
        isProviderNeverWorked: isProviderNeverWorked,
        canonicalLabelKey: canonicalLabelKey,
        tabLabel: tabLabel,
        providerShortLabel: providerShortLabel,
        providerLoginSite: providerLoginSite,
        providerLoginUrl: providerLoginUrl,
        dashboardUrl: dashboardUrl,
        statusUrl: statusUrl,
        statusAllowedHosts: statusAllowedHosts,
        safeIncidentUrl: safeIncidentUrl,
        statusIsBad: statusIsBad,
        statusLabelKey: statusLabelKey,
        activeIncidentTitle: activeIncidentTitle,
        hasActiveIncident: hasActiveIncident,
        providerAttentionState: providerAttentionState,
        panelAttentionState: panelAttentionState,
        installCommandFor: installCommandFor,
        recoveryActionsFor: recoveryActionsFor,
        buildDiagnosticsPayload: buildDiagnosticsPayload,
        usageLimits: usageLimits,
        budgetOverrun: budgetOverrun,
        needsAttention: needsAttention,
        providerPrimaryLimit: providerPrimaryLimit,
        providerWorstPercent: providerWorstPercent,
        highestPressureProviderKey: highestPressureProviderKey,
        anyNeedsAttention: anyNeedsAttention,
        badStatusProviderKeys: badStatusProviderKeys,
        anyStatusBad: anyStatusBad,
        panelHealthState: panelHealthState,
        escapeNotificationMarkup: escapeNotificationMarkup,
        normalizedCostLine: normalizedCostLine,
        costLineValue: costLineValue,
        compactUsd: compactUsd,
        formatLocaleUsd: formatLocaleUsd,
        displayPercent: displayPercent,
        displayQuotaPercent: displayQuotaPercent,
        formatQuotaPercent: formatQuotaPercent,
        parseIsoMs: parseIsoMs,
        relativeReset: relativeReset,
        isActiveBlockCurrent: isActiveBlockCurrent,
        activeBlockRemainingMinutes: activeBlockRemainingMinutes,
        activeBlockProgress: activeBlockProgress,
        activeBlockRemainingParts: activeBlockRemainingParts,
        resetParts: resetParts,
        formatResetText: formatResetText,
        localizedLimitLabel: localizedLimitLabel,
        localizedLimitSublabel: localizedLimitSublabel,
        localizedMessageKey: localizedMessageKey,
        localizedStatusLabel: localizedStatusLabel,
        formatAttentionMessage: formatAttentionMessage,
        durationParts: durationParts,
        resetText: resetText,
        staleAsOfMs: staleAsOfMs,
        readingAgeSeconds: readingAgeSeconds,
        ageParts: ageParts,
        unpricedModels: unpricedModels,
        parseLocaleAmount: parseLocaleAmount,
        prettyModelName: prettyModelName,
        cookieSourceForProvider: cookieSourceForProvider,
        manualCookieStatusForProvider: manualCookieStatusForProvider,
        validateManualCookieHeader: validateManualCookieHeader,
        changedCookieSourceProviders: changedCookieSourceProviders,
        providerAccounts: providerAccounts,
        activeAccountIdForProvider: activeAccountIdForProvider,
        activeAccountData: activeAccountData,
        snapshotAccountsForProvider: snapshotAccountsForProvider,
        accountPrimaryUsageText: accountPrimaryUsageText,
        manualCookieStatusForAccount: manualCookieStatusForAccount,
        changedAccountProviders: changedAccountProviders,
        slugifyAccountId: slugifyAccountId,
        availableBrowserStores: availableBrowserStores,
        formatBrowserProfile: formatBrowserProfile,
        formatBrowserChipLabel: formatBrowserChipLabel,
        mostRecentlyActiveStore: mostRecentlyActiveStore,
        resolveCookieHintTarget: resolveCookieHintTarget,
        formatBrowserProfileId: formatBrowserProfileId,
        resolveEffectiveCookieHintSource: resolveEffectiveCookieHintSource,
        localIsoDate: localIsoDate,
        isoDayNumber: isoDayNumber,
        monthCellTemporalState: monthCellTemporalState,
        providerInBudgetScope: providerInBudgetScope,
        allAiTotals: allAiTotals,
        allAiBudgetStatus: allAiBudgetStatus,
        allAiProjectedMonthCost: allAiProjectedMonthCost,
        sanitizeStderr: sanitizeStderr,
        stepPeriodDate: stepPeriodDate,
        isPeriodCurrent: isPeriodCurrent,
        costHistoryCacheKey: costHistoryCacheKey,
        createCostHistoryCache: createCostHistoryCache,
        costHistoryCacheDelete: costHistoryCacheDelete,
        costHistoryCacheGet: costHistoryCacheGet,
        costHistoryCacheSet: costHistoryCacheSet,
        csvEscapeField: csvEscapeField,
        formatPeriodCsv: formatPeriodCsv,
        shouldLoadChartHistory: shouldLoadChartHistory,
        shouldReloadChartHistoryAfterRefresh: shouldReloadChartHistoryAfterRefresh
    };
}
