import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: emptyStateSection

    property var root
    // Height of the VIEWPORT (the host's metricsScroller), passed in by the host. NOT
    // `parent.height`: the parent is the scroller's content column, whose height derives from
    // its children, so that collapses to the 120 floor and the message + action button bunch
    // up at the top instead of filling the body.
    property real availableHeight: 0

    Layout.fillWidth: true
    // "full" fills the body; "compact" is the short strip above the cost / extra-usage
    // sections of a provider whose status is not ok (its height is root.emptyStateCompactHeight()).
    readonly property string mode: root.emptyStateMode()
    readonly property bool compact: mode === "compact"

    Layout.preferredHeight: compact ? root.emptyStateCompactHeight() : Math.max(120, availableHeight)
    visible: mode !== "none"
    spacing: compact ? 8 : 12

    Text {
        id: emptyStateText

        readonly property string actionUrl: root.providerActionUrl()
        readonly property bool isLink: actionUrl.length > 0

        Layout.fillWidth: true
        Layout.fillHeight: true
        color: isLink ? root.accentColor() : root.mutedTextColor(0.68)
        elide: emptyStateSection.compact ? Text.ElideRight : Text.ElideNone
        font.family: root.uiFont
        font.pixelSize: emptyStateSection.compact ? 12 : 13
        maximumLineCount: emptyStateSection.compact ? (root.emptyStateHint().length > 0 ? 5 : 3) : 100
        font.underline: isLink && emptyStateLinkHover.hovered
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
        text: root.emptyStateMessage()

        Accessible.role: isLink ? Accessible.Button : Accessible.StaticText
        Accessible.name: text
        Accessible.description: isLink ? i18n("Open the sign-in page in your browser") : ""

        HoverHandler {
            id: emptyStateLinkHover
            enabled: emptyStateText.isLink
            cursorShape: Qt.PointingHandCursor
        }
        TapHandler {
            enabled: emptyStateText.isLink
            onTapped: root.openExternalUrlSafe(emptyStateText.actionUrl)
        }
    }

    readonly property var recoveryActions: root.emptyStateRecoveryActions()
    readonly property bool showHideTab: root.emptyStateShowsHideTab()

    Row {
        id: recoveryRow
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredHeight: visible ? 32 : 0
        Layout.bottomMargin: (emptyStateSection.compact || emptyStateSection.showHideTab) ? 0 : 8
        visible: emptyStateSection.recoveryActions.length > 0
            || (emptyStateSection.compact && emptyStateSection.showHideTab)
        spacing: 8

        Repeater {
            model: emptyStateSection.recoveryActions

            delegate: Rectangle {
                id: actionButton

                required property string modelData
                required property int index

                height: 32
                width: actionLabel.implicitWidth + (emptyStateSection.compact ? 22 : 28)
                radius: 16
                color: actionMouse.containsMouse
                    ? Qt.rgba(1, 1, 1, 0.18)
                    : (actionButton.index === 0 ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.07))
                border.width: 1
                border.color: actionButton.index === 0 ? Qt.rgba(1, 1, 1, 0.22) : Qt.rgba(1, 1, 1, 0.14)

                Behavior on color {
                    ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
                }

                Text {
                    id: actionLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: root.emptyStateActionLabel(actionButton.modelData, emptyStateSection.compact)
                    color: root.primaryTextColor(actionButton.index === 0 ? 0.94 : 0.84)
                    font.family: root.uiFont
                    font.pixelSize: emptyStateSection.compact ? 11 : 12
                    font.weight: actionButton.index === 0 ? Font.DemiBold : Font.Medium
                }

                ActivateArea {
                    id: actionMouse
                    anchors.fill: parent
                    ringRadius: actionButton.radius
                    ringColor: root.accentColor()
                    cursorShape: Qt.PointingHandCursor
                    hoverEnabled: true
                    onActivated: root.triggerRecoveryAction(actionButton.modelData)
                    Accessible.role: Accessible.Button
                    Accessible.name: root.emptyStateActionAccessibleName(actionButton.modelData)
                }
            }
        }

        // In compact mode, keep Hide Tab inline in the single button row so emptyStateCompactHeight stays exact.
        Rectangle {
            id: compactHideTabButton
            visible: emptyStateSection.compact && emptyStateSection.showHideTab
            height: 32
            width: compactHideTabLabel.implicitWidth + 18
            radius: 16
            color: compactHideTabMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : "transparent"
            border.width: 1
            border.color: Qt.rgba(1, 1, 1, 0.12)

            Text {
                id: compactHideTabLabel
                anchors.centerIn: parent
                text: i18n("Hide Tab")
                color: root.mutedTextColor(0.75)
                font.family: root.uiFont
                font.pixelSize: 11
                font.weight: Font.Medium
            }

            ActivateArea {
                id: compactHideTabMouse
                anchors.fill: parent
                ringRadius: compactHideTabButton.radius
                ringColor: root.accentColor()
                cursorShape: Qt.PointingHandCursor
                hoverEnabled: true
                onActivated: root.triggerRecoveryAction("hide-tab")
                Accessible.role: Accessible.Button
                Accessible.name: i18n("Hide Tab")
            }
        }
    }

    // In full mode, show Hide Tab as a subtle centered link-style button beneath the primary actions.
    Item {
        id: fullHideTabButton
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredWidth: fullHideTabLabel.implicitWidth + 16
        Layout.preferredHeight: visible ? 22 : 0
        Layout.bottomMargin: 4
        visible: !emptyStateSection.compact && emptyStateSection.showHideTab

        Text {
            id: fullHideTabLabel
            anchors.centerIn: parent
            text: i18n("Hide Tab")
            color: fullHideTabMouse.containsMouse ? root.primaryTextColor(0.9) : root.mutedTextColor(0.68)
            font.family: root.uiFont
            font.pixelSize: 12
            font.weight: Font.Medium
        }

        ActivateArea {
            id: fullHideTabMouse
            anchors.fill: parent
            ringRadius: 6
            ringColor: root.accentColor()
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            onActivated: root.triggerRecoveryAction("hide-tab")
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Hide Tab")
        }
    }
}
