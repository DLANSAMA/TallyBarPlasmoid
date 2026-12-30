import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: emptyStateSection

    property var root
    function sp(px) {
        return (root && root.scaledPx) ? root.scaledPx(px) : px;
    }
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
        color: isLink ? root.accentTextColor() : root.mutedTextColor(0.68)
        elide: emptyStateSection.compact ? Text.ElideRight : Text.ElideNone
        font.family: root.uiFont
        font.pixelSize: emptyStateSection.sp(emptyStateSection.compact ? 12 : 13)
        maximumLineCount: emptyStateSection.compact ? 3 : 100
        font.underline: isLink
        font.weight: isLink && (emptyStateLinkArea.containsMouse || emptyStateLinkArea.keyboardFocused) ? Font.Medium : Font.Normal
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        textFormat: Text.PlainText
        text: root.emptyStateMessage()

        Accessible.role: Accessible.StaticText
        Accessible.name: isLink ? "" : text
        Accessible.ignored: isLink

        ActivateArea {
            id: emptyStateLinkArea
            anchors.fill: parent
            keyNavHost: root
            enabled: emptyStateText.isLink
            visible: emptyStateText.isLink
            activeFocusOnTab: emptyStateText.isLink
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            stepWithArrows: false
            ringRadius: 6
            ringColor: root.accentColor()
            onActivated: root.openExternalUrlSafe(emptyStateText.actionUrl)
            Accessible.role: Accessible.Link
            Accessible.name: emptyStateText.text
            Accessible.description: i18n("Open the sign-in page in your browser")
        }
    }

    readonly property var recoveryActions: root.emptyStateRecoveryActions()
    readonly property bool showChangeProfile: root.emptyStateShowsChangeProfile()
    readonly property bool showHideTab: root.emptyStateShowsHideTab()

    Item {
        id: recoveryRowContainer
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.preferredHeight: visible
            ? (emptyStateSection.compact
                ? Math.max(emptyStateSection.sp(32), Math.ceil(recoveryRow.implicitHeight))
                : emptyStateSection.sp(32))
            : 0
        Layout.bottomMargin: (emptyStateSection.compact || root.emptyStateShowsStatusLineSetup() || emptyStateSection.showHideTab) ? 0 : 8
        visible: emptyStateSection.recoveryActions.length > 0
            || (emptyStateSection.compact && (emptyStateSection.showChangeProfile || emptyStateSection.showHideTab))

        Flow {
            id: recoveryRow
            readonly property real singleLineWidth: {
                let total = 0;
                let count = 0;
                for (let i = 0; i < children.length; ++i) {
                    const c = children[i];
                    if (c && c.visible && c.width > 0) {
                        total += c.width;
                        count += 1;
                    }
                }
                return count > 0 ? total + (count - 1) * spacing : 0;
            }
            anchors.horizontalCenter: parent.horizontalCenter
            width: parent.width > 0 ? Math.min(parent.width, singleLineWidth) : singleLineWidth
            spacing: 8

            Repeater {
                model: emptyStateSection.recoveryActions

                delegate: Rectangle {
                    id: actionButton

                    required property string modelData
                    required property int index
                    readonly property bool isBusy: root.loading
                        && (actionButton.modelData === "unlock" || actionButton.modelData === "retry")

                    height: emptyStateSection.sp(32)
                    width: actionLabel.implicitWidth + (emptyStateSection.compact ? 22 : 28)
                    radius: 16
                    opacity: actionButton.isBusy ? 0.5 : 1.0
                    color: (!actionButton.isBusy && actionMouse.containsMouse)
                        ? root.overlayColor(0.18)
                        : (actionButton.index === 0 ? root.overlayColor(0.12) : root.buttonFillColor(0.07))
                    border.width: 1
                    border.color: actionButton.index === 0 ? root.overlayColor(0.22) : root.overlayColor(0.14)

                    Behavior on color {
                        ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
                    }

                    Text {
                        id: actionLabel
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: actionButton.isBusy
                            ? i18n("Refreshing…")
                            : root.emptyStateActionLabel(actionButton.modelData, emptyStateSection.compact)
                        color: root.primaryTextColor(actionButton.index === 0 ? 0.94 : 0.84)
                        font.family: root.uiFont
                        font.pixelSize: emptyStateSection.sp(emptyStateSection.compact ? 11 : 12)
                        font.weight: actionButton.index === 0 ? Font.DemiBold : Font.Medium
                    }

                    ActivateArea {
                        id: actionMouse
                        keyNavHost: root
                        anchors.fill: parent
                        busy: actionButton.isBusy
                        stepWithArrows: false
                        ringRadius: actionButton.radius
                        ringColor: root.accentColor()
                        hoverEnabled: true
                        onActivated: root.triggerRecoveryAction(actionButton.modelData)
                        Accessible.role: Accessible.Button
                        Accessible.name: actionButton.isBusy
                            ? i18n("Refreshing…")
                            : root.emptyStateActionAccessibleName(actionButton.modelData)
                    }
                }
            }

            // In compact mode, expose Change profile inside the wrapping Flow so browser-profile
            // users can switch profiles directly without hunting through header icons.
            Rectangle {
                id: compactChangeProfileButton
                visible: emptyStateSection.compact && emptyStateSection.showChangeProfile
                height: emptyStateSection.sp(32)
                width: compactChangeProfileLabel.implicitWidth + 18
                radius: 16
                color: compactChangeProfileMouse.containsMouse ? root.overlayColor(0.12) : "transparent"
                border.width: 1
                border.color: root.overlayColor(0.14)

                Text {
                    id: compactChangeProfileLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: i18n("Change profile")
                    color: compactChangeProfileMouse.containsMouse ? root.primaryTextColor(0.92) : root.mutedTextColor(0.82)
                    font.family: root.uiFont
                    font.pixelSize: emptyStateSection.sp(11)
                    font.weight: Font.Medium
                }

                ActivateArea {
                    id: compactChangeProfileMouse
                    keyNavHost: root
                    anchors.fill: parent
                    stepWithArrows: false
                    ringRadius: compactChangeProfileButton.radius
                    ringColor: root.accentColor()
                    cursorShape: Qt.PointingHandCursor
                    hoverEnabled: true
                    onActivated: root.openProfileSettings(compactChangeProfileMouse)
                    Accessible.role: Accessible.Button
                    Accessible.name: i18n("Change profile")
                    Accessible.description: i18n("Open Settings to choose a browser profile for this provider")
                }
            }

            // In compact mode, keep Hide Tab inline in the wrapping Flow so it wraps cleanly when needed.
            Rectangle {
                id: compactHideTabButton
                visible: emptyStateSection.compact && emptyStateSection.showHideTab
                height: emptyStateSection.sp(32)
                width: compactHideTabLabel.implicitWidth + 18
                radius: 16
                color: compactHideTabMouse.containsMouse ? root.overlayColor(0.12) : "transparent"
                border.width: 1
                border.color: root.overlayColor(0.12)

                Text {
                    id: compactHideTabLabel
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: i18n("Hide Tab")
                    color: root.mutedTextColor(0.75)
                    font.family: root.uiFont
                    font.pixelSize: emptyStateSection.sp(11)
                    font.weight: Font.Medium
                }

                ActivateArea {
                    id: compactHideTabMouse
                    keyNavHost: root
                    anchors.fill: parent
                    busy: root.configSaving
                    stepWithArrows: false
                    ringRadius: compactHideTabButton.radius
                    ringColor: root.accentColor()
                    hoverEnabled: true
                    onActivated: {
                        root.triggerRecoveryAction("hide-tab");
                        if (root.focusAfterProviderSwitch)
                            Qt.callLater(root.focusAfterProviderSwitch);
                    }
                    Accessible.role: Accessible.Button
                    Accessible.name: i18n("Hide Tab")
                }
            }
        }
    }

    // In full mode, show Change profile and/or Hide Tab as subtle centered secondary actions beneath the primary row.
    Row {
        id: secondaryActionsRow
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredHeight: visible ? emptyStateSection.sp(root.minPointerTargetSize) : 0
        Layout.bottomMargin: 4
        visible: !emptyStateSection.compact && (root.emptyStateShowsChangeProfile() || emptyStateSection.showHideTab)
        spacing: 12

        Item {
            id: changeProfileButton
            width: changeProfileLabel.implicitWidth + 16
            height: emptyStateSection.sp(root.minPointerTargetSize)
            visible: root.emptyStateShowsChangeProfile()

            Text {
                id: changeProfileLabel
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: i18n("Change profile")
                color: changeProfileMouse.containsMouse ? root.primaryTextColor(0.9) : root.mutedTextColor(0.75)
                font.family: root.uiFont
                font.pixelSize: emptyStateSection.sp(12)
                font.weight: Font.Medium
            }

            ActivateArea {
                id: changeProfileMouse
                keyNavHost: root
                anchors.fill: parent
                stepWithArrows: false
                ringRadius: 6
                ringColor: root.accentColor()
                cursorShape: Qt.PointingHandCursor
                hoverEnabled: true
                onActivated: root.openProfileSettings(changeProfileMouse)
                Accessible.role: Accessible.Button
                Accessible.name: i18n("Change profile")
                Accessible.description: i18n("Open Settings to choose a browser profile for this provider")
            }
        }

        Item {
            id: fullHideTabButton
            width: fullHideTabLabel.implicitWidth + 16
            height: emptyStateSection.sp(root.minPointerTargetSize)
            visible: emptyStateSection.showHideTab

            Text {
                id: fullHideTabLabel
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: i18n("Hide Tab")
                color: fullHideTabMouse.containsMouse ? root.primaryTextColor(0.9) : root.mutedTextColor(0.68)
                font.family: root.uiFont
                font.pixelSize: emptyStateSection.sp(12)
                font.weight: Font.Medium
            }

            ActivateArea {
                id: fullHideTabMouse
                keyNavHost: root
                anchors.fill: parent
                busy: root.configSaving
                stepWithArrows: false
                ringRadius: 6
                ringColor: root.accentColor()
                hoverEnabled: true
                onActivated: {
                    root.triggerRecoveryAction("hide-tab");
                    if (root.focusAfterProviderSwitch)
                        Qt.callLater(root.focusAfterProviderSwitch);
                }
                Accessible.role: Accessible.Button
                Accessible.name: i18n("Hide Tab")
            }
        }
    }

    // Secondary button on Claude api-error/unauthorized empty states to open Settings at statusLine setup.
    Rectangle {
        id: statusLineSetupButton
        Layout.alignment: Qt.AlignHCenter
        Layout.preferredHeight: emptyStateSection.sp(32)
        Layout.preferredWidth: statusLineSetupLabel.implicitWidth + 32
        Layout.bottomMargin: emptyStateSection.compact ? 0 : 8
        visible: root.emptyStateShowsStatusLineSetup()
        radius: 8
        color: statusLineSetupMouse.containsMouse ? root.overlayColor(0.14) : root.buttonFillColor(0.05)
        border.width: 1
        border.color: statusLineSetupMouse.containsMouse ? root.overlayColor(0.18) : root.overlayColor(0.12)

        Behavior on color {
            ColorAnimation { duration: 120; easing.type: Easing.OutCubic }
        }

        Text {
            id: statusLineSetupLabel
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: i18n("Set up statusLine fallback")
            color: statusLineSetupMouse.containsMouse ? root.primaryTextColor(0.92) : root.mutedTextColor(0.84)
            font.family: root.uiFont
            font.pixelSize: emptyStateSection.sp(12)
            font.weight: Font.Medium
        }

        ActivateArea {
            id: statusLineSetupMouse
            keyNavHost: root
            Accessible.role: Accessible.Button
            Accessible.name: i18n("Set up statusLine fallback")
            Accessible.description: i18n("Open Settings to configure Claude Code's official statusLine fallback")
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            stepWithArrows: false
            ringRadius: 8
            ringColor: root.accentColor()
            onActivated: root.openSettingsToStatusLine()
        }
    }
}
