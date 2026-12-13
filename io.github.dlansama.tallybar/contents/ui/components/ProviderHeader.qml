import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Item {
    id: heroPanel

    property var root

    Layout.fillWidth: true
    Layout.preferredHeight: root.providerHeaderHeight

    function focusRefreshButton() {
        if (!heroPanel.visible || !refreshProviderButton.visible || !refreshProviderMouse.visible || !refreshProviderMouse.enabled)
            return false;
        refreshProviderMouse.forceActiveFocus(Qt.OtherFocusReason);
        return true;
    }

    RowLayout {
        id: headerTitleRow

        anchors.left: parent.left
        anchors.right: refreshProviderButton.left
        anchors.top: parent.top
        anchors.leftMargin: 0
        anchors.rightMargin: 8
        anchors.topMargin: root.scaledPx(2)
        spacing: 6

        AccessibleHeading {
            id: headerTitle
            Layout.fillWidth: !accountSwitcherPill.visible
            Layout.maximumWidth: accountSwitcherPill.visible
                ? Math.max(root.scaledPx(60), headerTitleRow.width - accountSwitcherPill.implicitWidth - headerTitleRow.spacing)
                : headerTitleRow.width
            Layout.alignment: Qt.AlignVCenter
            color: root.primaryTextColor()
            elide: Text.ElideRight
            font.family: root.displayFont
            font.pixelSize: root.scaledPx(13)
            font.weight: Font.DemiBold
            text: root.headerTitleText()
        }

        Rectangle {
            id: accountSwitcherPill

            visible: root.hasMultipleAccounts()
            Layout.alignment: Qt.AlignVCenter
            Layout.preferredHeight: root.scaledPx(20)
            Layout.preferredWidth: Math.min(root.scaledPx(124), accountSwitcherRow.implicitWidth + 14)
            implicitWidth: Math.min(root.scaledPx(124), accountSwitcherRow.implicitWidth + 14)
            radius: 6
            color: root.accentTintColor((root.accountMenuOpen || accountSwitcherMouse.containsMouse) ? 0.26 : 0.16)
            border.width: 1
            border.color: root.accentTintColor(root.accountMenuOpen ? 0.55 : 0.36)

            Behavior on color {
                ColorAnimation {
                    duration: 120
                    easing.type: Easing.OutCubic
                }
            }

            RowLayout {
                id: accountSwitcherRow

                anchors.fill: parent
                anchors.leftMargin: 7
                anchors.rightMargin: 5
                spacing: 3

                Text {
                    id: accountSwitcherLabel

                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    color: root.primaryTextColor(0.95)
                    elide: Text.ElideRight
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(10)
                    font.weight: Font.DemiBold
                    textFormat: Text.PlainText
                    text: root.activeAccountLabel()
                }

                Kirigami.Icon {
                    Layout.preferredWidth: root.scaledPx(10)
                    Layout.preferredHeight: root.scaledPx(10)
                    Layout.alignment: Qt.AlignVCenter
                    source: root.accountMenuOpen ? "go-up" : "go-down"
                    isMask: true
                    color: root.primaryTextColor(0.85)
                }
            }

            PlainToolTip {
                id: accountSwitcherTip
                parent: accountSwitcherPill
                delay: 400
                text: i18n("Switch %1 account (%2)", root.providerData().label, root.activeAccountLabel())
                coordinator: root.tooltipCoordinator
                enabledCondition: accountSwitcherPill.visible && !root.accountMenuOpen
                triggerHovered: accountSwitcherMouse.containsMouse
                triggerFocused: accountSwitcherMouse.activeFocus
            }

            ActivateArea {
                id: accountSwitcherMouse

                anchors.fill: parent
                hoverEnabled: true
                stepWithArrows: false
                ringRadius: 6
                ringColor: root.accentColor()
                onActivated: root.toggleAccountMenu()
                Accessible.role: Accessible.ComboBox
                Accessible.name: i18n("%1 account: %2", root.providerData().label, root.activeAccountLabel())
                Accessible.description: i18n("Switch between configured accounts for %1", root.providerData().label)
            }
        }

        Item {
            visible: accountSwitcherPill.visible
            Layout.fillWidth: true
        }
    }

    AccessibleAlertText {
        id: providerSubtitleLabel

        anchors.left: parent.left
        anchors.right: refreshProviderButton.left
        anchors.top: headerTitleRow.bottom
        anchors.rightMargin: 8
        anchors.topMargin: root.scaledPx(7)
        // Amber (fixed palette) once the snapshot is
        // stale (> 2× refresh interval), so an old "Updated 18m ago" actually reads as old.
        // Also amber when THIS provider's entry is a carried-forward (per-provider stale)
        // one, even if the overall snapshot timestamp is fresh.
        color: (root.currentStalenessLevel > 0 || root.refreshPaused() || root.providerStale()) ? "#e0a23c" : root.mutedTextColor(0.66)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        font.weight: Font.Normal
        textFormat: Text.PlainText
        text: root.providerSubtitleText()
        announceText: root.providerStatusAnnouncement()
        hideWhenInactive: false
        active: root.hostExpanded
    }

    Item {
        id: refreshProviderButton

        function requestRefresh() {
            if (root.loading)
                return;
            if (root.isAllView())
                root.refreshRequested();
            else
                root.providerRefreshRequested(root.selectedProvider);
        }

        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: -1
        width: root.scaledPx(26)
        height: root.scaledPx(26)

        PlainToolTip {
            id: refreshProviderTip
            parent: refreshProviderButton
            delay: 450
            text: root.isSelectedProviderRefreshing()
                ? i18n("Refreshing %1", root.providerData().label)
                : i18n("Refresh %1 (%2)", root.providerData().label, i18n("Ctrl+R"))
            coordinator: root.tooltipCoordinator
            triggerHovered: refreshProviderMouse.containsMouse
            triggerFocused: refreshProviderMouse.activeFocus
        }

        Rectangle {
            anchors.fill: parent
            radius: 6
            color: (refreshProviderMouse.containsMouse && !root.loading) ? Qt.rgba(1, 1, 1, 0.12) : "transparent"

            Behavior on color {
                ColorAnimation {
                    duration: 120
                    easing.type: Easing.OutCubic
                }
            }
        }

        Kirigami.Icon {
            anchors.centerIn: parent
            width: root.scaledPx(14)
            height: root.scaledPx(14)
            source: "view-refresh"
            color: (refreshProviderMouse.containsMouse && !root.loading)
                ? root.accentColor()
                : root.primaryTextColor(root.loading ? 0.36 : 0.72)
        }

        ActivateArea {
            id: refreshProviderMouse

            Accessible.role: Accessible.Button
            Accessible.name: root.loading ? i18n("Refreshing…") : i18n("Refresh %1", root.providerData().label)
            Accessible.description: root.loading
                ? i18n("A refresh is already in progress")
                : i18n("Refresh usage data for %1. Shortcut: %2", root.providerData().label, i18n("Ctrl+R"))

            anchors.fill: parent
            busy: root.loading
            hoverEnabled: true
            stepWithArrows: false
            ringRadius: 6
            ringColor: root.accentColor()
            onActivated: {
                refreshProviderButton.requestRefresh();
            }
        }
    }

    Rectangle {
        id: separator

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 1
        color: root.separatorColor(0.14)
    }
}
