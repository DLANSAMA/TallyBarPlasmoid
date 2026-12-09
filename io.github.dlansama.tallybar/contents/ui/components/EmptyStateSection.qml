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

        MouseArea {
            id: unlockMouse
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Unlock KWallet")
            Accessible.description: i18n("Run a foreground refresh that prompts for the KWallet password")
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            activeFocusOnTab: true
            onClicked: root.unlockWalletRequested()
            Keys.onPressed: (event) => {
                if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                    event.accepted = true;
                    root.unlockWalletRequested();
                }
            }
        }

        Rectangle {
            anchors.fill: parent
            radius: unlockButton.radius
            color: "transparent"
            border.width: 2
            border.color: root.accentColor()
            visible: unlockMouse.activeFocus
        }
    }

    // Sign-in + Change profile buttons (missing-cookies / unauthorized); mutually exclusive with the unlock button.
    Row {
        id: signInActionsRow
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredHeight: 32
        Layout.bottomMargin: emptyStateSection.compact ? 0 : 8
        visible: root.emptyStateShowsSignIn() || root.emptyStateShowsChangeProfile()
        spacing: 8

        Rectangle {
            id: signInButton
            height: 32
            width: signInLabel.implicitWidth + 28
            visible: root.emptyStateShowsSignIn()
            radius: 8
            color: signInMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.18) : Qt.rgba(1, 1, 1, 0.12)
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

            MouseArea {
                id: signInMouse
                Accessible.role: Accessible.Button
                Accessible.name: i18n("Sign in to %1", root.providerLoginSite(root.selectedProvider))
                Accessible.description: i18n("Open the sign-in page in your browser, then refresh")
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                hoverEnabled: true
                activeFocusOnTab: true
                onClicked: root.openExternalUrlSafe(root.providerLoginUrl(root.selectedProvider))
                Keys.onPressed: (event) => {
                    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                        event.accepted = true;
                        root.openExternalUrlSafe(root.providerLoginUrl(root.selectedProvider));
                    }
                }
            }

            Rectangle {
                anchors.fill: parent
                radius: signInButton.radius
                color: "transparent"
                border.width: 2
                border.color: root.accentColor()
                visible: signInMouse.activeFocus
            }
        }

        Rectangle {
            id: changeProfileButton
            height: 32
            width: changeProfileLabel.implicitWidth + 24
            visible: root.emptyStateShowsChangeProfile()
            radius: 8
            color: changeProfileMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.05)
            border.width: 1
            border.color: Qt.rgba(1, 1, 1, 0.10)

            Behavior on color {
                ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
            }

            Text {
                id: changeProfileLabel
                anchors.centerIn: parent
                text: i18n("Change profile")
                color: root.primaryTextColor(0.82)
                font.family: root.uiFont
                font.pixelSize: 12
                font.weight: Font.Medium
            }

            MouseArea {
                id: changeProfileMouse
                Accessible.role: Accessible.Button
                Accessible.name: i18n("Change profile")
                Accessible.description: i18n("Open Settings to choose a browser profile for this provider")
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                hoverEnabled: true
                activeFocusOnTab: true
                onClicked: root.openProfileSettings(changeProfileMouse)
                Keys.onPressed: (event) => {
                    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                        event.accepted = true;
                        root.openProfileSettings(changeProfileMouse);
                    }
                }
            }

            Rectangle {
                anchors.fill: parent
                radius: changeProfileButton.radius
                color: "transparent"
                border.width: 2
                border.color: root.accentColor()
                visible: changeProfileMouse.activeFocus
            }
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

        MouseArea {
            id: retryMouse
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Retry")
            Accessible.description: i18n("Refresh usage data now")
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            activeFocusOnTab: true
            onClicked: root.refreshRequested()
            Keys.onPressed: (event) => {
                if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                    event.accepted = true;
                    root.refreshRequested();
                }
            }
        }

        Rectangle {
            anchors.fill: parent
            radius: retryButton.radius
            color: "transparent"
            border.width: 2
            border.color: root.accentColor()
            visible: retryMouse.activeFocus
        }
    }
}
