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
        font.underline: isLink && (emptyStateLinkArea.containsMouse || emptyStateLinkArea.keyboardFocused)
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
        text: root.emptyStateMessage()

        Accessible.role: Accessible.StaticText
        Accessible.name: text

        ActivateArea {
            id: emptyStateLinkArea
            anchors.fill: parent
            keyNavHost: root
            stepRow: false
            enabled: emptyStateText.isLink
            activeFocusOnTab: emptyStateText.isLink
            hoverEnabled: true
            cursorShape: emptyStateText.isLink ? Qt.PointingHandCursor : Qt.ArrowCursor
            ringRadius: 6
            ringColor: root.accentColor()
            onActivated: root.openExternalUrlSafe(emptyStateText.actionUrl)
            Accessible.role: Accessible.Button
            Accessible.name: emptyStateText.text
            Accessible.description: i18n("Open the sign-in page in your browser")
        }
    }

    Rectangle {
        id: unlockButton
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredHeight: 32
        Layout.preferredWidth: unlockLabel.implicitWidth + 32
        Layout.bottomMargin: emptyStateSection.compact ? 0 : 8
        visible: root.emptyStateShowsUnlock()
        radius: 8
        color: unlockMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.18) : Qt.rgba(1, 1, 1, 0.10)
        border.width: 1
        border.color: Qt.rgba(1, 1, 1, 0.16)

        Behavior on color {
            ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
        }

        Text {
            id: unlockLabel
            anchors.centerIn: parent
            text: i18n("Unlock KWallet")
            color: root.primaryTextColor(0.92)
            font.family: root.uiFont
            font.pixelSize: 12
            font.weight: Font.DemiBold
        }

        ActivateArea {
            id: unlockMouse
            keyNavHost: root
            stepRow: false
            ringRadius: unlockButton.radius
            ringColor: root.accentColor()
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Unlock KWallet")
            Accessible.description: i18n("Run a foreground refresh that prompts for the KWallet password")
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            onActivated: root.unlockWalletRequested()
        }
    }

    // Sign-in button (missing-cookies / unauthorized); mutually exclusive with the unlock button.
    Rectangle {
        id: signInButton
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredHeight: 32
        Layout.preferredWidth: signInLabel.implicitWidth + 32
        Layout.bottomMargin: emptyStateSection.compact ? 0 : 8
        visible: root.emptyStateShowsSignIn()
        radius: 8
        color: signInMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.18) : Qt.rgba(1, 1, 1, 0.10)
        border.width: 1
        border.color: Qt.rgba(1, 1, 1, 0.16)

        Behavior on color {
            ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
        }

        Text {
            id: signInLabel
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: i18n("Sign in to %1", root.providerLoginSite(root.selectedProvider))
            color: root.primaryTextColor(0.92)
            font.family: root.uiFont
            font.pixelSize: 12
            font.weight: Font.DemiBold
        }

        ActivateArea {
            id: signInMouse
            keyNavHost: root
            stepRow: false
            ringRadius: signInButton.radius
            ringColor: root.accentColor()
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Sign in to %1", root.providerLoginSite(root.selectedProvider))
            Accessible.description: i18n("Open the sign-in page in your browser, then refresh")
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            onActivated: Qt.openUrlExternally(root.providerLoginUrl(root.selectedProvider))
        }
    }

    // Retry button for recoverable errors where neither unlock nor browser sign-in applies.
    Rectangle {
        id: retryButton
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredHeight: 32
        Layout.preferredWidth: retryLabel.implicitWidth + 32
        Layout.bottomMargin: emptyStateSection.compact ? 0 : 8
        visible: root.emptyStateShowsRetry()
        radius: 8
        color: retryMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.18) : Qt.rgba(1, 1, 1, 0.10)
        border.width: 1
        border.color: Qt.rgba(1, 1, 1, 0.16)

        Behavior on color {
            ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
        }

        Text {
            id: retryLabel
            anchors.centerIn: parent
            text: i18n("Retry")
            color: root.primaryTextColor(0.92)
            font.family: root.uiFont
            font.pixelSize: 12
            font.weight: Font.DemiBold
        }

        ActivateArea {
            id: retryMouse
            keyNavHost: root
            stepRow: false
            ringRadius: retryButton.radius
            ringColor: root.accentColor()
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Retry")
            Accessible.description: i18n("Refresh usage data now")
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            onActivated: root.refreshRequested()
        }
    }
}
