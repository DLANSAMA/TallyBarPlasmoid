import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Item {
    id: heroPanel

    property var root

    Layout.fillWidth: true
    Layout.preferredHeight: 50

    function focusRefreshButton() {
        if (!heroPanel.visible || !refreshProviderButton.visible || !refreshProviderMouse.visible || !refreshProviderMouse.enabled)
            return false;
        refreshProviderMouse.forceActiveFocus(Qt.OtherFocusReason);
        return true;
    }

    Text {
        anchors.left: parent.left
        anchors.right: refreshProviderButton.left
        anchors.top: parent.top
        anchors.leftMargin: 0
        anchors.rightMargin: 8
        anchors.topMargin: 3
        color: root.primaryTextColor()
        elide: Text.ElideRight
        font.family: root.displayFont
        font.pixelSize: 13
        font.weight: Font.DemiBold
        textFormat: Text.PlainText
        text: root.headerTitleText()
    }

    AccessibleAlertText {
        id: providerSubtitleLabel

        anchors.left: parent.left
        anchors.right: refreshProviderButton.left
        anchors.top: parent.top
        anchors.rightMargin: 8
        anchors.topMargin: 30
        // Amber (fixed palette) once the snapshot is
        // stale (> 2× refresh interval), so an old "Updated 18m ago" actually reads as old.
        // Also amber when THIS provider's entry is a carried-forward (per-provider stale)
        // one, even if the overall snapshot timestamp is fresh.
        color: (root.stalenessLevel() > 0 || root.refreshPaused() || root.providerStale()) ? "#e0a23c" : root.mutedTextColor(0.66)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: 11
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
        width: 26
        height: 26

        PlainToolTip {
            id: refreshProviderTip
            parent: refreshProviderButton
            delay: 450
            text: root.isSelectedProviderRefreshing()
                ? i18n("Refreshing %1", root.providerData().label)
                : i18n("Refresh %1", root.providerData().label)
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
            width: 14
            height: 14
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
                : i18n("Refresh usage data for %1", root.providerData().label)

            anchors.fill: parent
            busy: root.loading
            hoverEnabled: true
            stepWithArrows: false
            ringRadius: 6
            ringColor: root.accentColor()
            onActivated: {
                refreshProviderButton.requestRefresh();
            }
            Keys.onPressed: (event) => {
                if (event.key === Qt.Key_Escape && refreshProviderTip.visible) {
                    event.accepted = true;
                    refreshProviderTip.dismiss();
                }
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
