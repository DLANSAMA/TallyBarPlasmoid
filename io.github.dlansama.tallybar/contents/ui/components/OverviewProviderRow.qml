import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "../lib/ui_helpers.js" as UIHelpers

Item {
    id: row

    required property var root
    required property int index

    function sp(px) {
        return (root && root.scaledPx) ? root.scaledPx(px) : px;
    }

    property string providerKey: (root && root.overviewProviders) ? (root.overviewProviders()[index] || "") : ""
    property var provider: (root && root.telemetry && root.telemetry.providers && providerKey)
        ? (root.telemetry.providers[providerKey] || ({})) : ({})
    property var primaryLimit: (root && root.overviewPrimaryLimit) ? root.overviewPrimaryLimit(providerKey) : null
    property bool hasLimit: primaryLimit !== null && primaryLimit !== undefined
    property real pct: (hasLimit && root && root.safePercent) ? root.safePercent(primaryLimit.percent || 0) : 0
    readonly property bool showRemaining: !!(root && root.showRemainingUsage && root.showRemainingUsage())
    readonly property real barPct: showRemaining ? (hasLimit ? Math.max(0, 100 - pct) : 0) : pct
    property string severity: String(primaryLimit && primaryLimit.severity ? primaryLimit.severity : "")
    property bool muted: (root && root.providerMuted) ? root.providerMuted(providerKey) : false
    property bool statusBad: (root && root.tabStatusBad) ? root.tabStatusBad(providerKey) : false
    property string providerLabel: String(provider.label || ((root && root.tabLabel) ? root.tabLabel(providerKey) : providerKey))
    property string statusCue: (root && root.overviewStatusCue) ? root.overviewStatusCue(providerKey) : ""
    readonly property string statusTipText: (root && root.tabStatusMessage) ? root.tabStatusMessage(row.providerKey) : ""
    readonly property string resetText: row.resetDisplayText()

    function summaryText() {
        if (!row.hasLimit)
            return row.statusCue;
        const label = (root && root.localizedLimitLabel)
            ? String(root.localizedLimitLabel(row.primaryLimit) || "").trim()
            : String(row.primaryLimit.label || "").trim();
        const pctText = UIHelpers.displayQuotaPercent(row.pct, row.showRemaining);
        const base = row.showRemaining
            ? (label.length > 0 ? i18n("%1 · %2% left", label, pctText) : i18n("%1% left", pctText))
            : (label.length > 0 ? i18n("%1 · %2% used", label, pctText) : i18n("%1% used", pctText));
        return row.provider.stale === true ? i18n("%1 (cached)", base) : base;
    }

    function resetDisplayText() {
        if (!row.hasLimit)
            return "";
        return (root && root.limitResetText) ? root.limitResetText(row.primaryLimit) : String(row.primaryLimit.reset || "");
    }

    function accessibleDescription() {
        const parts = [];
        const summary = String(row.summaryText() || "").trim();
        if (summary.length > 0)
            parts.push(summary);
        const reset = String(row.resetText || "").trim();
        if (reset.length > 0)
            parts.push(reset);
        if (track.pacePct >= 0)
            parts.push(i18n("Pace %1%", UIHelpers.displayPercent(track.pacePct)));
        if (row.statusBad) {
            const msg = (root && root.tabStatusMessage) ? String(root.tabStatusMessage(row.providerKey) || "").trim() : "";
            parts.push(msg.length > 0 ? i18n("Warning: %1", msg) : i18n("Warning"));
        }
        if (row.muted)
            parts.push(i18n("Muted"));
        parts.push(i18n("Open %1 details", row.providerLabel));
        return parts.join(". ");
    }

    Layout.fillWidth: true
    Layout.preferredHeight: (root && root.overviewRowHeight) ? root.overviewRowHeight : 62
    clip: false

    Rectangle {
        id: rowSurface

        anchors.fill: parent
        anchors.leftMargin: -6
        anchors.rightMargin: -6
        radius: 8
        color: rowMouse.containsMouse ? root.overlayColor(0.08) : "transparent"

        Behavior on color {
            ColorAnimation {
                duration: 120
                easing.type: Easing.OutCubic
            }
        }
    }

    Kirigami.Icon {
        id: providerIcon

        Accessible.ignored: true
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.topMargin: row.sp(7)
        width: row.sp(15)
        height: row.sp(15)
        source: (root && root.switcherIconSource) ? root.switcherIconSource(row.providerKey, true) : ""
        isMask: true
        color: rowMouse.containsMouse
            ? ((root && root.primaryTextColor) ? root.primaryTextColor(0.96) : "#ffffff")
            : ((root && root.primaryTextColor) ? root.primaryTextColor(0.84) : "#dddddd")
        smooth: true
    }

    Text {
        id: nameLabel

        anchors.left: providerIcon.right
        anchors.leftMargin: 7
        anchors.verticalCenter: providerIcon.verticalCenter
        color: (root && root.primaryTextColor) ? root.primaryTextColor() : "#ffffff"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(13)
        font.weight: Font.DemiBold
        textFormat: Text.PlainText
        text: row.providerLabel
        width: Math.min(implicitWidth, Math.max(
            Math.min(implicitWidth, row.sp(72)),
            parent.width - providerIcon.width - 7
                - (statusBadge.visible ? 16 : 0)
                - (mutedBadge.visible ? 16 : 0)
                - (resetLabel.text.length > 0 ? resetLabel.width + 10 : 0)))
    }

    Kirigami.Icon {
        id: statusBadge

        Accessible.ignored: true
        anchors.left: nameLabel.right
        anchors.leftMargin: 5
        anchors.verticalCenter: providerIcon.verticalCenter
        width: 11
        height: 11
        visible: row.statusBad
        source: "data-warning"
        isMask: true
        color: root.warningColor()
    }

    Kirigami.Icon {
        id: mutedBadge

        Accessible.ignored: true
        anchors.left: statusBadge.visible ? statusBadge.right : nameLabel.right
        anchors.leftMargin: 5
        anchors.verticalCenter: providerIcon.verticalCenter
        width: 11
        height: 11
        visible: row.muted
        source: "audio-volume-muted"
        isMask: true
        color: (root && root.mutedTextColor) ? root.mutedTextColor(0.7) : "#888888"
    }

    Text {
        id: resetLabel

        anchors.right: parent.right
        anchors.verticalCenter: providerIcon.verticalCenter
        color: (root && root.mutedTextColor) ? root.mutedTextColor(0.64) : "#888888"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        horizontalAlignment: Text.AlignRight
        textFormat: Text.PlainText
        text: row.resetText
        width: Math.min(implicitWidth, Math.max(0, Math.round(parent.width * 0.42)))
    }

    UsageProgressBar {
        id: track

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: providerIcon.bottom
        anchors.topMargin: 7
        root: row.root
        pct: row.pct
        barPct: row.barPct
        severity: row.severity
        pulseEnabled: row.hasLimit && !row.muted
        fillColor: (root && root.tabAccentColor) ? root.tabAccentColor(row.providerKey) : "#3daee9"
        pacePct: (row.hasLimit && root && root.metricPacePercent) ? root.metricPacePercent(row.primaryLimit) : -1
        accessibleName: i18n("%1 usage", row.providerLabel)
        accessibleDescription: row.resetText.length > 0
            ? i18n("%1. %2", row.summaryText(), row.resetText)
            : row.summaryText()
    }

    Text {
        id: detailLabel

        anchors.left: parent.left
        anchors.right: chevronLabel.left
        anchors.rightMargin: 8
        anchors.top: track.bottom
        anchors.topMargin: 5
        color: (!row.hasLimit && row.statusBad)
            ? root.warningColor()
            : ((root && root.mutedTextColor) ? root.mutedTextColor(0.68) : "#aaaaaa")
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        font.weight: Font.Normal
        textFormat: Text.PlainText
        text: row.summaryText()
    }

    Text {
        id: chevronLabel

        Accessible.ignored: true
        anchors.right: parent.right
        anchors.verticalCenter: detailLabel.verticalCenter
        color: rowMouse.containsMouse
            ? ((root && root.primaryTextColor) ? root.primaryTextColor(0.9) : "#ffffff")
            : ((root && root.mutedTextColor) ? root.mutedTextColor(0.55) : "#888888")
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(13)
        text: "›"
    }

    PlainToolTip {
        id: rowStatusTip
        parent: row
        delay: 350
        text: row.statusTipText
        coordinator: root.tooltipCoordinator
        enabledCondition: row.statusBad && row.statusTipText.length > 0
        triggerHovered: rowMouse.containsMouse
        triggerFocused: rowMouse.activeFocus
    }

    ActivateArea {
        id: rowMouse

        Accessible.role: Accessible.Button
        Accessible.name: row.providerLabel
        Accessible.description: row.accessibleDescription()

        anchors.fill: parent
        hoverEnabled: true
        stepWithArrows: false
        ringRadius: rowSurface.radius
        ringColor: (root && root.tabAccentColor) ? root.tabAccentColor(row.providerKey) : "#3daee9"
        onActivated: {
            if (root) {
                root.costDrawerOpen = false;
                root.providerRequested(row.providerKey);
                if (root.focusAfterProviderSwitch)
                    Qt.callLater(root.focusAfterProviderSwitch);
            }
        }
    }
}
