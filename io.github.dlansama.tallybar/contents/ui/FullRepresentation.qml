import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "lib/format.js" as Fmt
import "lib/ui_helpers.js" as UIHelpers
import "lib/popout_helpers.js" as PopoutHelpers
import "components"

Item {
    id: root
    focus: true

    // Alias for passing this item into child components and delegates: binding `root: root`
    // triggers qmllint's [id-shadows-member] warning and inside a delegate resolves to the
    // delegate's own undefined `root` property. → tests/test_qml_render.py
    readonly property Item host: root
    readonly property alias tooltipCoordinator: tooltipRegistry

    TooltipCoordinator {
        id: tooltipRegistry
    }

    property var telemetry: ({
    })
    property var chartHistory: ({
    })
    property bool chartHistoryLoading: false
    property string chartHistoryError: ""
    property string selectedProvider: "claude"
    property bool verticalPanel: false
    property bool loading: false
    property string refreshingProvider: ""
    property string lastError: ""
    // True once a live fetch has painted (mirrors main.qml's liveLoaded). When false the
    // body is showing the cold-start cache, so the subtitle prefixes "Cached · ".
    property bool liveLoaded: false
    property bool configSaving: false
    property bool configRetrying: false
    property string configError: ""
    property string manualCookieError: ""
    property string manualCookieErrorProvider: ""
    property int manualCookieSuccessSeq: 0
    property string openrouterKeyError: ""
    property int openrouterKeySuccessSeq: 0
    property string notifyError: ""

    // Clear optimistic interval selection whenever a save finishes (success, failure, or
    // configWatchdog timeout) so a failed write never wedges pendingRefreshInterval.
    onConfigSavingChanged: {
        if (!root.configSaving)
            root.pendingRefreshInterval = 0;
    }

    // Re-open the settings popout when a fresh save error arrives ONLY while the main
    // popup is actually expanded and visible — never pop a stray window over other desktop
    // windows after the user closed the popup. If the popup was closed, degradedText()
    // surfaces a one-line save error notice when it next opens, and Settings keeps showing
    // root.configError until the next save succeeds.
    onConfigErrorChanged: {
        if (root.configError.length > 0) {
            root.pendingRefreshInterval = 0;
            if (root.hostExpanded && root.visible) {
                root.settingsTargetSection = "";
                root.settingsOpenedByKeyboard = false;
                root.settingsDrawerOpen = true;
            }
        }
    }
    property var tabs: ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode"]
    property var screenGeometry: null
    property bool hostExpanded: true
    property bool costDrawerOpen: false
    property bool settingsDrawerOpen: false
    property bool accountMenuOpen: false
    property bool allAiExpanded: false
    property bool degradedBannerExpanded: false
    property string copiedFeedbackKey: ""
    // The item that had keyboard focus when Settings opened; SettingsPopout refocuses it on close.
    property Item settingsOpener: null
    property bool settingsOpenedByKeyboard: false
    // Optional section target (e.g. "browserProfiles") consumed by SettingsPopout on open.
    property string settingsTargetSection: ""
    // The item that had keyboard focus when CostPopout opened; CostPopout refocuses it on close.
    property Item costOpener: null
    property bool costOpenedByKeyboard: false
    // False until a key is used in the main popup: ActivateArea hides its focus ring and
    // focus tooltips after mouse clicks so they don't linger on clicked controls.
    property bool keyNavigating: false
    property bool pendingTabFocusFromShortcut: false

    // Shared off-screen clipboard helper (QML has no direct clipboard API; mirrors CostPopout.qml).
    TextEdit {
        id: clipboardHelper
        visible: false
        width: 0
        height: 0
    }

    Timer {
        id: copiedFeedbackTimer
        interval: 1500
        onTriggered: root.copiedFeedbackKey = ""
    }

    function copyToClipboard(text, feedbackKey) {
        const s = String(text || "");
        if (s.length === 0)
            return false;
        clipboardHelper.text = s;
        clipboardHelper.selectAll();
        clipboardHelper.copy();
        clipboardHelper.deselect();
        if (feedbackKey) {
            root.copiedFeedbackKey = String(feedbackKey);
            copiedFeedbackTimer.restart();
        }
        return true;
    }

    function diagnosticsJsonText() {
        const payload = UIHelpers.buildDiagnosticsPayload(
            root.telemetry, root.lastError, root.configError, root.selectedProvider);
        return JSON.stringify(payload, null, 2);
    }

    function copyDiagnosticsJson() {
        return root.copyToClipboard(root.diagnosticsJsonText(), "diagnostics");
    }

    onLastErrorChanged: {
        if (root.degradedText().length === 0)
            root.degradedBannerExpanded = false;
    }
    // Set by the host (the panel's right-click "Settings" action) to ask for the Settings view;
    // answered with settingsRequestHandled once the popup is showing.
    property bool settingsRequested: false
    property bool settingsScrollToStatusLine: false
    property string costGraphMode: "week"
    property string costBreakdownTab: "models"
    property string costHistoryDate: ""
    property bool costHistoryLoading: false
    property string costHistoryError: ""
    property var costHistoryData: null
    property bool _historyStepPending: false
    // QML font.family takes a single family name (not a CSS fallback stack), so
    // resolve to the first installed family from an Apple-first preference list via Fmt.pickFont.
    // SF Pro Text/Display mirror macOS's optical-size split (body vs. headings).
    readonly property var availableFonts: Qt.fontFamilies()
    readonly property string uiFont: Fmt.pickFont(root.availableFonts, ["SF Pro Text", "SF Pro", "Inter", "Roboto", "Noto Sans"])
    readonly property string displayFont: Fmt.pickFont(root.availableFonts, ["SF Pro Display", "SF Pro", "Inter", "Roboto", "Noto Sans"])
    FontMetrics {
        id: systemFontMetrics
    }
    readonly property real textScale: Fmt.textScale(
        Qt.application.font.pointSize,
        Qt.application.font.pixelSize > 0 ? Qt.application.font.pixelSize : systemFontMetrics.font.pixelSize)
    function scaledPx(basePx) {
        return Fmt.scaledPx(basePx, root.textScale);
    }
    readonly property real availableScreenWidth: screenGeometry && Number(screenGeometry.width) > 0 ? Number(screenGeometry.width) : Number(Screen.width || 1280)
    readonly property real availableScreenHeight: screenGeometry && Number(screenGeometry.height) > 0 ? Number(screenGeometry.height) : Number(Screen.height || 760)
    readonly property real settingsWidth: Math.min(Math.max(390, root.availableScreenWidth - 48), root.scaledPx(390))
    readonly property real contentWidth: Math.min(Math.max(380, root.availableScreenWidth - 48), root.scaledPx(380))
    readonly property real drawerWidth: Math.min(Math.max(312, root.availableScreenWidth - 48), root.scaledPx(312))
    // WCAG 2.2 SC 2.5.8 minimum interactive pointer target size (24x24 px). → tests/test_qml_render.py::test_popout_close_buttons_and_toggles_meet_minimum_target_size
    readonly property int minPointerTargetSize: 24
    // The cost popout sizes to its footer content (chartArea is fixed at 150) so a sparse
    // provider (no burn rate, no per-model data — e.g. Gemini web) doesn't leave dead glass.
    // Per-section pixel heights of the cost-popout footer, shared by the footer rows
    // themselves AND drawerHeightFor()'s deterministic height mirror so the two cannot drift
    // (the same metricsBodyHeight() mirror foot-gun CLAUDE.md documents — but with a single
    // source of truth here). A row contributes its preferredHeight + the footer ColumnLayout
    // spacing (5). Change a row's height in ONE place and both the row and the mirror follow.
    readonly property int costFooterSpacing: root.scaledPx(5)
    readonly property int costSummaryRowHeight: root.scaledPx(18)
    readonly property int costHistoryNoteHeight: root.scaledPx(14)
    readonly property int costActiveBlockRowHeight: root.scaledPx(47)
    readonly property int costBurnRowHeight: root.scaledPx(18)
    readonly property int costBudgetPaceRowHeight: root.scaledPx(18)
    readonly property int costModelRowHeight: root.scaledPx(16)
    readonly property int costTypeRowHeight: root.scaledPx(16)
    // Header + tabs + chart + the three Today/7d/30d rows.
    readonly property int costDrawerBaseHeight: root.scaledPx(360)
    // Period navigation + Copy CSV control row below the Day/Week/Month tabs, mirrored in drawerHeightFor().
    readonly property int costPeriodControlHeight: root.scaledPx(26)
    // Weekday header row above the Month calendar grid, mirrored in drawerHeightFor().
    readonly property int costMonthHeaderHeight: root.scaledPx(18)
    // Day-mode hour-stepper bar below chartArea (mirrored in drawerHeightFor()).
    readonly property int costHourControlHeight: root.scaledPx(28)
    // The estimate note under the footer: its height plus the column spacing (10) above it.
    readonly property int costEstimateNoteHeight: root.scaledPx(14)
    // "BY TYPE": separator (3 top margin + 1 + 5 spacing) plus the header.
    readonly property int costTypeSeparatorHeight: root.scaledPx(9)
    readonly property int costTypeHeaderHeight: root.scaledPx(19)
    // "TOP MODELS": separator plus the header.
    readonly property int costModelSeparatorHeight: root.scaledPx(6)
    readonly property int costModelHeaderHeight: Math.max(root.minPointerTargetSize, root.scaledPx(24))
    // Extra-usage section height — single source shared by the section's own
    // Layout.preferredHeight AND metricsBodyHeight()'s mirror, so the two can't drift
    // (the documented foot-gun; the metric rows + cost section are already single-sourced
    // via rowMetricHeight()/costSectionHeight()).
    readonly property int extraUsageBodyHeight: root.scaledPx(86)
    // Single-sourced height for each compact row in the "All" overview tab, shared by
    // OverviewProviderRow's Layout.preferredHeight and metricsBodyHeight().
    readonly property int overviewRowHeight: root.scaledPx(62)
    // Single-sourced chrome heights shared by ProviderTabBar/ProviderHeader and popupChromeFixedHeight.
    readonly property int providerTabBarHeight: root.scaledPx(58)
    readonly property int providerHeaderHeight: root.scaledPx(50)
    readonly property int quickActionStripHeight: root.scaledPx(44)

    property int lastCostModelCount: 0
    readonly property int currentCostModelCount: root.costModelBreakdown().length
    onCurrentCostModelCountChanged: {
        if (!root.costHistoryLoading && root.currentCostModelCount > 0)
            root.lastCostModelCount = root.currentCostModelCount;
    }

    function drawerHeightFor() {
        const cost = root.costSummary() || ({});
        let h = root.costDrawerBaseHeight + root.costPeriodControlHeight + 10 + root.costEstimateNoteHeight + 10;
        if (root.costGraphMode === "month")
            h += root.costMonthHeaderHeight;
        if (root.costGraphMode === "day")
            h += root.costHourControlHeight + 10;
        if (root.isViewingHistory()) {
            // History mode replaces the three Today/7d/30d rows with one selected-period row.
            h -= 2 * (root.costSummaryRowHeight + root.costFooterSpacing);
            if (root.costHistoryProvenanceNote().length > 0)
                h += root.costHistoryNoteHeight + root.costFooterSpacing;
        } else {
            if (root.hasActiveBlock(cost))
                h += root.costActiveBlockRowHeight + root.costFooterSpacing;
            if (Number(cost.burnRatePerDay || 0) > 0)
                h += root.costBurnRowHeight + root.costFooterSpacing;
            if (root.monthlyBudgetValue() > 0)
                h += root.costBudgetPaceRowHeight + root.costFooterSpacing;
            const types = root.costTypeRows(root.costTypePeriod()).length;
            if (types > 0)
                h += root.costTypeSeparatorHeight + root.costTypeHeaderHeight + types * (root.costTypeRowHeight + root.costFooterSpacing);
        }
        const liveModels = root.costModelBreakdown().length;
        const models = (root.costHistoryLoading && liveModels === 0) ? root.lastCostModelCount : liveModels;
        if (models > 0)
            h += root.costModelSeparatorHeight + root.costModelHeaderHeight + models * (root.costModelRowHeight + root.costFooterSpacing);
        return h;
    }
    readonly property real drawerHeight: root.drawerExpanded ? root.drawerHeightFor() : root.costDrawerBaseHeight
    readonly property real drawerGap: 22

    signal providerRequested(string provider)
    signal refreshRequested()
    signal providerRefreshRequested(string provider)
    signal settingsRequestHandled()
    signal closeRequested()
    signal refreshIntervalRequested(real minutes)
    signal configChangeRequested(var changes)
    signal accountSwitchRequested(string provider, string accountId)
    signal manualCookieSaveRequested(string provider, string rawHeader, string accountId)
    signal manualCookieImportRequested(string provider, string accountId)
    signal manualCookieClearRequested(string provider, string accountId)
    signal clearManualCookieErrorRequested()
    signal openRouterKeySaveRequested(string rawKey)
    signal openRouterKeyClearRequested()
    signal clearOpenRouterKeyErrorRequested()
    signal claudeStatusLineActionRequested(string action)
    signal retryConfigWriteRequested()
    signal clearConfigErrorRequested()
    signal clearNotifyErrorRequested()
    signal testNotificationRequested()
    // Request a FOREGROUND refresh (backend run without --background) so a locked
    // KWallet pops its native unlock dialog. main.qml builds the flag conditionally.
    signal unlockWalletRequested()
    signal costHistoryRequested(string provider, string mode, string dateIso)
    signal costHistoryCleared()
    signal chartHistoryRetryRequested()

    function retryLastConfigWrite() {
        if (root.configSaving)
            return ;
        root.retryConfigWriteRequested();
    }

    function clearConfigError() {
        root.clearConfigErrorRequested();
    }

    function clearManualCookieError() {
        root.clearManualCookieErrorRequested();
    }

    function openrouterKeyStatus() {
        const cfg = root.telemetry && root.telemetry.config;
        const st = cfg && cfg.openrouterKeyStatus;
        return (st && typeof st === "object")
            ? st
            : { "configured": false, "source": "", "fileConfigured": false, "updatedAt": "" };
    }

    function clearOpenRouterKeyError() {
        root.clearOpenRouterKeyErrorRequested();
    }

    function clearNotifyError() {
        root.clearNotifyErrorRequested();
    }

    readonly property var refreshIntervalOptions: [1, 2, 5, 15, 30]
    // Optimistic selection so the segmented control updates the instant it is
    // tapped, before the backend round-trip lands a fresh telemetry payload.
    property real pendingRefreshInterval: 0

    function currentRefreshInterval() {
        const cfg = root.telemetry && root.telemetry.config;
        const minutes = cfg ? Number(cfg.refreshIntervalMinutes) : 0;
        return (isFinite(minutes) && minutes > 0) ? minutes : 5;
    }

    function effectiveRefreshInterval() {
        return root.pendingRefreshInterval > 0 ? root.pendingRefreshInterval : root.currentRefreshInterval();
    }

    function selectRefreshInterval(minutes) {
        if (Number(minutes) === root.effectiveRefreshInterval())
            return ;

        root.pendingRefreshInterval = Number(minutes);
        root.refreshIntervalRequested(Number(minutes));
    }

    function isAllView() {
        return root.selectedProvider === "all" && root.overviewProviders().length >= 2;
    }

    function overviewProviders() {
        const source = root.tabs || [];
        return source.length > 0 ? source : UIHelpers.DEFAULT_PROVIDER_KEYS;
    }

    function headerTitleText() {
        return root.isAllView() ? i18n("All Providers") : root.providerData().label;
    }

    function overviewPrimaryLimit(providerKey) {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        return UIHelpers.providerPrimaryLimit(providers[providerKey]);
    }

    function activeKeyringName() {
        const d = root.telemetry && root.telemetry.diagnostics;
        const browser = d && d.browser ? d.browser : null;
        if (!browser)
            return "KWallet";
        const kw = browser.kwallet || ({});
        const ss = browser.secretService || ({});
        const kwStatus = String(kw.status || "");
        const ssStatus = String(ss.status || "");
        if (kwStatus === "ok" && ssStatus === "ok")
            return i18n("KWallet / Secret Service");
        if (ssStatus === "ok" && kwStatus !== "ok")
            return "Secret Service";
        if (kwStatus === "ok" && ssStatus !== "ok")
            return "KWallet";
        const kwLocked = kwStatus === "wallet-locked" || kwStatus === "wallet-state-unknown";
        const ssLocked = ssStatus === "wallet-locked" || ssStatus === "wallet-state-unknown";
        if (kwLocked && ssLocked)
            return i18n("KWallet / Secret Service");
        if (ssLocked)
            return "Secret Service";
        if (kwLocked)
            return "KWallet";
        if (browser.activeKeyring && String(browser.activeKeyring).length > 0)
            return String(browser.activeKeyring);
        if (root.isSecretServiceKeyring())
            return "Secret Service";
        return "KWallet";
    }

    function keyringLockStatus() {
        const d = root.telemetry && root.telemetry.diagnostics;
        const browser = d && d.browser ? d.browser : null;
        if (!browser)
            return "";
        const kw = browser.kwallet && browser.kwallet.status ? String(browser.kwallet.status) : "";
        const ss = browser.secretService && browser.secretService.status ? String(browser.secretService.status) : "";
        const kr = browser.keyring && browser.keyring.status ? String(browser.keyring.status) : "";
        if (kw === "ok" || ss === "ok" || kr === "ok")
            return "";
        if (kw === "wallet-locked" || ss === "wallet-locked" || kr === "wallet-locked")
            return "wallet-locked";
        if (kw === "wallet-state-unknown" || ss === "wallet-state-unknown" || kr === "wallet-state-unknown")
            return "wallet-state-unknown";
        return "";
    }

    function localizedLimitLabel(limit) {
        return UIHelpers.localizedLimitLabel(limit, undefined, i18n);
    }

    function localizedLimitSublabel(limit) {
        return UIHelpers.localizedLimitSublabel(limit, undefined, i18n);
    }

    function localizedMessageKey(providerKey, p) {
        return UIHelpers.localizedMessageKey(
            providerKey,
            p ? p.messageKey : "",
            p ? p.label : "",
            i18n,
            { secretServiceKeyring: Boolean(root.isSecretServiceKeyring && root.isSecretServiceKeyring()) }
        );
    }

    function overviewStatusCue(providerKey) {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        const p = providers[providerKey] || ({});
        const s = String(p.status || "");
        if (root.loading && (s === "" || s === "ok" || s === "loading"))
            return i18n("Refreshing…");
        const label = UIHelpers.localizedStatusLabel(
            s,
            { keyringName: root.activeKeyringName(), detailedCookieError: true },
            i18n
        );
        if (label.length > 0)
            return label;
        return root.localizedMessageKey(providerKey, p) || String(p.message || "") || i18n("No usage data");
    }

    function providerData() {
        if (root.isAllView()) {
            return {
                "label": i18n("All Providers"),
                "limits": [],
                "status": "ok",
                "source": "all"
            };
        }
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({
        });
        return providers[root.selectedProvider] || {
            "label": root.selectedProvider,
            "limits": [],
            "status": "missing",
            "source": "none"
        };
    }

    function providerLimits() {
        const provider = root.providerData();
        return provider.limits || [];
    }

    readonly property var cachedUsageLimits: {
        const limits = root.providerLimits();
        let rows = [];
        for (let i = 0; i < limits.length; ++i) {
            if (!limits[i].isExtraUsage)
                rows.push(limits[i]);
        }
        return rows;
    }

    function usageLimits() {
        return root.cachedUsageLimits;
    }

    function extraUsageLimit() {
        const limits = root.providerLimits();
        for (let i = 0; i < limits.length; ++i) {
            if (limits[i].isExtraUsage)
                return limits[i];
        }
        return null;
    }

    function hasExtraUsage() {
        if (root.isAllView())
            return false;
        const provider = root.providerData();
        const creditBalance = provider.creditBalance;
        const balanceAmount = creditBalance ? Number(creditBalance.amount) : NaN;
        if (creditBalance && isFinite(balanceAmount) && balanceAmount > 0)
            return true;

        const extraLimit = root.extraUsageLimit();
        if (extraLimit) {
            const used = Number(extraLimit.used);
            const cap = Number(extraLimit.limit);
            if (extraLimit.used !== undefined && extraLimit.limit !== undefined && isFinite(used) && isFinite(cap) && cap > 0)
                return true;
            const reset = String(extraLimit.reset || "").trim();
            if (String(extraLimit.resetKey || "") === "monthly-credit-pool" || reset.length > 0)
                return true;
            if (extraLimit.percent !== undefined && extraLimit.percent !== null && isFinite(Number(extraLimit.percent)))
                return true;
        }

        const prepaidCents = Number(provider.prepaidSpentCents);
        if (provider.prepaidSpentCents !== undefined && provider.prepaidSpentCents !== null && isFinite(prepaidCents) && prepaidCents > 0)
            return true;

        return String(provider.formattedExtraUsageDetail || provider.extraUsageText || "").trim().length > 0;
    }

    function safePercent(value) {
        let n = Number(value || 0);
        if (!isFinite(n)) return 0;
        return Math.max(0, Math.min(100, n));
    }


    function tabLabel(provider) {
        if (provider === "all")
            return i18n("All");
        return UIHelpers.tabLabel(provider);
    }

    function switcherIconSource(provider, selected) {
        // Kirigami.Icon does not recolour an SVG loaded from a file, so the ink is baked in.
        const suffix = selected ? (root.lightTheme ? "selected-light" : "selected") : "inactive";
        return Qt.resolvedUrl("../images/tallybar-provider-icons/" + provider + "-" + suffix + ".svg");
    }

    function logoPixelSize(provider, baseSize) {
        if (provider === "antigravity") return baseSize * 1.04;
        if (provider === "gemini" || provider === "codex") return baseSize * 1.08;
        if (provider === "claude") return baseSize * 1.16;
        return baseSize;
    }

    function hexToRgba(c, alpha) {
        if (typeof c === 'string' && c.charAt(0) === '#') {
            var r = parseInt(c.substring(1, 3), 16) / 255.0;
            var g = parseInt(c.substring(3, 5), 16) / 255.0;
            var b = parseInt(c.substring(5, 7), 16) / 255.0;
            return Qt.rgba(r, g, b, alpha);
        }
        return Qt.rgba(c.r, c.g, c.b, alpha);
    }

    readonly property string highestPressureKey: {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        const enabled = root.overviewProviders();
        return UIHelpers.highestPressureProviderKey(providers, enabled, root.mutedProvidersValue());
    }

    readonly property string currentAccentColor: root.tabAccentColor(root.selectedProvider)

    // Per-provider accents come from the backend; the pre-telemetry fallback lives in
    // lib/format.js (Fmt.providerAccent), shared with CompactRepresentation.
    function accentColor() {
        return root.currentAccentColor;
    }

    function accentTextColor(minContrast) {
        if (root.lightTheme)
            return Fmt.accentTextColor(root.accentColor(), minContrast || 5.5, root.themeSurface);
        return Fmt.accentTextColor(root.accentColor(), minContrast);
    }

    // Accents are picked for dark surfaces; a pale one (Grok's grey) is lost on a light surface.
    function themedAccent(hex) {
        return root.lightTheme ? Fmt.accentFillColor(hex, root.themeSurface, 3.0) : hex;
    }

    function tabAccentColor(providerKey) {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        if (providerKey === "all") {
            const enabled = root.overviewProviders();
            const best = root.highestPressureKey || (enabled.length > 0 ? enabled[0] : "claude");
            const bp = providers[best] || {};
            return root.themedAccent(bp.accentColor || Fmt.providerAccent(best));
        }
        const p = providers[providerKey] || {};
        return root.themedAccent(p.accentColor || Fmt.providerAccent(providerKey));
    }

    function tabAccentTintColor(providerKey, alpha) {
        return root.hexToRgba(root.tabAccentColor(providerKey), alpha);
    }

    function accentTintColor(alpha) {
        return root.tabAccentTintColor(root.selectedProvider, alpha);
    }

    // Tab widths sized for legible labels inside the adaptive scrollable dock.
    function switcherTabWidth(provider) {
        if (provider === "claude" || provider === "gemini" || provider === "copilot") return root.scaledPx(56);
        if (provider === "antigravity" || provider === "openrouter" || provider === "opencode") return root.scaledPx(66);
        return root.scaledPx(54);
    }

    readonly property var cachedSwitcherTabs: {
        const source = root.tabs || [];
        if (source.length === 0)
            return [];
        return source.length >= 2 ? ["all"].concat(source) : source;
    }

    function switcherTabs() {
        return root.cachedSwitcherTabs;
    }

    readonly property int switcherAddButtonWidth: root.scaledPx(34)

    function switcherShowsAddButton() {
        return (root.tabs || []).length < root.allProviderKeys.length;
    }

    function switcherContentWidth() {
        const source = root.switcherTabs();
        let width = 0;
        for (let i = 0; i < source.length; ++i) {
            width += root.switcherTabWidth(source[i]);
        }
        if (root.switcherShowsAddButton())
            width += root.switcherAddButtonWidth;
        return width;
    }

    function switcherOuterPadding() {
        return 16;
    }

    function switcherComputedGap(containerWidth) {
        const count = root.switcherTabs().length + (root.switcherShowsAddButton() ? 1 : 0);
        if (count <= 1) return 0;
        const available = Math.max(0, containerWidth - root.switcherOuterPadding() * 2);
        // When all tabs fit, distribute space up to a 24px cap so few-tab layouts stay
        // centered. When tabs exceed the dock width, use a fixed 4px gap inside the
        // horizontally scrollable Flickable strip instead of cramping tabs together.
        const raw = (available - root.switcherContentWidth()) / (count - 1);
        if (raw < 1) return 4;
        return Math.min(24, raw);
    }

    function providerTabFontSize(provider) {
        return root.scaledPx(11);
    }

    // Plasma draws the popup surface, so the palette follows the theme background's luminance.
    // Dark themes get light ink; light themes get dark ink with higher alpha floors, because
    // ink loses contrast faster than white does as it fades.
    // → tests/test_light_theme.py
    readonly property string themeSurface: String(Kirigami.Theme.backgroundColor)
    readonly property bool lightTheme: Fmt.isLightSurface(root.themeSurface)

    function tone(darkColor, lightColor) {
        return root.lightTheme ? lightColor : darkColor;
    }

    function primaryTextColor(alpha) {
        const a = alpha === undefined ? 0.96 : alpha;
        return root.lightTheme ? Qt.rgba(0.09, 0.1, 0.13, Math.max(0.72, a)) : Qt.rgba(0.96, 0.97, 1, a);
    }

    function mutedTextColor(alpha) {
        // 0.55 alpha floor keeps muted text >= 4.5:1 on #232629, #1c1c1e, and #141416;
        // on a light surface the same ratio needs 0.74.
        const a = Number(alpha);
        if (root.lightTheme)
            return Qt.rgba(0.17, 0.19, 0.25, isFinite(a) ? Math.max(0.74, a) : 0.74);
        return Qt.rgba(0.86, 0.9, 1, isFinite(a) ? Math.max(0.55, a) : 0.55);
    }

    function controlBorderColor(alpha) {
        // 0.48 alpha floor keeps control boundaries >= 3.0:1 on #232629, #1c1c1e, #141416,
        // and adjoining ToggleSwitch / AccessibleTextField fills (WCAG 2.2 SC 1.4.11).
        const a = Number(alpha);
        if (root.lightTheme)
            return Qt.rgba(0.09, 0.1, 0.13, isFinite(a) ? Math.max(0.56, a) : 0.56);
        return Qt.rgba(1, 1, 1, isFinite(a) ? Math.max(0.48, a) : 0.48);
    }

    // Hover fills, hairlines and tracks: a veil of white on dark, of ink on light.
    function overlayColor(alpha) {
        return root.lightTheme ? Qt.rgba(0.09, 0.1, 0.13, alpha) : Qt.rgba(1, 1, 1, alpha);
    }

    // The selected segment of a tab row: brighter than its surroundings in both themes.
    function selectedFillColor(alpha) {
        return root.lightTheme ? Qt.rgba(1, 1, 1, 0.95) : Qt.rgba(1, 1, 1, alpha);
    }

    // Buttons and chips at rest: a faint veil on dark, a white key on light, where a grey
    // fill reads as disabled.
    function buttonFillColor(alpha) {
        return root.lightTheme ? Qt.rgba(1, 1, 1, 0.72) : Qt.rgba(1, 1, 1, alpha);
    }

    function fieldFillColor() {
        return root.lightTheme ? Qt.rgba(1, 1, 1, 0.9) : Qt.rgba(1, 1, 1, 0.06);
    }

    function focusRingColor() {
        return root.overlayColor(0.9);
    }

    function warningColor() {
        return root.tone("#e0a23c", "#8a5200");
    }

    function dangerColor() {
        return root.tone("#ff665d", "#b3261e");
    }

    function bannerTextColor(alpha) {
        return root.lightTheme ? Qt.rgba(0.32, 0.19, 0, Math.max(0.84, alpha)) : Qt.rgba(1, 0.92, 0.78, alpha);
    }

    function separatorColor(alpha) {
        return root.overlayColor(alpha);
    }

    function neutralUsageColor(alpha) {
        return root.overlayColor(root.lightTheme ? alpha * 0.7 : alpha);
    }

    function usageOpacityFromRatio(ratio, minimum, maximum) {
        const value = Number(ratio);
        if (!isFinite(value) || value <= 0) return 0;
        const clamped = Math.max(0, Math.min(1, value));
        return minimum + clamped * (maximum - minimum);
    }

    function usageOpacityFromPercent(percent, minimum, maximum) {
        return root.usageOpacityFromRatio(root.safePercent(percent) / 100, minimum, maximum);
    }



    // The "session" (primary, short-window) limit for the per-tab usage preview:
    // a limit labelled Session, else the first non-extra-usage limit.
    function providerSessionPercent(providerKey) {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        if (providerKey === "all") {
            const best = root.highestPressureKey;
            return best ? UIHelpers.providerWorstPercent(providers[best]) : 0;
        }
        const primary = UIHelpers.providerPrimaryLimit(providers[providerKey]);
        return primary ? root.safePercent(primary.percent || 0) : 0;
    }

    function providerHasUsageLimit(providerKey) {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        if (providerKey === "all") {
            const best = root.highestPressureKey;
            return best ? UIHelpers.usageLimits(providers[best] && providers[best].limits).length > 0 : false;
        }
        const provider = providers[providerKey] || ({});
        const limits = provider.limits || [];
        for (let i = 0; i < limits.length; ++i) {
            if (!limits[i].isExtraUsage && !limits[i].idle)
                return true;
        }
        return false;
    }

    function tabUsageColor(providerKey, percent, selected) {
        // Usage bars stay the provider color at every percentage — no warning/critical
        // recolor; the fill width still encodes how full it is.
        return root.tabAccentColor(providerKey);
    }

    // A row's reset countdown, counted live from its resetAt (the baked string is frozen at
    // fetch time). nowTick re-evaluates it every 30 s while the popup is open.
    function limitResetText(limit) {
        const _ = root.nowTick;
        return UIHelpers.formatResetText(limit, Date.now(), i18n);
    }

    function shortDurationText(seconds) {
        const p = UIHelpers.durationParts(seconds);
        if (p.kind === "now")
            return i18nc("short duration", "now");
        if (p.kind === "dh")
            return i18nc("days and hours", "%1d %2h", p.days, p.hours);
        if (p.kind === "hm")
            return i18nc("hours and minutes", "%1h %2m", p.hours, p.minutes);
        return i18nc("short minutes", "%1m", p.minutes);
    }

    function metricUsedText(limit) {
        if (!limit)
            return "";
        if (limit.idle)
            return i18n("Not started");
        const formattedRemaining = String(limit.formattedRemainingText || "").trim();
        const formattedUsed = String(limit.formattedUsedText || "").trim();
        const hasPercent = (typeof limit.percent === "number"
            || (typeof limit.percent === "string" && limit.percent.trim().length > 0))
            && isFinite(Number(limit.percent));
        if (root.showRemainingUsage()) {
            if (hasPercent)
                return i18n("%1% left", UIHelpers.formatQuotaPercent(limit.percent, true));
            return formattedRemaining;
        }
        if (hasPercent)
            return i18n("%1% used", UIHelpers.formatQuotaPercent(limit.percent, false));
        return formattedUsed;
    }

    function metricDetailLeftText(limit) {
        if (!limit)
            return "";
        // Session/weekly windows render pace in metricDetailText and explicitly clear formattedDetailLeft.
        if (limit.formattedDetailLeft === "")
            return "";
        const state = String(limit.paceState || "");
        if (state === "on-pace")
            return i18n("On pace");
        if (state === "deficit")
            return i18n("%1% in deficit", Math.round(Number(limit.paceDeltaPercent || 0)));
        if (state === "reserve")
            return i18n("%1% in reserve", Math.round(Number(limit.paceDeltaPercent || 0)));
        return String(limit.formattedDetailLeft || "").trim();
    }

    function metricDetailRightText(limit) {
        if (!limit)
            return "";
        if (limit.formattedDetailRight === "")
            return "";
        const kind = String(limit.runoutKind || "");
        if (kind === "lasts")
            return i18n("Lasts to reset");
        if (kind === "runs-out")
            return i18n("Runs out in %1", root.shortDurationText(limit.runoutSeconds));
        return String(limit.formattedDetailRight || "").trim();
    }

    function metricDetailText(limit) {
        if (!limit)
            return "";
        if (String(limit.detailKind || "") === "grok-billing-week") {
            const cs = root.costSummary();
            const tokens = cs ? Number(cs.billingWeekTokens || 0) : 0;
            if (isFinite(tokens) && tokens > 0) {
                const tokText = Fmt.compactCount(tokens);
                const cost = cs ? Number(cs.billingWeekCost || 0) : 0;
                if (isFinite(cost) && cost > 0)
                    return i18n("This week (Grok Build): %1 tokens · %2", tokText, root.formatExactUsd(cost));
                return i18n("This week (Grok Build): %1 tokens", tokText);
            }
        }
        const custom = String(limit.detailText || limit.detail || "").trim();
        if (custom.length > 0)
            return String(limit.formattedDetailText || custom).trim();

        const mins = Number(limit.windowMinutes || 0);
        const win = String(limit.window || "").toLowerCase();
        const lbl = String(limit.label || "").toLowerCase();
        const isWeekly = win === "weekly" || (mins > 1440 && mins <= 20160) || lbl.indexOf("week") >= 0;
        const isSession = win === "session" || (mins > 0 && mins <= 360) || lbl.indexOf("session") >= 0;

        const state = String(limit.paceState || "");
        const runoutKind = String(limit.runoutKind || "");
        if (isWeekly && state.length > 0) {
            const delta = Math.round(Number(limit.paceDeltaPercent || 0));
            let paceLabel = i18n("On pace");
            if (state === "reserve")
                paceLabel = i18n("Behind (-%1%)", delta);
            else if (state === "deficit")
                paceLabel = i18n("Ahead (+%1%)", delta);
            if (runoutKind === "lasts")
                return i18n("Pace: %1 · Lasts to reset", paceLabel);
            if (runoutKind === "runs-out")
                return i18n("Pace: %1 · Runs out in %2", paceLabel, root.shortDurationText(limit.runoutSeconds));
            return i18n("Pace: %1", paceLabel);
        }
        if (isSession && !limit.idle && (limit.forecastReady === true || String(limit.forecastText || "").trim().length > 0)) {
            if (runoutKind === "lasts")
                return i18n("At this pace: lasts to reset");
            if (runoutKind === "runs-out")
                return i18n("At this pace: runs out in %1", root.shortDurationText(limit.runoutSeconds));
        }
        return String(limit.formattedDetailText || "").trim();
    }

    // Position (0-100) of the elapsed-time marker on a usage bar, or -1 when the
    // backend didn't compute one. `pacePercent` is what usage WOULD be if the
    // window were spent evenly (parsers.usage_pace_detail), so the marker turns a
    // bare percentage into a pace read: fill past the marker = burning faster
    // than the window sustains, fill short of it = headroom.
    //
    // Deliberately not a colour change: bars stay provider-accent at every percentage.
    // → tests/test_enforced_rules.py::test_usage_bars_never_recolour_by_percentage
    // Endpoints are dropped (<=0, >=100): a marker pinned to an edge reads as chrome.
    function metricPacePercent(limit) {
        if (!limit)
            return -1;
        const p = Number(limit.pacePercent);
        if (!isFinite(p) || p <= 0 || p >= 100)
            return -1;
        return root.showRemainingUsage() ? (100 - p) : p;
    }

    function formatCurrencyAmount(value, currency) {
        const amount = Math.max(0, Number(value || 0));
        const num = amount.toLocaleString(Qt.locale(), 'f', 2);
        const code = String(currency || "USD").trim().toUpperCase();
        if (code === "USD" || code === "")
            return "$" + num;
        if (code === "EUR")
            return "€" + num;
        if (code === "GBP")
            return "£" + num;
        return code + " " + num;
    }

    function formatCreditAmount(amount) {
        const n = Number(amount || 0);
        if (!isFinite(n))
            return "0";
        if (n !== Math.floor(n) && Math.abs(n) < 1000) {
            const loc = Qt.locale();
            const dp = loc.decimalPoint;
            let s = n.toLocaleString(loc, 'f', 2);
            if (dp && s.indexOf(dp) >= 0) {
                s = s.replace(/0+$/, "");
                if (s.endsWith(dp))
                    s = s.slice(0, -dp.length);
            }
            return s;
        }
        return Fmt.compactCount(n);
    }

    function formatExpirationDuration(expiration) {
        const _ = root.nowTick;
        const p = UIHelpers.resetParts({ "resetAt": expiration }, Date.now());
        if (p.kind === "dh")
            return i18nc("days and hours", "%1d %2h", p.days, p.hours);
        if (p.kind === "hm")
            return i18nc("hours and minutes", "%1h %2m", p.hours, p.minutes);
        if (p.kind === "m")
            return i18nc("short minutes", "%1m", p.minutes);
        return "";
    }

    function extraUsageDetail() {
        const provider = root.providerData();
        const creditBalance = provider.creditBalance;
        const balanceAmount = creditBalance ? Number(creditBalance.amount) : NaN;
        if (creditBalance && isFinite(balanceAmount) && balanceAmount > 0) {
            const hasPrompt = creditBalance.promptAvailable !== undefined && creditBalance.promptAvailable !== null && isFinite(Number(creditBalance.promptAvailable));
            const hasFlow = creditBalance.flowAvailable !== undefined && creditBalance.flowAvailable !== null && isFinite(Number(creditBalance.flowAvailable));
            if (hasPrompt && hasFlow)
                return i18n("Credits: %1 prompt / %2 flow available", Fmt.compactCount(Number(creditBalance.promptAvailable)), Fmt.compactCount(Number(creditBalance.flowAvailable)));
            if (hasPrompt)
                return i18n("Credits: %1 prompt available", Fmt.compactCount(Number(creditBalance.promptAvailable)));
            if (hasFlow)
                return i18n("Credits: %1 flow available", Fmt.compactCount(Number(creditBalance.flowAvailable)));

            const expiration = String(creditBalance.expiration || "").trim();
            if (expiration.length > 0 || String(creditBalance.source || "") === "google-one-ai") {
                const when = expiration.length > 0 ? root.formatExpirationDuration(expiration) : "";
                if (when.length > 0)
                    return i18n("Credits: %1 available · expires in %2", Fmt.compactCount(balanceAmount), when);
                return i18n("Credits: %1 available", Fmt.compactCount(balanceAmount));
            }

            const currency = String(creditBalance.currency || "").trim().toLowerCase();
            const rawLabel = String(creditBalance.label || "").trim();
            if (currency === "credits" || currency === "credit") {
                const amtText = root.formatCreditAmount(balanceAmount);
                if (rawLabel.length === 0 || UIHelpers.canonicalLabelKey("", rawLabel) === "credits")
                    return i18n("Credits: %1 available", amtText);
                return i18n("%1: %2 available", rawLabel, amtText);
            }

            const money = root.formatCurrencyAmount(balanceAmount, creditBalance.currency || "USD");
            if (root.selectedProvider === "claude" || UIHelpers.canonicalLabelKey("", rawLabel) === "credits")
                return i18n("Credits: %1 available", money);
            if (rawLabel.length > 0 && rawLabel.toLowerCase() !== "usage credits")
                return i18n("%1: %2", rawLabel, money);
            return i18n("Usage credits: %1", money);
        }

        const extraLimit = root.extraUsageLimit();
        if (extraLimit) {
            const unit = String(extraLimit.currency || extraLimit.unit || "USD").toUpperCase();
            const used = Number(extraLimit.used);
            const cap = Number(extraLimit.limit);
            if (extraLimit.used !== undefined && extraLimit.limit !== undefined && isFinite(used) && isFinite(cap) && cap > 0) {
                if (unit === "CREDITS" || unit === "CREDIT")
                    return i18n("This month: %1 / %2 credits", Math.round(used), Math.round(cap));
                return i18n("This month: %1 / %2", root.formatCurrencyAmount(used, unit), root.formatCurrencyAmount(cap, unit));
            }
            const reset = String(extraLimit.reset || "").trim();
            if (String(extraLimit.resetKey || "") === "monthly-credit-pool" || reset === "Monthly credit pool")
                return i18n("Monthly credit pool");
            if (reset.indexOf("$") >= 0)
                return i18n("This month: %1", reset.replace(" of ", " / "));
            if (reset.length > 0)
                return reset;
            if (extraLimit.percent !== undefined && extraLimit.percent !== null && isFinite(Number(extraLimit.percent)))
                return i18n("%1% used", UIHelpers.formatQuotaPercent(extraLimit.percent, false));
        }

        const prepaidCents = Number(provider.prepaidSpentCents);
        if (provider.prepaidSpentCents !== undefined && provider.prepaidSpentCents !== null && isFinite(prepaidCents) && prepaidCents > 0)
            return i18n("Prepaid usage: %1 this month", root.formatExactUsd(prepaidCents / 100.0));

        return String(provider.formattedExtraUsageDetail || provider.extraUsageText || "").trim();
    }

    function costSummary() {
        const provider = root.providerData();
        return provider.costSummary || provider.cost || null;
    }

    // Whether a provider is in scope for All-AI totals and budget tracking: enabled in
    // config.providers (muted visible providers remain included).
    function providerInBudgetScope(key) {
        return UIHelpers.providerInBudgetScope(key, root.providersValue());
    }

    // Cross-provider "All AI" cost totals — summed from in-scope providers' costSummary,
    // excluding hidden providers (muted visible providers remain included), with per-provider
    // breakdown entries sorted by spend descending. Guarded so a provider with no costSummary
    // is skipped, never a throw.
    // mtd = true month-to-date (sum of inMonth calendar buckets), matching the budget.
    readonly property var cachedAllAiTotals: {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        return UIHelpers.allAiTotals(
            providers,
            root.providersValue(),
            root.monthlyBudgetValue(),
            root.tabAccentColor
        );
    }

    function allAiTotals() {
        return root.cachedAllAiTotals;
    }

    function allAiProjectedMonthCost() {
        return UIHelpers.allAiProjectedMonthCost(root.allAiTotals().mtd, new Date());
    }

    function budgetPaceStatus() {
        return UIHelpers.allAiBudgetStatus(root.allAiProjectedMonthCost(), root.monthlyBudgetValue());
    }

    function budgetPaceStatusText() {
        const status = root.budgetPaceStatus();
        if (status === "over")
            return i18n("Over budget");
        if (status === "near")
            return i18n("Near budget");
        return "";
    }

    function budgetPaceText() {
        const budget = root.monthlyBudgetValue();
        if (!(budget > 0))
            return "";
        const allProj = root.allAiProjectedMonthCost();
        return i18n("~%1 / %2", root.compactUsd(allProj), root.compactUsd(budget));
    }

    function budgetPaceTooltipText(nowDate) {
        const budget = root.monthlyBudgetValue();
        if (!(budget > 0))
            return "";
        const d = (nowDate && typeof nowDate.getDate === "function") ? nowDate : new Date();
        const totals = root.allAiTotals();
        const allProj = UIHelpers.allAiProjectedMonthCost(totals.mtd, d);
        const allPct = UIHelpers.displayPercent((allProj / budget) * 100);
        const lines = [
            i18n("All AI calendar pace: ~%1 / %2 (%3%)",
                root.compactUsd(allProj), root.compactUsd(budget), allPct)
        ];
        const entries = totals.entries || [];
        let activeEntry = null;
        for (let i = 0; i < entries.length; ++i) {
            if (entries[i] && entries[i].key === root.selectedProvider) {
                activeEntry = entries[i];
                break;
            }
        }
        if (activeEntry) {
            lines.push(i18n("%1 this month: %2 (%3% of budget)",
                activeEntry.label, root.compactUsd(activeEntry.mtd), activeEntry.sharePct));
        }
        if (d.getDate() < 3) {
            lines.push(i18n("Days 1–2: projection equals month-to-date spend until day 3."));
        } else {
            const status = UIHelpers.allAiBudgetStatus(allProj, budget);
            if (status === "over")
                lines.push(i18n("Over budget · All AI this month: %1", root.compactUsd(totals.mtd)));
            else if (status === "near")
                lines.push(i18n("Near budget · All AI this month: %1", root.compactUsd(totals.mtd)));
            else
                lines.push(i18n("All AI this month: %1", root.compactUsd(totals.mtd)));
        }
        return lines.join("\n");
    }

    function monthlyBudgetValue() {
        return Number(root.configValue("monthlyBudget", 0)) || 0;
    }

    function activeNotifyError() {
        return (root.notificationsEnabledValue() && root.notifyError.length > 0) ? root.notifyError : "";
    }

    // Degraded-state banner text from telemetry.diagnostics — values the backend computes
    // but the UI showed nowhere. Empty string = no banner.
    function degradedText() {
        const d = root.telemetry && root.telemetry.diagnostics;
        if (!d)
            return root.refreshFailedText() || root.configErrorBannerText() || root.activeNotifyError();
        // A whole-refresh fatal, or a post-snapshot (cache/notify) failure, reprints STALE
        // cached data with ok:true — the most severe cases, surfaced first. Truncate to ~80
        // chars so a stack string can't overflow the one-line banner (no raw tracebacks).
        if (d.fatal)
            return i18n("Backend error — showing last values");
        if (d.post_snapshot_error)
            return i18n("Post-refresh step failed — alerts and cache may be stale");
        const failed = root.refreshFailedText();
        if (failed.length > 0)
            return failed;
        const cfgErr = root.configErrorBannerText();
        if (cfgErr.length > 0)
            return cfgErr;
        // A worker scan still running outranks the plain timeout (both flags are set): the
        // totals are not stale for lack of a scan but waiting on one.
        if (d.cost_scan_running)
            return root.anyCostCarried() ? i18n("Cost scan still running — showing the last totals")
                                         : i18n("First cost scan running — totals appear when done");
        if (d.cost_summary_timeout)
            return i18n("Cost scan timed out — totals may be stale");
        const wallet = root.keyringLockStatus();
        if (wallet === "wallet-locked") {
            if (root.activeKeyringName() === "KWallet")
                return i18n("KWallet is locked — unlock it for full usage data");
            if (root.isSecretServiceKeyring() && !(d.browser && d.browser.secretService))
                return i18n("Keyring is locked — unlock it for full usage data");
            return i18n("%1 is locked — unlock it for full usage data", root.activeKeyringName());
        }
        if (wallet === "wallet-state-unknown") {
            if (root.activeKeyringName() === "KWallet")
                return i18n("KWallet state couldn't be checked — some usage may be missing");
            if (root.isSecretServiceKeyring() && !(d.browser && d.browser.secretService))
                return i18n("Keyring state couldn't be checked — some usage may be missing");
            return i18n("%1 state couldn't be checked — some usage may be missing", root.activeKeyringName());
        }
        if (d.cost_summary_error)
            return i18n("Cost summary error — totals may be incomplete");
        if (d.orchestrator_error)
            return i18n("Some providers failed to load — data may be partial");
        if (!d.pricing_offline) {
            if (d.pricing_refresh_error)
                return d.pricing_catalog === "built-in"
                    ? i18n("Price list update failed — costs use built-in rates")
                    : i18n("Price list update failed — costs use cached rates");
            if (d.pricing_catalog_old)
                return i18n("Price list is %1 days old — costs use those rates", d.pricing_catalog_age_days);
            if (d.pricing_catalog === "built-in")
                return i18n("No downloaded price list — costs use built-in rates");
        }
        if (root.activeNotifyError().length > 0)
            return root.activeNotifyError();
        // refresh_skipped === "screen-locked" is deliberately NOT a banner: it happens on
        // every unlock, and the banner's +32px chrome (popupChromeHeight) squeezes the
        // metrics body into a scrollbar. The paused state rides the "Updated…" subtitle
        // suffix instead — same footprint, no layout shift (updatedText()/refreshPaused()).
        return "";
    }

    // True when any provider's cost on screen is a previous scan's, carried forward.
    function anyCostCarried() {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        for (const key in providers) {
            const cost = providers[key] && providers[key].costSummary;
            if (cost && cost.stale)
                return true;
        }
        return false;
    }

    function keyringBackend() {
        const d = root.telemetry && root.telemetry.diagnostics;
        const k = d && d.browser && (d.browser.keyring || d.browser.kwallet) ? (d.browser.keyring || d.browser.kwallet) : null;
        return k ? String(k.backend || "") : "";
    }

    function isSecretServiceKeyring() {
        const b = root.keyringBackend();
        return b === "secret-service" || b === "secret-service-cli";
    }

    // Action chip shown on the right of the degraded banner: "unlock" for keyring lock states,
    // "retry" for recoverable refresh/backend/cost/orchestrator errors, "retry-config" for
    // failed config writes, "dismiss-notify" for notification errors, or "" when informational.
    function degradedAction() {
        const d = root.telemetry && root.telemetry.diagnostics;
        if (!d) {
            if (root.refreshFailedText().length > 0)
                return "retry";
            if (root.configErrorBannerText().length > 0)
                return "retry-config";
            if (root.activeNotifyError().length > 0)
                return "dismiss-notify";
            return "";
        }
        if (d.fatal || d.post_snapshot_error || root.refreshFailedText().length > 0)
            return "retry";
        if (root.configErrorBannerText().length > 0)
            return "retry-config";
        if (d.cost_scan_running)
            return "";
        if (d.cost_summary_timeout)
            return "retry";
        const wallet = root.keyringLockStatus();
        if (wallet === "wallet-locked" || wallet === "wallet-state-unknown")
            return "unlock";
        if (d.cost_summary_error || d.orchestrator_error || d.pricing_refresh_error)
            return "retry";
        if (d.pricing_catalog_old || d.pricing_catalog === "built-in")
            return "";
        if (root.activeNotifyError().length > 0)
            return "dismiss-notify";
        return "";
    }

    function degradedActionBusy(actionKind) {
        if (actionKind === "retry" || actionKind === "unlock")
            return root.loading;
        if (actionKind === "retry-config")
            return root.configSaving;
        return false;
    }

    function degradedActionBusyLabel(actionKind) {
        if (actionKind === "retry-config")
            return i18n("Saving…");
        return i18n("Refreshing…");
    }

    function degradedActionBusyDescription(actionKind) {
        if (actionKind === "retry-config")
            return i18n("A settings save is already in progress");
        return i18n("A refresh is already in progress");
    }

    function degradedIsInformational() {
        return root.degradedText().length > 0 && root.degradedAction().length === 0;
    }

    function triggerDegradedAction() {
        const action = root.degradedAction();
        if (action === "unlock")
            root.unlockWalletRequested();
        else if (action === "retry")
            root.refreshRequested();
        else if (action === "retry-config")
            root.retryLastConfigWrite();
        else if (action === "dismiss-notify")
            root.clearNotifyError();
    }

    // A refresh that failed while readings are on screen: the values below are the last good
    // ones. The empty state already prints lastError itself, so no strip repeats it there.
    function refreshFailedText() {
        if (root.lastError.length === 0 || root.emptyStateMode() === "full")
            return "";
        if (root.lastError.indexOf("Backend did not respond") >= 0)
            return i18n("Refresh failed — Backend did not respond in time");
        return i18n("Refresh failed — showing last values");
    }

    // A settings save that failed (including one that completed after the popup closed):
    // surface a one-line notice in the degraded strip until the next save succeeds.
    function configErrorBannerText() {
        if ((root.configSaving && !root.configRetrying) || root.configError.length === 0)
            return "";
        return i18n("Settings save failed: %1", root.configError.slice(0, 80));
    }

    function refreshFailedFullText() {
        if (root.lastError.length === 0 || root.emptyStateMode() === "full")
            return "";
        return i18n("Refresh failed, showing last values: %1", root.lastError);
    }

    // Untruncated banner text shown when the user expands the degraded banner inline.
    function degradedFullText() {
        const d = root.telemetry && root.telemetry.diagnostics;
        const cfgFull = ((!root.configSaving || root.configRetrying) && root.configError.length > 0)
            ? i18n("Settings save failed: %1", root.configError)
            : "";
        if (!d)
            return root.refreshFailedFullText() || cfgFull || root.activeNotifyError();
        if (d.fatal)
            return i18n("Backend error — showing last values (%1)", String(d.fatal));
        if (d.post_snapshot_error)
            return i18n("Post-refresh step failed — alerts and cache may be stale");
        const failed = root.refreshFailedFullText();
        if (failed.length > 0)
            return failed;
        if (cfgFull.length > 0)
            return cfgFull;
        return root.degradedText();
    }

    // A short, actionable hint for a provider whose local server/CLI isn't running
    // (status "not-running"). Empty for providers with no local process.
    function notRunningHint(providerKey) {
        switch (providerKey) {
        case "codex": return i18n("Codex isn't running — start the Codex app to read usage.");
        case "claude": return i18n("No Claude Code statusLine capture found — configure the hook in Settings and run Claude Code.");
        case "antigravity": return i18n("Antigravity isn't running — open it to read live session usage.");
        case "grok": return i18n("No Grok usage found — use the grok CLI or sign in to the Grok Bot app to see the shared weekly limit.");
        case "copilot": return i18n("No GitHub Copilot credentials found — sign in with Copilot editor config or run gh auth login, then refresh.");
        case "cursor": return i18n("No Cursor credentials found — open Cursor and sign in, then refresh.");
        case "openrouter": return i18n("No OpenRouter API key configured — add one in Settings or set OPENROUTER_API_KEY, then refresh.");
        case "opencode": return i18n("No OpenCode session logs found — run OpenCode to track local token usage.");
        default: return i18n("%1 isn't running.", root.tabLabel(providerKey));
        }
    }

    // The site the user logs into for a given provider's cookies (used by the
    // missing-cookies remediation hint).
    function providerLoginSite(providerKey) {
        return UIHelpers.providerLoginSite(providerKey);
    }

    // The full login URL for a provider whose empty state is missing-cookies/unauthorized —
    // the "Sign in to <site>" button opens it so the browser lands a fresh session cookie.
    // Empty for providers with no browser-cookie login (e.g. Antigravity's OAuth/local path),
    // which suppresses the button for them.
    function providerLoginUrl(providerKey) {
        return UIHelpers.providerLoginUrl(providerKey);
    }

    // Defense-in-depth: only hand https strings to the browser. Backend-supplied URLs
    // (e.g. the Gemini sign-in link scraped from fetched HTML) route through here so a
    // non-https or non-string value is never launched.
    function openExternalUrlSafe(url) {
        const s = String(url || "");
        if (s.indexOf("https://") === 0)
            Qt.openUrlExternally(s);
    }

    // True when the selected provider's empty state should offer a browser sign-in button:
    // its cookies are missing or its saved session was rejected, AND a login URL exists.
    function emptyStateShowsSignIn() {
        const p = root.providerData();
        const s = String(p.status || "");
        // A terminal sign-in is the fix; a browser button would contradict it.
        if (p.signInHint === "terminal")
            return false;
        // Manual cookie mode uses Settings rather than a browser sign-in flow.
        if (UIHelpers.resolveEffectiveCookieHintSource(root.telemetry, root.selectedProvider).mode === "manual")
            return false;
        return (s === "missing-cookies" || s === "unauthorized")
            && root.providerLoginUrl(root.selectedProvider).length > 0;
    }

    // True when the empty state should offer a "Change profile" button next to Sign in.
    function emptyStateShowsChangeProfile() {
        return root.emptyStateShowsSignIn();
    }

    // Actionable hint for a missing-cookies state: resolve the effective source in strict order:
    // manual cookie -> per-provider pin -> global default browserProfile -> most recently active Auto store.
    function cookieHint() {
        const effective = UIHelpers.resolveEffectiveCookieHintSource(root.telemetry, root.selectedProvider);
        if (root.refreshingProvider.length > 0 && root.refreshingProvider === root.selectedProvider) {
            if (effective.mode === "manual")
                return i18n("Refreshing %1 from manual cookie…", root.tabLabel(root.selectedProvider));
            return effective.label.length > 0
                ? i18n("Refreshing %1 from %2…", root.tabLabel(root.selectedProvider), effective.label)
                : i18n("Refreshing %1…", root.tabLabel(root.selectedProvider));
        }
        const site = root.providerLoginSite(root.selectedProvider);
        let hint = "";
        if (effective.mode === "manual") {
            hint = i18n("Update the manual Cookie header for %1 in Settings, or switch to a browser profile.", site);
        } else if (effective.mode === "provider-pin" || effective.mode === "global-default") {
            hint = i18n("Sign in to %1 in %2, or switch browser profiles in Settings.", site, effective.label);
        } else if (effective.mode === "auto") {
            hint = i18n("Sign in to %1 in %2, then refresh.", site, effective.label);
        } else {
            hint = i18n("No supported browser profiles found — sign in to %1 in Chrome, Firefox, or a Chromium browser (native, Flatpak, or Snap).", site);
        }
        if (root.selectedProvider === "codex")
            return hint + " " + i18n("Or install the Codex CLI and run codex login.");
        return hint;
    }

    function emptyStateRecoveryActions() {
        const p = root.providerData();
        const cookieMode = UIHelpers.resolveEffectiveCookieHintSource(root.telemetry, root.selectedProvider).mode;
        const actions = UIHelpers.recoveryActionsFor(
            String(p.status || ""),
            root.selectedProvider,
            String(p.signInHint || ""),
            String(p.source || ""),
            cookieMode
        );
        if (actions.length === 0 && !root.loading && root.lastError.length > 0 && root.emptyStateMode() === "full")
            return ["retry"];
        return actions;
    }

    function emptyStateInstallCommand() {
        const p = root.providerData();
        return UIHelpers.installCommandFor(String(p.status || ""), root.selectedProvider);
    }

    function emptyStateShowsHideTab() {
        if (root.emptyStateMode() === "none")
            return false;
        const status = String(root.providerData().status || "");
        if (!root.statusIsBad(status))
            return false;
        return root.providerNeverWorked(root.selectedProvider) && root.providersValue().length > 1;
    }

    function hideProviderTab(providerKey) {
        if (!root.providerEnabled(providerKey) || root.providersValue().length <= 1)
            return;
        root.toggleProvider(providerKey);
    }

    function openSettingsPopout() {
        root.costDrawerOpen = false;
        if (!root.settingsDrawerOpen) {
            const win = root.Window.window;
            root.settingsOpener = win ? win.activeFocusItem : null;
            root.settingsOpenedByKeyboard = !!(root.settingsOpener && root.settingsOpener.lastActivatedByKeyboard === true);
        }
        root.settingsDrawerOpen = true;
    }

    function emptyStateActionLabel(actionId, compact) {
        if (actionId === "unlock")
            return root.isSecretServiceKeyring() ? i18n("Unlock Keyring") : i18n("Unlock KWallet");
        if (actionId === "signin")
            return compact ? i18n("Sign in") : i18n("Sign in to %1", root.providerLoginSite(root.selectedProvider));
        if (actionId === "retry")
            return i18n("Retry");
        if (actionId === "copy-install")
            return root.copiedFeedbackKey === "install" ? i18n("Copied") : i18n("Copy install command");
        if (actionId === "status-page")
            return i18n("Status Page");
        if (actionId === "settings")
            return i18n("Open Settings");
        if (actionId === "hide-tab")
            return i18n("Hide Tab");
        return "";
    }

    function emptyStateActionAccessibleName(actionId) {
        if (actionId === "unlock")
            return root.isSecretServiceKeyring() ? i18n("Unlock Keyring") : i18n("Unlock KWallet");
        if (actionId === "signin")
            return i18n("Sign in to %1", root.providerLoginSite(root.selectedProvider));
        if (actionId === "retry")
            return i18n("Retry");
        if (actionId === "copy-install")
            return i18n("Copy install command");
        if (actionId === "status-page")
            return i18n("Status Page");
        if (actionId === "settings")
            return i18n("Open Settings");
        if (actionId === "hide-tab")
            return i18n("Hide Tab");
        return "";
    }

    function triggerRecoveryAction(actionId) {
        if (actionId === "unlock") {
            root.unlockWalletRequested();
            return;
        }
        if (actionId === "signin") {
            const target = root.providerActionUrl() || root.providerLoginUrl(root.selectedProvider);
            root.openExternalUrlSafe(target);
            return;
        }
        if (actionId === "retry") {
            root.refreshRequested();
            return;
        }
        if (actionId === "copy-install") {
            root.copyToClipboard(root.emptyStateInstallCommand(), "install");
            return;
        }
        if (actionId === "status-page") {
            root.openExternalUrlSafe(root.statusUrl());
            return;
        }
        if (actionId === "settings") {
            const p = root.providerData();
            const s = String(p.status || "");
            const cookieMode = UIHelpers.resolveEffectiveCookieHintSource(root.telemetry, root.selectedProvider).mode;
            if (cookieMode === "manual" && (s === "missing-cookies" || s === "unauthorized"))
                root.openProfileSettings();
            else
                root.openSettingsPopout();
            return;
        }
        if (actionId === "hide-tab") {
            root.hideProviderTab(root.selectedProvider);
        }
    }

    function emptyStateShowsAction() {
        return root.emptyStateRecoveryActions().length > 0
            || root.emptyStateShowsChangeProfile()
            || root.emptyStateShowsHideTab();
    }
    // "full": nothing else to show, so the message fills the body. "compact": the provider has
    // no limits and a status that is not ok, but cost or extra-usage data still shows below
    // it, so the message and its action take a short strip above them. "none" otherwise.
    function emptyStateMode() {
        if (root.isAllView())
            return "none";
        if (root.providerLimits().length > 0)
            return "none";
        if (!root.hasCostSection() && !root.hasExtraUsage())
            return "full";
        return String(root.providerData().status || "") !== "ok" ? "compact" : "none";
    }

    // Deterministic check for whether compact action pills wrap onto a second line inside
    // EmptyStateSection's Flow so metricsBodyHeight() mirrors the extra row without layout churn.
    function emptyStateCompactWraps() {
        const actions = root.emptyStateRecoveryActions();
        const showProfile = root.emptyStateShowsChangeProfile();
        const showHide = root.emptyStateShowsHideTab();
        const count = actions.length + (showProfile ? 1 : 0) + (showHide ? 1 : 0);
        if (count <= 1)
            return false;
        const charPx = root.scaledPx(11) * 0.65;
        let totalWidth = (count - 1) * 8;
        for (let i = 0; i < actions.length; ++i)
            totalWidth += root.emptyStateActionLabel(actions[i], true).length * charPx + 22;
        if (showProfile)
            totalWidth += i18n("Change profile").length * charPx + 18;
        if (showHide)
            totalWidth += i18n("Hide Tab").length * charPx + 18;
        const availableWidth = Math.max(0, root.contentWidth - 38);
        return count >= 4 || totalWidth > availableWidth;
    }

    // The compact strip: a message of up to three 12 px lines, plus any action buttons
    // (32 px and one 8 px gap each).
    readonly property int emptyStateCompactMessageHeight: root.scaledPx(50)
    readonly property int emptyStateCompactButtonHeight: root.scaledPx(40)
    function emptyStateCompactHeight() {
        return root.emptyStateCompactMessageHeight
            + (root.emptyStateShowsAction() ? root.emptyStateCompactButtonHeight : 0)
            + (root.emptyStateCompactWraps() ? root.emptyStateCompactButtonHeight : 0)
            + (root.emptyStateShowsStatusLineSetup() ? root.emptyStateCompactButtonHeight : 0);
    }

    function claudeStatusLineDiagnostics() {
        const d = root.telemetry && root.telemetry.diagnostics;
        return (d && d.claudeStatusLine && typeof d.claudeStatusLine === "object") ? d.claudeStatusLine : null;
    }

    function claudeStatusLineScriptPath() {
        const sl = root.claudeStatusLineDiagnostics();
        if (sl && typeof sl.scriptPath === "string" && sl.scriptPath.length > 0)
            return sl.scriptPath;
        const url = String(Qt.resolvedUrl("../code/claude_statusline.py"));
        return url.indexOf("file://") === 0 ? decodeURIComponent(url.substring(7)) : url;
    }

    function claudeStatusLineStatusText() {
        const _ = root.nowTick;
        const sl = root.claudeStatusLineDiagnostics();
        if (!sl || sl.configured !== true)
            return i18n("Not configured");
        const ts = UIHelpers.parseIsoMs(sl.lastCapturedAt);
        if (isNaN(ts))
            return i18n("Configured · waiting for Claude Code");
        const age = UIHelpers.ageParts(Math.max(0, (Date.now() - ts) / 1000));
        if (age.unit === "now")
            return i18n("Connected · just now");
        if (age.unit === "m")
            return i18n("Connected · %1m ago", age.n);
        if (age.unit === "h")
            return i18n("Connected · %1h ago", age.n);
        return i18n("Connected · %1d ago", age.n);
    }

    // Secondary button on Claude api-error/unauthorized empty states when statusLine isn't wired yet.
    function emptyStateShowsStatusLineSetup() {
        if (root.selectedProvider !== "claude")
            return false;
        if (root.emptyStateMode() === "none")
            return false;
        const s = String(root.providerData().status || "");
        if (s !== "api-error" && s !== "unauthorized")
            return false;
        const sl = root.claudeStatusLineDiagnostics();
        return !(sl && sl.configured === true);
    }

    // The empty-state message, enriched with a remediation hint per status. Falls
    // back to the provider message / generic "No usage data".
    function emptyStateMessage() {
        return root.emptyStateBaseMessage();
    }

    // True while the provider has never returned a live reading on this machine (the backend
    // keeps that list; a snapshot without it, e.g. the cold-start cache, claims nothing).
    function providerNeverWorked(providerKey) {
        return UIHelpers.isProviderNeverWorked(root.telemetry, providerKey);
    }

    function emptyStateBaseMessage() {
        // In the compact strip the degraded strip prints lastError, so the strip keeps the
        // provider's own status hint instead of repeating it.
        if (root.lastError.length > 0 && root.emptyStateMode() !== "compact")
            return root.lastError;
        const p = root.providerData();
        const status = String(p.status || "");
        const source = String(p.source || "");
        const rawMessage = String(p.message || "");
        // Cold start: a brand-new user's first open (no cached last_snapshot.json yet) hits the
        // empty state while the very first fetch runs. Without this branch it reads "No usage
        // data" — looks like failure though the hero subtitle already says "Refreshing". Only
        // fires when there's no concrete problem status to show.
        if (root.loading && (status === "" || status === "ok" || status === "loading"))
            return i18n("Fetching usage data…");
        // Grok's wallet need is the Grok Bot sign-in, not browser cookies.
        if (status === "wallet-locked" && root.selectedProvider === "grok")
            return root.isSecretServiceKeyring()
                ? i18n("Your desktop keyring is locked. Unlock it to read your Grok Bot sign-in.")
                : i18n("KWallet is locked. Unlock it to read your Grok Bot sign-in.");
        if (status === "wallet-state-unknown" && root.selectedProvider === "grok")
            return root.isSecretServiceKeyring()
                ? i18n("Your desktop keyring state couldn't be checked. Unlock it and refresh to read your Grok Bot sign-in.")
                : i18n("KWallet state couldn't be checked. Unlock it and refresh to read your Grok Bot sign-in.");
        if (status === "wallet-locked")
            return i18n("%1 is locked. Unlock it to read this provider's session cookies.", root.activeKeyringName());
        if (status === "wallet-state-unknown")
            return i18n("%1 state couldn't be checked. Unlock it and refresh to read this provider's session cookies.", root.activeKeyringName());
        if (status === "missing-dependency" && root.selectedProvider === "grok")
            return i18n("System keyring tools aren't installed, so TallyBar can't read your Grok Bot sign-in. Copy the install command below, then refresh.");
        if (status === "missing-dependency")
            return i18n("System keyring tools aren't installed, so TallyBar can't read your browser cookies. Copy the install command below, then refresh.");
        if (status === "cookie-decrypt-failed")
            return i18n("TallyBar found your %1 session cookies, but couldn't decrypt them with %2. Check your keyring or browser profile (native, Flatpak, or Snap), then retry.", root.providerLoginSite(root.selectedProvider), root.activeKeyringName());
        if (status === "missing-cookies")
            return root.cookieHint();
        // "missing-cli" carries its own install advice; "not-running" is the generic per-provider hint.
        if (status === "missing-cli")
            return root.localizedMessageKey(root.selectedProvider, p) || String(p.message || "") || root.notRunningHint(root.selectedProvider);
        if (status === "not-running") {
            if ((source === "claude-statusline" || source === "grok-billing-api" || source === "grok-billing-live")
                    && rawMessage.trim().length > 0)
                return root.localizedMessageKey(root.selectedProvider, p) || rawMessage;
            return root.notRunningHint(root.selectedProvider);
        }
        const keyMsg = root.localizedMessageKey(root.selectedProvider, p);
        if (keyMsg.length > 0)
            return keyMsg;
        if (status === "timeout")
            return i18n("%1 request timed out.", root.tabLabel(root.selectedProvider));
        if (status === "unauthorized") {
            if (p.signInHint === "terminal")
                return String(p.message || "") || i18n("%1 sign-in expired — sign in again in a terminal.", root.tabLabel(root.selectedProvider));
            return i18n("%1 rejected the saved session — sign in again to restore usage.", root.tabLabel(root.selectedProvider));
        }
        if (status === "api-empty") {
            if (source === "claude-statusline" && rawMessage.trim().length > 0)
                return rawMessage;
            return i18n("%1 didn't return any usage limits.", root.tabLabel(root.selectedProvider));
        }
        if (status === "api-error" || status === "error")
            return i18n("Couldn't reach %1.", root.tabLabel(root.selectedProvider));
        if (status === "idle")
            return i18n("No usage data");
        return String(p.message || "") || i18n("No usage data");
    }

    // The backend attaches an actionUrl to some bad states (e.g. Gemini/Claude
    // unauthorized → a sign-in page). When present, the empty-state message becomes a clickable
    // link that opens it. Empty string = no link.
    function providerActionUrl() {
        const s = String(root.providerData().status || "");
        if (!root.statusIsBad(s))
            return "";
        return String(root.providerData().actionUrl || "");
    }
    function statusIsBad(status) {
        return UIHelpers.statusIsBad(status);
    }

    function providerIncident(providerKey) {
        const key = providerKey !== undefined ? providerKey : root.selectedProvider;
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        const p = providers[key];
        return UIHelpers.activeIncidentTitle(p).length > 0 ? p.incident : null;
    }

    function incidentBannerText() {
        const inc = root.providerIncident(root.selectedProvider);
        return inc ? String(inc.title || "").trim() : "";
    }

    function incidentBannerUrl() {
        const inc = root.providerIncident(root.selectedProvider);
        return UIHelpers.safeIncidentUrl(inc ? inc.url : "", root.selectedProvider);
    }

    // A provider tab whose live status is bad or that has an active service incident while
    // it may still show cached limits — the message is otherwise invisible, so the tab gets
    // a warning glyph + tooltip.
    readonly property var cachedTabStatusBad: {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        const enabled = root.overviewProviders();
        const muted = root.mutedProvidersValue();
        const neverWorked = enabled.filter(root.providerNeverWorked);
        const map = {};
        for (let i = 0; i < enabled.length; ++i) {
            const key = enabled[i];
            map[key] = UIHelpers.providerAttentionState(
                providers[key],
                muted.indexOf(key) >= 0,
                neverWorked.indexOf(key) >= 0
            ).needsAttention;
        }
        map["all"] = UIHelpers.panelAttentionState(providers, "all", enabled, muted, neverWorked).needsAttention;
        return map;
    }

    function tabStatusBad(providerKey) {
        if (root.cachedTabStatusBad && Object.prototype.hasOwnProperty.call(root.cachedTabStatusBad, providerKey))
            return root.cachedTabStatusBad[providerKey];
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        if (providerKey === "all") {
            const enabled = root.overviewProviders();
            return UIHelpers.panelAttentionState(
                providers,
                "all",
                enabled,
                root.mutedProvidersValue(),
                enabled.filter(root.providerNeverWorked)
            ).needsAttention;
        }
        return UIHelpers.providerAttentionState(
            providers[providerKey],
            root.providerMuted(providerKey),
            root.providerNeverWorked(providerKey)
        ).needsAttention;
    }

    function tabStatusMessage(providerKey) {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        if (providerKey === "all") {
            const enabled = root.overviewProviders();
            const msgs = [];
            for (let i = 0; i < enabled.length; ++i) {
                const k = enabled[i];
                if (root.tabStatusBad(k)) {
                    const p = providers[k] || {};
                    const detail = root.tabStatusMessage(k);
                    if (detail.length > 0)
                        msgs.push((p.label || root.tabLabel(k)) + ": " + detail);
                }
            }
            return msgs.join("\n");
        }
        const p = providers[providerKey];
        if (!p)
            return "";
        const keyMsg = root.localizedMessageKey ? root.localizedMessageKey(providerKey, p) : "";
        return UIHelpers.formatAttentionMessage(
            p,
            {
                statusDetail: keyMsg || String(p.message || "").trim(),
                secretServiceKeyring: Boolean(root.isSecretServiceKeyring && root.isSecretServiceKeyring())
            },
            i18n
        );
    }

    // The cost block's title, marked "as of" when the backend kept previous totals because
    // the cost scan timed out.
    function costTitleText(cost) {
        const title = String(cost.title || "") || i18n("Cost");
        if (!cost.stale)
            return title;
        const _ = root.nowTick;
        const at = UIHelpers.parseIsoMs(cost.staleAsOf);
        if (isNaN(at))
            return i18n("%1 · stale", title);
        const age = UIHelpers.ageParts(Math.max(0, (Date.now() - at) / 1000));
        if (age.unit === "now")
            return i18n("%1 · as of just now", title);
        if (age.unit === "m")
            return i18n("%1 · as of %2m ago", title, age.n);
        if (age.unit === "h")
            return i18n("%1 · as of %2h ago", title, age.n);
        return i18n("%1 · as of %2d ago", title, age.n);
    }

    // Models the selected provider's cost priced at an inherited or default rate.
    function unpricedModelsText() {
        const names = UIHelpers.unpricedModels(root.telemetry && root.telemetry.diagnostics, root.selectedProvider);
        return names.length > 0 ? i18n("Estimated rate: %1", names.join(", ")) : "";
    }

    function hasCostSummary() {
        const cost = root.costSummary();
        if (!cost)
            return false;

        if (Number(cost.tokensToday || 0) > 0 || Number(cost.tokens30d || 0) > 0
                || Number(cost.costToday || 0) > 0 || Number(cost.cost30d || 0) > 0)
            return true;
        return String(cost.today || cost.sessionLine || cost.last30Days || cost.monthLine || "").trim().length > 0;
    }

    function formatExactUsd(value) {
        return UIHelpers.formatLocaleUsd(value, 2, Qt.locale());
    }

    function costWindowValue(cost, costKey, tokensKey, fallbackLine, fallbackLabel) {
        // An empty baked line hides the window. → tests/test_frontend_display_state.py::test_cost_section_height_collapses_without_week_line
        if (!cost || String(fallbackLine || "").length === 0)
            return "";
        if (cost[costKey] !== undefined || cost[tokensKey] !== undefined) {
            const hasCost = Number(cost.costToday || 0) > 0 || Number(cost.cost30d || 0) > 0 || Number(cost[costKey] || 0) > 0;
            const tokens = Fmt.compactCount(Number(cost[tokensKey] || 0));
            if (hasCost)
                return i18n("%1 · %2 tok", root.formatExactUsd(cost[costKey]), tokens);
            return i18n("%1 tokens", tokens);
        }
        return UIHelpers.costLineValue(UIHelpers.normalizedCostLine(fallbackLine || "", fallbackLabel), fallbackLabel);
    }

    function todayCostValue(cost) {
        return root.costWindowValue(cost, "costToday", "tokensToday", cost ? (cost.today || cost.sessionLine || "") : "", "Today");
    }

    function weekCostValue(cost) {
        return root.costWindowValue(cost, "cost7d", "tokens7d", cost ? (cost.last7Days || cost.weekLine || "") : "", "Last 7 days");
    }

    function monthCostValue(cost) {
        return root.costWindowValue(cost, "cost30d", "tokens30d", cost ? (cost.last30Days || cost.monthLine || "") : "", "Last 30 days");
    }

    function hasActiveBlock(cost) {
        const _ = root.nowTick;
        const block = cost && cost.activeBlock;
        return UIHelpers.isActiveBlockCurrent(block, Date.now());
    }

    function activeBlockRemainingText(block) {
        const _ = root.nowTick;
        const parts = UIHelpers.activeBlockRemainingParts(block, Date.now());
        if (parts.kind === "hm")
            return i18n("%1h %2m left", parts.hours, parts.minutes);
        if (parts.kind === "m")
            return i18n("%1m left", parts.minutes);
        return i18n("<1m left");
    }

    function activeBlockValueText(block) {
        if (!block || typeof block !== "object")
            return "";
        const spend = Number(block.cost || 0);
        const tokens = Number(block.tokens || 0);
        const remText = root.activeBlockRemainingText(block);
        const parts = [];
        if (spend > 0)
            parts.push(root.compactUsd(spend));
        if (tokens > 0)
            parts.push(i18n("%1 tok", Fmt.compactCount(tokens)));
        if (remText.length > 0)
            parts.push(remText);
        return parts.join(" · ");
    }

    function activeBlockBurnText(block) {
        if (!block || typeof block !== "object")
            return "";
        const burn = Number(block.burnRatePerHour || 0);
        if (burn <= 0)
            return "";
        const proj = block.projectedCost;
        if (proj !== null && proj !== undefined && Number(proj) > 0)
            return i18n("%1/hr · ~%2 proj", root.compactUsd(burn), root.compactUsd(Number(proj)));
        return i18n("%1/hr", root.compactUsd(burn));
    }

    function activeBlockProgress(block) {
        const _ = root.nowTick;
        return UIHelpers.activeBlockProgress(block, Date.now());
    }

    function normalizedCostLine(value, label) {
        return UIHelpers.normalizedCostLine(value, label);
    }

    function todayCostText(cost) {
        const val = root.todayCostValue(cost);
        return val.length > 0 ? i18n("Today: %1", val) : "";
    }

    function weekCostText(cost) {
        const val = root.weekCostValue(cost);
        return val.length > 0 ? i18n("Last 7 days: %1", val) : "";
    }

    function monthCostText(cost) {
        const val = root.monthCostValue(cost);
        return val.length > 0 ? i18n("Last 30 days: %1", val) : "";
    }

    function costLineValue(text, label) {
        return UIHelpers.costLineValue(text, label);
    }

    // Only show the cost section when we actually have data — empty
    // "Local estimate unavailable" placeholders look broken.
    function hasCostSection() {
        if (root.isAllView())
            return false;
        return root.hasCostSummary();
    }

    function providerChartHistory() {
        const charts = root.chartHistory || ({
        });
        return charts[root.selectedProvider] || ({
        });
    }

    function isViewingHistory() {
        return root.costHistoryDate.length > 0;
    }

    function activeHistoryMatch() {
        if (!root.isViewingHistory())
            return null;
        const d = root.costHistoryData;
        if (!d || !d.ok)
            return null;
        if (String(d.provider || "") !== root.selectedProvider)
            return null;
        if (String(d.mode || "") !== root.costGraphMode)
            return null;
        if (String(d.date || "") !== root.costHistoryDate)
            return null;
        return d;
    }

    function isHistoryPartial() {
        const match = root.activeHistoryMatch();
        return Boolean(match && match.partial === true);
    }

    function isHistoryAggregateOnly() {
        const match = root.activeHistoryMatch();
        if (!match || match.fromArchive !== true)
            return false;
        const totalTokens = Number(match.totalTokens || 0);
        const totalCost = Number(match.totalCost || 0);
        if (totalTokens <= 0 && totalCost <= 0)
            return false;
        const buckets = match.buckets || [];
        return root.costHistoryTotal(buckets, root.costGraphMode === "month") <= 0;
    }

    function stepCostPeriod(delta) {
        const today = root.todayIsoDate();
        const base = root.costHistoryDate.length > 0 ? root.costHistoryDate : today;
        const nextDate = UIHelpers.stepPeriodDate(base, root.costGraphMode, delta);
        if (nextDate.length === 0)
            return;
        if (UIHelpers.isPeriodCurrent(nextDate, today, root.costGraphMode)) {
            root.resetCostPeriod();
            return;
        }
        root._historyStepPending = true;
        root.costHistoryDate = nextDate;
        root.costHistoryRequested(root.selectedProvider, root.costGraphMode, nextDate);
        root._historyStepPending = false;
    }

    function retryCostHistory() {
        if (!root.isViewingHistory())
            return;
        root.costHistoryRequested(root.selectedProvider, root.costGraphMode, root.costHistoryDate);
    }

    function retryChartHistory() {
        if (root.isViewingHistory())
            return;
        root.chartHistoryRetryRequested();
    }

    function resetCostPeriod() {
        if (root.costHistoryDate.length > 0)
            root.costHistoryDate = "";
        root.costHistoryCleared();
    }

    function canCopyCostCsv() {
        const mode = root.costGraphMode;
        if (root.isViewingHistory()) {
            if (root.costHistoryLoading || root._historyStepPending || root.costHistoryError.length > 0)
                return false;
            if (root.isHistoryAggregateOnly())
                return true;
            const match = root.activeHistoryMatch();
            const histBuckets = (match && match.buckets) ? match.buckets : [];
            if (histBuckets.length === 0)
                return false;
            if (mode === "month") {
                for (let i = 0; i < histBuckets.length; ++i) {
                    if (histBuckets[i] && histBuckets[i].inMonth === true)
                        return true;
                }
                return false;
            }
            return true;
        }
        if (root.chartHistoryLoading || root.chartHistoryError.length > 0)
            return false;
        const buckets = mode === "day"
            ? root.costHourHistory()
            : (mode === "month" ? root.costMonthHistory() : root.costWeekHistory());
        if (!buckets || buckets.length === 0)
            return false;
        if (mode === "month") {
            for (let i = 0; i < buckets.length; ++i) {
                if (buckets[i] && buckets[i].inMonth === true)
                    return true;
            }
            return false;
        }
        return true;
    }

    function costCsvForCurrentPeriod() {
        if (!root.canCopyCostCsv())
            return "";
        const mode = root.costGraphMode;
        if (root.isViewingHistory()) {
            const match = root.activeHistoryMatch();
            const dateIso = match ? String(match.date || root.costHistoryDate) : root.costHistoryDate;
            if (root.isHistoryAggregateOnly()) {
                return UIHelpers.formatPeriodCsv(root.selectedProvider, mode, [], dateIso, {
                    "totalTokens": Number(match.totalTokens || 0),
                    "totalCost": Number(match.totalCost || 0)
                });
            }
            const buckets = (match && match.buckets) ? match.buckets : [];
            return UIHelpers.formatPeriodCsv(root.selectedProvider, mode, buckets, dateIso);
        }
        const buckets = mode === "day"
            ? root.costHourHistory()
            : (mode === "month" ? root.costMonthHistory() : root.costWeekHistory());
        return UIHelpers.formatPeriodCsv(root.selectedProvider, mode, buckets, root.todayIsoDate());
    }

    function liveWeekHistory() {
        const cost = root.costSummary() || ({
        });
        if (cost.weeklyTokenUsage !== undefined && cost.weeklyTokenUsage !== null)
            return cost.weeklyTokenUsage;
        if (cost.daily !== undefined && cost.daily !== null)
            return cost.daily;
        const loaded = root.providerChartHistory();
        return loaded.weeklyTokenUsage || [];
    }

    function liveMonthHistory() {
        const cost = root.costSummary() || ({
        });
        if (cost.monthlyTokenUsage !== undefined && cost.monthlyTokenUsage !== null)
            return cost.monthlyTokenUsage;
        const loaded = root.providerChartHistory();
        return loaded.monthlyTokenUsage || [];
    }

    function liveHourHistory() {
        const cost = root.costSummary() || ({
        });
        if (cost.hourlyTokenUsage !== undefined && cost.hourlyTokenUsage !== null)
            return cost.hourlyTokenUsage;
        const loaded = root.providerChartHistory();
        return loaded.hourlyTokenUsage || [];
    }

    // Keep the active chart buckets during an in-flight history load so CostPopout
    // Repeaters reuse their existing 7 / 24 / 42 delegates instead of tearing down to 0.
    function retainedHistoryBuckets(mode, liveBuckets) {
        const d = root.costHistoryData;
        if (d && d.ok
                && String(d.provider || "") === root.selectedProvider
                && String(d.mode || "") === mode
                && d.buckets && d.buckets.length > 0)
            return d.buckets;
        return liveBuckets;
    }

    function costWeekHistory() {
        if (root.isViewingHistory()) {
            const match = root.activeHistoryMatch();
            if (match && match.buckets)
                return match.buckets;
            if (root.costHistoryLoading || root._historyStepPending)
                return root.retainedHistoryBuckets("week", root.liveWeekHistory());
            return [];
        }
        return root.liveWeekHistory();
    }

    function costMonthHistory() {
        if (root.isViewingHistory()) {
            const match = root.activeHistoryMatch();
            if (match && match.buckets)
                return match.buckets;
            if (root.costHistoryLoading || root._historyStepPending)
                return root.retainedHistoryBuckets("month", root.liveMonthHistory());
            return [];
        }
        return root.liveMonthHistory();
    }

    function costHourHistory() {
        if (root.isViewingHistory()) {
            const match = root.activeHistoryMatch();
            if (match && match.buckets)
                return match.buckets;
            if (root.costHistoryLoading || root._historyStepPending)
                return root.retainedHistoryBuckets("day", root.liveHourHistory());
            return [];
        }
        return root.liveHourHistory();
    }

    function maxCostTokens(history, monthOnly) {
        let maxTokens = 0;
        for (let i = 0; i < history.length; ++i) {
            if (monthOnly && history[i].inMonth !== true)
                continue;

            maxTokens = Math.max(maxTokens, Number(history[i].tokens || 0));
        }
        return Math.max(1, maxTokens);
    }

    function costHistoryTotal(history, monthOnly) {
        let total = 0;
        for (let i = 0; i < history.length; ++i) {
            if (monthOnly && history[i].inMonth !== true)
                continue;

            total += Number(history[i].tokens || 0);
        }
        return total;
    }

    function maxMonthTokens() {
        return root.maxCostTokens(root.costMonthHistory(), true);
    }

    // Locale-aware date formatting (QML's Date.prototype.toLocaleDateString extension) so
    // the tooltip head follows the system locale's month names/order instead of a
    // hardcoded English array — i18n() alone wouldn't translate these (no catalog ships).
    function shortMonthDate(iso) {
        const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
        if (!m)
            return "";

        const date = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
        return date.toLocaleDateString(Qt.locale(), "MMM d");
    }

    function costGraphTotal() {
        if (root.costGraphMode === "day")
            return root.costHistoryTotal(root.costHourHistory(), false);

        const monthMode = root.costGraphMode === "month";
        return root.costHistoryTotal(monthMode ? root.costMonthHistory() : root.costWeekHistory(), monthMode);
    }

    // Optional YYYY-MM-DD override for offscreen render baselines (tools/preview/screenshot.qml);
    // empty in the live widget so local today advances only when localTodayIso rolls over.
    property string todayOverride: ""
    property string localTodayIso: UIHelpers.localIsoDate(Date.now())

    function syncLocalTodayIso() {
        const next = UIHelpers.localIsoDate(Date.now());
        if (next !== root.localTodayIso)
            root.localTodayIso = next;
    }

    function todayIsoDate() {
        if (root.todayOverride && root.todayOverride.length > 0)
            return root.todayOverride;
        return root.localTodayIso;
    }

    function monthGraphName() {
        const history = root.costMonthHistory();
        for (let i = 0; i < history.length; ++i) {
            const cell = history[i];
            if (cell && cell.inMonth === true) {
                const m = String(cell.date || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
                if (m) {
                    const date = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
                    return date.toLocaleDateString(Qt.locale(), "MMMM");
                }
            }
        }
        return "";
    }

    function monthGraphNameWithYear(iso) {
        const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
        if (!m)
            return "";
        const date = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
        return date.toLocaleDateString(Qt.locale(), "MMMM yyyy");
    }

    function costHistoryPeriodLabel() {
        if (!root.isViewingHistory())
            return "";
        const match = root.activeHistoryMatch();
        if (root.costGraphMode === "day")
            return root.shortMonthDate(root.costHistoryDate) || root.costHistoryDate;
        if (root.costGraphMode === "month")
            return root.monthGraphNameWithYear(root.costHistoryDate) || root.monthGraphName() || root.costHistoryDate;
        const startLabel = root.shortMonthDate(match ? match.periodStart : UIHelpers.stepPeriodDate(root.costHistoryDate, "day", -6));
        const endLabel = root.shortMonthDate(match ? match.periodEnd : root.costHistoryDate);
        if (startLabel.length > 0 && endLabel.length > 0)
            return i18n("%1 – %2", startLabel, endLabel);
        return startLabel || endLabel || root.costHistoryDate;
    }

    function costHistorySummaryValue() {
        if (root.costHistoryLoading)
            return i18n("Loading…");
        if (root.costHistoryError.length > 0)
            return i18n("Unavailable");
        const match = root.activeHistoryMatch();
        const totalTokens = match ? Number(match.totalTokens || 0) : root.costGraphTotal();
        const totalCost = match ? Number(match.totalCost || 0) : 0;
        return i18n("%1 · %2 tok", root.compactUsd(totalCost), Fmt.compactCount(totalTokens));
    }

    function costHistoryProvenanceNote() {
        if (root.costHistoryLoading || root.costHistoryError.length > 0)
            return "";
        const match = root.activeHistoryMatch();
        if (!match)
            return "";
        const archived = match.fromArchive === true;
        const partial = match.partial === true;
        if (archived && partial)
            return i18n("Archived history · partial coverage");
        if (archived)
            return i18n("Archived history");
        if (partial)
            return i18n("Partial history coverage");
        return "";
    }

    function costGraphSubtitle() {
        if (root.isViewingHistory()) {
            if (root.costHistoryLoading)
                return i18n("Loading…");
            if (root.costHistoryError.length > 0)
                return i18n("Query failed");
            const match = root.activeHistoryMatch();
            const totalTokens = match ? Number(match.totalTokens || 0) : root.costGraphTotal();
            const totalCost = match ? Number(match.totalCost || 0) : 0;
            const total = Fmt.compactCount(totalTokens);
            const costText = root.compactUsd(totalCost);
            const archived = root.isHistoryAggregateOnly();
            if (root.costGraphMode === "day") {
                const label = root.longMonthDate(root.costHistoryDate) || root.costHistoryDate;
                if (archived)
                    return i18n("%1 · %2 · %3 tok · archived", label, costText, total);
                return i18n("%1 · %2 · %3 tok", label, costText, total);
            }
            if (root.costGraphMode === "month") {
                const label = root.monthGraphNameWithYear(root.costHistoryDate) || root.monthGraphName();
                if (root.isHistoryPartial() && archived)
                    return i18n("%1 · %2 · %3 tok · partial · archived", label, costText, total);
                if (root.isHistoryPartial())
                    return i18n("%1 · %2 · %3 tok · partial", label, costText, total);
                if (archived)
                    return i18n("%1 · %2 · %3 tok · archived", label, costText, total);
                return i18n("%1 · %2 · %3 tok", label, costText, total);
            }
            const startLabel = root.shortMonthDate(match ? match.periodStart : UIHelpers.stepPeriodDate(root.costHistoryDate, "day", -6));
            const endLabel = root.shortMonthDate(match ? match.periodEnd : root.costHistoryDate);
            if (archived)
                return i18n("%1 – %2 · %3 · %4 tok · archived", startLabel, endLabel, costText, total);
            return i18n("%1 – %2 · %3 · %4 tok", startLabel, endLabel, costText, total);
        }

        if (root.chartHistoryLoading)
            return i18n("Loading…");
        if (root.chartHistoryError.length > 0)
            return i18n("Chart unavailable");

        const total = Fmt.compactCount(root.costGraphTotal());
        if (root.costGraphMode === "day")
            return i18n("%1 today", total);

        if (root.costGraphMode === "month") {
            const monthName = root.monthGraphName();
            return monthName.length > 0
                ? i18n("%1 · %2 tokens", monthName, total)
                : i18n("%1 this month", total);
        }
        return i18n("%1 this week", total);
    }

    function monthCellTemporalState(cell) {
        return UIHelpers.monthCellTemporalState(cell, root.todayIsoDate());
    }

    function monthCellIsToday(cell) {
        return root.monthCellTemporalState(cell) === "today";
    }

    function monthCellDayText(cell) {
        if (!cell || cell.inMonth !== true)
            return "";
        return UIHelpers.isoDayNumber(cell.date);
    }

    function monthCellTextColor(cell, fillOpacity) {
        const state = root.monthCellTemporalState(cell);
        if (state === "out")
            return "transparent";
        const tokens = Number(cell.tokens || 0);
        if (tokens > 0) {
            const effectiveOpacity = fillOpacity !== undefined ? fillOpacity : root.monthCellOpacity(cell);
            return Fmt.contrastTextColor(root.accentColor(), effectiveOpacity, root.lightTheme ? root.themeSurface : undefined);
        }
        if (state === "today")
            return root.primaryTextColor(0.96);
        if (state === "future")
            return root.mutedTextColor(0.55);
        return root.mutedTextColor(0.72);
    }

    function monthCellOpacity(cell, maxTokens) {
        if (!cell || cell.inMonth !== true)
            return 0;

        const tokens = Number(cell.tokens || 0);
        if (tokens <= 0)
            return root.monthCellTemporalState(cell) === "future" ? 0.7 : 1;

        const peak = (maxTokens !== undefined && maxTokens > 0) ? maxTokens : root.maxMonthTokens();
        const ratio = Math.max(0, Math.min(1, tokens / peak));
        return root.usageOpacityFromRatio(ratio, 0.28, 0.92);
    }

    function monthCellColor(cell) {
        if (!cell || cell.inMonth !== true)
            return "transparent";

        const tokens = Number(cell.tokens || 0);
        if (tokens <= 0) {
            return root.monthCellTemporalState(cell) === "future"
                ? root.neutralUsageColor(0.06)
                : root.neutralUsageColor(0.16);
        }

        return root.accentColor();
    }

    function formatTooltipUsd(value) {
        const amount = Number(value || 0);
        if (!isFinite(amount) || amount <= 0)
            return "$" + (0).toLocaleString(Qt.locale(), 'f', 2);
        if (amount < 0.01)
            return "<$" + (0.01).toLocaleString(Qt.locale(), 'f', 2);
        if (amount < 1)
            return "$" + amount.toLocaleString(Qt.locale(), 'f', 3);
        return "$" + amount.toLocaleString(Qt.locale(), 'f', 2);
    }

    function shortWeekday(iso, fallback) {
        const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
        if (!m)
            return String(fallback || "");
        const date = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
        return date.toLocaleDateString(Qt.locale(), "ddd");
    }

    function longMonthDate(iso) {
        const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
        if (!m)
            return "";
        const date = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
        return date.toLocaleDateString(Qt.locale(), "MMMM d");
    }

    // Tooltips are TWO compact lines (date on top, "N tok · $cost" below) so the box
    // stays narrow enough to never be cut off at the popout edge while still following
    // the cursor — see the chartTip x clamp.
    function monthCellTooltipText(cell) {
        if (!cell || cell.inMonth !== true)
            return "";
        const dateLabel = root.longMonthDate(cell.date);
        const tokens = Number(cell.tokens || 0);
        if (tokens <= 0) {
            const emptyLabel = root.monthCellTemporalState(cell) === "future"
                ? i18n("Upcoming")
                : i18n("No usage");
            return dateLabel + "\n" + emptyLabel;
        }
        const costValue = Number(cell.cost || 0);
        const costText = costValue > 0 ? " · " + root.formatTooltipUsd(costValue) : "";
        return dateLabel + "\n" + i18n("%1 tok", Fmt.compactCount(tokens)) + costText;
    }

    function formatHourLong(hour) {
        const h = Math.max(0, Math.min(23, Number(hour || 0)));
        const date = new Date(2000, 0, 1, h, 0, 0);
        // "AP" is Qt's locale-aware AM/PM designator (translated per-locale), replacing the
        // hardcoded " AM"/" PM" literals.
        return date.toLocaleTimeString(Qt.locale(), "h AP");
    }

    function hourTooltipText(item) {
        if (!item)
            return "";
        const head = root.formatHourLong(item.hour);
        const tokens = Number(item.tokens || 0);
        if (tokens <= 0)
            return head + "\n" + i18n("No usage");
        const costValue = Number(item.cost || 0);
        const costText = costValue > 0 ? " · " + root.formatTooltipUsd(costValue) : "";
        return head + "\n" + i18n("%1 tok", Fmt.compactCount(tokens)) + costText;
    }

    function weekDayTooltipText(item) {
        if (!item)
            return "";
        const dayName = root.shortWeekday(item.date, item.day);
        const dateLabel = root.shortMonthDate(item.date);
        const head = (dayName ? dayName + ", " : "") + dateLabel;
        const tokens = Number(item.tokens || 0);
        if (tokens <= 0)
            return head + "\n" + i18n("No usage");
        const costValue = Number(item.cost || 0);
        const costText = costValue > 0 ? " · " + root.formatTooltipUsd(costValue) : "";
        return head + "\n" + i18n("%1 tok", Fmt.compactCount(tokens)) + costText;
    }

    // Append the bucket's per-model breakdown to a chart tooltip — one "Model  Ntok · $x"
    // line per backend per-bucket models row (already top-4 by cost). Called only for the
    // CLICKED bucket (chartArea.expandedKey); hover tips stay the two base lines.
    // totalLabel ("Daily total"/"Hourly total") prefixes the base total line in the
    // expanded view only — once a single model dominates a bucket, the unlabeled total
    // reads as a nameless model row right above a near-identical named one.
    function withModelLines(base, bucket, totalLabel) {
        // Duck-type on length, NOT Array.isArray: a bucket that crossed a Repeater
        // boundary (modelData) carries `models` as a QVariantList, which indexes and
        // has .length like an array but fails Array.isArray — that silently dropped
        // every breakdown row.
        const rows = (bucket && bucket.models && bucket.models.length > 0) ? bucket.models : [];
        let text = base;
        if (rows.length > 0 && totalLabel) {
            // The total is base's second line ("<date>\n<N tok · $x>"); a "No usage"
            // bucket never gets here (no model rows), so the prefix can't land on it.
            const nl = text.indexOf("\n");
            if (nl >= 0)
                text = text.slice(0, nl + 1) + totalLabel + "   " + text.slice(nl + 1);
        }
        for (let i = 0; i < rows.length; ++i) {
            const r = rows[i];
            const costValue = Number(r.cost || 0);
            const costText = costValue > 0 ? " · " + root.formatTooltipUsd(costValue) : "";
            text += "\n" + root.prettyModelName(r.model) + "   "
                    + i18n("%1 tok", Fmt.compactCount(Number(r.tokens || 0))) + costText;
        }
        return text;
    }

    function isItemFocusable(item) {
        if (!item || !item.visible || !item.enabled)
            return false;
        for (let it = item.parent; it; it = it.parent) {
            if (!it.visible || !it.enabled)
                return false;
        }
        return true;
    }

    function restoreFocusOrFallback(preferredItem) {
        if (root.isItemFocusable(preferredItem)) {
            preferredItem.forceActiveFocus(Qt.OtherFocusReason);
            return true;
        }
        if (providerDock && providerDock.focusSelectedTab && providerDock.focusSelectedTab())
            return true;
        if (heroPanel && heroPanel.focusRefreshButton && heroPanel.focusRefreshButton())
            return true;
        const first = root.nextItemInFocusChain(true);
        if (first && first !== root && root.isItemFocusable(first)) {
            first.forceActiveFocus(Qt.OtherFocusReason);
            return true;
        }
        return false;
    }

    function focusAfterProviderSwitch() {
        if (providerDock && providerDock.focusSelectedTab && providerDock.focusSelectedTab())
            return true;
        if (heroPanel && heroPanel.focusRefreshButton && heroPanel.focusRefreshButton())
            return true;
        return root.restoreFocusOrFallback(null);
    }

    function focusSelectedTabFromShortcut() {
        root.keyNavigating = true;
        if (providerDock && providerDock.focusSelectedTab && providerDock.focusSelectedTab())
            return true;
        return root.focusAfterProviderSwitch();
    }

    function isTextInputFocused(sourceWindow) {
        if (settingsPopout && settingsPopout.budgetEditing)
            return true;
        const win = (sourceWindow && sourceWindow.activeFocusItem !== undefined)
            ? sourceWindow
            : root.Window.window;
        const focused = win ? win.activeFocusItem : null;
        if (!focused)
            return false;
        const typeName = String(focused);
        return typeName.indexOf("TextInput") >= 0
            || typeName.indexOf("TextEdit") >= 0
            || (typeof focused.insert === "function" && typeof focused.text === "string");
    }

    function handlePopupShortcut(event, sourceWindow) {
        if (!event)
            return false;
        const editingText = root.isTextInputFocused(sourceWindow);
        const isRefresh = event.matches(StandardKey.Refresh)
            || (event.key === Qt.Key_R && event.modifiers === Qt.ControlModifier);
        if (isRefresh) {
            event.accepted = true;
            root.keyNavigating = true;
            if (!event.isAutoRepeat && !root.loading)
                root.refreshRequested();
            return true;
        }
        if (event.matches(StandardKey.Preferences) || (event.key === Qt.Key_Comma && event.modifiers === Qt.ControlModifier)) {
            event.accepted = true;
            root.keyNavigating = true;
            if (!event.isAutoRepeat)
                root.toggleSettingsPopout(true);
            return true;
        }
        if (!editingText && (event.modifiers === Qt.AltModifier || event.modifiers === Qt.ControlModifier) && event.key >= Qt.Key_1 && event.key <= Qt.Key_9) {
            event.accepted = true;
            root.keyNavigating = true;
            if (!event.isAutoRepeat) {
                const tabs = root.switcherTabs();
                const idx = event.key - Qt.Key_1;
                if (idx < tabs.length) {
                    const targetProvider = tabs[idx];
                    const fromFlyout = root.settingsDrawerOpen || root.costDrawerOpen
                        || (sourceWindow && sourceWindow !== root && sourceWindow !== root.Window.window);
                    if (fromFlyout) {
                        root.settingsOpener = null;
                        root.costOpener = null;
                        root.settingsDrawerOpen = false;
                        root.costDrawerOpen = false;
                    } else {
                        root.costDrawerOpen = false;
                    }
                    if (root.selectedProvider === targetProvider) {
                        root.pendingTabFocusFromShortcut = false;
                        root.focusSelectedTabFromShortcut();
                    } else {
                        root.pendingTabFocusFromShortcut = true;
                        root.providerRequested(targetProvider);
                    }
                }
            }
            return true;
        }
        return false;
    }

    function captureOpener(host, fromKeyboard) {
        const target = host || root;
        const win = target === root
            ? root.Window.window
            : (target && target.Window ? target.Window.window : null);
        const opener = win ? win.activeFocusItem : null;
        const openedByKeyboard = fromKeyboard === true
            || (fromKeyboard === undefined && !!(opener && opener.lastActivatedByKeyboard === true));
        return {
            "opener": opener,
            "openedByKeyboard": openedByKeyboard
        };
    }

    function toggleCostPopout(fromKeyboard) {
        if (!root.hasCostSection()) {
            root.costDrawerOpen = false;
            return ;
        }
        root.settingsDrawerOpen = false;  // the two flyouts are mutually exclusive
        // Preserve the user's last selected costGraphMode across popout reopens.
        if (!root.costDrawerOpen) {
            const captured = root.captureOpener(root, fromKeyboard);
            root.costOpener = captured.opener;
            root.costOpenedByKeyboard = captured.openedByKeyboard;
        }
        root.costDrawerOpen = !root.costDrawerOpen;
    }

    function toggleSettingsPopout(fromKeyboard) {
        root.costDrawerOpen = false;  // mutually exclusive with the cost flyout
        root.settingsTargetSection = "";
        if (!root.settingsDrawerOpen) {
            const captured = root.captureOpener(root, fromKeyboard);
            root.settingsOpener = captured.opener;
            root.settingsOpenedByKeyboard = captured.openedByKeyboard;
        }
        root.settingsDrawerOpen = !root.settingsDrawerOpen;
    }

    function openSettingsToStatusLine() {
        root.costDrawerOpen = false;
        if (!root.settingsDrawerOpen) {
            const win = root.Window.window;
            root.settingsOpener = win ? win.activeFocusItem : null;
        }
        root.settingsScrollToStatusLine = true;
        root.settingsDrawerOpen = true;
    }

    function openProfileSettings(opener) {
        root.costDrawerOpen = false;
        const win = root.Window.window;
        root.settingsOpener = opener || (win ? win.activeFocusItem : null);
        root.settingsOpenedByKeyboard = !!(root.settingsOpener && root.settingsOpener.lastActivatedByKeyboard === true);
        root.settingsTargetSection = "browserProfiles";
        root.settingsDrawerOpen = true;
    }

    function openRequestedSettings() {
        if (!root.settingsRequested || !root.hostExpanded)
            return;
        root.settingsRequestHandled();
        // Deferred: opening in the same turn as the expand anchors the flyout to a window
        // that isn't mapped yet.
        Qt.callLater(() => {
            root.costDrawerOpen = false;
            root.settingsTargetSection = "";
            root.settingsOpenedByKeyboard = false;
            root.settingsDrawerOpen = true;
        });
    }

    onSettingsRequestedChanged: root.openRequestedSettings()
    Component.onCompleted: {
        if (root.currentCostModelCount > 0)
            root.lastCostModelCount = root.currentCostModelCount;
        root.openRequestedSettings();
    }

    // --- Settings config reads (with defaults matching backend.public_config) ---
    function configValue(key, fallback) {
        const c = root.telemetry && root.telemetry.config;
        return (c && c[key] !== undefined && c[key] !== null) ? c[key] : fallback;
    }
    function panelModeValue() {
        return String(root.configValue("panelDisplayMode", "percent"));
    }
    function usageDisplayModeValue() {
        return UIHelpers.isRemainingUsageMode(root.telemetry) ? "remaining" : "used";
    }
    function showRemainingUsage() {
        return root.usageDisplayModeValue() === "remaining";
    }
    function defaultProviderValue() {
        return String(root.configValue("defaultProvider", ""));
    }
    function panelProviderValue() {
        const val = String(root.configValue("panelProvider", ""));
        if (val.length > 0)
            return val;
        const enabled = root.providersValue();
        return enabled.length >= 2 ? "all" : (enabled.length > 0 ? enabled[0] : "all");
    }
    function notificationsEnabledValue() {
        return root.configValue("notificationsEnabled", true) !== false;
    }
    function resetAlertsEnabledValue() {
        return root.configValue("resetAlertsEnabled", true) !== false;
    }
    function warningPulseEnabledValue() {
        return root.configValue("warningPulseEnabled", true) !== false;
    }
    function claudeSignInFallbackValue() {
        return root.configValue("claudeSignInFallback", false) === true;
    }
    function offlinePricingValue() {
        return root.configValue("offlinePricing", false) === true;
    }
    function browserProfileValue() {
        return String(root.configValue("browserProfile", "")).trim();
    }
    function browserProfileDisplayLabel(profileId) {
        const raw = String(profileId || "").trim();
        if (raw.length === 0)
            return i18n("Auto");
        const sep = raw.indexOf(":");
        if (sep > 0 && sep < raw.length - 1)
            return raw.slice(0, sep) + " · " + raw.slice(sep + 1);
        return raw;
    }
    function browserProfileOptions() {
        const out = [{
            "id": "",
            "label": i18n("Auto")
        }];
        const seen = ({ "": true });
        const d = root.telemetry && root.telemetry.diagnostics;
        const browser = d && d.browser ? d.browser : null;
        const list = browser && browser.availableProfiles ? browser.availableProfiles : [];
        for (let i = 0; i < list.length; ++i) {
            const item = list[i];
            if (!item)
                continue;
            const b = String(item.browser || "").trim();
            const p = String(item.profile || "").trim();
            const id = String(item.id || (b && p ? (b + ":" + p) : "")).trim();
            if (id.length === 0 || seen[id])
                continue;
            seen[id] = true;
            out.push({
                "id": id,
                "label": p.length > 0 ? (b + " · " + p) : (b || id)
            });
        }
        const pinned = root.browserProfileValue();
        if (pinned.length > 0 && !seen[pinned]) {
            out.push({
                "id": pinned,
                "label": root.browserProfileDisplayLabel(pinned)
            });
        }
        return out;
    }
    function browserProfileCaption() {
        const pinned = root.browserProfileValue();
        if (pinned.length > 0)
            return i18n("Providers on Default use %1. Per-provider overrides never switch silently.", root.browserProfileDisplayLabel(pinned));
        return i18n("Providers on Auto use the most recently active browser profile. Per-provider overrides never switch silently.");
    }
    function providerSourcesValue() {
        const s = root.configValue("providerSources", ({}));
        return (s && typeof s === "object") ? s : ({});
    }
    function providerSourceValue(key) {
        const s = root.providerSourcesValue();
        const v = s[key];
        return (typeof v === "string" && v.length > 0) ? v : "auto";
    }
    function setProviderSource(key, value) {
        const current = root.providerSourcesValue();
        const next = {
            "claude": current.claude || "auto",
            "codex": current.codex || "auto",
            "grok": current.grok || "auto"
        };
        next[key] = value;
        root.configChangeRequested({
            "providerSources": next
        });
    }
    function integrationInfo(key) {
        const d = root.telemetry && root.telemetry.diagnostics;
        const map = d && d.integrations;
        const entry = map && map[key];
        return (entry && typeof entry === "object") ? entry : ({});
    }
    readonly property var cookieSourceProviderKeys: ["claude", "gemini", "codex"]
    function cookieSourcesValue() {
        return {
            "claude": UIHelpers.cookieSourceForProvider(root.telemetry, "claude"),
            "gemini": UIHelpers.cookieSourceForProvider(root.telemetry, "gemini"),
            "codex": UIHelpers.cookieSourceForProvider(root.telemetry, "codex")
        };
    }
    function cookieSourceFor(providerKey) {
        return UIHelpers.cookieSourceForProvider(root.telemetry, providerKey);
    }
    function manualCookieStatusFor(providerKey) {
        return UIHelpers.manualCookieStatusForProvider(root.telemetry, providerKey);
    }
    function manualCookieStatusForAccount(providerKey, accountId) {
        return UIHelpers.manualCookieStatusForAccount(root.telemetry, providerKey, accountId);
    }
    function providerAccountsFor(providerKey) {
        const key = providerKey || root.selectedProvider;
        return UIHelpers.providerAccounts(root.telemetry, key);
    }
    function snapshotAccountsFor(providerKey) {
        const key = providerKey || root.selectedProvider;
        return UIHelpers.snapshotAccountsForProvider(root.telemetry, key);
    }
    function activeAccountIdFor(providerKey) {
        const key = providerKey || root.selectedProvider;
        return UIHelpers.activeAccountIdForProvider(root.telemetry, key);
    }
    function activeAccountLabel(providerKey) {
        const key = providerKey || root.selectedProvider;
        const acct = UIHelpers.activeAccountData(root.telemetry, key);
        return acct && acct.label ? String(acct.label) : i18n("Default");
    }
    function hasMultipleAccounts(providerKey) {
        const key = providerKey || root.selectedProvider;
        if (root.isAllView() || root.cookieSourceProviderKeys.indexOf(key) < 0)
            return false;
        return UIHelpers.providerAccounts(root.telemetry, key).length > 1;
    }
    function accountUsageSummaryText(acct) {
        return UIHelpers.accountPrimaryUsageText(acct, UIHelpers.isRemainingUsageMode(root.telemetry));
    }
    function setProviderAccounts(providerKey, accountsList) {
        const patch = {};
        patch[providerKey] = accountsList;
        root.configChangeRequested({ "accounts": patch });
    }
    function toggleAccountMenu() {
        if (!root.hasMultipleAccounts()) {
            root.accountMenuOpen = false;
            return;
        }
        root.accountMenuOpen = !root.accountMenuOpen;
    }
    function openAccountSettings(providerKey) {
        root.accountMenuOpen = false;
        root.settingsTargetSection = "browserProfiles";
        root.openSettingsPopout();
    }
    function setCookieSource(providerKey, source) {
        const next = root.cookieSourcesValue();
        next[providerKey] = source;
        root.configChangeRequested({
            "cookieSources": next
        });
    }
    function availableBrowserStores() {
        return UIHelpers.availableBrowserStores(root.telemetry);
    }
    function thresholdsValue() {
        const t = root.configValue("notificationThresholds", [90, 100]);
        return Array.isArray(t) ? t : [90, 100];
    }
    function thresholdActive(v) {
        return root.thresholdsValue().indexOf(v) >= 0;
    }
    function toggleThreshold(v) {
        let t = root.thresholdsValue().slice();
        const i = t.indexOf(v);
        if (i >= 0) {
            if (t.length <= 1)
                return ;  // keep at least one alert level on (don't clear to "never")
            t.splice(i, 1);
        } else {
            t.push(v);
        }
        t.sort((a, b) => a - b);
        root.configChangeRequested({
            "notificationThresholds": t
        });
    }

    readonly property var allProviderKeys: UIHelpers.ALL_PROVIDER_KEYS
    function providersValue() {
        const p = root.configValue("providers", UIHelpers.DEFAULT_PROVIDER_KEYS);
        return Array.isArray(p) && p.length > 0 ? p : UIHelpers.DEFAULT_PROVIDER_KEYS;
    }
    function orderedProviderKeys() {
        const enabled = root.providersValue();
        const out = [];
        for (let i = 0; i < enabled.length; ++i) {
            const k = enabled[i];
            if (root.allProviderKeys.indexOf(k) >= 0 && out.indexOf(k) < 0)
                out.push(k);
        }
        for (let i = 0; i < root.allProviderKeys.length; ++i) {
            const k = root.allProviderKeys[i];
            if (out.indexOf(k) < 0)
                out.push(k);
        }
        return out;
    }
    function openOnProviderKeys() {
        const enabled = root.providersValue();
        const out = [];
        for (let i = 0; i < enabled.length; ++i) {
            const k = enabled[i];
            if (root.allProviderKeys.indexOf(k) >= 0 && out.indexOf(k) < 0)
                out.push(k);
        }
        const active = out.length > 0 ? out : root.allProviderKeys;
        return active.length >= 2 ? ["all"].concat(active) : active;
    }
    function providerEnabled(key) {
        return root.providersValue().indexOf(key) >= 0;
    }
    function toggleProvider(key) {
        let p = root.providersValue().slice();
        const i = p.indexOf(key);
        if (i >= 0) {
            if (p.length <= 1)
                return ;  // keep at least one provider visible
            p.splice(i, 1);
        } else {
            p.push(key);
        }
        root.configChangeRequested({
            "providers": p
        });
    }
    function moveProvider(key, delta) {
        let p = root.providersValue().slice();
        const i = p.indexOf(key);
        const target = i + delta;
        if (i < 0 || target < 0 || target >= p.length)
            return ;
        const tmp = p[target];
        p[target] = p[i];
        p[i] = tmp;
        root.configChangeRequested({
            "providers": p
        });
    }
    // Per-provider mute. A muted provider raises no notifications and is dropped
    // from the panel's badge/attention logic; it stays visible in the popup with a muted hint.
    function mutedProvidersValue() {
        return UIHelpers.mutedProviders(root.telemetry);
    }
    function providerMuted(key) {
        return root.mutedProvidersValue().indexOf(key) >= 0;
    }
    function toggleMuted(key) {
        let m = root.mutedProvidersValue().slice();
        const i = m.indexOf(key);
        if (i >= 0)
            m.splice(i, 1);
        else
            m.push(key);
        const ordered = root.allProviderKeys.filter((k) => m.indexOf(k) >= 0);
        root.configChangeRequested({
            "mutedProviders": ordered
        });
    }

    function providerShortLabel(key) {
        return UIHelpers.providerShortLabel(key);
    }

    function dashboardUrl() {
        return UIHelpers.dashboardUrl(root.selectedProvider);
    }

    function statusUrl() {
        return UIHelpers.statusUrl(root.selectedProvider);
    }

    function actionIcon(name) {
        return Qt.resolvedUrl("../images/action-icons/" + name + ".svg");
    }

    function quickActionRows() {
        // The strip is a fixed-height (44px) centered Row, so dropping an entry doesn't touch
        // actionFooterHeight()'s mirror.
        const common = [{
            "label": i18n("Refresh Now"),
            "shortLabel": i18n("Refresh"),
            "shortcut": i18n("Ctrl+R"),
            "icon": "view-refresh",
            "command": "refresh"
        }, {
            "label": i18n("Settings"),
            "shortLabel": i18n("Settings"),
            "shortcut": i18n("Ctrl+,"),
            "icon": "configure",
            "command": "settings"
        }];
        if (root.isAllView())
            return common;
        return [{
            "label": i18n("Usage Dashboard"),
            "shortLabel": i18n("Usage"),
            "icon": root.actionIcon("usage-dashboard"),
            "url": root.dashboardUrl()
        }, {
            "label": i18n("Status Page"),
            "shortLabel": i18n("Status"),
            "icon": root.actionIcon("status-page"),
            "url": root.statusUrl()
        }].concat(common);
    }

    function systemActionRows() {
        return [{
            "label": i18n("Close Panel"),
            "icon": "window-close",
            "command": "quit"
        }];
    }

    function actionRowHeight(row, index) {
        return root.scaledPx(30);
    }

    // Single-sourced All-AI footer heights shared by ActionFooter.qml and actionFooterHeight():
    // the header row (27, or 37 with the 4 px budget progress track) plus the expanded
    // per-provider breakdown.
    readonly property int allAiRowBaseHeight: root.scaledPx(27)
    readonly property int allAiBudgetTrackHeight: root.scaledPx(10)
    readonly property int allAiBreakdownRowHeight: root.scaledPx(root.minPointerTargetSize)
    readonly property int allAiBreakdownPadding: root.scaledPx(6)

    function allAiHeaderHeight() {
        return root.allAiRowBaseHeight + (root.monthlyBudgetValue() > 0 ? root.allAiBudgetTrackHeight : 0);
    }

    function allAiBreakdownHeight() {
        if (!root.allAiExpanded)
            return 0;
        const entries = root.allAiTotals().entries || [];
        if (entries.length === 0)
            return 0;
        return entries.length * root.allAiBreakdownRowHeight + root.allAiBreakdownPadding;
    }

    function allAiSectionHeight() {
        if (!root.allAiTotals().has)
            return 0;
        return root.allAiHeaderHeight() + root.allAiBreakdownHeight();
    }

    function actionFooterHeight() {
        const rows = root.systemActionRows();
        let height = 0;
        for (let i = 0; i < rows.length; ++i) {
            height += root.actionRowHeight(rows[i], i);
        }
        // All-AI cross-provider section (header + optional budget track + optional expanded
        // per-provider breakdown), shown only when some in-scope provider has cost data;
        // then 1px rule + quick-action strip (quickActionStripHeight) + 1px rule + system action rows (Quit).
        const allAi = root.allAiSectionHeight();
        return allAi + 1 + root.quickActionStripHeight + 1 + height;
    }

    function triggerAction(action, fromKeyboard) {
        const command = String(action && action.command || "");
        if (command === "refresh") {
            root.refreshRequested();
            return ;
        }
        if (command === "settings") {
            root.toggleSettingsPopout(fromKeyboard);
            return ;
        }
        if (command === "quit") {
            root.costDrawerOpen = false;
            root.closeRequested();
            return ;
        }
        const target = String(action && action.url || "");
        if (target.length > 0)
            root.openExternalUrlSafe(target);

    }

    function providerTierText() {
        const provider = root.providerData();
        const providerLabel = String(provider.label || root.selectedProvider || "").trim().toLowerCase();
        const providerKey = String(root.selectedProvider || "").trim().toLowerCase();
        const candidates = [provider.tier, provider.plan, provider.usageTier, provider.subscription, provider.subscriptionTier];
        for (let i = 0; i < candidates.length; ++i) {
            const text = String(candidates[i] || "").trim();
            const normalized = text.toLowerCase();
            if (text.length > 0 && normalized !== providerLabel && normalized !== providerKey)
                return text;

        }
        return "";
    }

    function providerSubtitleText() {
        const updated = root.updatedText();
        if (root.isAllView())
            return updated + " · " + i18n("%1 active", root.overviewProviders().length);
        const tier = root.providerTierText();
        return tier.length > 0 ? updated + " · " + tier : updated;
    }

    // Live-region text for ProviderHeader: announces refresh, pause, and stale state
    // transitions without reading nowTick so 30-second age ticks stay silent.
    function providerStatusAnnouncement() {
        if (root.isSelectedProviderRefreshing())
            return i18n("Refreshing");

        if (root.telemetry && root.telemetry.timestamp) {
            const cold = !root.liveLoaded;
            const paused = root.refreshPaused();
            const stale = root.liveLoaded && root.providerStale();

            if (cold && paused)
                return i18n("Cached (paused: screen locked)");
            if (cold)
                return i18n("Cached");
            if (paused)
                return i18n("Updated (paused: screen locked)");
            if (stale)
                return i18n("Updated (cached)");
            return i18n("Updated");
        }

        return i18n("Waiting for update");
    }

    // Bumped every 30 s by main.qml so updatedText() and reset countdowns advance
    // between refreshes (defaults to 0 for standalone previews without main.qml).
    property int nowTick: 0
    onNowTickChanged: root.syncLocalTodayIso()

    // The last background refresh was skipped because the screen was locked, so the
    // painted snapshot is deliberately stale ("paused"), not a failure.
    function refreshPaused() {
        const d = root.telemetry && root.telemetry.diagnostics;
        return !!(d && d.refresh_skipped === "screen-locked");
    }

    // Age in seconds of the reading the selected provider shows, or -1 without a usable
    // timestamp. Computed once per tick and shared by snapshotAgeSeconds(), stalenessLevel(),
    // updatedText(), and ProviderHeader so UIHelpers.readingAgeSeconds() runs once per tick.
    readonly property real currentSnapshotAgeSeconds: {
        const _ = root.nowTick;  // register the 30 s tick as a binding dependency
        const p = root.isAllView() ? null : root.providerData();
        return UIHelpers.readingAgeSeconds(p, root.telemetry ? root.telemetry.timestamp : "", Date.now());
    }

    function snapshotAgeSeconds() {
        return root.currentSnapshotAgeSeconds;
    }

    function isSelectedProviderRefreshing() {
        return root.loading && (root.refreshingProvider === "" || root.refreshingProvider === root.selectedProvider);
    }

    // 0 = fresh, 1 = stale (older than ~2× the refresh interval). Keyed off currentSnapshotAgeSeconds
    // so it advances while the popup is open. While loading we treat data as fresh (a refresh is
    // already in flight). Cache paints keep their original timestamp, so age is honest.
    readonly property int currentStalenessLevel: {
        if (root.isSelectedProviderRefreshing())
            return 0;
        const secs = root.currentSnapshotAgeSeconds;
        if (secs < 0)
            return 0;
        return secs > root.currentRefreshInterval() * 2 * 60 ? 1 : 0;
    }

    function stalenessLevel() {
        return root.currentStalenessLevel;
    }

    // Per-provider staleness: the backend's carry_forward_provider_last_good replaces a
    // transiently-failed claude/gemini/codex entry with the last-known-good one and stamps
    // stale=true on THAT provider's dict (independent of the top-level snapshot timestamp,
    // which may be fresh because the OTHER providers just refreshed fine). Guarded with
    // === true so an old-shape cached snapshot (no `stale` key) is safe.
    function providerStale() {
        return root.providerData().stale === true;
    }

    function updatedText() {
        if (root.isSelectedProviderRefreshing())
            return i18n("Refreshing");

        if (root.telemetry && root.telemetry.timestamp) {
            const secs = root.snapshotAgeSeconds();
            const age = UIHelpers.ageParts(Math.max(0, secs));
            const cold = !root.liveLoaded;
            const paused = root.refreshPaused();
            const stale = root.liveLoaded && root.providerStale();
            const agedStale = root.liveLoaded && root.stalenessLevel() > 0;

            if (cold && paused) {
                if (age.unit === "now")
                    return i18n("Cached · Updated just now (paused: screen locked)");
                if (age.unit === "m")
                    return i18np("Cached · Updated %1m ago (paused: screen locked)", "Cached · Updated %1m ago (paused: screen locked)", age.n);
                if (age.unit === "h")
                    return i18np("Cached · Updated %1h ago (paused: screen locked)", "Cached · Updated %1h ago (paused: screen locked)", age.n);
                return i18np("Cached · Updated %1d ago (paused: screen locked)", "Cached · Updated %1d ago (paused: screen locked)", age.n);
            }
            if (cold) {
                if (age.unit === "now")
                    return i18n("Cached · Updated just now");
                if (age.unit === "m")
                    return i18np("Cached · Updated %1m ago", "Cached · Updated %1m ago", age.n);
                if (age.unit === "h")
                    return i18np("Cached · Updated %1h ago", "Cached · Updated %1h ago", age.n);
                return i18np("Cached · Updated %1d ago", "Cached · Updated %1d ago", age.n);
            }
            if (paused) {
                if (age.unit === "now")
                    return i18n("Updated just now (paused: screen locked)");
                if (age.unit === "m")
                    return i18np("Updated %1m ago (paused: screen locked)", "Updated %1m ago (paused: screen locked)", age.n);
                if (age.unit === "h")
                    return i18np("Updated %1h ago (paused: screen locked)", "Updated %1h ago (paused: screen locked)", age.n);
                return i18np("Updated %1d ago (paused: screen locked)", "Updated %1d ago (paused: screen locked)", age.n);
            }
            if (stale) {
                if (age.unit === "now")
                    return i18n("Updated just now (cached)");
                if (age.unit === "m")
                    return i18np("Updated %1m ago (cached)", "Updated %1m ago (cached)", age.n);
                if (age.unit === "h")
                    return i18np("Updated %1h ago (cached)", "Updated %1h ago (cached)", age.n);
                return i18np("Updated %1d ago (cached)", "Updated %1d ago (cached)", age.n);
            }
            if (agedStale) {
                if (age.unit === "now")
                    return i18n("Updated just now (stale)");
                if (age.unit === "m")
                    return i18np("Updated %1m ago (stale)", "Updated %1m ago (stale)", age.n);
                if (age.unit === "h")
                    return i18np("Updated %1h ago (stale)", "Updated %1h ago (stale)", age.n);
                return i18np("Updated %1d ago (stale)", "Updated %1d ago (stale)", age.n);
            }
            if (age.unit === "now")
                return i18n("Updated just now");
            if (age.unit === "m")
                return i18np("Updated %1m ago", "Updated %1m ago", age.n);
            if (age.unit === "h")
                return i18np("Updated %1h ago", "Updated %1h ago", age.n);
            return i18np("Updated %1d ago", "Updated %1d ago", age.n);
        }

        return i18n("Waiting for update");
    }

    onSelectedProviderChanged: {
        const focusFromShortcut = root.pendingTabFocusFromShortcut;
        root.pendingTabFocusFromShortcut = false;
        root.accountMenuOpen = false;
        root.costDrawerOpen = false;
        root.resetCostPeriod();
        root.lastCostModelCount = root.costModelBreakdown().length;
        metricsScroller.contentY = 0;
        if (root.visible && root.hostExpanded && !root.settingsDrawerOpen && !root.costDrawerOpen) {
            if (focusFromShortcut) {
                Qt.callLater(root.focusSelectedTabFromShortcut);
            } else {
                const win = root.Window.window;
                if (win && !root.isItemFocusable(win.activeFocusItem))
                    Qt.callLater(root.focusAfterProviderSwitch);
            }
        }
    }
    onCostGraphModeChanged: {
        if (root.isViewingHistory()) {
            if (UIHelpers.isPeriodCurrent(root.costHistoryDate, root.todayIsoDate(), root.costGraphMode)) {
                root.resetCostPeriod();
            } else {
                root._historyStepPending = true;
                root.costHistoryRequested(root.selectedProvider, root.costGraphMode, root.costHistoryDate);
                root._historyStepPending = false;
            }
        }
    }
    onVisibleChanged: {
        if (!root.visible) {
            root.keyNavigating = false;
            root.pendingTabFocusFromShortcut = false;
            root.accountMenuOpen = false;
            root.costDrawerOpen = false;
            root.settingsDrawerOpen = false;
            root.degradedBannerExpanded = false;
        }

    }
    onHostExpandedChanged: {
        root.openRequestedSettings();
        if (root.hostExpanded) {
            root.forceActiveFocus(Qt.PopupFocusReason);
        } else {
            root.keyNavigating = false;
            root.pendingTabFocusFromShortcut = false;
            root.accountMenuOpen = false;
            root.costDrawerOpen = false;
            root.settingsDrawerOpen = false;
            root.degradedBannerExpanded = false;
        }

    }

    Keys.onEscapePressed: (event) => {
        event.accepted = true;
        if (event.isAutoRepeat)
            return;
        if (root.tooltipCoordinator.dismissActiveTooltips())
            return;
        if (root.accountMenuOpen)
            root.accountMenuOpen = false;
        else if (root.settingsDrawerOpen)
            root.settingsDrawerOpen = false;
        else if (root.costDrawerOpen)
            root.costDrawerOpen = false;
        else
            root.closeRequested();
    }

    Keys.onPressed: (event) => {
        root.keyNavigating = true;
        root.handlePopupShortcut(event, root);
    }
    onTelemetryChanged: {
        root.syncLocalTodayIso();
        if (root.costDrawerOpen && !root.hasCostSection())
            root.costDrawerOpen = false;
        if (root.degradedText().length === 0)
            root.degradedBannerExpanded = false;

        // Telemetry is authoritative for the saved interval; drop the optimistic pending value
        // so the control tracks persisted state — but NOT while a config write is in flight. A
        // periodic refresh that lands mid-save carries the OLD interval (main.qml preserves the
        // in-flight config), so clearing here would snap the pills back to the old value until
        // the write completes. The post-save telemetry update (configSaving already false) clears it.
        if (!root.configSaving)
            root.pendingRefreshInterval = 0;
    }
    // The token popout (costPopout) is a separate window; it takes focus itself when
    // shown, so no explicit focus call is needed here.
    // Size the popup to exactly fit the current provider's content so the body
    // never scrolls. Computed deterministically from the data — NOT from
    // metricsContent.implicitHeight, which reads 0 until the Repeater's
    // delegates instantiate asynchronously. Each term mirrors a real
    // Layout.preferredHeight in the layout below.
    function rowMetricHeight(limit) {
        const hasSplit = String(root.metricDetailLeftText(limit)).length > 0 || String(root.metricDetailRightText(limit)).length > 0;
        const hasLine = String(root.metricDetailText(limit)).length > 0;
        return root.scaledPx(58) + (hasSplit ? root.scaledPx(16) : 0) + (hasLine ? root.scaledPx(18) : 0);
    }

    // SINGLE source for the cost section's height — used by BOTH the section's own
    // Layout.preferredHeight AND the metricsBodyHeight() mirror, so the two can never
    // diverge (the documented scrollbar foot-gun).
    readonly property int costSectionBaseHeight: root.scaledPx(107)
    readonly property int costWeekLineHeight: root.scaledPx(21)
    readonly property int costBreakdownLineHeight: root.scaledPx(20)
    readonly property int costUnpricedLineHeight: root.scaledPx(20)
    function costSectionHeight() {
        if (!root.hasCostSection())
            return 0;
        const cost = root.costSummary() || ({});
        const hasWeek = root.hasCostSummary() && root.weekCostText(cost).length > 0;
        return root.costSectionBaseHeight
            - (hasWeek ? 0 : root.costWeekLineHeight)
            + (root.costBreakdownText().length > 0 ? root.costBreakdownLineHeight : 0)
            + (root.unpricedModelsText().length > 0 ? root.costUnpricedLineHeight : 0);
    }

    // Usage by type, from the backend's typeBreakdown: uncached input, output, cache reads,
    // cache writes, then "unsplit" — tokens a provider's own total held beyond its typed
    // parts. Display order.
    readonly property var costTypeKinds: ["input", "output", "cacheRead", "cacheWrite", "unsplit"]

    function costTypeLabel(kind) {
        if (kind === "input")
            return i18n("Uncached input");
        if (kind === "output")
            return i18n("Output");
        if (kind === "cacheRead")
            return i18n("Cache reads");
        if (kind === "cacheWrite")
            return i18n("Cache writes");
        return i18n("Not split by type");
    }

    // One window's ("today" / "7d" / "30d") types that hold anything, in display order, as
    // [{kind, tokens, cost}]. Empty for a snapshot cached before the split existed.
    function costTypeRows(windowKey) {
        const cost = root.costSummary() || ({});
        const split = cost.typeBreakdown ? cost.typeBreakdown[windowKey] : null;
        const rows = [];
        if (!split)
            return rows;
        for (let i = 0; i < root.costTypeKinds.length; ++i) {
            const kind = root.costTypeKinds[i];
            const slot = split[kind];
            if (!slot)
                continue;
            const tokens = Number(slot.tokens || 0);
            const usd = Number(slot.cost || 0);
            if (tokens > 0 || usd > 0)
                rows.push({ "kind": kind, "tokens": tokens, "cost": usd });
        }
        return rows;
    }

    // The popout's by-type window follows the Day / Week / Month switch, like Top models.
    function costTypePeriod() {
        if (root.costGraphMode === "day")
            return "today";
        return root.costGraphMode === "week" ? "7d" : "30d";
    }

    // The cost section's 30-day line: tokens by type, cache reads and writes apart. A
    // snapshot cached before the split keeps the backend's lumped "breakdown" line.
    function costBreakdownText() {
        const rows = root.costTypeRows("30d");
        if (rows.length === 0) {
            const cost = root.costSummary() || ({});
            return String(cost.breakdown || "").trim();
        }
        // Cache reads and writes share one "Cached" item: four items overflow the line at
        // real volumes, and each line's tooltip and the popout's BY TYPE list keep them apart.
        let input = 0, output = 0, cached = 0;
        for (let i = 0; i < rows.length; ++i) {
            if (rows[i].kind === "input")
                input = rows[i].tokens;
            else if (rows[i].kind === "output")
                output = rows[i].tokens;
            else if (rows[i].kind === "cacheRead" || rows[i].kind === "cacheWrite")
                cached += rows[i].tokens;
        }
        const parts = [];
        if (input > 0)
            parts.push(i18n("Input %1", Fmt.compactCount(input)));
        if (output > 0)
            parts.push(i18n("Output %1", Fmt.compactCount(output)));
        if (cached > 0)
            parts.push(i18n("Cached %1", Fmt.compactCount(cached)));
        return parts.join(" · ");
    }

    // Hover text for one of the cost section's Today / 7-day / 30-day lines: that window
    // by type, in dollars and tokens.
    function costTypeTooltip(windowKey) {
        const rows = root.costTypeRows(windowKey);
        if (rows.length === 0)
            return "";
        const lines = [windowKey === "today" ? i18n("Today by type")
            : (windowKey === "7d" ? i18n("Last 7 days by type") : i18n("Last 30 days by type"))];
        for (let i = 0; i < rows.length; ++i)
            lines.push(i18n("%1: %2 · %3 tok", root.costTypeLabel(rows[i].kind),
                root.compactUsd(rows[i].cost), Fmt.compactCount(rows[i].tokens)));
        return lines.join("\n");
    }

    function compactUsd(value) {
        return UIHelpers.compactUsd(value);
    }

    // The window the Top-models rows cover: the graph mode's own window when the backend
    // sent its breakdown, else the 30-day list. The header reads this too, so a snapshot
    // cached before modelBreakdown1d/7d existed never labels 30-day rows "Today".
    function costModelBreakdownPeriod() {
        const cost = root.costSummary() || ({});
        if (root.costGraphMode === "day" && Array.isArray(cost.modelBreakdown1d))
            return "day";
        if (root.costGraphMode === "week" && Array.isArray(cost.modelBreakdown7d))
            return "week";
        return "month";
    }

    function costModelBreakdownHeader() {
        if (root.isViewingHistory()) {
            const label = root.costHistoryPeriodLabel();
            return label.length > 0
                ? i18n("TOP MODELS · %1", label.toLocaleUpperCase())
                : i18n("TOP MODELS");
        }
        const period = root.costModelBreakdownPeriod();
        if (period === "day")
            return i18n("TOP MODELS · TODAY");
        if (period === "week")
            return i18n("TOP MODELS · 7 DAYS");
        return i18n("TOP MODELS · 30 DAYS");
    }

    // Top per-model cost rows for costModelBreakdownPeriod() (from the backend's
    // modelBreakdown1d / modelBreakdown7d / modelBreakdown, already top-6 by $), capped to
    // a handful for the popout. When the user switches the breakdown header to Projects or
    // Sessions (and data exists for that tab), returns the active tab's rows so both the
    // single 4-row Repeater and drawerHeightFor() stay deterministically synchronized.
    function costModelOnlyBreakdown(limit) {
        if (root.isViewingHistory()) {
            const match = root.activeHistoryMatch();
            const rows = (match && match.models) ? match.models : [];
            return rows.slice(0, limit || 4);
        }
        const cost = root.costSummary() || ({});
        const period = root.costModelBreakdownPeriod();
        const rows = period === "day" ? cost.modelBreakdown1d
            : (period === "week" ? cost.modelBreakdown7d : cost.modelBreakdown);
        return (Array.isArray(rows) ? rows : []).slice(0, limit || 4);
    }

    function costProjectBreakdownPeriod() {
        const cost = root.costSummary() || ({});
        if (root.costGraphMode === "day" && Array.isArray(cost.projectBreakdown1d))
            return "day";
        if (root.costGraphMode === "week" && Array.isArray(cost.projectBreakdown7d))
            return "week";
        return "month";
    }

    function costProjectBreakdown(limit) {
        if (root.isViewingHistory())
            return [];
        const cost = root.costSummary() || ({});
        const period = root.costProjectBreakdownPeriod();
        const rows = period === "day" ? cost.projectBreakdown1d
            : (period === "week" ? cost.projectBreakdown7d : cost.projectBreakdown);
        return (Array.isArray(rows) ? rows : []).slice(0, limit || 4);
    }

    function costSessionBreakdownPeriod() {
        const cost = root.costSummary() || ({});
        if (root.costGraphMode === "day" && Array.isArray(cost.sessionBreakdown1d))
            return "day";
        if (root.costGraphMode === "week" && Array.isArray(cost.sessionBreakdown7d))
            return "week";
        return "month";
    }

    function costSessionBreakdown(limit) {
        if (root.isViewingHistory())
            return [];
        const cost = root.costSummary() || ({});
        const period = root.costSessionBreakdownPeriod();
        const rows = period === "day" ? cost.sessionBreakdown1d
            : (period === "week" ? cost.sessionBreakdown7d : cost.sessionBreakdown);
        return (Array.isArray(rows) ? rows : []).slice(0, limit || 4);
    }

    function effectiveCostBreakdownTab() {
        if (root.costBreakdownTab === "projects" && root.costProjectBreakdown(1).length > 0)
            return "projects";
        if (root.costBreakdownTab === "sessions" && root.costSessionBreakdown(1).length > 0)
            return "sessions";
        return "models";
    }

    function costModelBreakdown(limit) {
        const tab = root.effectiveCostBreakdownTab();
        if (tab === "projects")
            return root.costProjectBreakdown(limit);
        if (tab === "sessions")
            return root.costSessionBreakdown(limit);
        return root.costModelOnlyBreakdown(limit);
    }

    function shortSessionLabel(sid) {
        const s = String(sid || "").trim();
        if (s.length <= 12)
            return s;
        return s.slice(0, 8);
    }

    function costBreakdownRowLabel(row) {
        const tab = root.effectiveCostBreakdownTab();
        if (tab === "projects")
            return String(row && row.project || "");
        if (tab === "sessions") {
            const proj = String(row && row.project || "").trim();
            const shortSid = root.shortSessionLabel(row && row.session);
            return proj.length > 0 ? (proj + " · " + shortSid) : shortSid;
        }
        return root.prettyModelName(row && row.model);
    }

    function costBreakdownRowTooltip(row) {
        const tab = root.effectiveCostBreakdownTab();
        if (tab === "projects") {
            const p = String(row && row.path || "").trim();
            return p.length > 0 ? p : String(row && row.project || "");
        }
        if (tab === "sessions") {
            const proj = String(row && (row.path || row.project) || "").trim();
            const sid = String(row && row.session || "").trim();
            return proj.length > 0 ? (proj + "\n" + sid) : sid;
        }
        return "";
    }

    // Prettify a pricing-catalog key for display: "claude-opus-4-7" -> "Claude Opus 4.7",
    // "gemini-3.5-flash" -> "Gemini 3.5 Flash", "claude-opus-4-6-20250929" -> "Claude Opus 4.6".
    // CLI display names (already spaced) pass through; the "Unknown" utility bucket reads "Other".
    function prettyModelName(name) {
        let s = String(name || "").trim();
        if (s.length === 0 || s === "Unknown")
            return i18n("Other");
        return UIHelpers.prettyModelName(s);
    }

    function metricsBodyHeight() {
        if (root.isAllView()) {
            const count = root.overviewProviders().length;
            if (count === 0)
                return root.scaledPx(130);
            return count * root.overviewRowHeight + (count - 1) * 8;
        }
        let parts = [];
        const rows = root.usageLimits();
        for (let i = 0; i < rows.length; ++i)
            parts.push(root.rowMetricHeight(rows[i]));

        if (root.hasExtraUsage())
            parts.push(root.extraUsageBodyHeight);

        if (root.hasCostSection())
            parts.push(root.costSectionHeight());

        if (root.emptyStateMode() === "compact")
            parts.unshift(root.emptyStateCompactHeight());

        if (parts.length === 0) {
            // Empty state. Recovery actions need ~44px more than the bare message, and each
            // secondary row (Change profile / Hide Tab, and Claude's statusLine setup button)
            // in full mode adds another row — keep this mirror in lockstep with the empty-state
            // ColumnLayout.
            return (root.emptyStateShowsAction() ? root.scaledPx(174) : root.scaledPx(130))
                + ((root.emptyStateShowsHideTab() || root.emptyStateShowsChangeProfile()) ? root.scaledPx(44) : 0)
                + (root.emptyStateShowsStatusLineSetup() ? root.scaledPx(44) : 0);
        }

        let total = 0;
        for (let i = 0; i < parts.length; ++i)
            total += parts[i];

        return total + (parts.length - 1) * 8;
    }

    // Chrome around the scrollable body, excluding the footer (actionFooterHeight()).
    readonly property int popupChromeFixedHeight: 6 + root.providerTabBarHeight + 8 + root.providerHeaderHeight + 8 + 10 + 8 + 10
    // Inline service incident strip, when shown: its own strip plus one ColumnLayout gap.
    readonly property int incidentBannerHeight: root.scaledPx(28) + 8
    // The degraded banner, when shown: its own strip (collapsed degradedBannerStripHeight
    // or expanded content) plus one ColumnLayout gap above the body.
    readonly property int degradedBannerStripHeight: root.scaledPx(32)
    readonly property int degradedBannerExpandedHeight: Math.max(root.scaledPx(68), Math.ceil(degradedBannerContent.implicitHeight) + 16)
    readonly property int degradedBannerHeight: (root.degradedBannerExpanded ? root.degradedBannerExpandedHeight : root.degradedBannerStripHeight) + 8
    readonly property real popupChromeHeight: root.popupChromeFixedHeight + root.actionFooterHeight() + (root.incidentBannerText().length > 0 ? root.incidentBannerHeight : 0) + (root.degradedText().length > 0 ? root.degradedBannerHeight : 0)
    readonly property real popupScreenCap: Math.max(440, root.availableScreenHeight - 96)
    readonly property real popupFitHeight: Math.max(360, Math.min(root.popupScreenCap, root.popupChromeHeight + root.metricsBodyHeight() + 6))

    // The token-usage graph is a SEPARATE floating window beside the widget (see
    // costPopout below), so the widget keeps its normal size when it opens.
    readonly property bool drawerExpanded: root.costDrawerOpen && root.hasCostSection()

    function inMetricsContent(item) {
        return PopoutHelpers.isDescendantOf(item, metricsContent);
    }

    function revealMetricsItem(item) {
        // Focus can land before layout sizes the viewport; a 0-high view would mis-scroll.
        PopoutHelpers.revealItemInFlickable(metricsScroller, item, 8, 8);
    }

    Connections {
        target: root.Window.window

        function onActiveFocusItemChanged() {
            const win = root.Window.window;
            const item = win ? win.activeFocusItem : null;
            if (item && root.inMetricsContent(item))
                root.revealMetricsItem(item);
        }
    }

    implicitWidth: root.contentWidth
    implicitHeight: root.popupFitHeight
    Layout.minimumWidth: root.contentWidth
    Layout.preferredWidth: root.contentWidth
    Layout.maximumWidth: root.contentWidth
    Layout.minimumHeight: root.popupFitHeight
    Layout.maximumHeight: root.popupFitHeight


    // Invisible anchor pinned to the LEFT EDGE of the widget. The token popup attaches
    // to THIS outer edge and opens LEFTWARD — toward the open desktop, away from the
    // screen edge the tray sits against (top-right) — so it lands cleanly beside the
    // body, submenu-style, and never over it. (Anchoring to the right edge folded it
    // back over the body because there's no room between the widget and the screen
    // edge; anchoring to an interior item like the Cost row had the same problem.)
    Item {
        id: flyoutAnchor

        // A small anchor point (not a tall rect) so KWin centers the popup on it
        // predictably. Offset DOWN from center so the card pops out next to the Cost
        // row (lower part of the widget) rather than level with the middle.
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: 160
        width: 1
        height: 1
    }

    // Anchor for the Settings flyout — same left-edge attach as flyoutAnchor, pinned near
    // the footer (where the gear lives) so the settings card opens beside the lower body.
    Item {
        id: settingsAnchor

        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: Math.min(240, Math.max(0, parent.height / 2 - 24))
        width: 1
        height: 1
    }

    // Token-usage graph (CostPopout.qml). `root` carries the helpers /
    // cost data / costGraphMode state; `anchorItem` is the left-edge flyoutAnchor KWin
    // places the window against (opens leftward, beside the Cost row).
    CostPopout {
        id: costPopout
        root: host
        anchorItem: flyoutAnchor
    }

    // Settings flyout (SettingsPopout.qml). `root` carries the helper
    // functions / config state / signals; `anchorItem` is the invisible left-edge
    // anchor KWin places the window against (opens leftward, beside the lower body).
    SettingsPopout {
        id: settingsPopout
        root: host
        anchorItem: settingsAnchor
        verticalPanel: root.verticalPanel
    }

    ColumnLayout {
        id: mainContent

        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: Math.max(0, root.contentWidth - 38)
        anchors.leftMargin: 19
        anchors.rightMargin: 19
        anchors.topMargin: 6
        anchors.bottomMargin: 10
        spacing: 8

        ProviderTabBar {
            id: providerDock
            root: host
        }

        ProviderHeader {
            id: heroPanel
            root: host
        }

        // Inline service incident strip: surfaces an active status-page outage directly
        // below the provider header without pushing metricsScroller into a scrollbar.
        // Its height (28) + one ColumnLayout gap (8) is mirrored in popupChromeHeight.
        Rectangle {
            id: incidentBanner

            Layout.fillWidth: true
            Layout.preferredHeight: visible ? root.scaledPx(28) : 0
            visible: root.incidentBannerText().length > 0
            radius: 6
            color: incidentMouse.containsMouse ? root.tone(Qt.rgba(0.92, 0.6, 0.2, 0.24), "#fde3b0") : root.tone(Qt.rgba(0.92, 0.6, 0.2, 0.16), "#fdeecf")
            border.width: 1
            border.color: root.tone(Qt.rgba(0.96, 0.7, 0.3, 0.36), Qt.rgba(0.7, 0.42, 0, 0.42))

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 9
                anchors.rightMargin: 9
                spacing: 6

                Kirigami.Icon {
                    Layout.preferredWidth: 12
                    Layout.preferredHeight: 12
                    Layout.alignment: Qt.AlignVCenter
                    source: "data-warning"
                    isMask: true
                    color: root.warningColor()
                }

                AccessibleAlertText {
                    id: incidentBannerLabel

                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    verticalAlignment: Text.AlignVCenter
                    horizontalAlignment: Text.AlignLeft
                    elide: Text.ElideRight
                    color: root.bannerTextColor(0.96)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(11)
                    font.weight: Font.Medium
                    textFormat: Text.PlainText
                    text: root.incidentBannerText()
                    accessibleName: i18n("Service incident: %1", root.incidentBannerText())
                    active: root.hostExpanded
                }

                Text {
                    Layout.alignment: Qt.AlignVCenter
                    color: root.tone(Qt.rgba(1, 0.88, 0.68, 0.8), root.bannerTextColor(0.84))
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(11)
                    text: "↗"
                }
            }

            ActivateArea {
                id: incidentMouse

                anchors.fill: parent
                ringRadius: incidentBanner.radius
                stepWithArrows: false
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                Accessible.role: Accessible.Link
                Accessible.name: i18n("Service incident: %1. Open status page.", root.incidentBannerText())
                onActivated: root.openExternalUrlSafe(root.incidentBannerUrl())
            }

            PlainToolTip {
                id: incidentTip
                parent: incidentBanner
                delay: 300
                text: root.incidentBannerText()
                coordinator: root.tooltipCoordinator
                enabledCondition: root.incidentBannerText().length > 0
                triggerHovered: incidentMouse.containsMouse
                triggerFocused: incidentMouse.activeFocus
            }
        }

        // Degraded-state banner: first UI consumer of telemetry.diagnostics (cost-scan
        // timeout / KWallet locked / cost error). Lives in the fixed chrome above the
        // scrollable body — never inside it — so it doesn't touch metricsBodyHeight().
        // Activating it expands inline to show the full untruncated message with Retry/Unlock and
        // Copy error actions; its collapsed (degradedBannerStripHeight) or expanded height + one
        // ColumnLayout gap (8) is mirrored in popupChromeHeight.
        Rectangle {
            id: degradedBanner
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? (root.degradedBannerExpanded ? root.degradedBannerExpandedHeight : root.degradedBannerStripHeight) : 0
            visible: root.degradedText().length > 0
            radius: root.degradedBannerExpanded ? 8 : 7
            color: degradedBannerToggle.containsMouse && !root.degradedBannerExpanded
                ? root.tone(Qt.rgba(0.92, 0.6, 0.2, 0.22), "#fde3b0")
                : root.tone(Qt.rgba(0.92, 0.6, 0.2, 0.16), "#fdeecf")
            border.width: 1
            border.color: root.tone(Qt.rgba(0.96, 0.7, 0.3, 0.32), Qt.rgba(0.7, 0.42, 0, 0.42))

            HoverHandler {
                id: degradedBannerHover
            }

            PlainToolTip {
                id: degradedBannerTip
                parent: degradedBanner
                delay: 300
                text: root.degradedText()
                coordinator: root.tooltipCoordinator
                enabledCondition: degradedBanner.visible && !root.degradedBannerExpanded && root.degradedText().length > 0
                triggerHovered: degradedBannerHover.hovered
                triggerFocused: degradedBannerToggle.keyboardFocused
            }

            // Collapsed one-line strip with inline quick-action chip
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 9
                anchors.rightMargin: 6
                visible: !root.degradedBannerExpanded
                spacing: 8

                Item {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumWidth: 0

                    RowLayout {
                        anchors.fill: parent
                        spacing: 4

                        AccessibleAlertText {
                            id: degradedBannerLabel

                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.minimumWidth: 0
                            verticalAlignment: Text.AlignVCenter
                            horizontalAlignment: Text.AlignLeft
                            elide: Text.ElideRight
                            color: root.bannerTextColor(0.95)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            textFormat: Text.PlainText
                            text: root.degradedText()
                            active: root.hostExpanded
                        }

                        Text {
                            id: degradedBannerChevron

                            Layout.alignment: Qt.AlignVCenter
                            color: degradedBannerToggle.containsMouse ? root.bannerTextColor(0.95) : root.bannerTextColor(0.72)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(10)
                            textFormat: Text.PlainText
                            text: "▾"
                        }
                    }

                    ActivateArea {
                        id: degradedBannerToggle
                        anchors.fill: parent
                        visible: !root.degradedBannerExpanded
                        keyNavHost: root
                        focusFallback: degradedBannerCollapse
                        ringRadius: 5
                        ringColor: root.accentColor()
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onActivated: root.degradedBannerExpanded = true
                        Accessible.role: Accessible.Button
                        Accessible.name: root.degradedText()
                        Accessible.description: root.degradedIsInformational() ? i18n("Expand notice details") : i18n("Expand error details")
                    }
                }

                Rectangle {
                    id: degradedActionButton
                    readonly property string actionKind: root.degradedAction()
                    readonly property bool actionBusy: root.degradedActionBusy(actionKind)
                    readonly property string actionLabel: actionKind === "unlock"
                        ? i18n("Unlock")
                        : (actionKind === "dismiss-notify" ? i18n("Dismiss") : i18n("Retry"))

                    Layout.alignment: Qt.AlignVCenter
                    Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                    Layout.preferredWidth: Math.max(root.scaledPx(root.minPointerTargetSize), degradedActionText.implicitWidth + 16)
                    visible: actionKind.length > 0
                    opacity: degradedActionButton.actionBusy ? 0.5 : 1.0
                    radius: 12
                    color: (!degradedActionButton.actionBusy && degradedActionMouse.containsMouse) ? Qt.rgba(0.98, 0.78, 0.36, 0.30) : Qt.rgba(0.98, 0.78, 0.36, 0.20)
                    border.width: 1
                    border.color: root.tone(Qt.rgba(0.99, 0.84, 0.48, 0.32), Qt.rgba(0.7, 0.42, 0, 0.42))

                    Behavior on color {
                        ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
                    }

                    Text {
                        id: degradedActionText
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: degradedActionButton.actionBusy ? root.degradedActionBusyLabel(degradedActionButton.actionKind) : degradedActionButton.actionLabel
                        color: root.tone(Qt.rgba(1, 0.95, 0.84, 0.96), root.bannerTextColor(0.96))
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(11)
                        font.weight: Font.DemiBold
                    }

                    ActivateArea {
                        id: degradedActionMouse
                        anchors.fill: parent
                        keyNavHost: root
                        busy: degradedActionButton.actionBusy
                        hoverEnabled: true
                        stepWithArrows: false
                        ringRadius: degradedActionButton.radius
                        Accessible.role: Accessible.Button
                        Accessible.name: degradedActionButton.actionBusy
                            ? root.degradedActionBusyLabel(degradedActionButton.actionKind)
                            : (degradedActionButton.actionKind === "unlock"
                                ? (root.isSecretServiceKeyring() ? i18n("Unlock keyring") : i18n("Unlock KWallet"))
                                : (degradedActionButton.actionKind === "retry-config"
                                    ? i18n("Retry saving settings")
                                    : (degradedActionButton.actionKind === "dismiss-notify"
                                        ? i18n("Dismiss notification error")
                                        : i18n("Retry refresh"))))
                        Accessible.description: degradedActionButton.actionBusy
                            ? root.degradedActionBusyDescription(degradedActionButton.actionKind)
                            : (degradedActionButton.actionKind === "unlock"
                                ? (root.isSecretServiceKeyring()
                                    ? i18n("Run a foreground refresh that prompts to unlock the desktop keyring")
                                    : i18n("Run a foreground refresh that prompts for the KWallet password"))
                                : (degradedActionButton.actionKind === "retry-config"
                                    ? i18n("Retry the last settings save")
                                    : (degradedActionButton.actionKind === "dismiss-notify"
                                        ? i18n("Clear the notification error banner")
                                        : i18n("Refresh usage data now"))))
                        onActivated: root.triggerDegradedAction()
                    }
                }
            }

            // Expanded view: full untruncated message + context-aware action, Copy error, and Collapse controls
            ColumnLayout {
                id: degradedBannerContent
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 8
                visible: root.degradedBannerExpanded
                spacing: 8

                Text {
                    id: degradedFullLabel
                    Layout.fillWidth: true
                    color: root.bannerTextColor(0.95)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(11)
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    text: root.degradedFullText()
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6

                    Rectangle {
                        id: bannerActionButton
                        readonly property string actionKind: root.degradedAction()
                        readonly property bool actionBusy: root.degradedActionBusy(actionKind)
                        readonly property string actionLabel: actionKind === "unlock"
                            ? i18n("Unlock")
                            : (actionKind === "dismiss-notify" ? i18n("Dismiss") : i18n("Retry"))

                        Layout.alignment: Qt.AlignVCenter
                        Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                        Layout.preferredWidth: Math.max(root.scaledPx(root.minPointerTargetSize), Math.ceil(bannerRetryLabel.implicitWidth) + 20)
                        Layout.minimumWidth: root.scaledPx(root.minPointerTargetSize)
                        visible: actionKind.length > 0
                        radius: 12
                        opacity: bannerActionButton.actionBusy ? 0.5 : 1.0
                        color: (!bannerActionButton.actionBusy && bannerRetryMouse.containsMouse) ? Qt.rgba(0.96, 0.7, 0.3, 0.34) : Qt.rgba(0.96, 0.7, 0.3, 0.22)
                        border.width: 1
                        border.color: root.tone(Qt.rgba(0.96, 0.7, 0.3, 0.45), Qt.rgba(0.7, 0.42, 0, 0.42))

                        Text {
                            id: bannerRetryLabel
                            anchors.verticalCenter: parent.verticalCenter
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            horizontalAlignment: Text.AlignHCenter
                            elide: Text.ElideRight
                            color: root.bannerTextColor(0.98)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            font.weight: Font.Medium
                            textFormat: Text.PlainText
                            text: bannerActionButton.actionBusy ? root.degradedActionBusyLabel(bannerActionButton.actionKind) : bannerActionButton.actionLabel
                        }

                        ActivateArea {
                            id: bannerRetryMouse
                            anchors.fill: parent
                            keyNavHost: root
                            busy: bannerActionButton.actionBusy
                            ringRadius: bannerActionButton.radius
                            hoverEnabled: true
                            stepWithArrows: false
                            onActivated: root.triggerDegradedAction()
                            Accessible.role: Accessible.Button
                            Accessible.name: bannerActionButton.actionBusy
                                ? root.degradedActionBusyLabel(bannerActionButton.actionKind)
                                : (bannerActionButton.actionKind === "unlock"
                                    ? (root.isSecretServiceKeyring() ? i18n("Unlock keyring") : i18n("Unlock KWallet"))
                                    : (bannerActionButton.actionKind === "retry-config"
                                        ? i18n("Retry saving settings")
                                        : (bannerActionButton.actionKind === "dismiss-notify"
                                            ? i18n("Dismiss notification error")
                                            : i18n("Retry refresh"))))
                            Accessible.description: bannerActionButton.actionBusy
                                ? root.degradedActionBusyDescription(bannerActionButton.actionKind)
                                : (bannerActionButton.actionKind === "unlock"
                                    ? (root.isSecretServiceKeyring()
                                        ? i18n("Run a foreground refresh that prompts to unlock the desktop keyring")
                                        : i18n("Run a foreground refresh that prompts for the KWallet password"))
                                    : (bannerActionButton.actionKind === "retry-config"
                                        ? i18n("Retry the last settings save")
                                        : (bannerActionButton.actionKind === "dismiss-notify"
                                            ? i18n("Clear the notification error banner")
                                            : i18n("Refresh usage data now"))))
                        }
                    }

                    Rectangle {
                        id: bannerCopyButton
                        Layout.alignment: Qt.AlignVCenter
                        Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                        Layout.preferredWidth: Math.max(root.scaledPx(root.minPointerTargetSize), Math.ceil(bannerCopyLabel.implicitWidth) + 20)
                        Layout.minimumWidth: root.scaledPx(root.minPointerTargetSize)
                        radius: 12
                        color: bannerCopyMouse.containsMouse ? root.overlayColor(0.16) : root.buttonFillColor(0.08)
                        border.width: 1
                        border.color: root.overlayColor(0.18)

                        Text {
                            id: bannerCopyLabel
                            anchors.verticalCenter: parent.verticalCenter
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            horizontalAlignment: Text.AlignHCenter
                            elide: Text.ElideRight
                            color: root.primaryTextColor(0.9)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            font.weight: Font.Medium
                            textFormat: Text.PlainText
                            text: root.copiedFeedbackKey === "banner-error"
                                ? i18n("Copied")
                                : (root.degradedIsInformational() ? i18n("Copy details") : i18n("Copy error"))
                        }

                        ActivateArea {
                            id: bannerCopyMouse
                            anchors.fill: parent
                            keyNavHost: root
                            ringRadius: bannerCopyButton.radius
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: root.copyToClipboard(root.degradedFullText(), "banner-error")
                            Accessible.role: Accessible.Button
                            Accessible.name: root.degradedIsInformational() ? i18n("Copy details") : i18n("Copy error")
                        }
                    }

                    Item {
                        Layout.fillWidth: true
                    }

                    Rectangle {
                        id: bannerCollapseButton
                        Layout.alignment: Qt.AlignVCenter
                        Layout.preferredHeight: root.scaledPx(root.minPointerTargetSize)
                        Layout.preferredWidth: Math.max(root.scaledPx(root.minPointerTargetSize), Math.ceil(bannerCollapseRow.implicitWidth) + 18)
                        Layout.minimumWidth: Layout.preferredWidth
                        radius: 12
                        color: degradedBannerCollapse.containsMouse ? root.overlayColor(0.16) : root.buttonFillColor(0.08)
                        border.width: 1
                        border.color: root.overlayColor(0.18)

                        Row {
                            id: bannerCollapseRow
                            anchors.centerIn: parent
                            spacing: 4

                            Text {
                                text: "▴"
                                color: root.primaryTextColor(0.85)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                textFormat: Text.PlainText
                            }

                            Text {
                                id: bannerCollapseLabel
                                text: i18n("Collapse")
                                color: root.primaryTextColor(0.9)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: Font.Medium
                                textFormat: Text.PlainText
                            }
                        }

                        ActivateArea {
                            id: degradedBannerCollapse
                            anchors.fill: parent
                            keyNavHost: root
                            focusFallback: degradedBannerToggle
                            ringRadius: bannerCollapseButton.radius
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: root.degradedBannerExpanded = false
                            Accessible.role: Accessible.Button
                            Accessible.name: root.degradedIsInformational() ? i18n("Collapse notice details") : i18n("Collapse error details")
                        }
                    }
                }
            }
        }

        Flickable {
            id: metricsScroller

            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            Layout.topMargin: 10
            activeFocusOnTab: metricsScroller.interactive
            Accessible.role: Accessible.Pane
            Accessible.name: i18n("Usage metrics")
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            contentHeight: metricsContent.implicitHeight
            contentWidth: width
            flickableDirection: Flickable.VerticalFlick
            interactive: contentHeight > height + 1

            onContentHeightChanged: {
                const maxY = Math.max(0, contentHeight - height);
                if (contentY > maxY)
                    contentY = maxY;
            }
            onHeightChanged: {
                const maxY = Math.max(0, contentHeight - height);
                if (contentY > maxY)
                    contentY = maxY;
            }

            Keys.onPressed: (event) => {
                if (!metricsScroller.interactive)
                    return;
                const maxY = Math.max(0, metricsScroller.contentHeight - metricsScroller.height);
                const step = 40;
                const pageStep = Math.max(step, metricsScroller.height - 24);
                if (event.key === Qt.Key_Up) {
                    metricsScroller.contentY = Math.max(0, metricsScroller.contentY - step);
                    event.accepted = true;
                } else if (event.key === Qt.Key_Down) {
                    metricsScroller.contentY = Math.min(maxY, metricsScroller.contentY + step);
                    event.accepted = true;
                } else if (event.key === Qt.Key_PageUp) {
                    metricsScroller.contentY = Math.max(0, metricsScroller.contentY - pageStep);
                    event.accepted = true;
                } else if (event.key === Qt.Key_PageDown) {
                    metricsScroller.contentY = Math.min(maxY, metricsScroller.contentY + pageStep);
                    event.accepted = true;
                } else if (event.key === Qt.Key_Home) {
                    metricsScroller.contentY = 0;
                    event.accepted = true;
                } else if (event.key === Qt.Key_End) {
                    metricsScroller.contentY = maxY;
                    event.accepted = true;
                }
            }

            HoverHandler {
                id: metricsHover
            }

            ColumnLayout {
                id: metricsContent

                width: metricsScroller.width
                spacing: 8

                Repeater {
                    model: root.isAllView() ? root.overviewProviders().length : 0

                    delegate: OverviewProviderRow {
                        root: host
                    }
                }

                Repeater {
                    // Model is the COUNT (a stable int), not the array — so a refresh that
                    // returns the same number of limits does NOT destroy/recreate the
                    // delegates. Each delegate looks its row up reactively below, so on
                    // update only `pct` changes and the fill springs from its CURRENT width
                    // to the new one instead of snapping to 0 and growing back up (which is
                    // what array-model delegate churn caused: a brand-new fill evaluates
                    // parent.width as 0 pre-layout, then the Behavior animates 0 -> value).
                    model: root.isAllView() ? 0 : root.usageLimits().length

                    delegate: UsageLimitCard {
                        root: host   // NOT `root: root` — see `host` above
                    }
                }

            // Above the extra-usage and cost sections: a provider with no limits and a
            // status that is not ok gets its message here, compactly, with them still below.
            EmptyStateSection {
                id: emptyStateSection
                root: host
                availableHeight: metricsScroller.height
            }

            ExtraUsageSection {
                id: extraUsageSection
                root: host
            }

            CostSection {
                id: costSection
                root: host
            }

            }

            // macOS overlay scrollbar: hidden at rest, fades in on scroll or hover.
            OverlayScrollBar {
                lightTheme: root.lightTheme
                flickable: metricsScroller
                hovered: metricsHover.hovered
                restingOpacity: 0
                siblingOfFlickable: false
            }

            Rectangle {
                x: 0
                y: metricsScroller.contentY
                width: metricsScroller.width
                height: metricsScroller.height
                radius: 8
                color: "transparent"
                border.width: 2
                border.color: root.accentColor()
                visible: metricsScroller.activeFocus
                z: 10
            }

        }

        ActionFooter {
            id: actionFooter
            root: host
        }

    }

    // Floating account switcher dropdown overlay (shown when a provider has 2+ accounts
    // and the user clicks the inline account pill in ProviderHeader).
    Item {
        id: accountSwitcherOverlay

        anchors.fill: parent
        visible: root.accountMenuOpen && root.hasMultipleAccounts()
        z: 40

        ActivateArea {
            id: accountMenuBackdrop
            anchors.fill: parent
            activeFocusOnTab: false
            focus: false
            focusOnPress: false
            stepWithArrows: false
            cursorShape: Qt.ArrowCursor
            onActivated: root.accountMenuOpen = false
            Accessible.ignored: true
        }

        Rectangle {
            id: accountSwitcherMenu

            anchors.top: parent.top
            anchors.topMargin: root.providerTabBarHeight + root.scaledPx(38)
            anchors.left: parent.left
            anchors.leftMargin: 19
            width: Math.min(root.scaledPx(232), Math.max(root.scaledPx(180), root.width - 38))
            height: accountMenuColumn.implicitHeight + 12
            radius: 10
            color: root.tone(Qt.rgba(0.11, 0.12, 0.14, 0.96), "#ffffff")
            border.width: 1
            border.color: root.overlayColor(0.14)

            ColumnLayout {
                id: accountMenuColumn

                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.margins: 6
                spacing: 2

                Repeater {
                    id: accountMenuRepeater
                    model: root.accountMenuOpen ? root.snapshotAccountsFor(root.selectedProvider) : []

                    delegate: Rectangle {
                        id: accountMenuRow
                        required property var modelData

                        property bool isActive: modelData.id === root.activeAccountIdFor(root.selectedProvider)
                        property string usageSummary: root.accountUsageSummaryText(modelData)

                        Layout.fillWidth: true
                        Layout.preferredHeight: root.scaledPx(28)
                        radius: 6
                        color: accountRowMouse.containsMouse
                            ? root.overlayColor(0.1)
                            : (isActive ? root.accentTintColor(0.14) : "transparent")

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 8
                            anchors.rightMargin: 8
                            spacing: 6

                            Kirigami.Icon {
                                Layout.preferredWidth: root.scaledPx(12)
                                Layout.preferredHeight: root.scaledPx(12)
                                Layout.alignment: Qt.AlignVCenter
                                source: "checkmark"
                                isMask: true
                                opacity: accountMenuRow.isActive ? 1 : 0
                                color: root.accentColor()
                            }

                            Text {
                                Layout.fillWidth: true
                                Layout.alignment: Qt.AlignVCenter
                                color: accountMenuRow.isActive ? root.primaryTextColor() : root.primaryTextColor(0.84)
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: accountMenuRow.isActive ? Font.DemiBold : Font.Normal
                                textFormat: Text.PlainText
                                text: modelData.label
                            }

                            Text {
                                visible: accountMenuRow.usageSummary.length > 0
                                Layout.alignment: Qt.AlignVCenter
                                color: root.mutedTextColor(0.72)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(10)
                                textFormat: Text.PlainText
                                text: accountMenuRow.usageSummary
                            }
                        }

                        ActivateArea {
                            id: accountRowMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            ringRadius: 6
                            ringColor: root.accentColor()
                            onActivated: {
                                root.accountMenuOpen = false;
                                if (!accountMenuRow.isActive)
                                    root.accountSwitchRequested(root.selectedProvider, modelData.id);
                            }
                            Accessible.role: Accessible.MenuItem
                            Accessible.checkable: true
                            Accessible.name: accountMenuRow.usageSummary.length > 0
                                ? i18n("%1 (%2)", modelData.label, accountMenuRow.usageSummary)
                                : modelData.label
                            Accessible.checked: accountMenuRow.isActive
                        }
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 2
                    Layout.bottomMargin: 2
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.14)
                }

                Rectangle {
                    id: manageAccountsRow

                    Layout.fillWidth: true
                    Layout.preferredHeight: root.scaledPx(28)
                    radius: 6
                    color: manageAccountsMouse.containsMouse ? root.overlayColor(0.1) : "transparent"

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 8
                        anchors.rightMargin: 8
                        spacing: 6

                        Kirigami.Icon {
                            Layout.preferredWidth: root.scaledPx(12)
                            Layout.preferredHeight: root.scaledPx(12)
                            Layout.alignment: Qt.AlignVCenter
                            source: "configure"
                            isMask: true
                            color: root.mutedTextColor(0.76)
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignVCenter
                            color: root.primaryTextColor(0.84)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            textFormat: Text.PlainText
                            text: i18n("Manage accounts…")
                        }
                    }

                    ActivateArea {
                        id: manageAccountsMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        ringRadius: 6
                        ringColor: root.accentColor()
                        onActivated: root.openAccountSettings(root.selectedProvider)
                        Accessible.role: Accessible.MenuItem
                        Accessible.name: i18n("Manage accounts")
                        Accessible.description: i18n("Open Settings to add, rename, or configure accounts")
                    }
                }
            }
        }
    }

}
