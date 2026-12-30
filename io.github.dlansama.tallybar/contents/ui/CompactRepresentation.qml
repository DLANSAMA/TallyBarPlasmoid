import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "components"
import "lib/format.js" as Fmt
import "lib/ui_helpers.js" as UIHelpers

Item {
    id: root

    signal toggleRequested()
    signal cycleModeRequested(int direction)
    // Accumulate wheel deltas so a high-resolution touchpad doesn't machine-gun the cycle;
    // one notch (Qt reports 120 per detent) = one provider step.
    property int wheelAccumulator: 0
    property var telemetry: ({
    })
    property string selectedProvider: "gemini"
    property var activeProviders: []
    property bool liveLoaded: false
    property string lastError: ""
    property bool loading: false
    readonly property real primaryPercent: percentAt(0)
    readonly property real secondaryPercent: percentAt(1)
    readonly property real primaryDisplayPercent: displayPercentAt(0)
    readonly property real secondaryDisplayPercent: displayPercentAt(1)
    readonly property bool showRemaining: UIHelpers.isRemainingUsageMode(root.telemetry)
    // Worst of EVERY capacity window, not just the two drawn: Antigravity's Claude · GPT lanes
    // and Claude's per-model caps sit at index 2+, and a near-exhausted one must still pulse.
    readonly property real worstPercent: worstUsagePercent()
    readonly property bool warning: worstPercent >= 72 && !root.isMuted()
    readonly property bool critical: worstPercent >= 90 && !root.isMuted()
    readonly property bool pulseActive: root.warning && Kirigami.Units.longDuration > 0 && root.warningPulseEnabled()
    property real warningPulse: 1.0
    property bool vertical: false
    property bool expanded: false
    readonly property real indicatorWidth: root.vertical ? 16 : Math.max(24, Math.min(root.width > 0 ? root.width - 8 : 30, 30))
    readonly property real barHeight: 3
    readonly property real barGap: 4
    property bool hovered: false

    function enabledProviders() {
        if (root.activeProviders && root.activeProviders.length > 0)
            return root.activeProviders;
        const cfg = root.telemetry && root.telemetry.config;
        if (cfg && Array.isArray(cfg.providers) && cfg.providers.length > 0)
            return cfg.providers;
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        const keys = Object.keys(providers);
        return keys.length > 0 ? keys : UIHelpers.DEFAULT_PROVIDER_KEYS;
    }

    function mutedProviders() {
        return UIHelpers.mutedProviders(root.telemetry);
    }

    readonly property string effectiveProviderKey: {
        if (root.selectedProvider !== "all")
            return root.selectedProvider;
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        const enabled = root.enabledProviders();
        const best = UIHelpers.highestPressureProviderKey(providers, enabled, root.mutedProviders());
        return best || (enabled.length > 0 ? enabled[0] : "claude");
    }

    readonly property var currentProviderData: {
        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
        return providers[root.effectiveProviderKey] || {
            "label": "TallyBar",
            "limits": []
        };
    }

    function providerData() {
        return root.currentProviderData;
    }

    // The panel's bars, pulse and text modes read CAPACITY windows only — an extra-usage /
    // credit row (e.g. Codex "Credits" as the 2nd limit) must not become the secondary bar
    // or trigger the warning pulse. Same filter as the tray badge (ui_helpers.usageLimits).
    readonly property var currentUsageRows: UIHelpers.usageLimits(root.currentProviderData.limits)

    function usageRows() {
        return root.currentUsageRows;
    }

    function percentAt(index) {
        const limits = root.currentUsageRows;
        if (limits.length <= index)
            return 0;

        return Math.max(0, Math.min(100, Number(limits[index].percent || 0)));
    }

    function displayPercentAt(index) {
        const limits = root.currentUsageRows;
        if (limits.length <= index)
            return 0;

        const used = Math.max(0, Math.min(100, Number(limits[index].percent || 0)));
        return root.showRemaining ? Math.max(0, 100 - used) : used;
    }

    function worstUsagePercent() {
        const rows = root.currentUsageRows;
        let worst = 0;
        for (let i = 0; i < rows.length; ++i) {
            const pct = Number(rows[i].percent || 0);
            if (isFinite(pct))
                worst = Math.max(worst, Math.max(0, Math.min(100, pct)));
        }
        return worst;
    }

    function usageSummary() {
        const limits = root.usageRows();
        if (limits.length === 0)
            return "--";

        let parts = [];
        const count = Math.min(2, limits.length);
        for (let i = 0; i < count; ++i) {
            const pct = Math.max(0, Math.min(100, Number(limits[i].percent || 0)));
            parts.push(UIHelpers.displayQuotaPercent(pct, root.showRemaining) + "%");
        }
        return parts.join("/");
    }

    function providerStatus() {
        return String(root.providerData().status || "");
    }

    // A shown provider whose live status can't report real usage (sign-in / unlock needed,
    // timed out, not running) renders identical empty bars to a healthy 0%-used account —
    // so the panel icon dims and shows a small badge, keyed off STATUS not usage percent
    // (never a usage-keyed recolour). Mirrors FullRepresentation's
    // tabStatusBad set, plus the sign-in / not-running actionable states.
    function statusIsBad(status) {
        // The ONE bad-status set lives in lib/ui_helpers.js (shared with FullRepresentation).
        return UIHelpers.statusIsBad(status);
    }
    // A muted provider is dropped from the badge/dim logic (still visible in popup).
    function isMuted() {
        const muted = root.mutedProviders();
        if (root.selectedProvider === "all") {
            const enabled = root.enabledProviders();
            if (enabled.length === 0)
                return false;
            for (let i = 0; i < enabled.length; ++i) {
                if (muted.indexOf(enabled[i]) < 0)
                    return false;
            }
            return true;
        }
        return muted.indexOf(root.selectedProvider) >= 0;
    }
    function warningPulseEnabled() {
        const cfg = root.telemetry && root.telemetry.config;
        return !cfg || cfg.warningPulseEnabled !== false;
    }
    // A provider that has never returned a live reading on this machine does not raise
    // the panel bad-status badge on first run (matching backend.compute_notifications).
    function neverWorkedProviders() {
        return UIHelpers.neverWorkedProviders(root.telemetry);
    }
    function isNeverWorked() {
        return UIHelpers.isProviderNeverWorked(root.telemetry, root.selectedProvider);
    }
    readonly property var healthState: {
        const _ = root.nowTick;
        return UIHelpers.panelHealthState({
            "telemetry": root.telemetry,
            "selectedProvider": root.selectedProvider,
            "enabledProviders": root.enabledProviders(),
            "mutedProviders": root.mutedProviders(),
            "neverWorkedProviders": root.neverWorkedProviders(),
            "liveLoaded": root.liveLoaded,
            "lastError": root.lastError,
            "loading": root.loading,
            "nowMs": Date.now()
        });
    }
    readonly property var attentionState: root.healthState.attention
    readonly property bool statusUnreachable: root.healthState.statusUnreachable
    readonly property bool hasActiveIncident: root.healthState.hasActiveIncident
    readonly property bool statusBad: root.healthState.statusBad
    // The shown reading is a carried-forward / cached / aged one, not a fresh live fetch:
    // a hollow amber ring in the badge's corner, so an old number never reads as live.
    readonly property bool readingStale: root.healthState.readingStale
    // Bumped every 30 s by main.qml so the panel's reset countdown advances.
    property int nowTick: 0

    function isSecretServiceKeyring() {
        const d = root.telemetry && root.telemetry.diagnostics;
        const k = d && d.browser && (d.browser.keyring || d.browser.kwallet) ? (d.browser.keyring || d.browser.kwallet) : null;
        const b = k ? String(k.backend || "") : "";
        return b === "secret-service" || b === "secret-service-cli";
    }

    function badStatusKeys() {
        return UIHelpers.badStatusProviderKeys(
            root.telemetry && root.telemetry.providers,
            root.enabledProviders(),
            root.mutedProviders(),
            root.neverWorkedProviders()
        );
    }

    // Short human phrase for a bad status, for the screen-reader description.
    function statusTextFor(status) {
        return UIHelpers.localizedStatusLabel(
            status,
            { lowercase: true, secretServiceKeyring: root.isSecretServiceKeyring() },
            i18n
        );
    }

    function attentionTextFor(provider) {
        return UIHelpers.formatAttentionMessage(
            provider,
            { lowercase: true, secretServiceKeyring: root.isSecretServiceKeyring() },
            i18n
        );
    }

    function statusText() {
        if (root.selectedProvider === "all") {
            const badKeys = root.attentionState ? root.attentionState.attentionKeys : root.badStatusKeys();
            if (badKeys.length === 1) {
                const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
                const p = providers[badKeys[0]] || ({});
                return root.attentionTextFor(p);
            }
            if (badKeys.length > 1)
                return i18np("%1 provider needs attention", "%1 providers need attention", badKeys.length);
        }
        return root.attentionTextFor(root.providerData());
    }

    readonly property string currentAccentColor: root.currentProviderData.accentColor || Fmt.providerAccent(root.effectiveProviderKey)

    function accentColor() {
        return root.currentAccentColor;
    }

    function accentTextColor() {
        return Fmt.accentTextColor(root.accentColor(), undefined, String(Kirigami.Theme.backgroundColor));
    }

    function compactFillColor() {
        // Provider colour at every percentage; width and the warning pulse convey fullness.
        // → tests/test_enforced_rules.py::test_usage_bars_never_recolour_by_percentage
        // → tests/test_enforced_rules.py::test_accent_fill_color_meets_wcag_nontext_contrast
        return Fmt.accentFillColor(root.accentColor(), String(Kirigami.Theme.backgroundColor), 3.0, 0.62);
    }

    function statusIndicatorColor() {
        return Fmt.accentFillColor("#e0a23c", String(Kirigami.Theme.backgroundColor), 3.0, 1.0);
    }

    readonly property var availableFonts: Qt.fontFamilies()
    readonly property string uiFont: Fmt.pickFont(root.availableFonts,
        ["SF Pro Text", "SF Pro", "Inter", "Roboto", "Noto Sans"])
    FontMetrics {
        id: systemFontMetrics
    }
    readonly property real textScale: Fmt.textScale(
        Qt.application.font.pointSize,
        Qt.application.font.pixelSize > 0 ? Qt.application.font.pixelSize : systemFontMetrics.font.pixelSize)
    function scaledPx(basePx) {
        return Fmt.scaledPx(basePx, root.textScale);
    }

    // Panel display mode (config.panelDisplayMode): "percent" keeps the two bars;
    // "reset"/"cost"/"pace" swap the bars for a compact text value of the selected
    // provider's primary limit.
    readonly property string panelMode: {
        const cfg = root.telemetry && root.telemetry.config;
        const m = cfg && cfg.panelDisplayMode ? String(cfg.panelDisplayMode) : "percent";
        return (m === "reset" || m === "cost" || m === "pace") ? m : "percent";
    }
    readonly property bool textMode: root.panelMode !== "percent" && !root.vertical

    function primaryLimit() {
        const limits = root.usageRows();
        return limits.length > 0 ? limits[0] : null;
    }

    function panelResetText() {
        const _ = root.nowTick;  // re-evaluate with the shared 30 s tick
        const l = root.primaryLimit();
        const p = UIHelpers.resetParts(l, Date.now());
        if (p.kind === "due")
            return i18nc("compact reset due", "0m");
        if (p.kind === "dh")
            return i18nc("compact days", "%1d", p.days);
        if (p.kind === "hm")
            return i18nc("compact hours", "%1h", p.hours);
        if (p.kind === "m")
            return i18nc("compact minutes", "%1m", p.minutes);
        if (p.kind === "raw") {
            const m = p.text.match(/(\d+)\s*([dhm])/);
            if (m) {
                const n = Number(m[1]);
                if (m[2] === "d")
                    return i18nc("compact days", "%1d", n);
                if (m[2] === "h")
                    return i18nc("compact hours", "%1h", n);
                return i18nc("compact minutes", "%1m", n);
            }
            // A non-time reset ("Enterprise spend limit", "Monthly credit pool", "") would
            // otherwise balloon the panel icon — keep it short.
            return p.text.length > 0 ? "—" : "--";
        }
        return "--";
    }

    function hasFiniteCostToday(cs) {
        if (!cs || cs.costToday === undefined || cs.costToday === null || cs.costToday === "")
            return false;
        const n = Number(cs.costToday);
        return isFinite(n) && n >= 0;
    }

    function panelCostText() {
        let v = 0;
        let hasCost = false;
        if (root.selectedProvider === "all") {
            const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
            const enabled = root.enabledProviders();
            for (let i = 0; i < enabled.length; ++i) {
                const p = providers[enabled[i]];
                const cs = p ? (p.costSummary || p.cost || null) : null;
                if (root.hasFiniteCostToday(cs)) {
                    hasCost = true;
                    v += Number(cs.costToday);
                }
            }
        } else {
            const cs = root.providerData().costSummary || root.providerData().cost || null;
            if (root.hasFiniteCostToday(cs)) {
                hasCost = true;
                v = Number(cs.costToday);
            }
        }
        if (!hasCost)
            return "--";
        if (!(v > 0))
            return "$0";
        if (v >= 1000)
            return "$" + (v / 1000).toFixed(1).replace(/\.0$/, "") + "K";  // uppercase K matches the rest of the UI
        if (v < 1)
            return "<$1";  // a real sub-dollar spend shouldn't read as "$0" (= no cost)
        return "$" + Math.round(v);
    }

    function panelPaceText() {
        const l = root.primaryLimit();
        if (!l)
            return "--";
        const state = String(l.paceState || "");
        if (state === "on-pace")
            return i18nc("compact on pace", "On");
        if (state === "deficit" || state === "reserve") {
            const delta = Math.abs(Math.round(Number(l.paceDeltaPercent || 0)));
            if (!isFinite(delta))
                return "--";
            return (state === "deficit" ? "+" : "-") + delta + "%";
        }
        return "--";
    }

    function panelText() {
        if (root.panelMode === "reset")
            return root.panelResetText();
        if (root.panelMode === "cost")
            return root.panelCostText();
        if (root.panelMode === "pace")
            return root.panelPaceText();
        return "";
    }

    function panelModeLabel() {
        if (root.vertical)
            return i18n("Bars");
        switch (root.panelMode) {
        case "reset":
            return i18n("Reset");
        case "cost":
            return i18n("Cost");
        case "pace":
            return i18n("Pace");
        default:
            return i18n("Bars");
        }
    }

    // In text mode on a horizontal panel the icon sizes to the value (e.g. "$1.2k" / "3d 18h");
    // vertical panels keep their narrow width bounds so long text scales/elides instead of widening the panel.
    Layout.minimumWidth: (root.textMode && !root.vertical) ? (panelLabel.implicitWidth + 8) : (vertical ? 24 : 32)
    Layout.preferredWidth: (root.textMode && !root.vertical) ? (panelLabel.implicitWidth + 12) : (vertical ? 28 : 36)
    Layout.maximumWidth: (root.textMode && !root.vertical) ? (panelLabel.implicitWidth + 16) : (vertical ? 32 : 38)
    Layout.minimumHeight: 0
    Layout.preferredHeight: root.textMode ? Math.max(24, Math.ceil(panelLabel.implicitHeight) + 4) : (vertical ? 28 : 24)
    Layout.maximumHeight: Infinity
    clip: true

    SequentialAnimation {
        id: pulseAnim
        running: root.visible && root.pulseActive
        loops: Animation.Infinite
        NumberAnimation { target: root; property: "warningPulse"; to: 0.62; duration: root.critical ? 450 : 1250; easing.type: Easing.InOutSine }
        NumberAnimation { target: root; property: "warningPulse"; to: 1.0; duration: root.critical ? 450 : 1250; easing.type: Easing.InOutSine }
    }
    onPulseActiveChanged: {
        if (!pulseActive) {
            pulseAnim.stop();
            warningPulse = 1.0;
        }
    }

    // Text mode: a compact metric value replaces the bars (provider-coloured, with the
    // same warning pulse). Sized by the Layout above.
    Text {
        id: panelLabel

        visible: root.textMode
        anchors.centerIn: parent
        width: root.vertical ? Math.max(0, root.width - 2) : implicitWidth
        textFormat: Text.PlainText
        text: root.panelText()
        color: root.textMode ? root.accentTextColor() : "#ffffff"
        // Dim (not recolour) only when unreachable; bounded to [0.82, 1.0] for WCAG AA contrast.
        opacity: root.statusUnreachable ? 0.82 : (root.warning ? (0.82 + (root.warningPulse - 0.62) / 0.38 * 0.18) : 1.0)
        font.pixelSize: root.scaledPx(root.vertical ? 11 : 12)
        font.weight: Font.DemiBold
        font.family: root.uiFont
        fontSizeMode: root.vertical ? Text.HorizontalFit : Text.FixedSize
        minimumPixelSize: 8
        elide: root.vertical ? Text.ElideRight : Text.ElideNone
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }

    Item {
        id: menuGlyph

        visible: !root.textMode
        anchors.centerIn: parent
        width: root.indicatorWidth
        height: root.barHeight * 2 + root.barGap
        opacity: root.statusUnreachable ? 0.4 : 1.0

        Rectangle {
            id: primaryTrack

            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: root.barHeight
            radius: height / 2
            color: Qt.rgba(
                Kirigami.Theme.textColor.r,
                Kirigami.Theme.textColor.g,
                Kirigami.Theme.textColor.b,
                root.hovered ? 0.30 : 0.18
            )
            border.width: 0

            Rectangle {
                id: primaryFill

                anchors.left: parent.left
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                width: root.primaryDisplayPercent > 0 ? Math.max(parent.height, parent.width * root.primaryDisplayPercent / 100) : 0
                radius: parent.radius
                color: root.compactFillColor()
                opacity: root.warning ? root.warningPulse : 0.95

                Behavior on width {
                    SpringAnimation {
    spring: 4.0
    damping: 0.85
    epsilon: 0.01
}

                }

            }

        }

        Rectangle {
            id: secondaryTrack

            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: root.barHeight
            radius: height / 2
            color: Qt.rgba(
                Kirigami.Theme.textColor.r,
                Kirigami.Theme.textColor.g,
                Kirigami.Theme.textColor.b,
                root.hovered ? 0.22 : 0.13
            )
            border.width: 0

            Rectangle {
                id: secondaryFill

                anchors.left: parent.left
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                width: root.secondaryDisplayPercent > 0 ? Math.max(parent.height, parent.width * root.secondaryDisplayPercent / 100) : 0
                radius: parent.radius
                color: root.compactFillColor()
                opacity: root.warning ? Math.max(0.62, root.warningPulse) : 0.72

                Behavior on width {
                    SpringAnimation {
    spring: 4.0
    damping: 0.85
    epsilon: 0.01
}

                }

            }

        }

    }

    // Small, unobtrusive status badge (a corner dot) whenever the shown provider is in a
    // bad/actionable status — the one cue that distinguishes an unreachable provider from a
    // healthy 0%-used one. Amber is a status colour (like FullRepresentation's tab warning
    // glyph), not a usage recolour, so the accent-colour-at-every-percent rule still holds.
    Rectangle {
        id: statusBadBadge

        visible: root.statusBad
        width: 5
        height: 5
        radius: 2.5
        color: root.statusIndicatorColor()
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.topMargin: 1
        anchors.rightMargin: 1
    }

    Rectangle {
        id: readingStaleBadge

        visible: root.readingStale
        width: 6
        height: 6
        radius: 3
        color: "transparent"
        border.width: 1
        border.color: root.statusIndicatorColor()
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.topMargin: 1
        anchors.rightMargin: 1
    }

    ActivateArea {
        id: compactArea

        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton
        stepWithArrows: false
        focusOnPress: false
        keyboardOnlyRing: true
        toggleable: true
        checked: root.expanded

        Accessible.role: Accessible.Button
        Accessible.name: root.selectedProvider === "all"
            ? i18n("All providers usage monitor")
            : i18n("%1 usage monitor", root.providerData().label)
        Accessible.description: {
            const modeLabel = root.panelModeLabel();
            if (root.healthState.state === "refresh-failed") {
                if (root.selectedProvider === "all")
                    return i18n("All providers — refresh failed, display mode: %1", modeLabel);
                return i18n("%1 — refresh failed, display mode: %2", root.providerData().label, modeLabel);
            }
            const metric = root.textMode ? root.panelText() : root.usageSummary();
            if (root.statusBad) {
                if (root.selectedProvider === "all") {
                    const badKeys = root.attentionState ? root.attentionState.attentionKeys : root.badStatusKeys();
                    if (badKeys.length === 1) {
                        const providers = root.telemetry && root.telemetry.providers ? root.telemetry.providers : ({});
                        const key = badKeys[0];
                        const p = providers[key] || ({});
                        const label = String(p.label || UIHelpers.tabLabel(key) || key);
                        const detail = root.attentionTextFor(p);
                        if (!root.statusUnreachable) {
                            if (key === root.effectiveProviderKey)
                                return i18n("%1 %2: %3, display mode: %4", label, metric, detail, modeLabel);
                            return i18n("%1 %2 — %3: %4, display mode: %5",
                                root.providerData().label, metric, label, detail, modeLabel);
                        }
                        return i18n("%1 — %2, display mode: %3", label, detail, modeLabel);
                    }
                    if (badKeys.length > 1)
                        return i18n("All providers — %1, display mode: %2",
                            i18np("%1 provider needs attention", "%1 providers need attention", badKeys.length),
                            modeLabel);
                }
                if (!root.statusUnreachable)
                    return i18n("%1 %2: %3, display mode: %4", root.providerData().label, metric, root.statusText(), modeLabel);
                return i18n("%1 — %2, display mode: %3", root.providerData().label, root.statusText(), modeLabel);
            }
            return root.readingStale
                ? i18n("%1 %2 (cached), display mode: %3", root.providerData().label, metric, modeLabel)
                : i18n("%1 %2, display mode: %3", root.providerData().label, metric, modeLabel);
        }

        onEntered: () => {
            root.hovered = true;
        }
        onExited: () => {
            root.hovered = false;
        }
        onActivated: root.toggleRequested()
        onClicked: (mouse) => {
            // Middle-click cycles the panel display mode on horizontal panels; vertical panels always show bars.
            if (mouse.button === Qt.MiddleButton && !root.vertical)
                root.cycleModeRequested(1);
        }
        Keys.onPressed: (event) => {
            // Cycle display mode with Up/Down or PageUp/PageDown on horizontal panels;
            // vertical panels always show bars so mode-cycling keys are ignored.
            if (root.vertical)
                return;
            if (event.key === Qt.Key_PageUp || event.key === Qt.Key_Up) {
                event.accepted = true;
                if (!event.isAutoRepeat)
                    root.cycleModeRequested(1);
            } else if (event.key === Qt.Key_PageDown || event.key === Qt.Key_Down) {
                event.accepted = true;
                if (!event.isAutoRepeat)
                    root.cycleModeRequested(-1);
            }
        }
        onWheel: (wheel) => {
            if (root.vertical) {
                wheel.accepted = false;
                return;
            }
            root.wheelAccumulator += wheel.angleDelta.y;
            // One detent (±120) = one step. Scroll-up cycles forward, scroll-down back.
            while (root.wheelAccumulator >= 120) {
                root.wheelAccumulator -= 120;
                root.cycleModeRequested(1);
            }
            while (root.wheelAccumulator <= -120) {
                root.wheelAccumulator += 120;
                root.cycleModeRequested(-1);
            }
            wheel.accepted = true;
        }
    }

}
