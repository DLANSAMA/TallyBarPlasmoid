import QtQuick
import QtQuick.Layouts

Item {
    id: extraUsageSection

    property var root
    property var extraLimit: root.extraUsageLimit() || ({})
    property real pct: root.safePercent(extraLimit.percent || 0)
    // The section is shown whenever there's an extra-usage DETAIL line, but the
    // bar only makes sense with a real isExtraUsage limit. A credit-only provider
    // (detail set, no isExtraUsage limit) would otherwise render an empty 0% track.
    property bool hasBar: root.extraUsageLimit() !== null
    readonly property real barPct: (!hasBar || (extraLimit && extraLimit.idle))
        ? 0
        : ((root && root.showRemainingUsage && root.showRemainingUsage())
            ? Math.max(0, 100 - pct)
            : pct)

    Layout.fillWidth: true
    Layout.preferredHeight: visible ? root.extraUsageBodyHeight : 0
    visible: root.hasExtraUsage()

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: 1
        color: root.separatorColor(0.14)
    }

    AccessibleHeading {
        id: extraTitle

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: root.scaledPx(18)
        color: root.primaryTextColor()
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(13)
        font.weight: Font.DemiBold
        text: i18n("Extra usage")
    }

    UsageProgressBar {
        id: extraTrack

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: extraTitle.bottom
        anchors.topMargin: 8
        root: extraUsageSection.root
        pct: extraUsageSection.barPct
        barPct: extraUsageSection.barPct
        pulseEnabled: false
        fillColor: root.accentColor()
        accessibleName: i18n("Extra usage")
        accessibleDescription: extraPercent.text.length > 0
            ? i18n("%1. %2", root.extraUsageDetail(), extraPercent.text)
            : root.extraUsageDetail()
        // Keep the geometry (the detail text anchors to extraTrack.bottom and the
        // section height mirror) but don't paint an empty track when
        // there's no real limit behind it.
        visible: extraUsageSection.hasBar
    }

    Text {
        anchors.left: parent.left
        anchors.right: extraPercent.left
        anchors.top: extraTrack.bottom
        anchors.rightMargin: 10
        anchors.topMargin: 7
        color: root.primaryTextColor(0.92)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        textFormat: Text.PlainText
        text: root.extraUsageDetail()
    }

    Text {
        id: extraPercent

        visible: extraUsageSection.hasBar
        anchors.right: parent.right
        anchors.top: extraTrack.bottom
        anchors.topMargin: 7
        color: root.mutedTextColor(0.64)
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        horizontalAlignment: Text.AlignRight
        textFormat: Text.PlainText
        text: extraUsageSection.hasBar ? root.metricUsedText(extraUsageSection.extraLimit) : ""
    }
}
