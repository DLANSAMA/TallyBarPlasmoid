// Settings flyout — a separate floating glass window beside the widget (same
// macOS-submenu pattern as the cost popout). `root` is the FullRepresentation root (all the helper
// functions/colours/signals live there) and `anchorItem` is the invisible 1x1
// left-edge anchor KWin places this window against. Auto-closes on focus-out.
import QtQuick
import QtQuick.Layouts
import org.kde.plasma.core as PlasmaCore
import "components"
import "lib/format.js" as Fmt
import "lib/ui_helpers.js" as UIHelpers
import "lib/popout_helpers.js" as PopoutHelpers

PlasmaCore.PopupPlasmaWindow {
    id: settingsPopout

    // The FullRepresentation root (helpers, colours, config state, signals) and the
    // invisible left-edge anchor this window is placed against.
    property var root
    property Item anchorItem
    property bool verticalPanel: false

    // Free-entry monthly budget. The presets row stays; a "Custom…" chip morphs into a
    // full-width inline editor. budgetIsCustom is true when the saved value isn't a preset.
    readonly property var budgetPresets: [0, 50, 100, 250, 500]
    readonly property bool budgetIsCustom: root.monthlyBudgetValue() > 0
                                           && budgetPresets.indexOf(root.monthlyBudgetValue()) < 0
    property bool budgetEditing: false
    property string budgetError: ""
    property string activeTab: "display"
    property bool statusLineConfirming: false
    property string statusLineAction: "install"
    property bool statusLineCopied: false
    property string copiedIntegrationKey: ""

    Timer {
        id: copiedIntegrationTimer
        interval: 1400
        repeat: false
        onTriggered: settingsPopout.copiedIntegrationKey = ""
    }

    // QML has no direct clipboard API; route snippet copy through a hidden TextEdit.
    TextEdit {
        id: snippetClipboardHelper
        visible: false
        width: 0
        height: 0
    }

    function copyIntegrationSnippet(hookKey, text) {
        const s = String(text || "");
        if (s.length === 0)
            return;
        snippetClipboardHelper.text = s;
        snippetClipboardHelper.selectAll();
        snippetClipboardHelper.copy();
        snippetClipboardHelper.deselect();
        settingsPopout.copiedIntegrationKey = hookKey;
        copiedIntegrationTimer.restart();
    }

    function integrationStatusLabel(status) {
        if (status === "active")
            return i18n("Active");
        if (status === "stale")
            return i18n("Stale");
        if (status === "configured-waiting")
            return i18n("Waiting");
        return i18n("Not configured");
    }

    function integrationStatusColor(status) {
        if (status === "active")
            return "#30b795";
        if (status === "stale")
            return "#f0a73a";
        if (status === "configured-waiting")
            return Fmt.accentTextColor("#2f74f5");
        return root.mutedTextColor(0.65);
    }

    function integrationSettingsPath(hookKey) {
        const info = root.integrationInfo(hookKey);
        if (info && typeof info.settingsPath === "string" && info.settingsPath.length > 0)
            return info.settingsPath;
        if (hookKey === "mcpServer")
            return "~/.claude.json / ~/.cursor/mcp.json";
        return hookKey === "claudeStatusline"
            ? "~/.claude/settings.json"
            : "~/.gemini/antigravity-cli/settings.json";
    }

    function integrationSnippet(hookKey) {
        const info = root.integrationInfo(hookKey);
        if (info && typeof info.snippet === "string" && info.snippet.length > 0)
            return info.snippet;
        if (hookKey === "mcpServer") {
            return JSON.stringify({
                "mcpServers": {
                    "tallybar": {
                        "command": "tallybar",
                        "args": ["--mcp"]
                    }
                }
            }, null, 2);
        }
        const cmd = hookKey === "claudeStatusline"
            ? "/path/to/TallyBarPlasmoid/integrations/claude_code/statusline_capture.py"
            : "/path/to/TallyBarPlasmoid/integrations/antigravity_cli/cli_statusline_capture.py";
        return JSON.stringify({
            "statusLine": {
                "type": "command",
                "command": cmd
            }
        }, null, 2);
    }

    // Provider currently selected in the ACCOUNTS picker.
    property string profileProvider: "claude"
    property string selectedAccountId: ""
    property bool manualCookieEditing: false
    property string manualCookieError: ""
    property string openrouterKeyError: ""
    property string lastManualCookieAction: ""

    function providerAccounts(providerKey) {
        const key = providerKey || settingsPopout.profileProvider;
        return root.providerAccountsFor(key);
    }

    function effectiveSelectedAccountId() {
        const list = settingsPopout.providerAccounts();
        if (settingsPopout.selectedAccountId.length > 0) {
            for (let i = 0; i < list.length; ++i) {
                if (list[i] && list[i].id === settingsPopout.selectedAccountId)
                    return settingsPopout.selectedAccountId;
            }
        }
        return root.activeAccountIdFor(settingsPopout.profileProvider);
    }

    function selectedAccount() {
        const list = settingsPopout.providerAccounts();
        const targetId = settingsPopout.effectiveSelectedAccountId();
        for (let i = 0; i < list.length; ++i) {
            if (list[i] && list[i].id === targetId)
                return list[i];
        }
        return list.length > 0 ? list[0] : { "id": "default", "label": i18n("Default"), "sourceMode": "auto" };
    }

    function accountSourceSummary(acct) {
        if (!acct)
            return i18n("Auto");
        if (acct.sourceMode === "manual")
            return i18n("Manual cookie");
        if (acct.sourceMode === "profile" && acct.browser && acct.profile)
            return UIHelpers.formatBrowserChipLabel(acct.browser, acct.profile, acct.profile);
        return i18n("Auto");
    }

    function _cloneAccountsList() {
        const list = settingsPopout.providerAccounts();
        const out = [];
        for (let i = 0; i < list.length; ++i) {
            const a = list[i];
            if (!a || !a.id)
                continue;
            const copy = {
                "id": String(a.id),
                "label": String(a.label || a.id),
                "sourceMode": String(a.sourceMode || "auto")
            };
            if (copy.sourceMode === "profile" && a.browser && a.profile) {
                copy.browser = String(a.browser);
                copy.profile = String(a.profile);
            }
            out.push(copy);
        }
        return out;
    }

    function addProviderAccount() {
        if (root.configSaving)
            return;
        const list = settingsPopout._cloneAccountsList();
        if (list.length >= UIHelpers.MAX_ACCOUNTS_PER_PROVIDER)
            return;
        const existingIds = [];
        for (let i = 0; i < list.length; ++i)
            existingIds.push(list[i].id);
        const label = i18n("Account %1", list.length + 1);
        const newId = UIHelpers.slugifyAccountId("account-" + (list.length + 1), existingIds);
        list.push({
            "id": newId,
            "label": label,
            "sourceMode": "auto"
        });
        settingsPopout.selectedAccountId = newId;
        settingsPopout.manualCookieEditing = false;
        root.setProviderAccounts(settingsPopout.profileProvider, list);
        Qt.callLater(function() {
            accountLabelField.text = label;
            accountLabelField.forceActiveFocus(Qt.OtherFocusReason);
            accountLabelField.selectAll();
        });
    }

    function renameSelectedAccount() {
        if (root.configSaving)
            return;
        const nextLabel = String(accountLabelField.text || "").trim();
        if (nextLabel.length === 0)
            return;
        const targetId = settingsPopout.effectiveSelectedAccountId();
        const list = settingsPopout._cloneAccountsList();
        let changed = false;
        for (let i = 0; i < list.length; ++i) {
            if (list[i].id === targetId) {
                if (list[i].label !== nextLabel) {
                    list[i].label = nextLabel;
                    changed = true;
                }
                break;
            }
        }
        if (changed)
            root.setProviderAccounts(settingsPopout.profileProvider, list);
    }

    function setSelectedAccountSource(mode, browser, profile) {
        if (root.configSaving)
            return;
        const targetId = settingsPopout.effectiveSelectedAccountId();
        const list = settingsPopout._cloneAccountsList();
        for (let i = 0; i < list.length; ++i) {
            if (list[i].id === targetId) {
                list[i].sourceMode = mode;
                if (mode === "profile") {
                    list[i].browser = String(browser || "");
                    list[i].profile = String(profile || "");
                } else {
                    delete list[i].browser;
                    delete list[i].profile;
                }
                break;
            }
        }
        root.setProviderAccounts(settingsPopout.profileProvider, list);
    }

    function deleteProviderAccount(accountId) {
        if (root.configSaving)
            return;
        const list = settingsPopout._cloneAccountsList();
        if (list.length <= 1)
            return;
        const filtered = [];
        for (let i = 0; i < list.length; ++i) {
            if (list[i].id !== accountId)
                filtered.push(list[i]);
        }
        if (filtered.length === list.length || filtered.length === 0)
            return;
        if (settingsPopout.selectedAccountId === accountId)
            settingsPopout.selectedAccountId = filtered[0].id;
        settingsPopout.manualCookieEditing = false;
        root.setProviderAccounts(settingsPopout.profileProvider, filtered);
    }

    onProfileProviderChanged: {
        settingsPopout.selectedAccountId = root.activeAccountIdFor(settingsPopout.profileProvider);
        settingsPopout.manualCookieEditing = false;
        settingsPopout.manualCookieError = "";
        settingsPopout.lastManualCookieAction = "";
        manualCookieField.text = "";
        if (root && root.clearManualCookieError)
            root.clearManualCookieError();
    }

    onSelectedAccountIdChanged: {
        settingsPopout.manualCookieEditing = false;
        settingsPopout.manualCookieError = "";
        settingsPopout.lastManualCookieAction = "";
        manualCookieField.text = "";
        if (root && root.clearManualCookieError)
            root.clearManualCookieError();
    }

    function profileOptions() {
        const globalProfile = root.browserProfileValue();
        const autoLabel = globalProfile.length > 0
            ? i18n("Default (%1)", root.browserProfileDisplayLabel(globalProfile))
            : i18n("Auto");
        const opts = [{
            "auto": true,
            "manual": false,
            "browser": "",
            "profile": "",
            "displayName": "",
            "label": autoLabel
        }];
        const stores = root.availableBrowserStores();
        const acct = settingsPopout.selectedAccount();
        const isPinned = acct && acct.sourceMode === "profile" && acct.browser && acct.profile;
        let pinSeen = !isPinned;
        for (let i = 0; i < stores.length; ++i) {
            const s = stores[i];
            if (!pinSeen && s.browser === acct.browser && s.profile === acct.profile)
                pinSeen = true;
            opts.push({
                "auto": false,
                "manual": false,
                "browser": s.browser,
                "profile": s.profile,
                "displayName": s.displayName,
                "label": UIHelpers.formatBrowserChipLabel(s.browser, s.profile, s.displayName)
            });
        }
        if (!pinSeen) {
            opts.push({
                "auto": false,
                "manual": false,
                "browser": acct.browser,
                "profile": acct.profile,
                "displayName": acct.profile,
                "label": UIHelpers.formatBrowserChipLabel(acct.browser, acct.profile, acct.profile)
            });
        }
        opts.push({
            "auto": false,
            "manual": true,
            "browser": "",
            "profile": "",
            "displayName": "",
            "label": i18n("Manual cookie")
        });
        return opts;
    }

    function isProfileOptionSelected(opt) {
        if (!opt)
            return false;
        const acct = settingsPopout.selectedAccount();
        const mode = acct ? String(acct.sourceMode || "auto") : "auto";
        if (opt.auto)
            return mode === "auto" && !settingsPopout.manualCookieEditing;
        if (opt.manual)
            return mode === "manual" || settingsPopout.manualCookieEditing;
        return mode === "profile" && !settingsPopout.manualCookieEditing
            && acct.browser === opt.browser && acct.profile === opt.profile;
    }

    function manualCookieStatusLabel() {
        const st = root.manualCookieStatusForAccount(
            settingsPopout.profileProvider,
            settingsPopout.effectiveSelectedAccountId()
        );
        if (!st || !st.configured)
            return i18n("No manual cookie saved");
        if (st.updatedAt && st.updatedAt.length > 0)
            return i18n("Saved · %1 cookies · %2", st.cookieCount, st.updatedAt);
        return i18n("Saved · %1 cookies", st.cookieCount);
    }

    function focusManualCookieChip() {
        if (!settingsPopout.visible)
            return;
        for (let i = 0; i < browserProfileRepeater.count; ++i) {
            const chip = browserProfileRepeater.itemAt(i);
            if (chip && chip.opt && chip.opt.manual && chip.takeFocus) {
                chip.takeFocus();
                return;
            }
        }
    }

    function startManualCookieEdit() {
        settingsPopout.manualCookieError = "";
        settingsPopout.lastManualCookieAction = "";
        if (root && root.clearManualCookieError)
            root.clearManualCookieError();
        settingsPopout.manualCookieEditing = true;
        manualCookieField.text = "";
        manualCookieField.forceActiveFocus(Qt.OtherFocusReason);
    }

    function cancelManualCookieEdit(restoreFocus) {
        settingsPopout.manualCookieEditing = false;
        settingsPopout.manualCookieError = "";
        settingsPopout.lastManualCookieAction = "";
        manualCookieField.text = "";
        if (root && root.clearManualCookieError)
            root.clearManualCookieError();
        if (restoreFocus === true)
            settingsPopout.focusManualCookieChip();
    }

    function saveManualCookie() {
        if (root.configSaving)
            return;
        const check = UIHelpers.validateManualCookieHeader(manualCookieField.text);
        if (!check.ok) {
            settingsPopout.lastManualCookieAction = "";
            if (check.error === "too-large")
                settingsPopout.manualCookieError = i18n("Cookie header exceeds 32 KiB limit.");
            else if (check.error === "control-chars")
                settingsPopout.manualCookieError = i18n("Cookie header contains invalid control characters.");
            else if (check.error === "empty")
                settingsPopout.manualCookieError = i18n("Paste a Cookie header or import from clipboard.");
            else
                settingsPopout.manualCookieError = i18n("Enter semicolon-separated name=value cookie pairs.");
            return;
        }
        settingsPopout.manualCookieError = "";
        settingsPopout.lastManualCookieAction = "save";
        if (root && root.clearManualCookieError)
            root.clearManualCookieError();
        // Keep manualCookieField.text intact until backend confirms Save succeeded so draft survives failure.
        root.manualCookieSaveRequested(
            settingsPopout.profileProvider,
            manualCookieField.text,
            settingsPopout.effectiveSelectedAccountId()
        );
    }

    function importManualCookieFromClipboard() {
        if (root.configSaving)
            return;
        settingsPopout.manualCookieError = "";
        settingsPopout.lastManualCookieAction = "import";
        if (root && root.clearManualCookieError)
            root.clearManualCookieError();
        manualCookieField.text = "";
        root.manualCookieImportRequested(
            settingsPopout.profileProvider,
            settingsPopout.effectiveSelectedAccountId()
        );
    }

    function clearManualCookie() {
        if (root.configSaving)
            return;
        settingsPopout.manualCookieError = "";
        settingsPopout.lastManualCookieAction = "clear";
        if (root && root.clearManualCookieError)
            root.clearManualCookieError();
        root.manualCookieClearRequested(
            settingsPopout.profileProvider,
            settingsPopout.effectiveSelectedAccountId()
        );
    }

    function openrouterKeyStatusLabel() {
        const st = root && root.openrouterKeyStatus ? root.openrouterKeyStatus() : null;
        if (st && st.configured) {
            if (st.source === "env")
                return i18n("Status: Configured via OPENROUTER_API_KEY");
            return i18n("Status: Saved locally (0600)");
        }
        return i18n("Status: Not configured");
    }

    function saveOpenRouterKey() {
        if (root.configSaving)
            return;
        const raw = String(openrouterKeyField.text || "").trim();
        if (raw.length === 0) {
            settingsPopout.openrouterKeyError = i18n("Paste an OpenRouter API key to save.");
            return;
        }
        settingsPopout.openrouterKeyError = "";
        if (root && root.clearOpenRouterKeyError)
            root.clearOpenRouterKeyError();
        root.openRouterKeySaveRequested(raw);
    }

    function clearOpenRouterKey() {
        if (root.configSaving)
            return;
        settingsPopout.openrouterKeyError = "";
        openrouterKeyField.text = "";
        if (root && root.clearOpenRouterKeyError)
            root.clearOpenRouterKeyError();
        root.openRouterKeyClearRequested();
    }

    function retryManualCookieAction() {
        if (root.configSaving)
            return;
        if (settingsPopout.lastManualCookieAction === "save")
            settingsPopout.saveManualCookie();
        else if (settingsPopout.lastManualCookieAction === "import")
            settingsPopout.importManualCookieFromClipboard();
        else if (settingsPopout.lastManualCookieAction === "clear")
            settingsPopout.clearManualCookie();
    }

    visualParent: anchorItem
    popupDirection: Qt.LeftEdge
    floating: true
    animated: true
    margin: root.drawerGap
    width: settingsCard.implicitWidth + leftPadding + rightPadding
    height: settingsCard.implicitHeight + topPadding + bottomPadding
    visible: root.settingsDrawerOpen

    // False until a key is used in this window: ActivateArea hides its focus ring until then,
    // so the control focused on open doesn't look like a selected chip to a mouse user.
    property bool keyNavigating: false
    readonly property alias tooltipCoordinator: tooltipRegistry
    property string pendingReorderFocusKey: ""
    property int pendingReorderFocusDelta: 0
    property bool pendingScrollToBrowserProfiles: false

    TooltipCoordinator {
        id: tooltipRegistry
    }

    Connections {
        target: root

        function onTelemetryChanged() {
            if (settingsPopout.pendingReorderFocusKey.length > 0)
                Qt.callLater(settingsPopout.focusMovedProviderButton);
        }

        function onConfigErrorChanged() {
            if (root.configError.length > 0) {
                settingsPopout.pendingReorderFocusKey = "";
                settingsPopout.pendingReorderFocusDelta = 0;
            }
        }

        function onManualCookieErrorChanged() {
            if (root.manualCookieError.length > 0) {
                if (root.manualCookieErrorProvider.length === 0
                    || root.manualCookieErrorProvider === settingsPopout.profileProvider) {
                    settingsPopout.manualCookieError = root.manualCookieError;
                    settingsPopout.manualCookieEditing = true;
                }
            }
        }

        function onManualCookieSuccessSeqChanged() {
            settingsPopout.manualCookieEditing = false;
            settingsPopout.manualCookieError = "";
            settingsPopout.lastManualCookieAction = "";
            manualCookieField.text = "";
        }

        function onOpenrouterKeyErrorChanged() {
            if (root.openrouterKeyError.length > 0)
                settingsPopout.openrouterKeyError = root.openrouterKeyError;
        }

        function onOpenrouterKeySuccessSeqChanged() {
            settingsPopout.openrouterKeyError = "";
            openrouterKeyField.text = "";
        }

        function onSettingsTargetSectionChanged() {
            if (settingsPopout.visible && root.settingsTargetSection === "browserProfiles") {
                root.settingsTargetSection = "";
                if (root.cookieSourceProviderKeys.indexOf(root.selectedProvider) >= 0)
                    settingsPopout.profileProvider = root.selectedProvider;
                settingsPopout.selectTab("advanced");
                settingsPopout.pendingScrollToBrowserProfiles = true;
                Qt.callLater(settingsPopout.focusBrowserProfiles);
            }
        }

        function onSettingsScrollToStatusLineChanged() {
            if (settingsPopout.visible && root.settingsScrollToStatusLine) {
                root.settingsScrollToStatusLine = false;
                settingsPopout.pendingScrollToBrowserProfiles = false;
                settingsPopout.selectTab("advanced");
                Qt.callLater(settingsPopout.focusStatusLineSection);
            }
        }
    }

    onActiveChanged: {
        if (!active)
            root.settingsDrawerOpen = false;
    }

    onVisibleChanged: {
        if (visible) {
            if (root.cookieSourceProviderKeys.indexOf(root.selectedProvider) >= 0)
                settingsPopout.profileProvider = root.selectedProvider;
            PopoutHelpers.handoffPopoutOpen(settingsPopout, root, "settingsOpenedByKeyboard");
            const targetSection = root.settingsTargetSection;
            root.settingsTargetSection = "";
            if (root.settingsScrollToStatusLine) {
                root.settingsScrollToStatusLine = false;
                settingsPopout.pendingScrollToBrowserProfiles = false;
                settingsPopout.selectTab("advanced");
                Qt.callLater(settingsPopout.focusStatusLineSection);
            } else if (targetSection === "browserProfiles") {
                settingsPopout.selectTab("advanced");
                settingsPopout.pendingScrollToBrowserProfiles = true;
                Qt.callLater(settingsPopout.focusBrowserProfiles);
            } else {
                settingsPopout.pendingScrollToBrowserProfiles = false;
                settingsScroller.contentY = 0;
                Qt.callLater(settingsPopout.focusFirstControl);
            }
        } else {
            settingsPopout.budgetEditing = false;
            settingsPopout.budgetError = "";
            settingsPopout.manualCookieEditing = false;
            settingsPopout.manualCookieError = "";
            settingsPopout.lastManualCookieAction = "";
            manualCookieField.text = "";
            if (root && root.clearManualCookieError)
                root.clearManualCookieError();
            settingsPopout.pendingReorderFocusKey = "";
            settingsPopout.pendingReorderFocusDelta = 0;
            if (root.configError.length === 0)
                settingsPopout.activeTab = "display";
            settingsPopout.statusLineConfirming = false;
            settingsPopout.statusLineCopied = false;
            statusLineCopiedTimer.stop();
            settingsPopout.pendingScrollToBrowserProfiles = false;
            root.settingsTargetSection = "";
            // Hand focus back to the control that opened Settings (the footer button when
            // opened from the keyboard) or a visible fallback so the next Tab continues in order.
            PopoutHelpers.restorePopoutOpener(root, "settingsOpener", Qt.OtherFocusReason);
        }
    }

    function focusMovedProviderButton() {
        const key = settingsPopout.pendingReorderFocusKey;
        const delta = settingsPopout.pendingReorderFocusDelta;
        settingsPopout.pendingReorderFocusKey = "";
        settingsPopout.pendingReorderFocusDelta = 0;
        if (!settingsPopout.visible || key.length === 0)
            return;
        for (let i = 0; i < showProvidersRepeater.count; ++i) {
            const tile = showProvidersRepeater.itemAt(i);
            if (tile && tile.providerKey === key && tile.focusMoveButton) {
                tile.focusMoveButton(delta);
                return;
            }
        }
    }

    function selectTab(tabId) {
        if (settingsPopout.activeTab === tabId)
            return;
        if (tabId !== "alerts") {
            settingsPopout.budgetEditing = false;
            settingsPopout.budgetError = "";
        }
        if (tabId !== "display") {
            settingsPopout.pendingReorderFocusKey = "";
            settingsPopout.pendingReorderFocusDelta = 0;
        }
        if (tabId !== "advanced") {
            settingsPopout.pendingScrollToBrowserProfiles = false;
            settingsPopout.statusLineConfirming = false;
            settingsPopout.manualCookieEditing = false;
            settingsPopout.manualCookieError = "";
            settingsPopout.lastManualCookieAction = "";
            manualCookieField.text = "";
            if (root && root.clearManualCookieError)
                root.clearManualCookieError();
        }
        settingsPopout.activeTab = tabId;
        settingsScroller.contentY = 0;
    }

    function startBudgetEdit() {
        settingsPopout.budgetError = "";
        settingsPopout.budgetEditing = true;
        budgetField.text = settingsPopout.budgetIsCustom ? String(root.monthlyBudgetValue()) : "";
        budgetField.forceActiveFocus(Qt.OtherFocusReason);
        budgetField.selectAll();
    }

    function cancelBudgetEdit() {
        settingsPopout.budgetEditing = false;
        settingsPopout.budgetError = "";
        if (settingsPopout.visible)
            customBudgetChip.takeFocus();
    }

    function shellQuote(text) {
        return "'" + String(text).replace(/\0/g, "").replace(/'/g, "'\"'\"'") + "'";
    }

    function statusLineConfigured() {
        const sl = root.claudeStatusLineDiagnostics();
        return !!(sl && sl.configured === true);
    }

    function statusLineHasExistingCustom() {
        const sl = root.claudeStatusLineDiagnostics();
        return !!(sl && sl.hasExistingCustom === true);
    }

    function statusLineExistingCommand() {
        const sl = root.claudeStatusLineDiagnostics();
        return (sl && typeof sl.existingCommand === "string") ? sl.existingCommand : "";
    }

    function statusLineSnippet() {
        let cmd = "python3 " + settingsPopout.shellQuote(root.claudeStatusLineScriptPath());
        const existing = settingsPopout.statusLineExistingCommand();
        if (settingsPopout.statusLineHasExistingCustom() && existing.length > 0)
            cmd += " --chain " + settingsPopout.shellQuote(existing);
        return JSON.stringify({
            "statusLine": {
                "type": "command",
                "command": cmd
            }
        }, null, 2);
    }

    function copyStatusLineJson() {
        if (!root || !root.copyToClipboard(settingsPopout.statusLineSnippet()))
            return;
        settingsPopout.statusLineCopied = true;
        statusLineCopiedTimer.restart();
    }

    function startStatusLineConfirm(action) {
        settingsPopout.statusLineAction = action;
        settingsPopout.statusLineConfirming = true;
        Qt.callLater(() => {
            if (settingsPopout.visible && settingsPopout.statusLineConfirming) {
                statusLineApplyChip.takeFocus();
                settingsPopout.reveal(statusLineConfirmBox);
            }
        });
    }

    function cancelStatusLineConfirm() {
        settingsPopout.statusLineConfirming = false;
        if (settingsPopout.visible)
            statusLineConfigureChip.takeFocus();
    }

    function focusStatusLineSection() {
        if (!settingsPopout.visible)
            return;
        if (settingsPopout.activeTab !== "advanced")
            settingsPopout.selectTab("advanced");
        settingsPopout.reveal(statusLineSection);
        statusLineConfigureChip.takeFocus();
    }

    function focusFirstControl() {
        const first = closeSettingsButton.focusTarget.nextItemInFocusChain(true);
        if (settingsPopout.visible && first && first !== closeSettingsButton.focusTarget)
            first.forceActiveFocus(Qt.TabFocusReason);
    }

    function chipColumns(count, minChipBaseWidth, spacingPx) {
        const safeCount = Math.max(1, count);
        if (root.textScale <= 1.01)
            return safeCount;
        const available = Math.max(1, root.settingsWidth - 28);
        const minChip = root.scaledPx(minChipBaseWidth);
        const cols = Math.floor((available + spacingPx) / (minChip + spacingPx));
        return Math.max(1, Math.min(safeCount, cols));
    }

    function chipWidth(count, minChipBaseWidth, spacingPx) {
        const cols = settingsPopout.chipColumns(count, minChipBaseWidth, spacingPx);
        const raw = (root.settingsWidth - 28 - spacingPx * (cols - 1)) / cols;
        // At 100% scale return the exact floating-point value for byte-identical layout;
        // when wrapped in a Flow, floor to avoid rounding pushing the last chip onto a new line.
        return root.textScale <= 1.01 ? raw : Math.floor(raw);
    }

    function activeProfileChip() {
        let fallback = null;
        for (let i = 0; i < browserProfileRepeater.count; ++i) {
            const item = browserProfileRepeater.itemAt(i);
            if (!item)
                continue;
            if (!fallback)
                fallback = item;
            if (item.sel)
                return item;
        }
        return fallback;
    }

    function scrollToBrowserProfiles() {
        const view = settingsScroller;
        if (!settingsPopout.visible || settingsPopout.activeTab !== "advanced" || view.height <= 0)
            return false;
        const headerTop = browserProfilesHeader.mapToItem(view.contentItem, 0, 0).y;
        const maxY = Math.max(0, view.contentHeight - view.height);
        view.contentY = Math.min(maxY, Math.max(0, headerTop - 12));
        const chip = settingsPopout.activeProfileChip();
        if (chip)
            settingsPopout.reveal(chip);
        settingsPopout.pendingScrollToBrowserProfiles = false;
        return true;
    }

    function focusBrowserProfiles() {
        if (!settingsPopout.visible)
            return;
        if (settingsPopout.activeTab !== "advanced")
            settingsPopout.selectTab("advanced");
        const chip = settingsPopout.activeProfileChip();
        if (chip && chip.takeFocus)
            chip.takeFocus();
        settingsPopout.scrollToBrowserProfiles();
    }

    function inColumn(item) {
        return PopoutHelpers.isDescendantOf(item, settingsColumn);
    }

    // Scroll the card so the focused control is on screen (the card is height-capped).
    function reveal(item) {
        PopoutHelpers.revealItemInFlickable(settingsScroller, item, 0, 8);
    }

    onActiveFocusItemChanged: {
        const item = settingsPopout.activeFocusItem;
        if (item && settingsPopout.inColumn(item)) {
            settingsPopout.reveal(item);
        }
    }

    component SectionHeader: AccessibleHeading {
        color: settingsPopout.root.mutedTextColor(0.55)
        font.family: settingsPopout.root.uiFont
        font.pixelSize: settingsPopout.root.scaledPx(10)
        font.weight: Font.DemiBold
    }

    component OptionChip: Rectangle {
        id: chip

        property string label: ""
        property bool selected: false
        property bool highlightedBorder: chip.selected
        property int chipHeight: settingsPopout.root.scaledPx(30)
        property int labelPixelSize: settingsPopout.root.scaledPx(11)
        property bool elideLabel: false
        property color activeColor: settingsPopout.root.accentTintColor(0.22)
        property color activeBorderColor: settingsPopout.root.accentTintColor(0.4)
        property real inactiveTextAlpha: 0.7
        property bool controlEnabled: true
        property bool busy: settingsPopout.root.configSaving
        property int controlCursorShape: Qt.PointingHandCursor
        property int gridColumns: 0
        property int accessibleRole: Accessible.RadioButton
        property string accessibleName: ""
        property bool accessibleCheckable: chip.accessibleRole === Accessible.CheckBox
                                           || chip.accessibleRole === Accessible.RadioButton
        property bool accessibleChecked: chip.selected
        property string accessibleDescription: ""

        signal activated()

        function takeFocus() {
            chipArea.forceActiveFocus(Qt.OtherFocusReason);
        }

        height: chip.chipHeight
        radius: 7
        opacity: chip.controlEnabled ? 1.0 : 0.4
        color: chip.selected
               ? chip.activeColor
               : ((chip.controlEnabled && chipArea.containsMouse) ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
        border.width: chip.highlightedBorder ? 1 : 0
        border.color: chip.activeBorderColor

        Text {
            anchors.centerIn: parent
            width: chip.elideLabel ? Math.max(0, parent.width - 4) : implicitWidth
            horizontalAlignment: Text.AlignHCenter
            elide: chip.elideLabel ? Text.ElideRight : Text.ElideNone
            color: chip.selected
                   ? settingsPopout.root.primaryTextColor()
                   : settingsPopout.root.primaryTextColor(chip.inactiveTextAlpha)
            font.family: settingsPopout.root.uiFont
            font.pixelSize: chip.labelPixelSize
            textFormat: Text.PlainText
            text: chip.label
        }

        ActivateArea {
            id: chipArea
            anchors.fill: parent
            enabled: chip.controlEnabled
            busy: chip.busy
            idleCursorShape: chip.controlCursorShape
            gridColumns: chip.gridColumns
            hoverEnabled: chip.controlEnabled
            toggleable: chip.accessibleCheckable
            checked: chip.accessibleChecked
            onActivated: {
                if (chip.controlEnabled && !settingsPopout.root.configSaving)
                    chip.activated();
            }
            Accessible.role: chip.accessibleRole
            Accessible.name: chip.accessibleName
            Accessible.checkable: chip.accessibleCheckable
            Accessible.checked: chip.accessibleChecked
            Accessible.description: chip.accessibleDescription
        }
    }

    component ToggleSwitch: Rectangle {
        id: toggle

        property bool checked: false
        property bool controlEnabled: true
        property bool busy: settingsPopout.root.configSaving
        property string accessibleName: ""

        signal activated()

        function takeFocus() {
            toggleArea.forceActiveFocus(Qt.OtherFocusReason);
        }

        implicitWidth: 40
        implicitHeight: settingsPopout.root.minPointerTargetSize
        Layout.minimumWidth: settingsPopout.root.minPointerTargetSize
        Layout.minimumHeight: settingsPopout.root.minPointerTargetSize
        radius: 12
        color: toggle.checked ? settingsPopout.root.accentTintColor(0.55) : Qt.rgba(1, 1, 1, 0.12)
        border.width: toggle.checked ? 0 : 1
        border.color: toggle.checked ? "transparent" : settingsPopout.root.controlBorderColor()

        Behavior on color {
            ColorAnimation { duration: 140 }
        }

        Rectangle {
            width: 20
            height: 20
            radius: 10
            y: 2
            x: toggle.checked ? parent.width - width - 2 : 2
            color: "#f5f6f8"

            Behavior on x {
                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
            }
        }

        ActivateArea {
            id: toggleArea
            anchors.fill: parent
            enabled: toggle.controlEnabled
            ringRadius: 12
            busy: toggle.busy
            idleCursorShape: toggle.controlEnabled ? Qt.PointingHandCursor : Qt.ArrowCursor
            onActivated: toggle.activated()
            Accessible.role: Accessible.CheckBox
            Accessible.name: toggle.accessibleName
            Accessible.checked: toggle.checked
        }
    }

    component ToggleRow: RowLayout {
        id: toggleRow

        property string label: ""
        property bool checked: false
        property bool controlEnabled: true
        property string accessibleName: toggleRow.label
        default property alias trailingContent: extraSlot.data

        signal activated()

        function takeFocus() {
            toggleSwitch.takeFocus();
        }

        Layout.fillWidth: true
        Layout.preferredHeight: settingsPopout.root.scaledPx(24)
        spacing: 10

        Text {
            Layout.fillWidth: true
            color: settingsPopout.root.primaryTextColor(0.92)
            elide: Text.ElideRight
            font.family: settingsPopout.root.uiFont
            font.pixelSize: settingsPopout.root.scaledPx(13)
            textFormat: Text.PlainText
            text: toggleRow.label
        }

        RowLayout {
            id: extraSlot

            visible: children.length > 0
            spacing: 10
        }

        ToggleSwitch {
            id: toggleSwitch
            // Layout.preferred*, not width/height: this ToggleSwitch is a direct child of
            // the RowLayout above, which owns its geometry — setting width/height on a
            // layout-managed item is undefined behaviour (Quick.layout-positioning).
            Layout.preferredWidth: 40
            Layout.preferredHeight: 24
            checked: toggleRow.checked
            controlEnabled: toggleRow.controlEnabled
            accessibleName: toggleRow.accessibleName
            onActivated: toggleRow.activated()
        }
    }

    mainItem: Item {
        id: settingsCard

        // Empty while the popout is hidden (or on an inactive tab) so background refreshes
        // and config writes instantiate no hidden delegates or tooltips.
        readonly property var orderedKeys: settingsPopout.visible ? root.orderedProviderKeys() : []
        readonly property var openOnKeys: settingsPopout.visible ? root.openOnProviderKeys() : []
        readonly property var muteProviderKeys: (settingsPopout.visible && settingsPopout.activeTab === "alerts")
            ? root.providersValue() : []
        readonly property var defaultBrowserProfileOptions: (settingsPopout.visible && settingsPopout.activeTab === "advanced")
            ? root.browserProfileOptions() : []
        readonly property var advancedProfileOptions: (settingsPopout.visible && settingsPopout.activeTab === "advanced")
            ? settingsPopout.profileOptions() : []

        implicitWidth: root.settingsWidth
        // Content-sized (+ 14px top/bottom margins), CAPPED to the screen: a popout taller
        // than the screen makes PopupPlasmaWindow collapse to just the header (observed live
        // 2026-07-06 when the mute row pushed it over 1080p). Overflow scrolls instead.
        implicitHeight: PopoutHelpers.cappedPopoutHeight(settingsColumn.implicitHeight + 28, Screen.desktopAvailableHeight)
        focus: true

        Keys.onEscapePressed: (event) => {
            if (settingsPopout.tooltipCoordinator.dismissActiveTooltips()) {
                event.accepted = true;
                return;
            }
            root.settingsDrawerOpen = false;
            event.accepted = true;
        }

        Keys.onPressed: (event) => {
            if (root && root.handlePopupShortcut)
                root.handlePopupShortcut(event, settingsPopout);
        }

        Timer {
            id: statusLineCopiedTimer
            interval: 1400
            repeat: false
            onTriggered: settingsPopout.statusLineCopied = false
        }

        Flickable {
            id: settingsScroller

            anchors.fill: parent
            contentWidth: width
            contentHeight: settingsColumn.implicitHeight + 28
            interactive: contentHeight > height
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            onHeightChanged: {
                if (settingsPopout.pendingScrollToBrowserProfiles && height > 0)
                    settingsPopout.scrollToBrowserProfiles();
            }

            onContentHeightChanged: {
                if (settingsPopout.pendingScrollToBrowserProfiles && height > 0)
                    settingsPopout.scrollToBrowserProfiles();
            }

            HoverHandler {
                id: settingsHover
            }

        ColumnLayout {
            id: settingsColumn

            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 14
            spacing: 11

            // Dim controls visually while a config write is in flight, but keep the column
            // enabled so keyboard focus is never stripped; ActivateArea.busy gates input.
            opacity: root.configSaving ? 0.55 : 1.0

            // --- Header: title + saving status + close --------------------------
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: root.scaledPx(24)

                AccessibleHeading {
                    Layout.fillWidth: true
                    color: root.primaryTextColor()
                    font.family: root.displayFont
                    font.pixelSize: root.scaledPx(14)
                    font.weight: Font.DemiBold
                    text: i18n("Settings")
                }

                AccessibleAlertText {
                    id: savingLabel
                    visible: root.configSaving
                    active: root.configSaving && settingsPopout.visible
                    color: root.mutedTextColor(0.6)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(11)
                    text: i18n("Saving…")
                }

                PopoutCloseButton {
                    id: closeSettingsButton
                    root: settingsPopout.root
                    accessibleName: i18n("Close settings")
                    onActivated: root.settingsDrawerOpen = false
                }
            }

            Rectangle {
                id: configErrorCard
                Layout.fillWidth: true
                implicitHeight: configErrorColumn.implicitHeight + 20
                Layout.preferredHeight: visible ? implicitHeight : 0
                visible: !root.configSaving && root.configError.length > 0
                radius: 9
                color: Qt.rgba(58 / 255, 28 / 255, 30 / 255, 0.85)
                border.width: 1
                border.color: Qt.rgba(248 / 255, 113 / 255, 113 / 255, 0.32)

                HoverHandler {
                    id: configErrorHover
                }

                PlainToolTip {
                    id: configErrorTip
                    parent: configErrorCard
                    delay: 300
                    text: root.configError
                    coordinator: settingsPopout.tooltipCoordinator
                    enabledCondition: configErrorCard.visible && root.configError.length > 0
                    triggerHovered: configErrorHover.hovered
                    triggerFocused: false
                }

                ColumnLayout {
                    id: configErrorColumn
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 10
                    spacing: 6

                    Text {
                        Layout.fillWidth: true
                        color: "#fca5a5"
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(12)
                        font.weight: Font.DemiBold
                        textFormat: Text.PlainText
                        text: i18n("Save failed")
                    }

                    AccessibleAlertText {
                        id: configErrorDetail
                        Layout.fillWidth: true
                        color: Qt.rgba(252 / 255, 165 / 255, 165 / 255, 0.88)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(11)
                        wrapMode: Text.Wrap
                        maximumLineCount: 3
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: root.configError
                        accessibleName: i18n("Save failed: %1", root.configError)
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.topMargin: 2
                        spacing: 6

                        Item {
                            Layout.fillWidth: true
                        }

                        Rectangle {
                            Layout.preferredWidth: Math.max(root.scaledPx(root.minPointerTargetSize), Math.ceil(copyConfigErrLabel.implicitWidth) + 18)
                            Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                            radius: 6
                            color: copyConfigErrMouse.containsMouse
                                ? Qt.rgba(1, 1, 1, 0.16)
                                : Qt.rgba(1, 1, 1, 0.08)
                            border.width: 1
                            border.color: Qt.rgba(1, 1, 1, 0.16)

                            Text {
                                id: copyConfigErrLabel
                                anchors.centerIn: parent
                                color: "#ffb4ab"
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: Font.Medium
                                textFormat: Text.PlainText
                                text: root.copiedFeedbackKey === "config-error" ? i18n("Copied") : i18n("Copy error")
                            }

                            ActivateArea {
                                id: copyConfigErrMouse
                                anchors.fill: parent
                                ringRadius: 6
                                cursorShape: Qt.PointingHandCursor
                                hoverEnabled: true
                                onActivated: root.copyToClipboard(root.configError, "config-error")
                                Accessible.role: Accessible.Button
                                Accessible.name: i18n("Copy error")
                            }
                        }

                        Rectangle {
                            Layout.preferredWidth: Math.max(52, Math.ceil(retryConfigLabel.implicitWidth) + 20)
                            Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                            radius: 6
                            color: retryConfigMouse.containsMouse
                                ? Qt.rgba(252 / 255, 165 / 255, 165 / 255, 0.25)
                                : Qt.rgba(252 / 255, 165 / 255, 165 / 255, 0.15)
                            border.width: 1
                            border.color: Qt.rgba(252 / 255, 165 / 255, 165 / 255, 0.32)

                            Text {
                                id: retryConfigLabel
                                anchors.centerIn: parent
                                color: "#fecaca"
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: Font.Medium
                                textFormat: Text.PlainText
                                text: i18n("Retry")
                            }

                            ActivateArea {
                                id: retryConfigMouse
                                ringRadius: 6
                                anchors.fill: parent
                                busy: root.configSaving
                                hoverEnabled: true
                                onActivated: {
                                    if (!root.configSaving)
                                        root.retryLastConfigWrite();
                                }
                                Accessible.role: Accessible.Button
                                Accessible.name: i18n("Retry saving settings")
                            }
                        }

                        Rectangle {
                            Layout.preferredWidth: Math.max(58, Math.ceil(dismissConfigLabel.implicitWidth) + 20)
                            Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                            radius: 6
                            color: dismissConfigMouse.containsMouse
                                ? Qt.rgba(1, 1, 1, 0.14)
                                : Qt.rgba(1, 1, 1, 0.08)
                            border.width: 1
                            border.color: Qt.rgba(1, 1, 1, 0.12)

                            Text {
                                id: dismissConfigLabel
                                anchors.centerIn: parent
                                color: root.primaryTextColor(0.85)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: Font.Medium
                                textFormat: Text.PlainText
                                text: i18n("Dismiss")
                            }

                            ActivateArea {
                                id: dismissConfigMouse
                                ringRadius: 6
                                anchors.fill: parent
                                busy: root.configSaving
                                hoverEnabled: true
                                onActivated: {
                                    if (root.configSaving)
                                        return;
                                    const hadFocus = dismissConfigMouse.activeFocus;
                                    root.clearConfigError();
                                    if (hadFocus && settingsPopout.visible)
                                        Qt.callLater(settingsPopout.focusFirstControl);
                                }
                                Accessible.role: Accessible.Button
                                Accessible.name: i18n("Dismiss save error")
                            }
                        }
                    }
                }
            }

            // --- Section tabs: Display | Alerts & Budget | Advanced -------------
            Rectangle {
                id: settingsTabBar

                Layout.fillWidth: true
                Layout.preferredHeight: root.scaledPx(30)
                radius: 8
                color: Qt.rgba(1, 1, 1, 0.04)
                border.width: 1
                border.color: root.separatorColor(0.12)

                RowLayout {
                    id: settingsTabRow

                    anchors.fill: parent
                    anchors.margins: 2
                    spacing: 2

                    Repeater {
                        model: [{
                            "id": "display",
                            "label": i18n("Display")
                        }, {
                            "id": "alerts",
                            "label": i18n("Alerts & Budget")
                        }, {
                            "id": "advanced",
                            "label": i18n("Advanced")
                        }]

                        delegate: Rectangle {
                            id: settingsTab

                            required property var modelData
                            readonly property bool selected: settingsPopout.activeTab === modelData.id

                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: Math.ceil(tabLabel.implicitWidth) + 14
                            radius: 6
                            color: settingsTab.selected
                                   ? root.accentTintColor(0.22)
                                   : (tabButton.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : "transparent")
                            border.width: settingsTab.selected ? 1 : 0
                            border.color: root.accentTintColor(0.45)

                            Text {
                                id: tabLabel

                                anchors.centerIn: parent
                                width: Math.min(implicitWidth, Math.max(0, parent.width - 8))
                                horizontalAlignment: Text.AlignHCenter
                                elide: Text.ElideRight
                                color: settingsTab.selected
                                       ? root.primaryTextColor()
                                       : (tabButton.containsMouse ? root.primaryTextColor(0.9) : root.mutedTextColor(0.72))
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: settingsTab.selected ? Font.DemiBold : Font.Medium
                                textFormat: Text.PlainText
                                text: modelData.label
                            }

                            AccessibleTabButton {
                                id: tabButton

                                anchors.fill: parent
                                ringRadius: 6
                                selected: settingsTab.selected
                                accessibleName: modelData.label
                                onActivated: settingsPopout.selectTab(modelData.id)
                            }
                        }
                    }
                }
            }

            // === Tab 1: Display =================================================
            ColumnLayout {
                id: displayTabSection

                visible: settingsPopout.activeTab === "display"
                Layout.fillWidth: true
                spacing: 11

                // --- Panel icon shows ------------------------------------------
                SectionHeader {
                    text: i18n("PANEL ICON SHOWS")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Panel icon shows")

                    Flow {
                        Layout.fillWidth: true
                        spacing: 6

                        Repeater {
                            model: [{
                                "m": "percent", "l": i18n("Bars")
                            }, {
                                "m": "reset", "l": i18n("Reset")
                            }, {
                                "m": "cost", "l": i18n("Cost")
                            }, {
                                "m": "pace", "l": i18n("Pace")
                            }]

                            delegate: OptionChip {
                                required property var modelData
                                readonly property bool modeAllowed: !settingsPopout.verticalPanel || modelData.m === "percent"

                                width: settingsPopout.chipWidth(4, 58, 6)
                                label: modelData.l
                                selected: settingsPopout.verticalPanel
                                    ? (modelData.m === "percent")
                                    : (root.panelModeValue() === modelData.m)
                                controlEnabled: modeAllowed
                                controlCursorShape: modeAllowed ? Qt.PointingHandCursor : Qt.ArrowCursor
                                accessibleRole: Accessible.RadioButton
                                accessibleName: i18n("Panel icon shows %1", modelData.l)
                                onActivated: root.configChangeRequested({
                                    "panelDisplayMode": modelData.m
                                })
                            }
                        }
                    }
                }

                Text {
                    id: verticalPanelNotice
                    visible: settingsPopout.verticalPanel
                    Layout.fillWidth: true
                    color: root.mutedTextColor(0.65)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(11)
                    wrapMode: Text.NoWrap
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: i18n("Vertical panels always show usage bars.")
                }

                // --- Panel tracks ----------------------------------------------
                SectionHeader {
                    text: i18n("PANEL TRACKS")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Panel tracks")

                    Flow {
                        Layout.fillWidth: true
                        spacing: 6

                        Repeater {
                            id: panelTracksRepeater
                            model: settingsCard.openOnKeys.length

                            delegate: OptionChip {
                                id: panelProviderChip
                                required property int index
                                readonly property string targetKey: String(settingsCard.openOnKeys[index] || "")

                                // 4 chips per row at 100% scale (28px horizontal margins, 3×6px gaps),
                                // wrapping cleanly when system font scaling grows chip labels.
                                width: settingsPopout.chipWidth(4, 54, 6)
                                chipHeight: root.scaledPx(28)
                                labelPixelSize: root.scaledPx(10)
                                elideLabel: true
                                label: panelProviderChip.targetKey === "all"
                                    ? i18n("All")
                                    : root.providerShortLabel(panelProviderChip.targetKey)
                                selected: panelProviderChip.targetKey.length > 0
                                    && root.panelProviderValue() === panelProviderChip.targetKey
                                accessibleRole: Accessible.RadioButton
                                accessibleName: i18n("Panel tracks %1", panelProviderChip.label)
                                onActivated: root.configChangeRequested({
                                    "panelProvider": panelProviderChip.targetKey
                                })
                            }
                        }
                    }
                }

                // --- Quota display mode ----------------------------------------
                SectionHeader {
                    text: i18n("QUOTA DISPLAY")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Quota display")

                    Flow {
                        Layout.fillWidth: true
                        spacing: 6

                        Repeater {
                            model: [{
                                "m": "used", "l": i18n("Used")
                            }, {
                                "m": "remaining", "l": i18n("Remaining")
                            }]

                            delegate: OptionChip {
                                required property var modelData

                                width: settingsPopout.chipWidth(2, 90, 6)
                                label: modelData.l
                                selected: root.usageDisplayModeValue() === modelData.m
                                accessibleRole: Accessible.RadioButton
                                accessibleName: i18n("Quota display %1", modelData.l)
                                onActivated: root.configChangeRequested({
                                    "usageDisplayMode": modelData.m
                                })
                            }
                        }
                    }
                }

                // --- Refresh interval (moved here from the main footer) ---------
                SectionHeader {
                    text: i18n("REFRESH EVERY")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Refresh every")

                    Flow {
                        Layout.fillWidth: true
                        spacing: 5

                        Repeater {
                            model: root.refreshIntervalOptions

                            delegate: OptionChip {
                                id: refreshChip
                                required property var modelData

                                width: settingsPopout.chipWidth(root.refreshIntervalOptions.length, 44, 5)
                                label: i18nc("short minutes", "%1m", modelData)
                                selected: Number(modelData) === root.effectiveRefreshInterval()
                                accessibleRole: Accessible.RadioButton
                                accessibleName: i18nc("accessible refresh interval", "%1, refresh interval", refreshChip.label)
                                accessibleDescription: i18np("Refresh every %1 minute", "Refresh every %1 minutes", modelData)
                                onActivated: root.selectRefreshInterval(Number(modelData))
                            }
                        }
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Provider visibility and order -----------------------------
                SectionHeader {
                    text: i18n("SHOW PROVIDERS")
                }

                Flow {
                    Layout.fillWidth: true
                    spacing: 6

                    Repeater {
                        id: showProvidersRepeater
                        model: settingsCard.orderedKeys.length

                        delegate: Column {
                            id: provTile
                            required property int index
                            readonly property string providerKey: String(settingsCard.orderedKeys[index] || "")
                            readonly property var enabledKeys: root.providersValue()
                            readonly property int enabledIndex: enabledKeys.indexOf(providerKey)
                            readonly property bool isEnabled: enabledIndex >= 0
                            readonly property bool showReorderPair: isEnabled && enabledKeys.length >= 2
                            readonly property bool canMoveLeft: showReorderPair && enabledIndex > 0
                            readonly property bool canMoveRight: showReorderPair && enabledIndex < enabledKeys.length - 1

                            function focusMoveButton(delta) {
                                if (delta < 0 && moveLeftBtn.controlEnabled) {
                                    moveLeftBtn.takeFocus();
                                    return true;
                                }
                                if (delta > 0 && moveRightBtn.controlEnabled) {
                                    moveRightBtn.takeFocus();
                                    return true;
                                }
                                if (moveLeftBtn.controlEnabled) {
                                    moveLeftBtn.takeFocus();
                                    return true;
                                }
                                if (moveRightBtn.controlEnabled) {
                                    moveRightBtn.takeFocus();
                                    return true;
                                }
                                return false;
                            }

                            // 4 provider tiles per row across the settings card (28px horizontal margins, 3×6px gaps).
                            width: (root.settingsWidth - 28 - 6 * 3) / 4
                            spacing: 2

                            OptionChip {
                                id: provChip

                                width: provTile.width
                                chipHeight: root.scaledPx(28)
                                label: root.providerShortLabel(provTile.providerKey)
                                selected: provTile.isEnabled
                                activeColor: root.tabAccentTintColor(provTile.providerKey, 0.24)
                                activeBorderColor: root.tabAccentTintColor(provTile.providerKey, 0.45)
                                inactiveTextAlpha: 0.55
                                // The protected last-on provider reads as non-deselectable.
                                controlCursorShape: (provChip.selected && provTile.enabledKeys.length <= 1) ? Qt.ArrowCursor : Qt.PointingHandCursor
                                accessibleRole: Accessible.CheckBox
                                accessibleName: i18n("Show %1", root.providerShortLabel(provTile.providerKey))
                                onActivated: root.toggleProvider(provTile.providerKey)
                            }

                            Row {
                                id: reorderPairRow

                                visible: provTile.showReorderPair
                                width: provTile.width
                                spacing: 3

                                StepTargetButton {
                                    id: moveLeftBtn

                                    root: settingsPopout.root
                                    width: (provTile.width - 3) / 2
                                    height: root.minPointerTargetSize
                                    glyph: "‹"
                                    busy: root.configSaving
                                    controlEnabled: provTile.canMoveLeft
                                    accessibleName: i18n("Move %1 left", root.providerShortLabel(provTile.providerKey))
                                    onActivated: {
                                        settingsPopout.pendingReorderFocusKey = provTile.providerKey;
                                        settingsPopout.pendingReorderFocusDelta = -1;
                                        root.moveProvider(provTile.providerKey, -1);
                                    }
                                }

                                StepTargetButton {
                                    id: moveRightBtn

                                    root: settingsPopout.root
                                    width: (provTile.width - 3) / 2
                                    height: root.minPointerTargetSize
                                    glyph: "›"
                                    busy: root.configSaving
                                    controlEnabled: provTile.canMoveRight
                                    accessibleName: i18n("Move %1 right", root.providerShortLabel(provTile.providerKey))
                                    onActivated: {
                                        settingsPopout.pendingReorderFocusKey = provTile.providerKey;
                                        settingsPopout.pendingReorderFocusDelta = 1;
                                        root.moveProvider(provTile.providerKey, 1);
                                    }
                                }
                            }
                        }
                    }
                }

                // --- Tab the widget opens on -----------------------------------
                SectionHeader {
                    text: i18n("OPENS ON")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Opens on")

                    Flow {
                        Layout.fillWidth: true
                        spacing: 6

                        Repeater {
                            id: openOnRepeater
                            model: settingsCard.openOnKeys.length

                            delegate: OptionChip {
                                id: openChip
                                required property int index
                                readonly property string targetKey: String(settingsCard.openOnKeys[index] || "")

                                // 4 chips per row at 100% scale (28px horizontal margins, 3×6px gaps),
                                // wrapping cleanly when system font scaling grows chip labels.
                                width: settingsPopout.chipWidth(4, 54, 6)
                                chipHeight: root.scaledPx(28)
                                labelPixelSize: root.scaledPx(10)
                                elideLabel: true
                                label: openChip.targetKey === "all" ? i18n("All") : root.providerShortLabel(openChip.targetKey)
                                selected: openChip.targetKey.length > 0 && root.defaultProviderValue() === openChip.targetKey
                                accessibleRole: Accessible.RadioButton
                                accessibleName: openChip.targetKey === "all"
                                    ? i18n("Open on All")
                                    : i18n("Open on %1", root.providerShortLabel(openChip.targetKey))
                                // Clicking the chosen one again clears it.
                                onActivated: root.configChangeRequested({
                                    "defaultProvider": openChip.selected ? "" : openChip.targetKey
                                })
                            }
                        }
                    }
                }
            }

            // === Tab 2: Alerts & Budget =========================================
            ColumnLayout {
                id: alertsTabSection

                visible: settingsPopout.activeTab === "alerts"
                Layout.fillWidth: true
                spacing: 11

                // --- Notifications on/off + test --------------------------------
                ToggleRow {
                    id: notifToggle

                    label: i18n("Usage notifications")
                    checked: root.notificationsEnabledValue()
                    onActivated: root.configChangeRequested({
                        "notificationsEnabled": !notifToggle.checked
                    })

                    Rectangle {
                        Layout.minimumWidth: root.scaledPx(50)
                        Layout.preferredWidth: Math.min(Math.round((root.settingsWidth - 28) * 0.45), Math.max(root.scaledPx(50), Math.ceil(testButtonLabel.implicitWidth) + 20))
                        Layout.preferredHeight: root.scaledPx(24)
                        radius: 7
                        opacity: root.notificationsEnabledValue() ? 1.0 : 0.4
                        color: testMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.06)
                        border.width: 1
                        border.color: Qt.rgba(1, 1, 1, 0.1)

                        Text {
                            id: testButtonLabel
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            horizontalAlignment: Text.AlignHCenter
                            elide: Text.ElideRight
                            color: root.primaryTextColor(0.82)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            text: i18n("Test")
                        }

                        ActivateArea {
                            id: testMouse
                            anchors.fill: parent
                            enabled: root.notificationsEnabledValue()
                            busy: root.configSaving
                            hoverEnabled: true
                            onActivated: {
                                if (!root.configSaving)
                                    root.testNotificationRequested();
                            }
                            Accessible.role: Accessible.Button
                            Accessible.name: i18n("Send a test notification")
                        }
                    }
                }

                RowLayout {
                    id: notifyErrorRow
                    Layout.fillWidth: true
                    visible: root.notificationsEnabledValue() && root.notifyError.length > 0
                    spacing: 8

                    AccessibleAlertText {
                        id: notifyErrorText
                        Layout.fillWidth: true
                        visible: root.notifyError.length > 0
                        color: "#fca5a5"
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(11)
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                        text: root.notifyError
                    }

                    Rectangle {
                        Layout.alignment: Qt.AlignVCenter
                        Layout.preferredWidth: Math.max(54, Math.ceil(dismissNotifyLabel.implicitWidth) + 18)
                        Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                        radius: 6
                        color: dismissNotifyMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.14) : Qt.rgba(1, 1, 1, 0.08)
                        border.width: 1
                        border.color: Qt.rgba(1, 1, 1, 0.12)

                        Text {
                            id: dismissNotifyLabel
                            anchors.centerIn: parent
                            color: root.primaryTextColor(0.85)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            font.weight: Font.Medium
                            text: i18n("Dismiss")
                        }

                        ActivateArea {
                            id: dismissNotifyMouse
                            ringRadius: 6
                            anchors.fill: parent
                            busy: root.configSaving
                            hoverEnabled: true
                            onActivated: {
                                if (root.configSaving)
                                    return;
                                const hadFocus = dismissNotifyMouse.activeFocus;
                                root.clearNotifyError();
                                if (hadFocus && settingsPopout.visible)
                                    notifToggle.takeFocus();
                            }
                            Accessible.role: Accessible.Button
                            Accessible.name: i18n("Dismiss notification error")
                        }
                    }
                }

                // --- Alert thresholds ------------------------------------------
                SectionHeader {
                    opacity: root.notificationsEnabledValue() ? 1.0 : 0.4
                    text: i18n("ALERT WHEN USAGE PASSES")
                }

                Flow {
                    Layout.fillWidth: true
                    spacing: 6
                    opacity: root.notificationsEnabledValue() ? 1.0 : 0.4

                    Repeater {
                        model: [80, 90, 95, 100]

                        delegate: OptionChip {
                            id: thChip
                            required property int modelData

                            width: settingsPopout.chipWidth(4, 58, 6)  // fill the row like the segmented controls above
                            chipHeight: root.scaledPx(28)
                            label: modelData + "%"
                            selected: root.thresholdActive(modelData)
                            inactiveTextAlpha: 0.6
                            controlEnabled: root.notificationsEnabledValue()
                            // The protected last-on threshold reads as non-deselectable.
                            controlCursorShape: (thChip.selected && root.thresholdsValue().length <= 1) ? Qt.ArrowCursor : Qt.PointingHandCursor
                            accessibleRole: Accessible.CheckBox
                            accessibleName: i18n("%1, alert threshold", thChip.label)
                            accessibleDescription: i18n("Alert at %1 percent usage", modelData)
                            onActivated: root.toggleThreshold(modelData)
                        }
                    }
                }

                // --- Quota reset alerts on/off ---------------------------------
                ToggleRow {
                    id: resetAlertsToggle

                    opacity: root.notificationsEnabledValue() ? 1.0 : 0.4
                    label: i18n("Quota reset alerts")
                    checked: root.resetAlertsEnabledValue()
                    controlEnabled: root.notificationsEnabledValue()
                    onActivated: root.configChangeRequested({
                        "resetAlertsEnabled": !resetAlertsToggle.checked
                    })
                }

                // --- Mute alerts per visible provider --------------------------
                SectionHeader {
                    text: i18n("MUTE ALERTS")
                }

                Flow {
                    id: muteAlertsRow

                    Layout.fillWidth: true
                    spacing: 6

                    Repeater {
                        id: muteAlertsRepeater
                        model: settingsCard.muteProviderKeys.length

                        delegate: OptionChip {
                            id: muteChip
                            required property int index
                            readonly property string providerKey: String(settingsCard.muteProviderKeys[index] || "")

                            // 4 chips per row at 100% scale (28px horizontal margins, 3×6px gaps),
                            // wrapping cleanly when system font scaling grows chip labels.
                            width: settingsPopout.chipWidth(4, 58, 6)
                            chipHeight: root.scaledPx(28)
                            elideLabel: true
                            label: root.providerShortLabel(muteChip.providerKey)
                            // Muted reads as the "active" (highlighted) chip here.
                            selected: muteChip.providerKey.length > 0 && root.providerMuted(muteChip.providerKey)
                            activeColor: root.accentTintColor(0.24)
                            activeBorderColor: root.accentTintColor(0.45)
                            inactiveTextAlpha: 0.55
                            accessibleRole: Accessible.CheckBox
                            accessibleName: i18n("Mute %1 alerts", root.providerShortLabel(muteChip.providerKey))
                            onActivated: {
                                if (muteChip.providerKey.length > 0)
                                    root.toggleMuted(muteChip.providerKey);
                            }
                        }
                    }
                }

                Text {
                    id: muteScopeHelper

                    Layout.fillWidth: true
                    Layout.topMargin: -5
                    color: root.mutedTextColor(0.55)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(10)
                    wrapMode: Text.WordWrap
                    textFormat: Text.PlainText
                    text: i18n("Silences alerts and panel badges; spend still counts in All-AI totals and monthly budgets.")
                }

                // --- Warning pulse animation on/off ----------------------------
                ToggleRow {
                    id: pulseToggle

                    label: i18n("Warning pulse animation")
                    checked: root.warningPulseEnabledValue()
                    onActivated: root.configChangeRequested({
                        "warningPulseEnabled": !pulseToggle.checked
                    })
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Monthly cost budget ---------------------------------------
                SectionHeader {
                    text: i18n("MONTHLY BUDGET")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Monthly budget")

                    Flow {
                        Layout.fillWidth: true
                        spacing: 5

                        Repeater {
                            model: [{ "v": 0, "l": i18n("Off") }, { "v": 50, "l": "$50" },
                                    { "v": 100, "l": "$100" }, { "v": 250, "l": "$250" },
                                    { "v": 500, "l": "$500" }]

                            delegate: OptionChip {
                                required property var modelData

                                width: settingsPopout.chipWidth(5, 48, 5)
                                label: modelData.l
                                selected: root.monthlyBudgetValue() === modelData.v
                                accessibleRole: Accessible.RadioButton
                                accessibleName: i18n("%1, monthly budget", modelData.l)
                                accessibleDescription: modelData.v === 0 ? i18n("No monthly budget") : ""
                                onActivated: {
                                    settingsPopout.budgetEditing = false;
                                    settingsPopout.budgetError = "";
                                    root.configChangeRequested({ "monthlyBudget": modelData.v });
                                }
                            }
                        }
                    }
                }

                // Custom… chip that morphs in place into a full-width editor with Apply/Cancel
                // and inline validation. The chip reads selected (and shows the value) when a
                // non-preset budget is saved.
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 4

                    OptionChip {
                        id: customBudgetChip

                        visible: !settingsPopout.budgetEditing
                        Layout.preferredWidth: root.scaledPx(84)
                        Layout.preferredHeight: root.scaledPx(30)
                        label: settingsPopout.budgetIsCustom ? ("$" + root.monthlyBudgetValue()) : i18n("Custom…")
                        selected: settingsPopout.budgetIsCustom
                        accessibleRole: Accessible.Button
                        accessibleName: settingsPopout.budgetIsCustom
                            ? i18n("Custom monthly budget %1", "$" + root.monthlyBudgetValue())
                            : i18n("Set a custom monthly budget")
                        accessibleCheckable: true
                        accessibleChecked: settingsPopout.budgetIsCustom
                        accessibleDescription: i18n("Open the custom monthly budget editor")
                        onActivated: settingsPopout.startBudgetEdit()
                    }

                    RowLayout {
                        id: budgetEditorRow

                        visible: settingsPopout.budgetEditing
                        Layout.fillWidth: true
                        spacing: 6

                        Keys.onEscapePressed: (event) => {
                            if (settingsPopout.tooltipCoordinator.dismissActiveTooltips()) {
                                event.accepted = true;
                                return;
                            }
                            settingsPopout.cancelBudgetEdit();
                            event.accepted = true;
                        }

                        AccessibleTextField {
                            id: budgetField

                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(30)
                            textScale: root.textScale
                            prefixText: "$"
                            prefixColor: root.primaryTextColor(0.6)
                            textColor: root.primaryTextColor()
                            fontFamily: root.uiFont
                            fontPixelSize: root.scaledPx(12)
                            placeholderText: i18n("0–1,000,000")
                            placeholderColor: root.mutedTextColor(0.60)
                            borderColor: settingsPopout.budgetError.length > 0 ? "#ff665d" : root.controlBorderColor()
                            accessibleName: i18n("Custom monthly budget")
                            accessibleDescription: i18n("Enter a monthly budget in US dollars between 0 and 1,000,000")
                            errorText: settingsPopout.budgetError
                            inputMethodHints: Qt.ImhFormattedNumbersOnly

                            function commit() {
                                if (root.configSaving)
                                    return;
                                // Parse with the RUNTIME locale's separators, the ones the user types.
                                const loc = Qt.locale();
                                const v = UIHelpers.parseLocaleAmount(budgetField.text, loc.decimalPoint, loc.groupSeparator);
                                if (isNaN(v) || v < 0 || v > 1000000) {
                                    settingsPopout.budgetError = i18n("Enter a number between 0 and 1,000,000");
                                    return;
                                }
                                settingsPopout.budgetError = "";
                                settingsPopout.budgetEditing = false;
                                root.configChangeRequested({ "monthlyBudget": v });
                                if (settingsPopout.visible)
                                    customBudgetChip.takeFocus();
                            }

                            onTextEdited: settingsPopout.budgetError = ""
                            onAccepted: budgetField.commit()
                            Keys.onEscapePressed: (event) => {
                                if (settingsPopout.tooltipCoordinator.dismissActiveTooltips()) {
                                    event.accepted = true;
                                    return;
                                }
                                settingsPopout.cancelBudgetEdit();
                                event.accepted = true;
                            }
                        }

                        OptionChip {
                            id: budgetApplyButton

                            Layout.preferredWidth: root.scaledPx(30)
                            Layout.preferredHeight: root.scaledPx(30)
                            label: "✓"
                            selected: true
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Apply custom monthly budget")
                            accessibleDescription: i18n("Save the entered monthly budget")
                            accessibleChecked: false
                            onActivated: budgetField.commit()
                        }

                        OptionChip {
                            id: budgetCancelButton

                            Layout.preferredWidth: root.scaledPx(30)
                            Layout.preferredHeight: root.scaledPx(30)
                            label: "×"
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Cancel custom monthly budget")
                            accessibleDescription: i18n("Discard changes and keep the current monthly budget")
                            accessibleChecked: false
                            onActivated: settingsPopout.cancelBudgetEdit()
                        }
                    }

                    AccessibleAlertText {
                        id: budgetErrorText
                        visible: settingsPopout.budgetEditing && settingsPopout.budgetError.length > 0
                        Layout.fillWidth: true
                        color: "#ff665d"
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        wrapMode: Text.WordWrap
                        textFormat: Text.PlainText
                        text: settingsPopout.budgetError
                    }
                }
            }

            // === Tab 3: Advanced ================================================
            ColumnLayout {
                id: advancedTabSection

                visible: settingsPopout.activeTab === "advanced"
                Layout.fillWidth: true
                spacing: 11

                // --- Claude Code statusLine (official fallback) -----------------
                ColumnLayout {
                    id: statusLineSection

                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    spacing: 6

                    SectionHeader {
                        text: i18n("CLAUDE CODE STATUSLINE")
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8

                        Text {
                            Layout.fillWidth: true
                            color: settingsPopout.statusLineConfigured()
                                   ? root.primaryTextColor(0.85)
                                   : root.mutedTextColor(0.75)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            textFormat: Text.PlainText
                            text: (settingsPopout.visible && settingsPopout.activeTab === "advanced")
                                ? root.claudeStatusLineStatusText() : ""
                        }

                        Text {
                            color: root.mutedTextColor(0.55)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(10)
                            text: i18n("Official fallback")
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6

                        OptionChip {
                            id: statusLineCopyChip

                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(30)
                            chipHeight: root.scaledPx(30)
                            elideLabel: true
                            label: settingsPopout.statusLineCopied ? i18n("Copied") : i18n("Copy JSON")
                            selected: settingsPopout.statusLineCopied
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Copy Claude Code statusLine JSON snippet")
                            accessibleDescription: i18n("Copy a ready-to-paste statusLine snippet for ~/.claude/settings.json")
                            accessibleChecked: false
                            onActivated: settingsPopout.copyStatusLineJson()
                        }

                        OptionChip {
                            id: statusLineConfigureChip

                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(30)
                            chipHeight: root.scaledPx(30)
                            elideLabel: true
                            label: settingsPopout.statusLineConfigured()
                                   ? i18n("Remove hook…")
                                   : i18n("Configure Claude Code…")
                            selected: !settingsPopout.statusLineConfigured() || settingsPopout.statusLineConfirming
                            controlEnabled: !root.configSaving
                            accessibleRole: Accessible.Button
                            accessibleName: settingsPopout.statusLineConfigured()
                                            ? i18n("Remove Claude Code statusLine hook")
                                            : i18n("Configure Claude Code statusLine")
                            accessibleDescription: settingsPopout.statusLineConfigured()
                                                   ? i18n("Review and remove TallyBar's statusLine hook from ~/.claude/settings.json")
                                                   : i18n("Review and apply TallyBar's statusLine hook to ~/.claude/settings.json")
                            accessibleCheckable: true
                            accessibleChecked: settingsPopout.statusLineConfirming
                            onActivated: {
                                if (settingsPopout.statusLineConfirming)
                                    settingsPopout.cancelStatusLineConfirm();
                                else
                                    settingsPopout.startStatusLineConfirm(settingsPopout.statusLineConfigured() ? "remove" : "install");
                            }
                        }
                    }

                    Rectangle {
                        id: statusLineConfirmBox

                        visible: settingsPopout.statusLineConfirming
                        Layout.fillWidth: true
                        implicitHeight: statusLineConfirmCol.implicitHeight + 18
                        radius: 10
                        color: Qt.rgba(1, 1, 1, 0.04)
                        border.width: 1
                        border.color: Qt.rgba(1, 1, 1, 0.09)

                        Keys.onEscapePressed: (event) => {
                            if (settingsPopout.tooltipCoordinator.dismissActiveTooltips()) {
                                event.accepted = true;
                                return;
                            }
                            settingsPopout.cancelStatusLineConfirm();
                            event.accepted = true;
                        }

                        ColumnLayout {
                            id: statusLineConfirmCol

                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.margins: 9
                            spacing: 8

                            Text {
                                Layout.fillWidth: true
                                color: root.mutedTextColor(0.75)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                wrapMode: Text.WordWrap
                                textFormat: Text.PlainText
                                text: {
                                    const existing = settingsPopout.statusLineExistingCommand();
                                    if (settingsPopout.statusLineAction === "remove") {
                                        if (settingsPopout.statusLineHasExistingCustom() && existing.length > 0)
                                            return i18n("Updates ~/.claude/settings.json and saves a .bak backup. Restores your previous statusLine command (%1).", existing);
                                        return i18n("Removes statusLine from ~/.claude/settings.json and saves a .bak backup.");
                                    }
                                    if (settingsPopout.statusLineHasExistingCustom() && existing.length > 0)
                                        return i18n("Updates ~/.claude/settings.json and saves a .bak backup. Chains your existing statusLine command (%1) via --chain.", existing);
                                    return i18n("Updates ~/.claude/settings.json and saves a .bak backup. Chains any existing statusLine command.");
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6

                                OptionChip {
                                    id: statusLineApplyChip

                                    Layout.preferredWidth: root.scaledPx(72)
                                    Layout.preferredHeight: root.scaledPx(28)
                                    chipHeight: root.scaledPx(28)
                                    label: i18n("Apply")
                                    selected: true
                                    controlEnabled: !root.configSaving
                                    accessibleRole: Accessible.Button
                                    accessibleName: settingsPopout.statusLineAction === "remove"
                                                    ? i18n("Apply removal of Claude Code statusLine hook")
                                                    : i18n("Apply Claude Code statusLine configuration")
                                    accessibleDescription: i18n("Write the updated configuration to ~/.claude/settings.json")
                                    accessibleChecked: false
                                    onActivated: {
                                        const action = settingsPopout.statusLineAction;
                                        settingsPopout.statusLineConfirming = false;
                                        root.claudeStatusLineActionRequested(action);
                                        if (settingsPopout.visible)
                                            statusLineConfigureChip.takeFocus();
                                    }
                                }

                                OptionChip {
                                    id: statusLineCancelChip

                                    Layout.preferredWidth: root.scaledPx(72)
                                    Layout.preferredHeight: root.scaledPx(28)
                                    chipHeight: root.scaledPx(28)
                                    label: i18n("Cancel")
                                    accessibleRole: Accessible.Button
                                    accessibleName: i18n("Cancel Claude Code statusLine setup")
                                    accessibleDescription: i18n("Close the confirmation without modifying ~/.claude/settings.json")
                                    accessibleChecked: false
                                    onActivated: settingsPopout.cancelStatusLineConfirm()
                                }

                                Item {
                                    Layout.fillWidth: true
                                }
                            }
                        }
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Per-provider data sources ----------------------------------
                SectionHeader {
                    text: i18n("DATA SOURCES")
                }

                ColumnLayout {
                    id: dataSourcesSection
                    Layout.fillWidth: true
                    spacing: 8

                    // Claude data source
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 4

                        RowLayout {
                            id: claudeSourceHeaderRow
                            Layout.fillWidth: true
                            spacing: 6

                            readonly property var hookInfo: root.integrationInfo("claudeStatusline")
                            readonly property string hookStatus: (hookInfo && typeof hookInfo.status === "string")
                                ? hookInfo.status
                                : "not-configured"

                            Text {
                                Layout.fillWidth: true
                                color: root.primaryTextColor(0.86)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(12)
                                text: i18n("Claude")
                            }

                            Text {
                                id: claudeStatuslineHookBadge
                                color: settingsPopout.integrationStatusColor(claudeSourceHeaderRow.hookStatus)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(10)
                                font.weight: Font.DemiBold
                                textFormat: Text.PlainText
                                text: i18n("StatusLine hook: %1", settingsPopout.integrationStatusLabel(claudeSourceHeaderRow.hookStatus))
                            }
                        }

                        AccessibleRadioGroup {
                            accessibleName: i18n("Claude data source")

                            Flow {
                                id: claudeSourceRow
                                Layout.fillWidth: true
                                spacing: 5

                                Repeater {
                                    model: [
                                        { "v": "auto", "l": i18n("Auto") },
                                        { "v": "browser", "l": i18n("Browser") },
                                        { "v": "oauth", "l": i18n("OAuth") },
                                        { "v": "statusline", "l": i18n("StatusLine") }
                                    ]

                                    delegate: OptionChip {
                                        required property var modelData

                                        width: settingsPopout.chipWidth(4, 58, 5)
                                        chipHeight: root.scaledPx(28)
                                        elideLabel: true
                                        label: modelData.l
                                        selected: root.providerSourceValue("claude") === modelData.v
                                        accessibleRole: Accessible.RadioButton
                                        accessibleName: i18n("Claude data source: %1", modelData.l)
                                        onActivated: root.setProviderSource("claude", modelData.v)
                                    }
                                }
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            color: root.mutedTextColor(0.55)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(10)
                            wrapMode: Text.WordWrap
                            text: i18n("OAuth uses Claude Code's local sign-in token. Anthropic's terms limit plan sign-in to its own apps, so OAuth is an explicit opt-in.")
                        }
                    }

                    // Codex data source
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 4

                        Text {
                            Layout.fillWidth: true
                            color: root.primaryTextColor(0.86)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(12)
                            text: i18n("Codex")
                        }

                        AccessibleRadioGroup {
                            accessibleName: i18n("Codex data source")

                            Flow {
                                id: codexSourceRow
                                Layout.fillWidth: true
                                spacing: 6

                                Repeater {
                                    model: [
                                        { "v": "auto", "l": i18n("Auto") },
                                        { "v": "cli", "l": i18n("CLI") },
                                        { "v": "browser", "l": i18n("Browser") }
                                    ]

                                    delegate: OptionChip {
                                        required property var modelData

                                        width: settingsPopout.chipWidth(3, 68, 6)
                                        chipHeight: root.scaledPx(28)
                                        elideLabel: true
                                        label: modelData.l
                                        selected: root.providerSourceValue("codex") === modelData.v
                                        accessibleRole: Accessible.RadioButton
                                        accessibleName: i18n("Codex data source: %1", modelData.l)
                                        onActivated: root.setProviderSource("codex", modelData.v)
                                    }
                                }
                            }
                        }
                    }

                    // Grok data source
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 4

                        Text {
                            Layout.fillWidth: true
                            color: root.primaryTextColor(0.86)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(12)
                            text: i18n("Grok")
                        }

                        AccessibleRadioGroup {
                            accessibleName: i18n("Grok data source")

                            Flow {
                                id: grokSourceRow
                                Layout.fillWidth: true
                                spacing: 5

                                Repeater {
                                    model: [
                                        { "v": "auto", "l": i18n("Auto") },
                                        { "v": "billing", "l": i18n("Billing") },
                                        { "v": "local", "l": i18n("Local log") },
                                        { "v": "grok-bot", "l": i18n("Grok Bot") }
                                    ]

                                    delegate: OptionChip {
                                        required property var modelData

                                        width: settingsPopout.chipWidth(4, 58, 5)
                                        chipHeight: root.scaledPx(28)
                                        elideLabel: true
                                        label: modelData.l
                                        selected: root.providerSourceValue("grok") === modelData.v
                                        accessibleRole: Accessible.RadioButton
                                        accessibleName: i18n("Grok data source: %1", modelData.l)
                                        onActivated: root.setProviderSource("grok", modelData.v)
                                    }
                                }
                            }
                        }
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Accounts (default browser profile + per-provider accounts) ---------
                SectionHeader {
                    id: browserProfilesHeader
                    text: i18n("ACCOUNTS")
                }

                Text {
                    Layout.fillWidth: true
                    color: root.mutedTextColor(0.65)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(10)
                    wrapMode: Text.WordWrap
                    textFormat: Text.PlainText
                    text: i18n("Default profile (all Auto providers)")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Default browser profile")

                    Grid {
                        id: defaultBrowserProfileGrid
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: 6
                        rowSpacing: 6

                        Repeater {
                            id: defaultBrowserProfileRepeater
                            model: settingsCard.defaultBrowserProfileOptions.length

                            delegate: Rectangle {
                                id: defaultBpChip
                                required property int index
                                readonly property var opt: settingsCard.defaultBrowserProfileOptions[index] || null
                                readonly property string optId: opt ? String(opt.id || "") : ""
                                readonly property string optLabel: opt ? String(opt.label || "") : ""

                                property bool sel: opt !== null && root.browserProfileValue() === defaultBpChip.optId

                                width: (root.settingsWidth - 28 - 6) / 2
                                height: root.scaledPx(28)
                                radius: 7
                                color: sel ? root.accentTintColor(0.22) : (defaultBpChipMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                                border.width: sel ? 1 : 0
                                border.color: root.accentTintColor(0.4)

                                Text {
                                    id: defaultBpChipLabel
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.leftMargin: 9
                                    anchors.rightMargin: 9
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                                    elide: Text.ElideRight
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(11)
                                    textFormat: Text.PlainText
                                    text: defaultBpChip.optLabel
                                }

                                PlainToolTip {
                                    id: defaultBpChipTip
                                    parent: defaultBpChip
                                    delay: 350
                                    text: defaultBpChip.optLabel
                                    coordinator: settingsPopout.tooltipCoordinator
                                    enabledCondition: defaultBpChip.optId.length > 0 || defaultBpChipLabel.truncated
                                    triggerHovered: defaultBpChipMouse.containsMouse
                                    triggerFocused: defaultBpChipMouse.activeFocus
                                }

                                ActivateArea {
                                    id: defaultBpChipMouse
                                    anchors.fill: parent
                                    busy: root.configSaving
                                    hoverEnabled: true
                                    gridColumns: 2
                                    onActivated: {
                                        if (defaultBpChip.opt && root.browserProfileValue() !== defaultBpChip.optId) {
                                            root.configChangeRequested({
                                                "browserProfile": defaultBpChip.optId
                                            });
                                        }
                                    }
                                    Accessible.role: Accessible.RadioButton
                                    Accessible.name: defaultBpChip.optId === ""
                                        ? i18n("Default browser profile Auto")
                                        : i18n("Default browser profile %1", defaultBpChip.optLabel)
                                    Accessible.checked: parent.sel
                                }
                            }
                        }
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                Text {
                    Layout.fillWidth: true
                    color: root.mutedTextColor(0.65)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(10)
                    wrapMode: Text.WordWrap
                    textFormat: Text.PlainText
                    text: i18n("Provider accounts (up to 5 per provider)")
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Browser profile provider")

                    Row {
                        Layout.fillWidth: true
                        spacing: 6

                        Repeater {
                            model: root.cookieSourceProviderKeys

                            delegate: Rectangle {
                                required property string modelData

                                property bool sel: settingsPopout.profileProvider === modelData
                                property int accountCount: root.providerAccountsFor(modelData).length
                                property bool isCustom: accountCount > 1 || root.cookieSourceFor(modelData) !== "auto"

                                width: (root.settingsWidth - 28 - 12) / 3
                                height: root.scaledPx(28)
                                radius: 7
                                color: sel ? root.tabAccentTintColor(modelData, 0.24) : (bpProvMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                                border.width: sel ? 1 : 0
                                border.color: root.tabAccentTintColor(modelData, 0.45)

                                Row {
                                    anchors.centerIn: parent
                                    spacing: 4

                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: parent.parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                                        font.family: root.uiFont
                                        font.pixelSize: root.scaledPx(11)
                                        textFormat: Text.PlainText
                                        text: root.providerShortLabel(modelData)
                                    }

                                    Rectangle {
                                        visible: parent.parent.isCustom
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: customTagLabel.implicitWidth + 8
                                        height: customTagLabel.implicitHeight + 4
                                        radius: 4
                                        color: root.tabAccentTintColor(modelData, 0.25)

                                        Text {
                                            id: customTagLabel
                                            anchors.centerIn: parent
                                            color: root.primaryTextColor(0.9)
                                            font.family: root.uiFont
                                            font.pixelSize: root.scaledPx(9)
                                            textFormat: Text.PlainText
                                            text: parent.parent.parent.accountCount > 1
                                                ? String(parent.parent.parent.accountCount)
                                                : i18n("Custom")
                                        }
                                    }
                                }

                                ActivateArea {
                                    id: bpProvMouse
                                    anchors.fill: parent
                                    busy: root.configSaving
                                    hoverEnabled: true
                                    onActivated: settingsPopout.profileProvider = modelData
                                    Accessible.role: Accessible.RadioButton
                                    Accessible.name: parent.accountCount > 1
                                        ? i18n("Accounts for %1 (%2)", root.providerShortLabel(modelData), parent.accountCount)
                                        : (parent.isCustom
                                            ? i18n("Accounts for %1 (Custom)", root.providerShortLabel(modelData))
                                            : i18n("Accounts for %1", root.providerShortLabel(modelData)))
                                    Accessible.checked: parent.sel
                                }
                            }
                        }
                    }
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Provider accounts")

                    ColumnLayout {
                        id: accountsListColumn
                        Layout.fillWidth: true
                        spacing: 4

                        Repeater {
                            id: accountsListRepeater
                            model: settingsPopout.providerAccounts()

                            delegate: Rectangle {
                                id: accountListRow
                                required property var modelData

                                property bool isSelected: modelData.id === settingsPopout.effectiveSelectedAccountId()
                                property bool isActive: modelData.id === root.activeAccountIdFor(settingsPopout.profileProvider)
                                property bool canDelete: settingsPopout.providerAccounts().length > 1

                                Layout.fillWidth: true
                                Layout.preferredHeight: root.scaledPx(32)
                                radius: 7
                                color: isSelected
                                    ? root.tabAccentTintColor(settingsPopout.profileProvider, 0.20)
                                    : (accountRowSelectMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                                border.width: isSelected ? 1 : 0
                                border.color: root.tabAccentTintColor(settingsPopout.profileProvider, 0.45)

                                ActivateArea {
                                    id: accountRowSelectMouse
                                    anchors.left: parent.left
                                    anchors.top: parent.top
                                    anchors.bottom: parent.bottom
                                    anchors.right: accountDeleteBtn.visible ? accountDeleteBtn.left : parent.right
                                    busy: root.configSaving
                                    hoverEnabled: true
                                    ringRadius: 7
                                    ringColor: root.tabAccentTintColor(settingsPopout.profileProvider, 0.7)
                                    onActivated: settingsPopout.selectedAccountId = modelData.id
                                    Accessible.role: Accessible.RadioButton
                                    Accessible.name: i18n("%1 (%2)", modelData.label, settingsPopout.accountSourceSummary(modelData))
                                    Accessible.checked: accountListRow.isSelected
                                }

                                RowLayout {
                                    anchors.left: parent.left
                                    anchors.right: accountDeleteBtn.visible ? accountDeleteBtn.left : parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.leftMargin: 9
                                    anchors.rightMargin: 6
                                    spacing: 6

                                    Rectangle {
                                        Layout.preferredWidth: root.scaledPx(6)
                                        Layout.preferredHeight: root.scaledPx(6)
                                        Layout.alignment: Qt.AlignVCenter
                                        radius: root.scaledPx(3)
                                        color: accountListRow.isActive
                                            ? root.tabAccentColor(settingsPopout.profileProvider)
                                            : Qt.rgba(1, 1, 1, 0.2)
                                    }

                                    Text {
                                        Layout.fillWidth: true
                                        Layout.alignment: Qt.AlignVCenter
                                        color: accountListRow.isSelected ? root.primaryTextColor() : root.primaryTextColor(0.82)
                                        elide: Text.ElideRight
                                        font.family: root.uiFont
                                        font.pixelSize: root.scaledPx(11)
                                        font.weight: accountListRow.isSelected ? Font.DemiBold : Font.Normal
                                        textFormat: Text.PlainText
                                        text: modelData.label
                                    }

                                    Text {
                                        Layout.alignment: Qt.AlignVCenter
                                        color: root.mutedTextColor(0.65)
                                        font.family: root.uiFont
                                        font.pixelSize: root.scaledPx(10)
                                        elide: Text.ElideRight
                                        textFormat: Text.PlainText
                                        text: settingsPopout.accountSourceSummary(modelData)
                                    }
                                }

                                Item {
                                    id: accountDeleteBtn
                                    visible: accountListRow.canDelete
                                    anchors.right: parent.right
                                    anchors.rightMargin: 4
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: root.scaledPx(24)
                                    height: root.scaledPx(24)

                                    Rectangle {
                                        anchors.fill: parent
                                        radius: 5
                                        color: accountDeleteMouse.containsMouse ? Qt.rgba(0.95, 0.35, 0.35, 0.24) : "transparent"
                                    }

                                    Kirigami.Icon {
                                        anchors.centerIn: parent
                                        width: root.scaledPx(12)
                                        height: root.scaledPx(12)
                                        source: "edit-delete"
                                        isMask: true
                                        color: accountDeleteMouse.containsMouse ? "#ff665d" : root.mutedTextColor(0.65)
                                    }

                                    PlainToolTip {
                                        parent: accountDeleteBtn
                                        delay: 350
                                        text: i18n("Remove account %1", modelData.label)
                                        coordinator: settingsPopout.tooltipCoordinator
                                        enabledCondition: accountDeleteBtn.visible
                                        triggerHovered: accountDeleteMouse.containsMouse
                                        triggerFocused: accountDeleteMouse.activeFocus
                                    }

                                    ActivateArea {
                                        id: accountDeleteMouse
                                        anchors.fill: parent
                                        busy: root.configSaving
                                        hoverEnabled: true
                                        ringRadius: 5
                                        ringColor: "#ff665d"
                                        onActivated: settingsPopout.deleteProviderAccount(modelData.id)
                                        Accessible.role: Accessible.Button
                                        Accessible.name: i18n("Remove account %1", modelData.label)
                                    }
                                }
                            }
                        }
                    }
                }

                OptionChip {
                    id: addAccountButton
                    visible: settingsPopout.providerAccounts().length < UIHelpers.MAX_ACCOUNTS_PER_PROVIDER
                    Layout.fillWidth: true
                    Layout.preferredHeight: root.scaledPx(26)
                    chipHeight: root.scaledPx(26)
                    labelPixelSize: root.scaledPx(11)
                    label: i18n("+ Add account")
                    accessibleRole: Accessible.Button
                    accessibleName: i18n("Add account for %1", root.providerShortLabel(settingsPopout.profileProvider))
                    accessibleDescription: i18n("Add another tracked account for %1 (maximum 5)", root.providerShortLabel(settingsPopout.profileProvider))
                    accessibleChecked: false
                    onActivated: settingsPopout.addProviderAccount()
                }

                RowLayout {
                    id: accountRenameRow
                    Layout.fillWidth: true
                    spacing: 6

                    AccessibleTextField {
                        id: accountLabelField
                        Layout.fillWidth: true
                        Layout.preferredHeight: root.scaledPx(28)
                        textScale: root.textScale
                        textColor: root.primaryTextColor()
                        fontFamily: root.uiFont
                        fontPixelSize: root.scaledPx(11)
                        text: settingsPopout.selectedAccount().label || ""
                        placeholderText: i18n("Account label (e.g. Work, Personal)")
                        placeholderColor: root.mutedTextColor(0.55)
                        borderColor: Qt.rgba(1, 1, 1, 0.14)
                        accessibleName: i18n("Account label for %1", root.providerShortLabel(settingsPopout.profileProvider))
                        accessibleDescription: i18n("Edit the display label for the selected account")
                        onAccepted: settingsPopout.renameSelectedAccount()
                    }

                    OptionChip {
                        id: accountRenameSaveButton
                        Layout.preferredWidth: root.scaledPx(62)
                        Layout.preferredHeight: root.scaledPx(28)
                        chipHeight: root.scaledPx(28)
                        labelPixelSize: root.scaledPx(11)
                        label: i18n("Rename")
                        accessibleRole: Accessible.Button
                        accessibleName: i18n("Rename selected account")
                        accessibleChecked: false
                        onActivated: settingsPopout.renameSelectedAccount()
                    }
                }

                Text {
                    Layout.fillWidth: true
                    color: root.mutedTextColor(0.65)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(10)
                    wrapMode: Text.WordWrap
                    textFormat: Text.PlainText
                    text: i18n("Cookie source for %1", settingsPopout.selectedAccount().label || i18n("Default"))
                }

                AccessibleRadioGroup {
                    accessibleName: i18n("Browser profile selection")

                    Grid {
                        id: browserProfileGrid
                        Layout.fillWidth: true
                        columns: 2
                        columnSpacing: 6
                        rowSpacing: 6

                        Repeater {
                            id: browserProfileRepeater
                            model: settingsCard.advancedProfileOptions.length

                            delegate: Rectangle {
                                id: bpChip
                                required property int index
                                readonly property var opt: settingsCard.advancedProfileOptions[index] || null
                                readonly property string optLabel: opt ? String(opt.label || "") : ""
                                readonly property bool isAuto: !!(opt && opt.auto)
                                readonly property bool isManual: !!(opt && opt.manual)

                                property bool sel: settingsPopout.isProfileOptionSelected(bpChip.opt)

                                function takeFocus() {
                                    bpChipMouse.forceActiveFocus(Qt.OtherFocusReason);
                                }

                                width: (root.settingsWidth - 28 - 6) / 2
                                height: root.scaledPx(28)
                                radius: 7
                                color: sel ? root.tabAccentTintColor(settingsPopout.profileProvider, 0.24) : (bpChipMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                                border.width: sel ? 1 : 0
                                border.color: root.tabAccentTintColor(settingsPopout.profileProvider, 0.45)

                                Text {
                                    id: bpChipLabel
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.leftMargin: 9
                                    anchors.rightMargin: 9
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                                    elide: Text.ElideRight
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(11)
                                    textFormat: Text.PlainText
                                    text: bpChip.optLabel
                                }

                                PlainToolTip {
                                    id: bpChipTip
                                    parent: bpChip
                                    delay: 350
                                    text: bpChip.optLabel
                                    coordinator: settingsPopout.tooltipCoordinator
                                    enabledCondition: (bpChip.opt !== null && !bpChip.isAuto && !bpChip.isManual) || bpChipLabel.truncated
                                    triggerHovered: bpChipMouse.containsMouse
                                    triggerFocused: bpChipMouse.activeFocus
                                }

                                ActivateArea {
                                    id: bpChipMouse
                                    anchors.fill: parent
                                    busy: root.configSaving
                                    hoverEnabled: true
                                    gridColumns: 2
                                    onActivated: {
                                        const entry = bpChip.opt;
                                        if (!entry)
                                            return;
                                        if (entry.manual) {
                                            const curAcct = settingsPopout.selectedAccount();
                                            const st = root.manualCookieStatusForAccount(
                                                settingsPopout.profileProvider,
                                                settingsPopout.effectiveSelectedAccountId()
                                            );
                                            if ((!curAcct || curAcct.sourceMode !== "manual") && st && st.configured)
                                                settingsPopout.setSelectedAccountSource("manual", "", "");
                                            settingsPopout.startManualCookieEdit();
                                        } else if (entry.auto) {
                                            settingsPopout.cancelManualCookieEdit(false);
                                            settingsPopout.setSelectedAccountSource("auto", "", "");
                                        } else {
                                            settingsPopout.cancelManualCookieEdit(false);
                                            settingsPopout.setSelectedAccountSource(
                                                "profile",
                                                entry.browser,
                                                entry.profile
                                            );
                                        }
                                    }
                                    Accessible.role: Accessible.RadioButton
                                    Accessible.name: bpChip.isAuto
                                        ? (root.browserProfileValue().length > 0
                                            ? i18n("Default browser profile (%1) for %2", root.browserProfileDisplayLabel(root.browserProfileValue()), root.providerShortLabel(settingsPopout.profileProvider))
                                            : i18n("Auto browser profile for %1", root.providerShortLabel(settingsPopout.profileProvider)))
                                        : (bpChip.isManual
                                            ? i18n("Manual cookie header for %1", root.providerShortLabel(settingsPopout.profileProvider))
                                            : i18n("Use %1 for %2", bpChip.optLabel, root.providerShortLabel(settingsPopout.profileProvider)))
                                    Accessible.checked: parent.sel
                                }
                            }
                        }
                    }
                }

                ColumnLayout {
                    id: manualCookieEditor

                    visible: settingsPopout.manualCookieEditing
                        || (settingsPopout.selectedAccount() && settingsPopout.selectedAccount().sourceMode === "manual")
                    Layout.fillWidth: true
                    spacing: 6

                    Text {
                        id: manualCookieStatusText
                        Layout.fillWidth: true
                        color: root.mutedTextColor(0.65)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: settingsPopout.manualCookieStatusLabel()
                    }

                    AccessibleTextField {
                        id: manualCookieField

                        Layout.fillWidth: true
                        Layout.preferredHeight: root.scaledPx(30)
                        textScale: root.textScale
                        echoMode: TextInput.Password
                        textColor: root.primaryTextColor()
                        fontFamily: root.uiFont
                        fontPixelSize: root.scaledPx(12)
                        placeholderText: i18n("Paste Cookie header (name=value; …)")
                        placeholderColor: root.mutedTextColor(0.55)
                        borderColor: settingsPopout.manualCookieError.length > 0 ? "#ff665d" : Qt.rgba(1, 1, 1, 0.14)
                        accessibleName: i18n("Manual cookie header for %1", root.providerShortLabel(settingsPopout.profileProvider))
                        accessibleDescription: i18n("Paste a browser Cookie header or import from clipboard. Input is masked and stored privately.")
                        errorText: settingsPopout.manualCookieError
                        onTextEdited: settingsPopout.manualCookieError = ""
                        onAccepted: settingsPopout.saveManualCookie()
                        Keys.onEscapePressed: (event) => {
                            if (settingsPopout.manualCookieEditing
                                || manualCookieField.text.length > 0
                                || settingsPopout.manualCookieError.length > 0) {
                                settingsPopout.cancelManualCookieEdit(true);
                                event.accepted = true;
                            } else {
                                event.accepted = false;
                            }
                        }
                    }

                    OptionChip {
                        id: manualCookieImportButton
                        Layout.fillWidth: true
                        Layout.preferredHeight: root.scaledPx(28)
                        chipHeight: root.scaledPx(28)
                        label: i18n("Import from clipboard")
                        accessibleRole: Accessible.Button
                        accessibleName: i18n("Import cookie header from clipboard for %1", root.providerShortLabel(settingsPopout.profileProvider))
                        accessibleDescription: i18n("Read the Cookie header from the system clipboard and save it")
                        accessibleChecked: false
                        onActivated: settingsPopout.importManualCookieFromClipboard()
                    }

                    RowLayout {
                        id: manualCookieActionsRow
                        Layout.fillWidth: true
                        spacing: 6

                        OptionChip {
                            id: manualCookieSaveButton
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(28)
                            chipHeight: root.scaledPx(28)
                            label: i18n("Save")
                            selected: true
                            activeColor: root.tabAccentTintColor(settingsPopout.profileProvider, 0.28)
                            activeBorderColor: root.tabAccentTintColor(settingsPopout.profileProvider, 0.55)
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Save manual cookie header for %1", root.providerShortLabel(settingsPopout.profileProvider))
                            accessibleDescription: i18n("Validate and save the entered Cookie header")
                            accessibleChecked: false
                            onActivated: settingsPopout.saveManualCookie()
                        }

                        OptionChip {
                            id: manualCookieCancelButton
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(28)
                            chipHeight: root.scaledPx(28)
                            label: i18n("Cancel")
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Cancel manual cookie edit for %1", root.providerShortLabel(settingsPopout.profileProvider))
                            accessibleDescription: i18n("Discard unsaved input and exit manual cookie edit mode")
                            accessibleChecked: false
                            onActivated: settingsPopout.cancelManualCookieEdit(true)
                        }

                        OptionChip {
                            id: manualCookieClearButton
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(28)
                            chipHeight: root.scaledPx(28)
                            label: i18n("Clear")
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Clear manual cookie header for %1", root.providerShortLabel(settingsPopout.profileProvider))
                            accessibleDescription: i18n("Delete the saved manual Cookie header and return to Auto")
                            accessibleChecked: false
                            onActivated: settingsPopout.clearManualCookie()
                        }
                    }

                    RowLayout {
                        id: manualCookieErrorRow
                        visible: manualCookieEditor.visible && settingsPopout.manualCookieError.length > 0
                        Layout.fillWidth: true
                        spacing: 8

                        AccessibleAlertText {
                            id: manualCookieErrorText
                            visible: manualCookieEditor.visible && settingsPopout.manualCookieError.length > 0
                            Layout.fillWidth: true
                            color: "#ff665d"
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(10)
                            wrapMode: Text.WordWrap
                            textFormat: Text.PlainText
                            text: settingsPopout.manualCookieError
                        }

                        OptionChip {
                            id: manualCookieRetryButton
                            visible: settingsPopout.lastManualCookieAction.length > 0
                            Layout.preferredWidth: root.scaledPx(52)
                            Layout.preferredHeight: root.scaledPx(24)
                            chipHeight: root.scaledPx(24)
                            labelPixelSize: root.scaledPx(10)
                            label: i18n("Retry")
                            selected: true
                            activeColor: Qt.rgba(147 / 255, 0, 10 / 255, 0.45)
                            activeBorderColor: Qt.rgba(242 / 255, 95 / 255, 108 / 255, 0.6)
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Retry manual cookie action for %1", root.providerShortLabel(settingsPopout.profileProvider))
                            accessibleDescription: i18n("Retry the failed manual cookie request")
                            accessibleChecked: false
                            onActivated: settingsPopout.retryManualCookieAction()
                        }
                    }

                    Text {
                        id: manualCookieAutoNote
                        Layout.fillWidth: true
                        color: root.mutedTextColor(0.6)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        wrapMode: Text.WordWrap
                        textFormat: Text.PlainText
                        text: i18n("Switching to Auto keeps your saved cookie. Use Clear to delete it.")
                    }
                }

                Text {
                    id: browserProfilesCaption
                    Layout.fillWidth: true
                    color: root.mutedTextColor(0.55)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(10)
                    wrapMode: Text.WordWrap
                    textFormat: Text.PlainText
                    text: root.browserProfileCaption()
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- OpenRouter API key (stored at mode 0600) ------------------
                ColumnLayout {
                    id: openrouterKeySection
                    Layout.fillWidth: true
                    spacing: 6

                    Text {
                        Layout.fillWidth: true
                        color: root.primaryTextColor()
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(11)
                        font.weight: Font.Medium
                        text: i18n("OpenRouter API key")
                    }

                    Text {
                        id: openrouterKeyStatusText
                        Layout.fillWidth: true
                        color: root.mutedTextColor(0.65)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: settingsPopout.openrouterKeyStatusLabel()
                    }

                    AccessibleTextField {
                        id: openrouterKeyField
                        Layout.fillWidth: true
                        Layout.preferredHeight: root.scaledPx(30)
                        textScale: root.textScale
                        echoMode: TextInput.Password
                        textColor: root.primaryTextColor()
                        fontFamily: root.uiFont
                        fontPixelSize: root.scaledPx(12)
                        placeholderText: i18n("Paste OpenRouter API key (sk-or-…)")
                        placeholderColor: root.mutedTextColor(0.55)
                        borderColor: settingsPopout.openrouterKeyError.length > 0 ? "#ff665d" : Qt.rgba(1, 1, 1, 0.14)
                        accessibleName: i18n("OpenRouter API key")
                        accessibleDescription: i18n("Enter an OpenRouter API key to monitor credit balance and key limits. Stored privately at mode 0600.")
                        errorText: settingsPopout.openrouterKeyError
                        onTextEdited: settingsPopout.openrouterKeyError = ""
                        onAccepted: settingsPopout.saveOpenRouterKey()
                    }

                    RowLayout {
                        id: openrouterKeyActionsRow
                        Layout.fillWidth: true
                        spacing: 6

                        OptionChip {
                            id: openrouterKeySaveButton
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(28)
                            chipHeight: root.scaledPx(28)
                            label: i18n("Save")
                            selected: true
                            activeColor: root.tabAccentTintColor("openrouter", 0.28)
                            activeBorderColor: root.tabAccentTintColor("openrouter", 0.55)
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Save OpenRouter API key")
                            accessibleDescription: i18n("Validate and save the OpenRouter API key to a private 0600 file")
                            accessibleChecked: false
                            onActivated: settingsPopout.saveOpenRouterKey()
                        }

                        OptionChip {
                            id: openrouterKeyClearButton
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(28)
                            chipHeight: root.scaledPx(28)
                            label: i18n("Clear")
                            accessibleRole: Accessible.Button
                            accessibleName: i18n("Clear OpenRouter API key")
                            accessibleDescription: i18n("Delete the saved OpenRouter API key file")
                            accessibleChecked: false
                            onActivated: settingsPopout.clearOpenRouterKey()
                        }
                    }

                    AccessibleAlertText {
                        id: openrouterKeyErrorText
                        visible: settingsPopout.openrouterKeyError.length > 0
                        Layout.fillWidth: true
                        color: "#ff665d"
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        wrapMode: Text.WordWrap
                        textFormat: Text.PlainText
                        text: settingsPopout.openrouterKeyError
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Claude Code sign-in fallback (off by default) --------------
                ColumnLayout {
                    id: signInFallbackSection
                    readonly property bool activeForSource: root.providerSourceValue("claude") === "auto"

                    Layout.fillWidth: true
                    spacing: 4
                    opacity: activeForSource ? 1.0 : 0.45

                    ToggleRow {
                        id: signInToggle

                        label: i18n("Claude Code sign-in fallback")
                        checked: root.claudeSignInFallbackValue()
                        controlEnabled: signInFallbackSection.activeForSource
                        onActivated: {
                            if (!signInFallbackSection.activeForSource)
                                return;
                            root.configChangeRequested({
                                "claudeSignInFallback": !signInToggle.checked
                            });
                        }
                    }

                    Text {
                        Layout.fillWidth: true
                        color: root.mutedTextColor(0.55)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        wrapMode: Text.WordWrap
                        textFormat: Text.PlainText
                        text: signInFallbackSection.activeForSource
                            ? i18n("When Claude is on Auto and the browser route has no reading, ask Anthropic's usage endpoint with the access token Claude Code keeps on this computer. Anthropic's terms limit plan sign-in to its own apps, so this is off unless you turn it on.")
                            : i18n("Only applies when Claude is on Auto.")
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Read-only integrations -------------------------------------
                SectionHeader {
                    text: i18n("INTEGRATIONS")
                }

                ColumnLayout {
                    id: integrationsSection
                    Layout.fillWidth: true
                    spacing: 6

                    Repeater {
                        model: [
                            { "key": "claudeStatusline", "title": i18n("Claude Code statusLine") },
                            { "key": "antigravityCliStatusline", "title": i18n("Antigravity CLI statusLine") },
                            { "key": "mcpServer", "title": i18n("TallyBar MCP server") }
                        ]

                        delegate: Rectangle {
                            id: hookCard
                            required property var modelData
                            readonly property var info: root.integrationInfo(modelData.key)
                            readonly property string hookStatus: (info && typeof info.status === "string") ? info.status : "not-configured"

                            Layout.fillWidth: true
                            implicitHeight: hookColumn.implicitHeight + 14
                            radius: 7
                            color: Qt.rgba(1, 1, 1, 0.04)
                            border.width: 1
                            border.color: Qt.rgba(1, 1, 1, 0.08)

                            ColumnLayout {
                                id: hookColumn
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.top: parent.top
                                anchors.margins: 7
                                spacing: 5

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    Text {
                                        Layout.fillWidth: true
                                        elide: Text.ElideRight
                                        color: root.primaryTextColor(0.9)
                                        font.family: root.uiFont
                                        font.pixelSize: root.scaledPx(11)
                                        font.weight: Font.Medium
                                        textFormat: Text.PlainText
                                        text: hookCard.modelData.title
                                    }

                                    Text {
                                        color: settingsPopout.integrationStatusColor(hookCard.hookStatus)
                                        font.family: root.uiFont
                                        font.pixelSize: root.scaledPx(10)
                                        font.weight: Font.DemiBold
                                        textFormat: Text.PlainText
                                        text: settingsPopout.integrationStatusLabel(hookCard.hookStatus)
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    Text {
                                        Layout.fillWidth: true
                                        elide: Text.ElideMiddle
                                        color: root.mutedTextColor(0.58)
                                        font.family: root.uiFont
                                        font.pixelSize: root.scaledPx(10)
                                        textFormat: Text.PlainText
                                        text: settingsPopout.integrationSettingsPath(hookCard.modelData.key)
                                    }

                                    OptionChip {
                                        id: copySnippetChip
                                        Layout.preferredWidth: root.scaledPx(92)
                                        Layout.preferredHeight: root.scaledPx(26)
                                        chipHeight: root.scaledPx(26)
                                        labelPixelSize: root.scaledPx(10)
                                        elideLabel: true
                                        label: settingsPopout.copiedIntegrationKey === hookCard.modelData.key
                                            ? i18n("Copied")
                                            : i18n("Copy snippet")
                                        selected: settingsPopout.copiedIntegrationKey === hookCard.modelData.key
                                        accessibleRole: Accessible.Button
                                        accessibleName: i18n("%1, %2", copySnippetChip.label, hookCard.modelData.title)
                                        accessibleDescription: i18n("Copy %1 setup snippet", hookCard.modelData.title)
                                        accessibleChecked: false
                                        onActivated: settingsPopout.copyIntegrationSnippet(
                                            hookCard.modelData.key,
                                            settingsPopout.integrationSnippet(hookCard.modelData.key)
                                        )
                                    }
                                }
                            }
                        }
                    }

                    Text {
                        Layout.fillWidth: true
                        color: root.mutedTextColor(0.55)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        wrapMode: Text.WordWrap
                        text: i18n("Read-only status. Paste the copied JSON into the external settings file; TallyBar never edits files outside ~/.tallybar.")
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Keyboard shortcuts -----------------------------------------
                SectionHeader {
                    text: i18n("KEYBOARD SHORTCUTS")
                }

                ColumnLayout {
                    id: keyboardShortcutsSection

                    Layout.fillWidth: true
                    spacing: 6

                    Repeater {
                        model: [{
                            "keys": i18n("Alt+1-9"),
                            "action": i18n("Switch provider")
                        }, {
                            "keys": i18n("Left / Right"),
                            "action": i18n("Step tabs")
                        }, {
                            "keys": i18n("Ctrl+R / F5"),
                            "action": i18n("Refresh data")
                        }, {
                            "keys": i18n("Ctrl+,"),
                            "action": i18n("Toggle settings")
                        }, {
                            "keys": i18n("Esc"),
                            "action": i18n("Close flyout or panel")
                        }]

                        delegate: RowLayout {
                            id: shortcutLegendRow

                            required property var modelData

                            Layout.fillWidth: true
                            spacing: 8

                            Rectangle {
                                Layout.preferredWidth: Math.max(root.scaledPx(32), Math.ceil(shortcutKeyLabel.implicitWidth) + 12)
                                Layout.preferredHeight: root.scaledPx(20)
                                radius: 5
                                color: Qt.rgba(1, 1, 1, 0.06)
                                border.width: 1
                                border.color: Qt.rgba(1, 1, 1, 0.12)

                                Text {
                                    id: shortcutKeyLabel

                                    anchors.centerIn: parent
                                    color: root.primaryTextColor(0.86)
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(10)
                                    font.weight: Font.Medium
                                    textFormat: Text.PlainText
                                    text: shortcutLegendRow.modelData.keys
                                }
                            }

                            Text {
                                Layout.fillWidth: true
                                color: root.primaryTextColor(0.84)
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: Font.Normal
                                horizontalAlignment: Text.AlignRight
                                textFormat: Text.PlainText
                                text: shortcutLegendRow.modelData.action
                            }
                        }
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.12)
                }

                // --- Diagnostics -----------------------------------------------
                SectionHeader {
                    text: i18n("DIAGNOSTICS")
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: root.scaledPx(30)
                    radius: 7
                    color: diagCopyMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.06)
                    border.width: 1
                    border.color: Qt.rgba(1, 1, 1, 0.12)

                    Text {
                        anchors.centerIn: parent
                        color: root.copiedFeedbackKey === "diagnostics" ? root.accentTextColor(6.6) : root.primaryTextColor(0.88)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(11)
                        font.weight: Font.Medium
                        textFormat: Text.PlainText
                        text: root.copiedFeedbackKey === "diagnostics" ? i18n("Copied") : i18n("Copy diagnostics JSON")
                    }

                    ActivateArea {
                        id: diagCopyMouse
                        anchors.fill: parent
                        ringRadius: 7
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onActivated: root.copyDiagnosticsJson()
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Copy diagnostics JSON")
                    }
                }
            }
        }
        }

        // A sibling of the Flickable, not a child: children land in its contentItem and
        // would scroll away with the content. Subtle overlay scrollbar: visible at rest
        // whenever overflow makes the view interactive (e.g. high DPI scaling), brightening
        // on scroll or hover.
        OverlayScrollBar {
            flickable: settingsScroller
            hovered: settingsHover.hovered
            restingOpacity: 0.35
        }
    }
}
