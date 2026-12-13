import QtQuick
import QtQuick.Layouts

Item {
    id: row

    required property var root
    required property int index

    function sp(px) {
        return (root && root.scaledPx) ? root.scaledPx(px) : px;
    }

    // Reactive lookup (re-evaluates when telemetry changes) instead of a
    // model-provided role, so the persistent delegate refreshes in place.
    property var modelData: (root && root.usageLimits) ? (root.usageLimits()[index] || ({})) : ({})
    property real pct: (root && root.safePercent) ? root.safePercent(modelData ? (modelData.percent || 0) : 0) : 0
    readonly property real barPct: (root && root.showRemainingUsage && root.showRemainingUsage())
        ? (modelData && modelData.idle ? 0 : Math.max(0, 100 - pct))
        : pct
    // Claude sends its own severity per window; it can flag a bar below these thresholds.
    property string severity: String(modelData && modelData.severity ? modelData.severity : "")

    property string detailLeft: (root && root.metricDetailLeftText) ? root.metricDetailLeftText(modelData) : ""
    property string detailRight: (root && root.metricDetailRightText) ? root.metricDetailRightText(modelData) : ""
    property string detailText: (root && root.metricDetailText) ? root.metricDetailText(modelData) : ""
    property bool hasSplitDetail: detailLeft.length > 0 || detailRight.length > 0
    property bool hasDetailLine: detailText.length > 0

    Layout.fillWidth: true
    Layout.preferredHeight: (root && root.rowMetricHeight) ? root.rowMetricHeight(modelData) : 0  // single source, mirrored in metricsBodyHeight()
    clip: false

    Text {
        id: label

        anchors.left: parent.left
        anchors.top: parent.top
        anchors.topMargin: 1
        color: (root && root.primaryTextColor) ? root.primaryTextColor() : "#ffffff"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(13)
        font.weight: Font.DemiBold
        textFormat: Text.PlainText
        text: ((root && root.localizedLimitLabel) ? root.localizedLimitLabel(modelData) : ((modelData && modelData.label) ? modelData.label : "")) || i18n("Usage")
        width: Math.min(implicitWidth, parent.width)
    }

    Text {
        id: sublabel

        anchors.left: label.right
        anchors.leftMargin: 7
        anchors.baseline: label.baseline
        visible: text.length > 0
        color: (root && root.mutedTextColor) ? root.mutedTextColor(0.55) : "#888888"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        font.weight: Font.Normal
        textFormat: Text.PlainText
        text: (root && root.localizedLimitSublabel)
            ? root.localizedLimitSublabel(row.modelData)
            : String(row.modelData && row.modelData.sublabel ? row.modelData.sublabel : "")
        width: Math.min(implicitWidth, Math.max(0, parent.width - label.width - 7))
    }

    UsageProgressBar {
        id: track

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: label.bottom
        anchors.topMargin: 8
        root: row.root
        pct: row.pct
        barPct: row.barPct
        severity: row.severity
        fillColor: (root && root.accentColor) ? root.accentColor() : "#3daee9"
        pacePct: (root && root.metricPacePercent) ? root.metricPacePercent(row.modelData) : -1
        accessibleName: sublabel.text.length > 0
            ? i18n("%1 (%2)", label.text, sublabel.text)
            : label.text
        accessibleDescription: resetText.text.length > 0
            ? i18n("%1. %2", usedText.text, resetText.text)
            : usedText.text
    }

    Text {
        id: usedText

        anchors.left: parent.left
        anchors.right: resetText.left
        anchors.top: track.bottom
        anchors.rightMargin: 10
        anchors.topMargin: 5
        color: (root && root.primaryTextColor) ? root.primaryTextColor(0.92) : "#ffffff"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        font.weight: Font.Normal
        textFormat: Text.PlainText
        text: (root && root.metricUsedText) ? root.metricUsedText(modelData) : ""
    }

    Text {
        id: resetText

        anchors.right: parent.right
        anchors.top: track.bottom
        anchors.topMargin: 5
        width: Math.min(implicitWidth, Math.max(0, parent.width / 2))
        color: (root && root.mutedTextColor) ? root.mutedTextColor(0.64) : "#888888"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        horizontalAlignment: Text.AlignRight
        textFormat: Text.PlainText
        text: (root && root.limitResetText) ? root.limitResetText(modelData) : ((modelData && modelData.reset) ? modelData.reset : "")
    }

    Text {
        id: detailLeftText

        anchors.left: parent.left
        anchors.right: detailRightText.left
        anchors.top: usedText.bottom
        anchors.rightMargin: 10
        anchors.topMargin: 2
        color: (root && root.primaryTextColor) ? root.primaryTextColor(0.88) : "#ffffff"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        visible: row.hasSplitDetail
        textFormat: Text.PlainText
        text: row.detailLeft
    }

    Text {
        id: detailRightText

        anchors.right: parent.right
        anchors.top: usedText.bottom
        anchors.topMargin: 2
        width: Math.min(implicitWidth, Math.max(0, parent.width / 2))
        color: (root && root.mutedTextColor) ? root.mutedTextColor(0.64) : "#888888"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        horizontalAlignment: Text.AlignRight
        visible: row.hasSplitDetail
        textFormat: Text.PlainText
        text: row.detailRight
    }

    Text {
        id: detailLineText

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: row.hasSplitDetail ? detailLeftText.bottom : usedText.bottom
        anchors.topMargin: 2
        color: (root && root.mutedTextColor) ? root.mutedTextColor(0.64) : "#888888"
        elide: Text.ElideRight
        font.family: (root && root.uiFont) ? root.uiFont : ""
        font.pixelSize: row.sp(11)
        visible: row.hasDetailLine
        textFormat: Text.PlainText
        text: row.detailText
    }
}
