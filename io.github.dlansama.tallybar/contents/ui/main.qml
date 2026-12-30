import QtQuick
import org.kde.plasma.plasma5support as Plasma5Support
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import "lib/ui_helpers.js" as UIHelpers

PlasmoidItem {
    id: root

    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            text: i18n("Refresh")
            icon.name: "view-refresh"
            enabled: !root.loading
            onTriggered: root.refresh()
        },
        PlasmaCore.Action {
            text: i18n("Settings")
            icon.name: "configure"
            onTriggered: {
                root.settingsRequested = true;
                root.expanded = true;
            }
        },
        PlasmaCore.Action {
            text: root.isSecretServiceKeyring() ? i18n("Unlock Keyring") : i18n("Unlock KWallet")
            icon.name: "kwalletmanager"
            visible: root.anyWalletBlocked()
            enabled: !root.loading
            onTriggered: root.refreshForeground()
        }
    ]

    property string popupProvider: "claude"
    readonly property string panelProvider: {
        const cfg = root.telemetry && root.telemetry.config;
        const tabs = root.activeProviders || [];
        const selectable = tabs.length >= 2 ? ["all"].concat(tabs) : tabs;
        const pinned = cfg && typeof cfg.panelProvider === "string" ? cfg.panelProvider : "";
        if (pinned.length > 0 && selectable.indexOf(pinned) >= 0)
            return pinned;
        return tabs.length >= 2 ? "all" : (tabs.length > 0 ? tabs[0] : "claude");
    }
    property bool defaultProviderApplied: false
    property bool loading: false
    // Empty during a full refresh (or idle); set to a provider key during a single-provider
    // refresh so only that tab shows the "Refreshing" subtitle/tooltip state.
    property string refreshingProvider: ""
    // The panel menu's "Settings" asked for the Settings view; FullRepresentation clears it
    // (settingsRequestHandled) once it has opened.
    property bool settingsRequested: false
    property bool liveLoaded: false
    // Wall-clock (Date.now() ms) of the last SUCCESSFUL live refresh. Used to debounce the
    // refresh fired on every popup expand: actively opening/closing the widget must not burst
    // the internal APIs (each open = a full 5-provider fetch, which contributes to Cloudflare
    // rate-limiting Claude). 0 = never refreshed live this session.
    property double lastRefreshMs: 0
    // Skip a popup-open refresh when the last successful one was under this many ms ago.
    readonly property int popupRefreshDebounceMs: 20000
    property string lastError: ""
    property bool configSaving: false
    property bool configRetrying: false
    property bool refreshAfterConfigSave: false
    property bool pendingConfigHadCookieSources: false
    // Provider key (or "all") queued for refresh when --set-config finishes while root.loading is true.
    property string pendingRefreshProvider: ""
    // Set when providerSources changes while root.loading is true so one follow-up refresh()
    // runs as soon as the active fetch finishes or hits the watchdog timeout.
    property bool pendingRefreshAfterLoad: false
    property string configError: ""
    property string manualCookieError: ""
    property string manualCookieErrorProvider: ""
    property int manualCookieSuccessSeq: 0
    property string openrouterKeyError: ""
    property int openrouterKeySuccessSeq: 0
    property string _pendingOpenRouterKey: ""
    property string pendingManualRefreshProvider: ""
    property string _pendingManualCookieProvider: ""
    property string _pendingManualCookieAccountId: ""
    property string _pendingManualCookieHeader: ""
    property bool pendingConfigHadAccounts: false
    property var _pendingManualCookieXhr: null
    property string notifyError: ""
    // Last attempted config write so Retry can replay it after a failure without re-toggling.
    property var lastConfigWrite: null
    property bool costHistoryLoading: false
    property string costHistoryError: ""
    property var costHistoryData: null
    property int costHistorySeq: 0
    property string costHistoryActiveSource: ""
    property string costHistoryPendingProvider: ""
    property string costHistoryPendingMode: ""
    property string costHistoryPendingDate: ""
    readonly property int historyDebounceMs: 160
    readonly property int historyWatchdogMs: 10000
    property var costHistoryCache: UIHelpers.createCostHistoryCache(32)
    // Monotonic counter bumped each time a config write (writeConfig/writeRefreshInterval)
    // successfully lands a new config (configExecutable.onNewData). refresh()/refreshForeground()
    // snapshot it into configSeqAtRefreshStart when a refresh begins; if the counter has moved
    // by the time that refresh's onNewData arrives, a config write completed mid-flight and this
    // refresh's own (pre-write) parsed.config is stale -- see the preserve check below. This
    // covers the window configSaving alone misses: it flips back to false as soon as the fast
    // --set-config call returns, well before a slower concurrent refresh's backend process exits.
    property int configWriteSeq: 0
    property int configSeqAtRefreshStart: 0
    property var providerOrder: UIHelpers.ALL_PROVIDER_KEYS
    property var activeProviders: activeProviderTabs()
    property var chartHistory: ({})
    property string chartHistoryTimestamp: ""
    property bool chartHistoryLoaded: false
    property bool chartHistoryLoading: false
    property bool chartHistoryPendingReload: false
    property string chartHistoryInFlightTimestamp: ""
    property string chartHistoryError: ""
    property int chartHistorySeq: 0
    property string chartHistoryActiveSource: ""
    readonly property int chartWatchdogMs: 10000
    property var telemetry: ({
        "ok": false,
        "timestamp": "",
        "providers": {
            "gemini": {
                "label": "Gemini",
                "status": "loading",
                "source": "gemini-web",
                "limits": []
            },
            "antigravity": {
                "label": "Antigravity",
                "status": "loading",
                "source": "local",
                "limits": []
            },
            "codex": {
                "label": "Codex",
                "status": "loading",
                "source": "json-rpc",
                "limits": []
            },
            "claude": {
                "label": "Claude",
                "status": "loading",
                "source": "browser",
                "limits": []
            },
            "grok": {
                "label": "Grok",
                "status": "loading",
                "source": "local-grok-logs",
                "limits": []
            },
            "copilot": {
                "label": "Copilot",
                "status": "loading",
                "source": "copilot-api",
                "limits": []
            },
            "cursor": {
                "label": "Cursor",
                "status": "loading",
                "source": "cursor-api",
                "limits": []
            },
            "openrouter": {
                "label": "OpenRouter",
                "status": "loading",
                "source": "openrouter-api",
                "limits": []
            },
            "opencode": {
                "label": "OpenCode",
                "status": "loading",
                "source": "local-opencode-logs",
                "limits": []
            }
        }
    })

    function localPath(url) {
        let text = String(url);
        if (text.indexOf("file://") === 0)
            return decodeURIComponent(text.substring(7));

        return text;
    }

    function shellQuote(text) {
        return "'" + String(text).replace(/\0/g, "").replace(/'/g, "'\"'\"'") + "'";
    }

    // A constant, never built from config: it is spliced into the shell command unquoted.
    // → tests/test_enforced_rules.py::test_python_exec_is_a_constant
    property string pythonExec: "/usr/bin/env python3"
    // Per-provider timeout handed to the backend (--timeout). The backend's refresh can take
    // up to backend.refresh_worst_case_seconds(timeout) = 3*timeout + 2 (38s at 12) plus
    // interpreter startup, so the watchdog below must sit above that.
    // → tests/test_backend.py::test_refresh_watchdog_covers_backend_worst_case
    readonly property int backendTimeoutSeconds: 12
    readonly property int refreshWatchdogMs: 45000

    // background defaults true (the widget's normal timer refresh). Pass false for the
    // "Unlock KWallet" path: dropping --background lets the backend's KWallet open()
    // pop the native unlock dialog (and runs the documented GUI-prompt credential action).
    // Passing a valid provider key narrows the run to that single provider (--provider).
    function backendCommand(background, provider) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        let cmd = root.pythonExec + " " + root.shellQuote(backend) + " --once --timeout " + root.backendTimeoutSeconds + " --omit-charts";
        if (background !== false)
            cmd += " --background";
        if (typeof provider === "string" && root.providerOrder.indexOf(provider) >= 0)
            cmd += " --provider " + provider;
        return cmd;
    }

    function configCommand(minutes) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        const safeMinutes = (isFinite(Number(minutes)) && Number(minutes) > 0) ? Number(minutes) : 5;
        return root.pythonExec + " " + root.shellQuote(backend) + " --set-refresh-interval " + safeMinutes;
    }

    function lastSnapshotCommand() {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        return root.pythonExec + " " + root.shellQuote(backend) + " --last-snapshot --omit-charts";
    }

    function chartHistoryCommand(seq) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        const s = seq !== undefined ? seq : root.chartHistorySeq;
        return "TALLYBAR_CSEQ=" + s + " " + root.pythonExec + " " + root.shellQuote(backend) + " --chart-history";
    }

    function loadChartHistory(force) {
        const targetTs = String((root.telemetry && root.telemetry.timestamp) || "").trim();
        if (root.chartHistoryLoading) {
            if (force || (targetTs.length > 0 && targetTs !== root.chartHistoryInFlightTimestamp))
                root.chartHistoryPendingReload = true;
            return;
        }
        if (!force && !UIHelpers.shouldLoadChartHistory(
                targetTs, root.chartHistoryTimestamp, root.chartHistoryLoading, root.chartHistoryLoaded)) {
            return;
        }
        if (root.chartHistoryActiveSource.length > 0) {
            chartLoader.disconnectSource(root.chartHistoryActiveSource);
            root.chartHistoryActiveSource = "";
        }
        const seq = ++root.chartHistorySeq;
        const cmd = root.chartHistoryCommand(seq);
        root.chartHistoryActiveSource = cmd;
        root.chartHistoryInFlightTimestamp = targetTs;
        root.chartHistoryPendingReload = false;
        root.chartHistoryLoading = true;
        root.chartHistoryError = "";
        chartWatchdog.restart();
        chartLoader.exec(cmd);
    }

    function telemetryWithConfig(config) {
        return Object.assign({}, root.telemetry || ({}), { "config": config });
    }

    function telemetryWithClaudeStatusLine(statusLine) {
        const copy = JSON.parse(JSON.stringify(root.telemetry || ({
        })));
        if (!copy.diagnostics || typeof copy.diagnostics !== "object")
            copy.diagnostics = {};
        copy.diagnostics.claudeStatusLine = statusLine;
        return copy;
    }

    function claudeStatusLineCommand(action) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        const flag = action === "remove" ? "--remove-claude-statusline" : "--install-claude-statusline";
        return root.pythonExec + " " + root.shellQuote(backend) + " " + flag;
    }

    function runClaudeStatusLineAction(action) {
        if (root.configSaving)
            return ;

        root.lastConfigWrite = { "kind": "claudeStatusLine", "action": action };
        root.configSaving = true;
        root.pendingConfigHadCookieSources = false;
        if (!root.configRetrying)
            root.configError = "";
        configWatchdog.restart();
        configExecutable.exec(root.claudeStatusLineCommand(action));
    }

    function writeRefreshInterval(minutes) {
        if (root.configSaving)
            return ;

        root.lastConfigWrite = { "kind": "interval", "minutes": Number(minutes) };
        root.configSaving = true;
        root.refreshAfterConfigSave = false;
        root.pendingConfigHadCookieSources = false;
        if (!root.configRetrying)
            root.configError = "";
        configWatchdog.restart();
        configExecutable.exec(root.configCommand(minutes));
    }

    function setConfigCommand(obj) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        return root.pythonExec + " " + root.shellQuote(backend) + " --set-config " + root.shellQuote(JSON.stringify(obj));
    }

    // Generic config write (notifications + panel display) — shares configExecutable's
    // round-trip + configSaving race handling with writeRefreshInterval.
    function writeConfig(obj) {
        if (root.configSaving)
            return ;

        root.lastConfigWrite = { "kind": "config", "payload": JSON.parse(JSON.stringify(obj || ({}))) };
        root.configSaving = true;
        root.refreshAfterConfigSave = !!(obj && obj.browserProfile !== undefined);
        root.pendingConfigHadCookieSources = !!(obj && obj.cookieSources !== undefined);
        root.pendingConfigHadAccounts = !!(obj && obj.accounts !== undefined);
        if (!root.configRetrying)
            root.configError = "";
        root.pendingManualRefreshProvider = "";
        configWatchdog.restart();
        configExecutable.exec(root.setConfigCommand(obj));
    }

    // Switch the active account for a provider immediately from the cached snapshot's
    // per-account readings (no network refresh), then persist activeAccountId to config.json.
    function switchProviderAccount(provider, accountId) {
        if (provider !== "claude" && provider !== "gemini" && provider !== "codex")
            return;
        const targetId = String(accountId || "").trim();
        if (targetId.length === 0)
            return;
        const tel = root.telemetry;
        if (tel && tel.providers && tel.providers[provider]) {
            const copy = JSON.parse(JSON.stringify(tel));
            const pdata = copy.providers[provider];
            if (pdata && Array.isArray(pdata.accounts)) {
                let chosen = null;
                for (let i = 0; i < pdata.accounts.length; ++i) {
                    if (pdata.accounts[i] && pdata.accounts[i].id === targetId) {
                        chosen = pdata.accounts[i];
                        break;
                    }
                }
                if (chosen) {
                    pdata.activeAccountId = chosen.id;
                    pdata.accountLabel = chosen.label || chosen.id;
                    const mirrorFields = [
                        "status", "source", "message", "plan", "limits",
                        "fetchedAt", "stale", "staleAsOf", "creditBalance",
                        "extraUsageText", "formattedExtraUsageDetail", "signInHint"
                    ];
                    for (let j = 0; j < mirrorFields.length; ++j) {
                        const f = mirrorFields[j];
                        if (chosen[f] !== undefined)
                            pdata[f] = JSON.parse(JSON.stringify(chosen[f]));
                        else
                            delete pdata[f];
                    }
                }
            }
            if (!copy.config || typeof copy.config !== "object")
                copy.config = {};
            if (!copy.config.activeAccountId || typeof copy.config.activeAccountId !== "object")
                copy.config.activeAccountId = {};
            copy.config.activeAccountId[provider] = targetId;
            root.telemetry = copy;
        }
        const activePatch = {};
        activePatch[provider] = targetId;
        root.writeConfig({ "activeAccountId": activePatch });
    }

    // Manual cookie IPC never passes raw cookie values in command arguments (/proc/<pid>/cmdline).
    function prepareManualCookieHandoffCommand() {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        return root.pythonExec + " " + root.shellQuote(backend) + " --prepare-manual-cookie-handoff";
    }

    function setManualCookieFromFileCommand(provider, handoffPath, accountId) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        let cmd = root.pythonExec + " " + root.shellQuote(backend)
            + " --set-manual-cookie --provider " + provider
            + " --from-file " + root.shellQuote(handoffPath);
        if (typeof accountId === "string" && accountId.length > 0)
            cmd += " --account " + root.shellQuote(accountId);
        return cmd;
    }

    function setManualCookieFromClipboardCommand(provider, accountId) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        let cmd = root.pythonExec + " " + root.shellQuote(backend)
            + " --set-manual-cookie --provider " + provider + " --from-clipboard";
        if (typeof accountId === "string" && accountId.length > 0)
            cmd += " --account " + root.shellQuote(accountId);
        return cmd;
    }

    function clearManualCookieCommand(provider, accountId) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        let cmd = root.pythonExec + " " + root.shellQuote(backend)
            + " --clear-manual-cookie --provider " + provider;
        if (typeof accountId === "string" && accountId.length > 0)
            cmd += " --account " + root.shellQuote(accountId);
        return cmd;
    }

    function saveManualCookie(provider, rawHeader, accountId) {
        if (root.configSaving)
            return;
        if (provider !== "claude" && provider !== "gemini" && provider !== "codex")
            return;
        const acct = typeof accountId === "string" ? accountId.trim() : "";
        root.lastConfigWrite = { "kind": "manual-save", "provider": provider, "accountId": acct };
        root.configSaving = true;
        root.manualCookieError = "";
        root.manualCookieErrorProvider = "";
        root.pendingManualRefreshProvider = provider;
        root._pendingManualCookieProvider = provider;
        root._pendingManualCookieAccountId = acct;
        root._pendingManualCookieHeader = String(rawHeader || "");
        configWatchdog.restart();
        configExecutable.exec(root.prepareManualCookieHandoffCommand());
    }

    function _completeManualCookieHandoff(provider, port, token, handoffPath) {
        const header = root._pendingManualCookieHeader;
        const acct = root._pendingManualCookieAccountId;
        root._pendingManualCookieHeader = "";
        const xhr = new XMLHttpRequest();
        root._pendingManualCookieXhr = xhr;
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE)
                return;
            root._pendingManualCookieXhr = null;
            if (!root.configSaving)
                return;
            if (xhr.status === 200) {
                configExecutable.exec(root.setManualCookieFromFileCommand(provider, handoffPath, acct));
            } else {
                configWatchdog.stop();
                root.configSaving = false;
                root.configRetrying = false;
                root.pendingManualRefreshProvider = "";
                root._pendingManualCookieProvider = "";
                root._pendingManualCookieAccountId = "";
                root.manualCookieErrorProvider = provider;
                root.manualCookieError = i18n("Could not hand off cookie header to backend.");
            }
        };
        xhr.open("POST", "http://127.0.0.1:" + port + "/handoff");
        xhr.setRequestHeader("Content-Type", "text/plain; charset=utf-8");
        xhr.setRequestHeader("X-TallyBar-Handoff-Token", token);
        xhr.send(header);
    }

    function importManualCookieFromClipboard(provider, accountId) {
        if (root.configSaving)
            return;
        if (provider !== "claude" && provider !== "gemini" && provider !== "codex")
            return;
        const acct = typeof accountId === "string" ? accountId.trim() : "";
        root.lastConfigWrite = { "kind": "manual-import", "provider": provider, "accountId": acct };
        root.configSaving = true;
        root.manualCookieError = "";
        root.manualCookieErrorProvider = "";
        root.pendingManualRefreshProvider = provider;
        configWatchdog.restart();
        configExecutable.exec(root.setManualCookieFromClipboardCommand(provider, acct));
    }

    function clearManualCookie(provider, accountId) {
        if (root.configSaving)
            return;
        if (provider !== "claude" && provider !== "gemini" && provider !== "codex")
            return;
        const acct = typeof accountId === "string" ? accountId.trim() : "";
        root.lastConfigWrite = { "kind": "manual-clear", "provider": provider, "accountId": acct };
        root.configSaving = true;
        root.manualCookieError = "";
        root.manualCookieErrorProvider = "";
        root.pendingManualRefreshProvider = provider;
        configWatchdog.restart();
        configExecutable.exec(root.clearManualCookieCommand(provider, acct));
    }

    function clearManualCookieError() {
        root.manualCookieError = "";
        root.manualCookieErrorProvider = "";
    }

    function setOpenRouterKeyFromFileCommand(handoffPath) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        return root.pythonExec + " " + root.shellQuote(backend)
            + " --set-openrouter-key --from-file " + root.shellQuote(handoffPath);
    }

    function clearOpenRouterKeyCommand() {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        return root.pythonExec + " " + root.shellQuote(backend) + " --clear-openrouter-key";
    }

    function saveOpenRouterKey(rawKey) {
        if (root.configSaving)
            return;
        root.lastConfigWrite = { "kind": "openrouter-key-save", "provider": "openrouter" };
        root.configSaving = true;
        root.openrouterKeyError = "";
        root.pendingManualRefreshProvider = "openrouter";
        root._pendingOpenRouterKey = String(rawKey || "");
        configWatchdog.restart();
        configExecutable.exec(root.prepareManualCookieHandoffCommand());
    }

    function _completeOpenRouterKeyHandoff(port, token, handoffPath) {
        const apiKey = root._pendingOpenRouterKey;
        root._pendingOpenRouterKey = "";
        const xhr = new XMLHttpRequest();
        root._pendingManualCookieXhr = xhr;
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE)
                return;
            root._pendingManualCookieXhr = null;
            if (!root.configSaving)
                return;
            if (xhr.status === 200) {
                configExecutable.exec(root.setOpenRouterKeyFromFileCommand(handoffPath));
            } else {
                configWatchdog.stop();
                root.configSaving = false;
                root.pendingManualRefreshProvider = "";
                root.openrouterKeyError = i18n("Could not hand off OpenRouter API key to backend.");
            }
        };
        xhr.open("POST", "http://127.0.0.1:" + port + "/handoff");
        xhr.setRequestHeader("Content-Type", "text/plain; charset=utf-8");
        xhr.setRequestHeader("X-TallyBar-Handoff-Token", token);
        xhr.send(apiKey);
    }

    function clearOpenRouterKey() {
        if (root.configSaving)
            return;
        root.lastConfigWrite = { "kind": "openrouter-key-clear", "provider": "openrouter" };
        root.configSaving = true;
        root.openrouterKeyError = "";
        root.pendingManualRefreshProvider = "openrouter";
        configWatchdog.restart();
        configExecutable.exec(root.clearOpenRouterKeyCommand());
    }

    function clearOpenRouterKeyError() {
        root.openrouterKeyError = "";
    }

    function retryLastConfigWrite() {
        if (root.configSaving || !root.lastConfigWrite)
            return ;
        const kind = root.lastConfigWrite.kind;
        if (kind === "interval" || kind === "config" || kind === "claudeStatusLine")
            root.configRetrying = true;
        if (kind === "interval")
            root.writeRefreshInterval(root.lastConfigWrite.minutes);
        else if (kind === "config")
            root.writeConfig(root.lastConfigWrite.payload);
        else if (kind === "manual-import")
            root.importManualCookieFromClipboard(root.lastConfigWrite.provider, root.lastConfigWrite.accountId);
        else if (kind === "manual-clear")
            root.clearManualCookie(root.lastConfigWrite.provider, root.lastConfigWrite.accountId);
        else if (kind === "claudeStatusLine")
            root.runClaudeStatusLineAction(root.lastConfigWrite.action);
    }

    function clearConfigError() {
        root.configError = "";
        root.configRetrying = false;
    }

    function clearNotifyError() {
        root.notifyError = "";
    }

    function costHistoryCommand(provider, mode, dateIso, seq) {
        const backend = root.localPath(Qt.resolvedUrl("../code/backend.py"));
        return "TALLYBAR_HSEQ=" + seq + " "
            + root.pythonExec + " " + root.shellQuote(backend)
            + " --cost-history --provider " + provider
            + " --mode " + mode
            + " --date " + root.shellQuote(dateIso);
    }

    function cancelPendingCostHistory() {
        historyDebounceTimer.stop();
        root.costHistoryPendingProvider = "";
        root.costHistoryPendingMode = "";
        root.costHistoryPendingDate = "";
        historyWatchdog.stop();
        if (root.costHistoryActiveSource.length > 0) {
            historyExecutable.disconnectSource(root.costHistoryActiveSource);
            root.costHistoryActiveSource = "";
        }
    }

    function requestCostHistory(provider, mode, dateIso) {
        if (root.providerOrder.indexOf(provider) < 0)
            return;
        if (mode !== "day" && mode !== "week" && mode !== "month")
            return;
        if (!/^\d{4}-\d{2}-\d{2}$/.test(String(dateIso || "")))
            return;
        const today = UIHelpers.localIsoDate();
        const cached = UIHelpers.costHistoryCacheGet(root.costHistoryCache, provider, mode, dateIso, today);
        if (cached !== null) {
            root.cancelPendingCostHistory();
            ++root.costHistorySeq;
            root.costHistoryData = cached;
            root.costHistoryError = "";
            root.costHistoryLoading = false;
            return;
        }
        root.costHistoryLoading = true;
        root.costHistoryError = "";
        root.costHistoryPendingProvider = provider;
        root.costHistoryPendingMode = mode;
        root.costHistoryPendingDate = dateIso;
        historyDebounceTimer.restart();
    }

    function clearCostHistory() {
        ++root.costHistorySeq;
        root.cancelPendingCostHistory();
        root.costHistoryLoading = false;
        root.costHistoryError = "";
        root.costHistoryData = null;
    }

    function parseBackendResponse(context, exitCode, stdout, stderr) {
        if (exitCode !== 0) {
            const cleaned = UIHelpers.sanitizeStderr(stderr);
            return {
                "error": cleaned.length > 0 ? cleaned : i18n("%1 exited with %2", context, exitCode),
                "parsed": null
            };
        }
        try {
            const parsed = JSON.parse(stdout);
            return {
                "error": parsed && parsed.ok ? "" : ((parsed && parsed.message) || ""),
                "parsed": parsed
            };
        } catch (error) {
            return {
                "error": i18n("invalid backend JSON: %1", error),
                "parsed": null
            };
        }
    }

    function extractExitError(stdout, stderr, fallbackMessage) {
        let errMsg = "";
        const trimmedOut = String(stdout || "").trim();
        if (trimmedOut.length > 0) {
            try {
                const parsedErr = JSON.parse(trimmedOut);
                if (parsedErr && parsedErr.error !== undefined && parsedErr.error !== null)
                    errMsg = String(parsedErr.error).trim();
            } catch (e) {
                // Fall back to sanitized stderr or exit-code message below.
            }
        }
        if (errMsg.length === 0)
            errMsg = UIHelpers.sanitizeStderr(stderr);
        return errMsg.length > 0 ? errMsg : fallbackMessage;
    }

    // backend.py's main() has three fallback paths (BaseException from build_snapshot,
    // a post-build notifications/save error, a non-serializable snapshot) that all reprint
    // a prior cached/degraded snapshot with diagnostics.fatal or diagnostics.post_snapshot_error
    // set -- but leave `ok` true (inherited from the cached snapshot, which is always ok:true
    // per contract) and never set a top-level `message`. handleError() alone can't see this
    // (it only looks at exitCode/ok/message), so a backend that's fatally failing on every
    // refresh would otherwise look like an uninterrupted stream of fresh live successes.
    // Returns the diagnostic string, or "" when the snapshot isn't degraded this way.
    function degradedSnapshotReason(parsed) {
        const d = parsed && parsed.diagnostics;
        if (!d)
            return "";
        return String(d.fatal || d.post_snapshot_error || "");
    }

    function providerData(provider) {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({
        });
        return providers[provider] || {
            "label": provider,
            "limits": [],
            "status": "missing",
            "source": "none"
        };
    }


    function activeProviderTabs() {
        // Respect the user's provider-visibility and ordering choice (config.providers);
        // fall back to the default set if unset or empty (never 0 tabs).
        const cfg = root.telemetry && root.telemetry.config;
        const enabled = cfg && Array.isArray(cfg.providers) ? cfg.providers : null;
        if (!enabled || enabled.length === 0)
            return UIHelpers.DEFAULT_PROVIDER_KEYS;
        const tabs = [];
        for (let i = 0; i < enabled.length; ++i) {
            const p = enabled[i];
            if (root.providerOrder.indexOf(p) >= 0 && tabs.indexOf(p) < 0)
                tabs.push(p);
        }
        return tabs.length > 0 ? tabs : UIHelpers.DEFAULT_PROVIDER_KEYS;
    }

    function neverWorkedList() {
        return UIHelpers.neverWorkedProviders(root.telemetry);
    }

    function providerNeverWorked(provider) {
        return UIHelpers.isProviderNeverWorked(root.telemetry, provider);
    }

    function syncActiveProviders() {
        // activeProviders is a live binding on activeProviderTabs() (which reads telemetry +
        // providerOrder, both reactive), so it self-updates — don't reassign it here (that would
        // destroy the binding). Only reconcile the selection so it never points at a hidden tab.
        const tabs = root.activeProviders;
        const selectable = tabs.length >= 2 ? ["all"].concat(tabs) : tabs;
        // The saved default applies once, on the first config that carries it (a cached
        // snapshot written by an older version doesn't): a later Settings change must not
        // yank the tab the user is looking at.
        const cfg = root.telemetry && root.telemetry.config;
        if (!root.defaultProviderApplied && cfg && typeof cfg.defaultProvider === "string") {
            root.defaultProviderApplied = true;
            if (cfg.defaultProvider.length > 0 && selectable.indexOf(cfg.defaultProvider) >= 0) {
                root.popupProvider = cfg.defaultProvider;
            } else if (tabs.indexOf("claude") < 0 || root.providerNeverWorked("claude")) {
                let firstWorked = "";
                for (let i = 0; i < tabs.length; ++i) {
                    if (!root.providerNeverWorked(tabs[i])) {
                        firstWorked = tabs[i];
                        break;
                    }
                }
                root.popupProvider = firstWorked.length > 0 ? firstWorked : tabs[0];
            }
        }
        if (selectable.indexOf(root.popupProvider) < 0)
            root.popupProvider = tabs[0];
    }

    // Surface-scoped 30 s tick counters so each visible surface advances its own
    // countdowns and ages without waking idle or hidden bindings.
    property int popupTick: 0
    property int tooltipTick: 0
    property int panelTick: 0
    property bool compactHovered: false
    readonly property bool panelResetModeActive: {
        const cfg = root.telemetry && root.telemetry.config;
        const mode = cfg && cfg.panelDisplayMode ? String(cfg.panelDisplayMode) : "percent";
        return mode === "reset" && Plasmoid.formFactor !== PlasmaCore.Types.Vertical;
    }

    onCompactHoveredChanged: {
        if (root.compactHovered)
            root.tooltipTick = root.tooltipTick + 1;
    }
    onPanelResetModeActiveChanged: {
        if (root.panelResetModeActive)
            root.panelTick = root.panelTick + 1;
    }

    Timer {
        id: displayTickTimer
        interval: 30000
        repeat: true
        running: root.expanded || root.compactHovered || root.panelResetModeActive
        onTriggered: {
            if (root.expanded)
                root.popupTick = root.popupTick + 1;
            if (root.compactHovered)
                root.tooltipTick = root.tooltipTick + 1;
            if (root.panelResetModeActive)
                root.panelTick = root.panelTick + 1;
        }
    }

    // "3m ago" / "2h ago" / "1d ago" for a reading's age in seconds.
    function agoText(seconds) {
        const age = UIHelpers.ageParts(Math.max(0, seconds));
        if (age.unit === "now")
            return i18n("just now");
        if (age.unit === "m")
            return i18n("%1m ago", age.n);
        if (age.unit === "h")
            return i18n("%1h ago", age.n);
        return i18n("%1d ago", age.n);
    }

    function localizedLimitLabel(limitOrKey, fallbackLabel) {
        return UIHelpers.localizedLimitLabel(limitOrKey, fallbackLabel, i18n);
    }

    function localizedStatusKey(providerKey, messageKey, plabel) {
        return UIHelpers.localizedMessageKey(
            providerKey,
            messageKey,
            plabel,
            i18n,
            { secretServiceKeyring: Boolean(root.isSecretServiceKeyring && root.isSecretServiceKeyring()) }
        );
    }

    function formatResetText(limit) {
        const _ = root.tooltipTick;
        return UIHelpers.formatResetText(limit, Date.now(), i18n);
    }

    function showRemainingUsage() {
        return UIHelpers.isRemainingUsageMode(root.telemetry);
    }

    function tooltipText() {
        const _ = root.tooltipTick;  // re-evaluate on hover and while hovered
        const target = root.panelProvider;
        const nowMs = Date.now();
        const health = UIHelpers.panelHealthState({
            "telemetry": root.telemetry,
            "selectedProvider": target,
            "enabledProviders": root.activeProviders || [],
            "mutedProviders": root.mutedProvidersList ? root.mutedProvidersList() : UIHelpers.mutedProviders(root.telemetry),
            "neverWorkedProviders": root.neverWorkedList ? root.neverWorkedList() : UIHelpers.neverWorkedProviders(root.telemetry),
            "liveLoaded": root.liveLoaded !== false,
            "lastError": root.lastError || "",
            "loading": Boolean(root.loading),
            "nowMs": nowMs
        });
        const refreshFailedFooter = health.isTimeoutError
            ? i18n("Refresh failed — Backend did not respond in time")
            : i18n("Refresh failed — showing last values");
        const refreshFailedEmpty = health.isTimeoutError
            ? i18n("Refresh failed — Backend did not respond in time")
            : (health.refreshError.length > 0
                ? i18n("Refresh failed: %1", health.refreshError)
                : i18n("Refresh failed"));
        if (target === "all") {
            const showRemaining = root.showRemainingUsage();
            const tabs = root.activeProviders || [];
            let lines = [i18n("All Providers")];
            let hasAnyReading = false;
            for (let i = 0; i < tabs.length; ++i) {
                const key = tabs[i];
                const p = root.providerData(key);
                const primary = UIHelpers.providerPrimaryLimit(p);
                const attention = UIHelpers.providerAttentionState(p, false, false);
                if (!primary) {
                    const keyMsg = root.localizedStatusKey ? root.localizedStatusKey(key, p.messageKey, p.label) : "";
                    const msg = keyMsg || String(p.message || "").trim();
                    const attentionMsg = UIHelpers.formatAttentionMessage(
                        p,
                        {
                            statusDetail: msg,
                            secretServiceKeyring: Boolean(root.isSecretServiceKeyring && root.isSecretServiceKeyring())
                        },
                        i18n
                    );
                    const fallback = attentionMsg.length > 0
                        ? attentionMsg
                        : (msg.length > 0 ? msg : i18n("No usage data"));
                    lines.push((p.label || key) + ": " + fallback);
                    continue;
                }
                hasAnyReading = true;
                const pct = Math.max(0, Math.min(100, Number(primary.percent || 0)));
                const metric = showRemaining
                    ? i18n("%1% left", UIHelpers.displayQuotaPercent(pct, true))
                    : UIHelpers.displayPercent(pct) + "%";
                let line = (p.label || key) + " " + metric;
                const reset = root.formatResetText(primary).trim();
                if (reset.length > 0)
                    line = i18n("%1 · %2", line, reset);
                if (p.stale === true)
                    line = i18n("%1 (cached)", line);
                if (attention.hasIncident)
                    line = i18n("%1 · %2", line, attention.incidentTitle);
                lines.push(line);
            }
            if (!hasAnyReading && !root.loading && health.state === "refresh-failed")
                return refreshFailedEmpty;
            if (hasAnyReading) {
                if (health.state === "refresh-failed") {
                    lines.push(refreshFailedFooter);
                } else if (health.state === "stale") {
                    lines.push(health.ageSeconds >= 0
                        ? i18n("Cached reading · updated %1", root.agoText(health.ageSeconds))
                        : i18n("Cached reading"));
                }
            }
            if (root.loading) {
                if (!hasAnyReading)
                    return i18n("Refreshing usage");
                lines.push(i18n("Refreshing…"));
            }
            return lines.join("\n");
        }
        const provider = root.providerData(target);
        const limits = provider.limits || [];
        const isRefreshing = root.loading && (root.refreshingProvider === "" || root.refreshingProvider === target);
        const attention = UIHelpers.providerAttentionState(provider, false, false);

        if (limits.length === 0) {
            if (isRefreshing)
                return i18n("Refreshing %1 usage", provider.label);
            if (health.state === "refresh-failed")
                return refreshFailedEmpty;
            const keyMsg = root.localizedStatusKey ? root.localizedStatusKey(target, provider.messageKey, provider.label) : "";
            const msg = keyMsg || String(provider.message || "").trim();
            const attentionMsg = UIHelpers.formatAttentionMessage(
                provider,
                {
                    statusDetail: msg,
                    secretServiceKeyring: Boolean(root.isSecretServiceKeyring && root.isSecretServiceKeyring())
                },
                i18n
            );
            const detail = attentionMsg.length > 0
                ? attentionMsg
                : (msg.length > 0 ? msg : i18n("No usage data"));
            return provider.label + ": " + detail;
        }

        // One line per usage window — "<label> <pct>% · <reset>" — so the tooltip
        // shows the pace/reset breakdown for the selected provider without opening the popup.
        const showRemaining = root.showRemainingUsage();
        let lines = [provider.label];
        for (let i = 0; i < limits.length; ++i) {
            const limit = limits[i];
            const pct = Math.max(0, Math.min(100, Number(limit.percent || 0)));
            const label = root.localizedLimitLabel(limit);
            const metric = limit.idle
                ? i18n("Not started")
                : (showRemaining
                    ? i18n("%1% left", UIHelpers.displayQuotaPercent(pct, true))
                    : UIHelpers.displayPercent(pct) + "%");
            let line = (label.length > 0 ? label + " " : "") + metric;
            const reset = root.formatResetText(limit).trim();
            if (reset.length > 0)
                line += " · " + reset;
            lines.push(line);
        }
        if (attention.hasIncident)
            lines.push(attention.incidentTitle);
        if (health.state === "refresh-failed") {
            lines.push(refreshFailedFooter);
        } else if (health.state === "stale") {
            lines.push(health.ageSeconds >= 0
                ? i18n("Cached reading · updated %1", root.agoText(health.ageSeconds))
                : i18n("Cached reading"));
        }
        if (isRefreshing)
            lines.push(i18n("Refreshing…"));
        return lines.join("\n");
    }

    function isSecretServiceKeyring() {
        const d = root.telemetry && root.telemetry.diagnostics;
        const k = d && d.browser && (d.browser.keyring || d.browser.kwallet) ? (d.browser.keyring || d.browser.kwallet) : null;
        const b = k ? String(k.backend || "") : "";
        return b === "secret-service" || b === "secret-service-cli";
    }

    function anyWalletBlocked() {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        for (const key in providers) {
            const s = String((providers[key] || {}).status || "");
            if (s === "wallet-locked" || s === "wallet-state-unknown")
                return true;
        }
        return false;
    }

    function refresh() {
        if (root.loading)
            return ;

        root.loading = true;
        root.pendingRefreshAfterLoad = false;
        root.refreshingProvider = "";
        root.lastError = "";
        root.configSeqAtRefreshStart = root.configWriteSeq;
        console.info("io.github.dlansama.tallybar backend refresh starting");
        refreshWatchdog.restart();
        executable.exec(root.backendCommand());
    }

    function refreshProvider(provider) {
        if (root.loading)
            return ;

        const key = String(provider || "");
        if (key === "all") {
            root.refresh();
            return ;
        }
        if (root.providerOrder.indexOf(key) < 0)
            return ;

        root.loading = true;
        root.refreshingProvider = key;
        root.lastError = "";
        root.configSeqAtRefreshStart = root.configWriteSeq;
        console.info("io.github.dlansama.tallybar provider refresh starting: " + key);
        refreshWatchdog.restart();
        executable.exec(root.backendCommand(true, key));
    }

    function scheduleCookieSourceRefresh(changedProviders) {
        if (!changedProviders || changedProviders.length === 0)
            return;
        const target = changedProviders.length === 1 ? String(changedProviders[0]) : "all";
        if (root.loading) {
            if (root.pendingRefreshProvider === "" || root.pendingRefreshProvider === target)
                root.pendingRefreshProvider = target;
            else
                root.pendingRefreshProvider = "all";
            return;
        }
        if (target === "all")
            root.refresh();
        else
            root.refreshProvider(target);
    }

    function drainPendingRefresh() {
        if (root.loading)
            return;
        if (root.pendingRefreshAfterLoad) {
            root.pendingRefreshAfterLoad = false;
            root.pendingRefreshProvider = "";
            root.refresh();
            return;
        }
        if (root.pendingRefreshProvider === "")
            return;
        const nextProvider = root.pendingRefreshProvider;
        root.pendingRefreshProvider = "";
        if (nextProvider === "all")
            root.refresh();
        else
            root.refreshProvider(nextProvider);
    }

    // A foreground refresh (no --background) so a locked KWallet pops its native
    // unlock dialog; the normal onNewData path paints full data once the user unlocks.
    // Guarded by the same `loading` flag. The refreshWatchdog may fire while the dialog
    // is still up — that just re-enables the button (a fresh click retries), which is fine.
    function refreshForeground() {
        if (root.loading)
            return ;

        root.loading = true;
        root.refreshingProvider = "";
        root.lastError = "";
        root.configSeqAtRefreshStart = root.configWriteSeq;
        console.info("io.github.dlansama.tallybar foreground (unlock) refresh starting");
        refreshWatchdog.restart();
        executable.exec(root.backendCommand(false));
    }

    // Watchdog: if the backend process never delivers a result (hung pipe, the
    // process getting SIGKILLed, a stuck DataSource), onNewData never fires and
    // loading stays true forever — refresh() then early-returns on every Timer
    // tick and the widget is permanently stuck "Refreshing". This forces loading
    // back to false after refreshWatchdogMs (above the backend's worst case — see
    // backendTimeoutSeconds) so the next tick can retry. The normal path disarms
    // this in executable.onNewData.
    Timer {
        id: refreshWatchdog
        interval: root.refreshWatchdogMs
        repeat: false
        onTriggered: () => {
            if (root.loading) {
                console.warn("io.github.dlansama.tallybar backend refresh watchdog fired; forcing loading=false");
                root.loading = false;
                root.refreshingProvider = "";
                if (root.lastError === "")
                    root.lastError = i18n("Backend did not respond in time");
                // The watchdog fires precisely because onNewData never arrived, so its
                // disconnectSource() never ran. Drop the hung source(s) here, otherwise
                // Plasma's source-name dedup reuses the dead source on every later refresh
                // (the command string is constant) and the widget is stuck forever.
                // Iterate a COPY — disconnectSource() mutates connectedSources in place.
                const sources = executable.connectedSources.slice();
                for (let i = 0; i < sources.length; ++i)
                    executable.disconnectSource(sources[i]);
                root.drainPendingRefresh();
            }
        }
    }

    Timer {
        id: configWatchdog
        interval: 25000
        repeat: false
        onTriggered: () => {
            if (root.configSaving) {
                console.warn("io.github.dlansama.tallybar config watchdog fired; forcing configSaving=false");
                if (root._pendingManualCookieXhr) {
                    try {
                        root._pendingManualCookieXhr.abort();
                    } catch (e) {
                    }
                    root._pendingManualCookieXhr = null;
                }
                root._pendingManualCookieHeader = "";
                root._pendingManualCookieProvider = "";
                const wasRetrying = root.configRetrying;
                root.configSaving = false;
                root.configRetrying = false;
                root.refreshAfterConfigSave = false;
                root.pendingConfigHadCookieSources = false;
                root.pendingManualRefreshProvider = "";
                const isManualWrite = !!(root.lastConfigWrite
                    && (root.lastConfigWrite.kind === "manual-save"
                        || root.lastConfigWrite.kind === "manual-import"
                        || root.lastConfigWrite.kind === "manual-clear"));
                if (isManualWrite) {
                    root.manualCookieErrorProvider = String(root.lastConfigWrite.provider || "");
                    if (root.manualCookieError === "")
                        root.manualCookieError = i18n("Backend did not respond in time");
                } else if (root.configError === "" || wasRetrying) {
                    root.configError = i18n("Backend did not respond in time");
                }
                // Same as refreshWatchdog: onNewData never fired, so drop the hung
                // source(s) to keep Plasma's source dedup from reusing a dead source.
                const sources = configExecutable.connectedSources.slice();
                for (let i = 0; i < sources.length; ++i)
                    configExecutable.disconnectSource(sources[i]);
            }
        }
    }

    Timer {
        id: historyDebounceTimer
        interval: root.historyDebounceMs
        repeat: false
        onTriggered: () => {
            const provider = root.costHistoryPendingProvider;
            const mode = root.costHistoryPendingMode;
            const dateIso = root.costHistoryPendingDate;
            root.costHistoryPendingProvider = "";
            root.costHistoryPendingMode = "";
            root.costHistoryPendingDate = "";
            if (provider.length === 0 || mode.length === 0 || dateIso.length === 0)
                return;
            if (root.costHistoryActiveSource.length > 0) {
                historyExecutable.disconnectSource(root.costHistoryActiveSource);
                root.costHistoryActiveSource = "";
            }
            const seq = ++root.costHistorySeq;
            const cmd = root.costHistoryCommand(provider, mode, dateIso, seq);
            root.costHistoryActiveSource = cmd;
            historyWatchdog.restart();
            historyExecutable.exec(cmd);
        }
    }

    Timer {
        id: historyWatchdog
        interval: root.historyWatchdogMs
        repeat: false
        onTriggered: () => {
            if (root.costHistoryLoading) {
                ++root.costHistorySeq;
                root.costHistoryActiveSource = "";
                const sources = historyExecutable.connectedSources.slice();
                for (let i = 0; i < sources.length; ++i)
                    historyExecutable.disconnectSource(sources[i]);
                if (!historyDebounceTimer.running) {
                    root.costHistoryLoading = false;
                    root.costHistoryError = i18n("History query timed out");
                }
            }
        }
    }

    Timer {
        id: chartWatchdog
        interval: root.chartWatchdogMs
        repeat: false
        onTriggered: () => {
            if (root.chartHistoryLoading) {
                console.warn("io.github.dlansama.tallybar chart loader watchdog fired; forcing chartHistoryLoading=false");
                ++root.chartHistorySeq;
                root.chartHistoryActiveSource = "";
                const sources = chartLoader.connectedSources.slice();
                for (let i = 0; i < sources.length; ++i)
                    chartLoader.disconnectSource(sources[i]);
                root.chartHistoryInFlightTimestamp = "";
                root.chartHistoryPendingReload = false;
                root.chartHistoryLoading = false;
                root.chartHistoryError = i18n("Chart loader timed out");
            }
        }
    }

    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground
    Plasmoid.icon: "utilities-system-monitor"
    // Providers the user has muted are dropped from the panel's attention/badge
    // logic (they stay visible in the popup). Reads config.mutedProviders written via the
    // config-write DataSource.
    function mutedProvidersList() {
        return UIHelpers.mutedProviders(root.telemetry);
    }

    function providerMuted(provider) {
        return root.mutedProvidersList().indexOf(provider) >= 0;
    }

    // Same scope as the footer total and the backend budget alert: hidden providers'
    // spend doesn't count toward the budget, while muted visible providers still do.
    function allAiMonthToDateSpend() {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        const cfg = (root.telemetry && root.telemetry.config) || ({});
        return UIHelpers.allAiTotals(providers, cfg.providers, 0).mtd;
    }

    function monthlyBudgetOverrun() {
        const cfg = root.telemetry && root.telemetry.config;
        const budget = cfg ? Number(cfg.monthlyBudget || 0) : 0;
        return UIHelpers.budgetOverrun(root.allAiMonthToDateSpend(), budget);
    }

    // NeedsAttention for a cross-provider monthly budget overrun (100%+), an actionable
    // status (sign in / unlock), or a capacity window at >= 90% across all enabled,
    // unmuted providers — independent of the open popup tab or panel selection.
    // Rule lives in ui_helpers.anyNeedsAttention (node-tested).
    Plasmoid.status: UIHelpers.anyNeedsAttention(
            root.telemetry && root.telemetry.providers,
            root.activeProviders,
            root.mutedProvidersList(),
            root.monthlyBudgetOverrun(),
            root.neverWorkedList())
        ? PlasmaCore.Types.NeedsAttentionStatus : PlasmaCore.Types.ActiveStatus
    Plasmoid.title: "TallyBar"
    toolTipMainText: "TallyBar"
    toolTipSubText: root.tooltipText()
    preferredRepresentation: compactRepresentation
    onExpandedChanged: {
        if (root.expanded) {
            root.popupTick = root.popupTick + 1;
            // Debounce: only refresh on open when the last successful refresh is stale enough.
            // The periodic Timer keeps data fresh in the background, so a just-opened popup
            // already shows recent numbers — re-fetching on every open only adds API load.
            if (root.lastRefreshMs === 0 || (Date.now() - root.lastRefreshMs) > root.popupRefreshDebounceMs)
                root.refresh();
        } else if (fullRepresentationItem) {  // lazily instantiated — may be null before first expand
            fullRepresentationItem.costDrawerOpen = false;
        }
    }
    Component.onCompleted: {
        // Paint last-known values instantly; the Timer's triggeredOnStart fires
        // the live refresh in parallel.
        cacheLoader.exec(root.lastSnapshotCommand());
    }

    Plasma5Support.DataSource {
        id: executable

        function exec(command) {
            executable.connectSource(command);
        }

        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            const stdout = data["stdout"] || "";
            const stderr = data["stderr"] || "";
            const exitCode = Number(data["exit code"] || 0);
            console.info("io.github.dlansama.tallybar backend completed exitCode=" + exitCode + " stdoutBytes=" + stdout.length + " stderrBytes=" + stderr.length);
            // The executable engine drops stderr; on a clean exit it carries the backend's warnings.
            if (exitCode === 0 && stderr.trim().length > 0)
                console.warn("io.github.dlansama.tallybar backend: " + stderr.trim());
            const wasSingleProvider = root.refreshingProvider !== "";
            refreshWatchdog.stop();
            root.loading = false;
            root.refreshingProvider = "";
            executable.disconnectSource(sourceName);
            
            const result = root.parseBackendResponse("backend", exitCode, stdout, stderr);
            root.lastError = result.error;
            if (root.lastError === "" && exitCode === 0 && result.parsed) {
                try {
                    const parsed = result.parsed;
                    // A write in flight or landed mid-refresh: this refresh's parsed.config
                    // predates it, so keep the newer in-memory one.
                    const configWriteLandedMidRefresh = root.configWriteSeq !== root.configSeqAtRefreshStart;
                    if ((root.configSaving || configWriteLandedMidRefresh) && root.telemetry && root.telemetry.config) {
                        parsed.config = root.telemetry.config;
                    }
                    if ((root.configSaving || configWriteLandedMidRefresh)
                            && root.telemetry && root.telemetry.diagnostics && root.telemetry.diagnostics.claudeStatusLine) {
                        if (!parsed.diagnostics || typeof parsed.diagnostics !== "object")
                            parsed.diagnostics = {};
                        parsed.diagnostics.claudeStatusLine = root.telemetry.diagnostics.claudeStatusLine;
                    }
                    root.telemetry = parsed;
                    // A backend fatal (or post-snapshot-processing error) reprints a stale
                    // cached/degraded snapshot rather than fresh live data — ok stays true and
                    // no top-level message is set (see degradedSnapshotReason's comment), so
                    // don't paint it as a live success: keep/drop liveLoaded back to false so
                    // the existing "Cached · " indicator reflects the staleness, and surface
                    // the reason as the visible error text.
                    const degradedReason = root.degradedSnapshotReason(parsed);
                    if (degradedReason !== "") {
                        root.liveLoaded = false;
                        root.lastError = degradedReason;
                    } else {
                        root.liveLoaded = true;
                        // Record the moment of a full live success for the popup-open debounce.
                        if (!wasSingleProvider)
                            root.lastRefreshMs = Date.now();
                    }
                    root.syncActiveProviders();
                    const refreshSkipped = Boolean(parsed.diagnostics && parsed.diagnostics.refresh_skipped);
                    if (UIHelpers.shouldReloadChartHistoryAfterRefresh(
                            Boolean(fullRepresentationItem && fullRepresentationItem.costDrawerOpen),
                            wasSingleProvider,
                            degradedReason,
                            refreshSkipped)) {
                        root.loadChartHistory();
                    }
                    // Threshold notifications: the backend already de-duped these (only
                    // newly-crossed limits arrive here) and attaches them ONLY to the live
                    // --once stdout, never the cached snapshot — so this can't re-fire on
                    // cold start. Fire each via the desktop notification service.
                    if (parsed.notifications && parsed.notifications.length)
                        root.fireNotifications(parsed.notifications);
                } catch (e) {
                    console.error("io.github.dlansama.tallybar: failed to parse/process backend JSON in executable: " + e + "\n" + e.stack);
                    root.lastError = i18n("JSON processing failed: %1", e.message);
                }
            }
            root.drainPendingRefresh();
        }
    }

    // Read-only loader: seeds last-known telemetry from disk on cold start so the
    // widget paints real values immediately instead of empty "loading" bars. A
    // live refresh runs in parallel; the liveLoaded guard ensures this slower
    // cache read can never overwrite fresher data if the live fetch wins the race.
    Plasma5Support.DataSource {
        id: cacheLoader

        function exec(command) {
            cacheLoader.connectSource(command);
        }

        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            const stdout = data["stdout"] || "";
            const exitCode = Number(data["exit code"] || 0);
            cacheLoader.disconnectSource(sourceName);
            if (root.liveLoaded || exitCode !== 0)
                return ;

            try {
                const cached = JSON.parse(stdout);
                if (cached && cached.providers) {
                    root.telemetry = cached;
                    root.syncActiveProviders();
                }
            } catch (e) {
                console.error("io.github.dlansama.tallybar: failed to parse/process cached JSON in cacheLoader: " + e + "\n" + e.stack);
            }
        }
    }

    // On-demand chart loader: reads per-provider chart arrays from the cached
    // snapshot on disk only when CostPopout opens or a live refresh finishes
    // while CostPopout is visible, avoiding shipping chart arrays on every tick.
    Plasma5Support.DataSource {
        id: chartLoader

        function exec(command) {
            chartLoader.connectSource(command);
        }

        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            const stdout = String(data["stdout"] || "");
            const stderr = String(data["stderr"] || "");
            const exitCode = Number(data["exit code"] || 0);
            chartLoader.disconnectSource(sourceName);
            // Ignore stale responses when a newer chart load or watchdog superseded this run.
            if (sourceName !== root.chartHistoryActiveSource)
                return;
            chartWatchdog.stop();
            root.chartHistoryActiveSource = "";
            root.chartHistoryInFlightTimestamp = "";
            if (exitCode !== 0) {
                root.chartHistoryError = root.extractExitError(
                    stdout,
                    stderr,
                    i18n("Chart loader failed (exit %1)", exitCode)
                );
                root.chartHistoryLoading = false;
                const retryAfterError = root.chartHistoryPendingReload;
                root.chartHistoryPendingReload = false;
                if (retryAfterError && fullRepresentationItem && fullRepresentationItem.costDrawerOpen)
                    root.loadChartHistory();
                return;
            }

            try {
                const parsed = JSON.parse(stdout);
                if (parsed && parsed.ok && parsed.charts && typeof parsed.charts === "object") {
                    const returnedTs = String(parsed.timestamp || "").trim();
                    const sameTimestamp = root.chartHistoryLoaded
                        && returnedTs.length > 0
                        && returnedTs === root.chartHistoryTimestamp;
                    if (!sameTimestamp) {
                        root.chartHistory = parsed.charts;
                        root.chartHistoryTimestamp = returnedTs;
                        root.chartHistoryLoaded = true;
                    }
                    root.chartHistoryError = "";
                } else {
                    const backendErr = parsed && parsed.error !== undefined && parsed.error !== null
                        ? String(parsed.error).trim()
                        : "";
                    root.chartHistoryError = backendErr.length > 0
                        ? backendErr
                        : i18n("Chart loader returned an invalid response");
                }
            } catch (e) {
                console.error("io.github.dlansama.tallybar: failed to parse/process chart history JSON in chartLoader: " + e + "\n" + e.stack);
                root.chartHistoryError = i18n("Invalid chart JSON: %1", e.message);
            }
            root.chartHistoryLoading = false;
            const shouldFollowUp = root.chartHistoryPendingReload;
            root.chartHistoryPendingReload = false;
            if (shouldFollowUp && fullRepresentationItem && fullRepresentationItem.costDrawerOpen)
                root.loadChartHistory();
        }
    }

    // Fires desktop notifications via notify-send (libnotify) — routes through the same
    // org.freedesktop.Notifications D-Bus service KDE owns, so alerts appear in the
    // Plasma notification popup/history and respect the user's notification settings.
    Plasma5Support.DataSource {
        id: notifier

        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            const exitCode = Number(data["exit code"] || 0);
            const stderr = String(data["stderr"] || "").trim();
            notifier.disconnectSource(sourceName);
            if (exitCode === 0) {
                root.notifyError = "";
                return;
            }
            if (exitCode === 127) {
                root.notifyError = i18n("notify-send not found — install libnotify for desktop alerts");
            } else if (stderr.length > 0) {
                root.notifyError = i18n("Notification failed: %1", stderr.slice(0, 120));
            } else {
                root.notifyError = i18n("Notification failed (exit code %1)", exitCode);
            }
            console.warn("io.github.dlansama.tallybar notify-send failed exitCode=" + exitCode + " stderr=" + stderr);
        }
    }

    // Monotonic counter making each notify-send source NAME unique. The executable engine
    // keys running sources by their command string, so two identical commands (two alerts
    // with the same title+body, or a double-clicked Test button before onNewData
    // disconnects) would collapse to one connectSource() no-op and silently drop the
    // duplicate. A harmless env-var prefix the shell consumes (notify-send ignores it)
    // makes every invocation a distinct source.
    property int notifySeq: 0

    function formatNotificationUsd(value, decimals) {
        return UIHelpers.formatLocaleUsd(value, decimals, Qt.locale());
    }

    // Format a backend notification from its structured semantic fields through i18n()
    // and Qt.locale(), falling back to n.title/n.body for legacy payloads and test alerts.
    function formatNotification(n) {
        if (!n)
            return null;
        const kind = String(n.kind || "");
        const plabel = String(n.providerLabel || "");
        const label = root.localizedLimitLabel(n.labelKey, n.label);
        const pct = UIHelpers.displayPercent(n.percent);
        const threshold = Math.round(Number(n.threshold || 0));

        if (kind === "status") {
            const status = String(n.status || "");
            const providerLabels = [];
            if (n.providerLabels && n.providerLabels.length > 1) {
                for (let i = 0; i < n.providerLabels.length; ++i) {
                    const name = String(n.providerLabels[i] || "").trim();
                    if (name.length > 0)
                        providerLabels.push(name);
                }
            }
            if (providerLabels.length > 1) {
                const joined = providerLabels.join(", ");
                if (status === "wallet-locked")
                    return root.isSecretServiceKeyring()
                        ? {
                            "title": i18n("Keyring locked"),
                            "body": i18n("Unlock your desktop keyring so TallyBar can read session usage for %1.", joined)
                        }
                        : {
                            "title": i18n("KWallet locked"),
                            "body": i18n("Unlock KWallet so TallyBar can read session usage for %1.", joined)
                        };
                if (status === "wallet-state-unknown")
                    return root.isSecretServiceKeyring()
                        ? {
                            "title": i18n("Keyring unavailable"),
                            "body": i18n("TallyBar couldn't check your desktop keyring, so session usage is unavailable for %1.", joined)
                        }
                        : {
                            "title": i18n("KWallet unavailable"),
                            "body": i18n("TallyBar couldn't check KWallet, so session usage is unavailable for %1.", joined)
                        };
                if (status === "timeout")
                    return {
                        "title": i18n("Providers not responding"),
                        "body": i18n("Usage requests timed out for %1.", joined)
                    };
                return {
                    "title": i18n("Multiple providers unavailable"),
                    "body": i18n("Couldn't load usage for %1.", joined)
                };
            }
            const keyMsg = root.localizedStatusKey(String(n.provider || ""), n.messageKey, plabel);
            if (status === "wallet-locked")
                return root.isSecretServiceKeyring()
                    ? {
                        "title": i18n("%1: keyring locked", plabel),
                        "body": i18n("Unlock your desktop keyring so TallyBar can read %1's session usage.", plabel)
                    }
                    : {
                        "title": i18n("%1: KWallet locked", plabel),
                        "body": i18n("Unlock KWallet so TallyBar can read %1's session usage.", plabel)
                    };
            if (status === "wallet-state-unknown")
                return root.isSecretServiceKeyring()
                    ? {
                        "title": i18n("%1: keyring unavailable", plabel),
                        "body": i18n("TallyBar couldn't check your desktop keyring, so %1's session usage is unavailable.", plabel)
                    }
                    : {
                        "title": i18n("%1: KWallet unavailable", plabel),
                        "body": i18n("TallyBar couldn't check KWallet, so %1's session usage is unavailable.", plabel)
                    };
            if (status === "missing-cookies")
                return {
                    "title": i18n("%1: sign-in needed", plabel),
                    "body": i18n("TallyBar can't read %1's browser session — sign in, then refresh.", plabel)
                };
            if (status === "unauthorized")
                return {
                    "title": i18n("%1: sign-in needed", plabel),
                    "body": keyMsg.length > 0 ? keyMsg : i18n("%1 rejected the saved session — sign in again to restore usage.", plabel)
                };
            if (status === "timeout")
                return {
                    "title": i18n("%1: not responding", plabel),
                    "body": i18n("The %1 usage request timed out.", plabel)
                };
            return {
                "title": i18n("%1: usage error", plabel),
                "body": keyMsg.length > 0 ? keyMsg : i18n("Couldn't load %1 usage.", plabel)
            };
        }
        if (kind === "weekly-threshold") {
            return {
                "title": i18n("%1: weekly usage past %2%", plabel, threshold),
                "body": i18n("%1 weekly window is at %2% used.", label, pct)
            };
        }
        if (kind === "usage-threshold") {
            if (threshold >= 100) {
                return {
                    "title": i18n("%1: %2 limit reached", plabel, label),
                    "body": i18n("%1 is at %2% — limit reached.", label, pct)
                };
            }
            return {
                "title": i18n("%1: %2 %3% used", plabel, label, threshold),
                "body": i18n("%1 usage has passed %2% (%3%).", label, threshold, pct)
            };
        }
        if (kind === "quota-reset") {
            return {
                "title": i18n("%1: %2 quota reset", plabel, label),
                "body": i18n("%1 usage reset (%2% used) — ready to resume.", label, pct)
            };
        }
        if (kind === "budget-threshold") {
            const mtdText = root.formatNotificationUsd(n.mtd, 2);
            const budgetText = root.formatNotificationUsd(n.budget, 0);
            return {
                "title": threshold >= 100
                    ? i18n("All AI: monthly budget reached")
                    : i18n("All AI: %1% of monthly budget", threshold),
                "body": i18n("%1 of %2 this month (%3%).", mtdText, budgetText, pct)
            };
        }
        if (kind === "budget-projected") {
            const projectedText = root.formatNotificationUsd(n.projected, 2);
            const budgetText = root.formatNotificationUsd(n.budget, 0);
            const elapsedPct = Math.round(Number(n.elapsedPct || 0));
            return {
                "title": i18n("All AI: on pace to exceed monthly budget"),
                "body": i18n("Projected %1 vs %2 budget (%3% of month elapsed).", projectedText, budgetText, elapsedPct)
            };
        }
        return {
            "title": String(n.title || ""),
            "body": String(n.body || "")
        };
    }

    // Fire desktop notifications. root.shellQuote escapes the title/body for the SHELL; the
    // body is additionally markup-escaped (UIHelpers.escapeNotificationMarkup) because the
    // notification server renders body markup and bodies can carry provider/API messages.
    function fireNotifications(list) {
        for (let i = 0; i < list.length; ++i) {
            const n = list[i];
            const formatted = root.formatNotification(n);
            if (!formatted || !formatted.title)
                continue;
            const urgency = n.urgency === "critical" ? "critical" : "normal";
            const cmd = "TALLYBAR_NSEQ=" + (++root.notifySeq) + " "
                + "notify-send --app-name=TallyBar --urgency=" + urgency
                + " --icon=utilities-system-monitor -- "
                + root.shellQuote(formatted.title) + " " + root.shellQuote(UIHelpers.escapeNotificationMarkup(formatted.body || ""));
            notifier.connectSource(cmd);
        }
    }

    // On-demand local cost history query (--cost-history). Dedicated DataSource so
    // browsing past periods never blocks or collides with periodic telemetry refreshes.
    Plasma5Support.DataSource {
        id: historyExecutable

        function exec(command) {
            historyExecutable.connectSource(command);
        }

        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            const stdout = data["stdout"] || "";
            const stderr = data["stderr"] || "";
            const exitCode = Number(data["exit code"] || 0);
            historyExecutable.disconnectSource(sourceName);
            // Ignore stale responses when the user stepped again or switched providers.
            if (sourceName !== root.costHistoryActiveSource)
                return;
            historyWatchdog.stop();
            root.costHistoryActiveSource = "";
            // If a newer debounced navigation is queued, keep loading state intact.
            if (historyDebounceTimer.running) {
                if (exitCode === 0) {
                    try {
                        const completed = JSON.parse(stdout);
                        if (completed && completed.ok && !UIHelpers.isPeriodCurrent(completed.date, UIHelpers.localIsoDate(), completed.mode))
                            UIHelpers.costHistoryCacheSet(root.costHistoryCache, completed, UIHelpers.localIsoDate());
                    } catch (e) {
                    }
                }
                return;
            }
            if (exitCode !== 0) {
                root.costHistoryError = root.extractExitError(
                    stdout,
                    stderr,
                    i18n("History query failed (exit %1)", exitCode)
                );
                root.costHistoryLoading = false;
                return;
            }
            try {
                const parsed = JSON.parse(stdout);
                if (parsed && parsed.ok) {
                    const today = UIHelpers.localIsoDate();
                    if (!UIHelpers.isPeriodCurrent(parsed.date, today, parsed.mode))
                        UIHelpers.costHistoryCacheSet(root.costHistoryCache, parsed, today);
                    root.costHistoryData = parsed;
                    root.costHistoryError = "";
                } else {
                    root.costHistoryError = String((parsed && parsed.error) || i18n("History query failed"));
                }
            } catch (e) {
                root.costHistoryError = i18n("Invalid history JSON: %1", e.message);
            }
            root.costHistoryLoading = false;
        }
    }

    Plasma5Support.DataSource {
        id: configExecutable

        function exec(command) {
            configExecutable.connectSource(command);
        }

        engine: "executable"
        connectedSources: []
        onNewData: (sourceName, data) => {
            const stdout = data["stdout"] || "";
            const stderr = data["stderr"] || "";
            const exitCode = Number(data["exit code"] || 0);
            const hadCookieSources = root.pendingConfigHadCookieSources;
            const hadAccounts = root.pendingConfigHadAccounts;
            const prevConfig = root.telemetry && root.telemetry.config ? root.telemetry.config : null;
            configExecutable.disconnectSource(sourceName);

            const isManualWrite = !!(root.lastConfigWrite
                && (root.lastConfigWrite.kind === "manual-save"
                    || root.lastConfigWrite.kind === "manual-import"
                    || root.lastConfigWrite.kind === "manual-clear"));
            const isOpenRouterKeyWrite = !!(root.lastConfigWrite
                && (root.lastConfigWrite.kind === "openrouter-key-save"
                    || root.lastConfigWrite.kind === "openrouter-key-clear"));
            const manualProv = isManualWrite ? String(root.lastConfigWrite.provider || "") : "";
            const result = root.parseBackendResponse("config", exitCode, stdout, stderr);

            // Step 1 of private manual-cookie Save: receiver started and returned loopback port + token + 0600 file path.
            if (isManualWrite
                && root.lastConfigWrite.kind === "manual-save"
                && root._pendingManualCookieHeader.length > 0
                && result.error === ""
                && exitCode === 0
                && result.parsed
                && result.parsed.port
                && result.parsed.token
                && result.parsed.handoffPath) {
                root._completeManualCookieHandoff(
                    manualProv,
                    Number(result.parsed.port),
                    String(result.parsed.token),
                    String(result.parsed.handoffPath)
                );
                return;
            }

            if (isOpenRouterKeyWrite
                && root.lastConfigWrite.kind === "openrouter-key-save"
                && root._pendingOpenRouterKey.length > 0
                && result.error === ""
                && exitCode === 0
                && result.parsed
                && result.parsed.port
                && result.parsed.token
                && result.parsed.handoffPath) {
                root._completeOpenRouterKeyHandoff(
                    Number(result.parsed.port),
                    String(result.parsed.token),
                    String(result.parsed.handoffPath)
                );
                return;
            }

            configWatchdog.stop();
            const shouldRefresh = root.refreshAfterConfigSave;
            root.refreshAfterConfigSave = false;
            root.configSaving = false;
            root.configRetrying = false;
            root.pendingConfigHadCookieSources = false;
            root.pendingConfigHadAccounts = false;
            root._pendingManualCookieHeader = "";
            root._pendingManualCookieProvider = "";
            root._pendingManualCookieAccountId = "";
            root._pendingOpenRouterKey = "";

            const refreshProv = root.pendingManualRefreshProvider;
            root.pendingManualRefreshProvider = "";
            if (isManualWrite) {
                if (result.error.length > 0 || exitCode !== 0 || !result.parsed) {
                    root.manualCookieErrorProvider = manualProv;
                    root.manualCookieError = result.error.length > 0
                        ? result.error
                        : i18n("Could not update manual cookie.");
                    return;
                }
                root.manualCookieError = "";
                root.manualCookieErrorProvider = "";
            } else if (isOpenRouterKeyWrite) {
                if (result.error.length > 0 || exitCode !== 0 || !result.parsed) {
                    root.openrouterKeyError = result.error.length > 0
                        ? result.error
                        : i18n("Could not update OpenRouter API key.");
                    return;
                }
                root.openrouterKeyError = "";
            } else {
                root.configError = result.error;
            }
            if ((isManualWrite || isOpenRouterKeyWrite || root.configError === "") && exitCode === 0 && result.parsed) {
                try {
                    const parsed = result.parsed;
                    if (parsed && parsed.config) {
                        const prevSources = JSON.stringify((root.telemetry && root.telemetry.config && root.telemetry.config.providerSources) || ({}));
                        const nextSources = JSON.stringify(parsed.config.providerSources || ({}));
                        root.telemetry = root.telemetryWithConfig(parsed.config);
                        root.configWriteSeq++;
                        if (isManualWrite)
                            root.manualCookieSuccessSeq++;
                        if (isOpenRouterKeyWrite)
                            root.openrouterKeySuccessSeq++;
                        root.lastConfigWrite = null;
                        if (parsed.config.notificationsEnabled === false)
                            root.notifyError = "";
                        // Re-sync after a config write too (the fetch paths already do):
                        // if the user just hid the SELECTED provider, this re-points
                        // selectedProvider to a visible tab so the body/tab/popout/icon
                        // follow immediately instead of orphaning until the next refresh.
                        root.syncActiveProviders();
                        if (prevSources !== nextSources || shouldRefresh) {
                            if (root.loading) {
                                root.pendingRefreshAfterLoad = true;
                            } else {
                                Qt.callLater(function() {
                                    if (root.loading)
                                        root.pendingRefreshAfterLoad = true;
                                    else
                                        root.refresh();
                                });
                            }
                        } else if (refreshProv.length > 0) {
                            root.scheduleCookieSourceRefresh([refreshProv]);
                        } else if (hadAccounts) {
                            const changed = UIHelpers.changedAccountProviders(prevConfig, parsed.config);
                            root.scheduleCookieSourceRefresh(changed);
                        } else if (hadCookieSources) {
                            const changed = UIHelpers.changedCookieSourceProviders(prevConfig, parsed.config);
                            root.scheduleCookieSourceRefresh(changed);
                        }
                    } else if (parsed && parsed.claudeStatusLine) {
                        root.telemetry = root.telemetryWithClaudeStatusLine(parsed.claudeStatusLine);
                        root.configWriteSeq++;
                        root.lastConfigWrite = null;
                    }
                } catch (e) {
                    console.error("io.github.dlansama.tallybar: failed to parse/process config JSON in configExecutable: " + e + "\n" + e.stack);
                    if (isManualWrite) {
                        root.manualCookieErrorProvider = manualProv;
                        root.manualCookieError = i18n("JSON processing failed: %1", e.message);
                    } else {
                        root.configError = i18n("JSON processing failed: %1", e.message);
                    }
                }
            }
        }
    }

    Timer {
        interval: {
            const cfg = root.telemetry && root.telemetry.config;
            const minutes = cfg ? Number(cfg.refreshIntervalMinutes) : 0;
            return (isFinite(minutes) && minutes > 0) ? Math.round(minutes * 60000) : 300000;
        }
        repeat: true
        running: true
        triggeredOnStart: true
        onTriggered: () => {
            root.refresh();
        }
    }

    compactRepresentation: CompactRepresentation {
        vertical: Plasmoid.formFactor === PlasmaCore.Types.Vertical
        expanded: root.expanded
        selectedProvider: root.panelProvider
        activeProviders: root.activeProviders
        telemetry: root.telemetry
        liveLoaded: root.liveLoaded
        lastError: root.lastError
        loading: root.loading
        nowTick: root.panelTick
        onHoveredChanged: {
            root.compactHovered = hovered;
        }
        onToggleRequested: () => {
            root.expanded = !root.expanded;
        }
        // Wheel / middle-click cycle the panel display mode and persist it via the
        // config-write DataSource (same path SettingsPopout uses). writeConfig no-ops while a
        // config write is already in flight, so a rapid scroll settles on the last landed mode.
        onCycleModeRequested: (direction) => {
            if (Plasmoid.formFactor === PlasmaCore.Types.Vertical)
                return;
            const modes = ["percent", "reset", "cost", "pace"];
            const cfg = root.telemetry && root.telemetry.config;
            const cur = cfg && cfg.panelDisplayMode ? String(cfg.panelDisplayMode) : "percent";
            let i = modes.indexOf(cur);
            if (i < 0)
                i = 0;
            const n = modes.length;
            const next = modes[((i + direction) % n + n) % n];
            root.writeConfig({ "panelDisplayMode": next });
        }
    }

    fullRepresentation: FullRepresentation {
        id: fullRepresentationItem

        selectedProvider: root.popupProvider
        verticalPanel: Plasmoid.formFactor === PlasmaCore.Types.Vertical
        hostExpanded: root.expanded
        screenGeometry: Plasmoid.containment ? Plasmoid.containment.screenGeometry : null
        tabs: root.activeProviders
        telemetry: root.telemetry
        nowTick: root.popupTick
        chartHistory: root.chartHistory
        chartHistoryLoading: root.chartHistoryLoading
        chartHistoryError: root.chartHistoryError
        onChartHistoryRetryRequested: () => {
            root.loadChartHistory(true);
        }
        loading: root.loading
        onCostDrawerOpenChanged: {
            if (fullRepresentationItem.costDrawerOpen)
                root.loadChartHistory();
        }
        refreshingProvider: root.refreshingProvider
        liveLoaded: root.liveLoaded
        lastError: root.lastError
        settingsRequested: root.settingsRequested
        onSettingsRequestHandled: () => {
            root.settingsRequested = false;
        }
        configSaving: root.configSaving
        configRetrying: root.configRetrying
        configError: root.configError
        manualCookieError: root.manualCookieError
        manualCookieErrorProvider: root.manualCookieErrorProvider
        manualCookieSuccessSeq: root.manualCookieSuccessSeq
        openrouterKeyError: root.openrouterKeyError
        openrouterKeySuccessSeq: root.openrouterKeySuccessSeq
        notifyError: root.notifyError
        costHistoryLoading: root.costHistoryLoading
        costHistoryError: root.costHistoryError
        costHistoryData: root.costHistoryData
        onCostHistoryRequested: (provider, mode, dateIso) => {
            root.requestCostHistory(provider, mode, dateIso);
        }
        onCostHistoryCleared: () => {
            root.clearCostHistory();
        }
        onProviderRequested: (provider) => {
            root.popupProvider = provider;
        }
        onRefreshRequested: () => {
            root.refresh();
        }
        onProviderRefreshRequested: (provider) => {
            root.refreshProvider(provider);
        }
        onUnlockWalletRequested: () => {
            root.refreshForeground();
        }
        onCloseRequested: () => {
            root.expanded = false;
        }
        onRefreshIntervalRequested: (minutes) => {
            root.writeRefreshInterval(minutes);
        }
        onConfigChangeRequested: (changes) => {
            root.writeConfig(changes);
        }
        onAccountSwitchRequested: (provider, accountId) => {
            root.switchProviderAccount(provider, accountId);
        }
        onManualCookieSaveRequested: (provider, rawHeader, accountId) => {
            root.saveManualCookie(provider, rawHeader, accountId);
        }
        onManualCookieImportRequested: (provider, accountId) => {
            root.importManualCookieFromClipboard(provider, accountId);
        }
        onManualCookieClearRequested: (provider, accountId) => {
            root.clearManualCookie(provider, accountId);
        }
        onClearManualCookieErrorRequested: () => {
            root.clearManualCookieError();
        }
        onOpenRouterKeySaveRequested: (rawKey) => {
            root.saveOpenRouterKey(rawKey);
        }
        onOpenRouterKeyClearRequested: () => {
            root.clearOpenRouterKey();
        }
        onClearOpenRouterKeyErrorRequested: () => {
            root.clearOpenRouterKeyError();
        }
        onClaudeStatusLineActionRequested: (action) => {
            root.runClaudeStatusLineAction(action);
        }
        onRetryConfigWriteRequested: () => {
            root.retryLastConfigWrite();
        }
        onClearConfigErrorRequested: () => {
            root.clearConfigError();
        }
        onClearNotifyErrorRequested: () => {
            root.clearNotifyError();
        }
        onTestNotificationRequested: () => {
            root.notifyError = "";
            root.fireNotifications([{
                "title": i18n("TallyBar · test notification"),
                "body": i18n("Usage alerts are working."),
                "urgency": "normal"
            }]);
        }
    }

}
