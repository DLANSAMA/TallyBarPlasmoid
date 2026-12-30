import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "../lib/ui_helpers.js" as UIHelpers

Item {
    id: providerDock

    property var root

    Layout.fillWidth: true
    Layout.leftMargin: -5
    Layout.rightMargin: -5
    Layout.preferredHeight: root.providerTabBarHeight

    readonly property var tabsList: root ? root.switcherTabs() : []
    readonly property real unchevronedWidth: Math.max(0, providerDock.width - root.switcherOuterPadding() * 2)
    readonly property bool overflows: tabRow.width > unchevronedWidth + 1
    readonly property bool canScrollLeft: overflows && tabFlickable.contentX > 1
    readonly property bool canScrollRight: overflows && tabFlickable.contentX < (tabFlickable.contentWidth - tabFlickable.width - 1)

    function focusSelectedTab() {
        let firstVisible = null;
        for (let i = 0; i < providerTabRepeater.count; ++i) {
            const tab = providerTabRepeater.itemAt(i);
            if (!tab || !tab.visible)
                continue;
            if (!firstVisible)
                firstVisible = tab;
            if (tab.selected && tab.takeFocus) {
                tab.takeFocus();
                return true;
            }
        }
        if (firstVisible && firstVisible.takeFocus) {
            firstVisible.takeFocus();
            return true;
        }
        return false;
    }

    function scrollBy(delta) {
        if (!providerDock.overflows)
            return;
        const maxX = Math.max(0, tabFlickable.contentWidth - tabFlickable.width);
        tabFlickable.contentX = Math.max(0, Math.min(maxX, tabFlickable.contentX + delta));
    }

    function ensureItemVisible(item) {
        if (!providerDock.overflows || !item || tabFlickable.width <= 0)
            return;
        // 12px clearance keeps the 2px focus ring comfortably inside the scrollable viewport.
        const clearance = 12;
        const itemLeft = tabRow.x + item.x;
        const itemRight = itemLeft + item.width;
        const maxX = Math.max(0, tabFlickable.contentWidth - tabFlickable.width);
        if (itemLeft < tabFlickable.contentX + clearance)
            tabFlickable.contentX = Math.max(0, itemLeft - clearance);
        else if (itemRight > tabFlickable.contentX + tabFlickable.width - clearance)
            tabFlickable.contentX = Math.min(maxX, itemRight - tabFlickable.width + clearance);
    }

    function ensureSelectedVisible() {
        if (!providerDock.overflows || !root)
            return;
        const tabs = providerDock.tabsList;
        const idx = tabs.indexOf(root.selectedProvider);
        if (idx < 0 || idx >= providerTabRepeater.count)
            return;
        const item = providerTabRepeater.itemAt(idx);
        if (!item)
            return;
        providerDock.ensureItemVisible(item);
    }

    Connections {
        target: providerDock.root
        function onSelectedProviderChanged() {
            providerDock.ensureSelectedVisible();
        }
    }

    // The strip has no width yet when the popup opens; scroll once its layout says it overflows.
    // → tests/test_qml_render.py::test_provider_tab_bar_opens_scrolled_to_the_selected_tab
    onOverflowsChanged: Qt.callLater(providerDock.ensureSelectedVisible)
    Component.onCompleted: Qt.callLater(providerDock.ensureSelectedVisible)

    RowLayout {
        id: dockLayout

        anchors.fill: parent
        anchors.leftMargin: providerDock.overflows ? 0 : root.switcherOuterPadding()
        anchors.rightMargin: providerDock.overflows ? 0 : root.switcherOuterPadding()
        spacing: providerDock.overflows ? 4 : 0

        StepTargetButton {
            id: leftChevron

            root: providerDock.root
            Layout.preferredWidth: Math.max(root.minPointerTargetSize, root.scaledPx(24))
            Layout.preferredHeight: root.scaledPx(36)
            Layout.alignment: Qt.AlignVCenter
            visible: providerDock.overflows
            controlEnabled: providerDock.canScrollLeft
            keyNavHost: providerDock.root
            ringColor: root.accentColor()
            fillColor: "transparent"
            hoverColor: root.overlayColor(0.08)
            contentColor: root.mutedTextColor(0.65)
            contentHoverColor: root.primaryTextColor(0.95)
            iconSource: "arrow-left"
            iconSize: root.scaledPx(12)
            accessibleName: i18n("Scroll provider tabs left")
            onActivated: providerDock.scrollBy(-root.scaledPx(64))

            PlainToolTip {
                id: leftChevronTip
                parent: leftChevron
                delay: 350
                text: i18n("Scroll provider tabs left")
                coordinator: root.tooltipCoordinator
                triggerHovered: leftChevron.hovered
                triggerFocused: leftChevron.keyboardFocused
            }
        }

        Flickable {
            id: tabFlickable

            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            flickableDirection: Flickable.HorizontalFlick
            boundsBehavior: Flickable.StopAtBounds
            interactive: providerDock.overflows
            contentWidth: Math.max(width, tabRow.width)
            contentHeight: height

            Behavior on contentX {
                NumberAnimation {
                    duration: 160
                    easing.type: Easing.OutCubic
                }
            }

            WheelHandler {
                enabled: providerDock.overflows
                acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                onWheel: (event) => {
                    const delta = Math.abs(event.angleDelta.x) > Math.abs(event.angleDelta.y)
                        ? -event.angleDelta.x
                        : -event.angleDelta.y;
                    if (delta !== 0)
                        providerDock.scrollBy(delta > 0 ? 48 : -48);
                }
            }

            Row {
                id: tabRow

                Accessible.role: Accessible.PageTabList
                Accessible.name: i18n("Providers")

                // Center the row when all tabs fit; left-align inside the Flickable when overflowing.
                x: width < tabFlickable.width ? (tabFlickable.width - width) / 2 : 0
                height: tabFlickable.height
                spacing: root.switcherComputedGap(providerDock.width)

                Repeater {
                    id: providerTabRepeater
                    model: Math.max(1, providerDock.tabsList.length)

                    delegate: Item {
                        id: providerTab

                        required property int index

                        function takeFocus() {
                            tabMouse.forceActiveFocus(Qt.OtherFocusReason);
                        }
                        property string providerKey: providerDock.tabsList.length > 0
                            ? providerDock.tabsList[Math.min(index, providerDock.tabsList.length - 1)]
                            : ""
                        property bool selected: root.selectedProvider === providerKey
                        property var tabProvider: root.telemetry && root.telemetry.providers ? root.telemetry.providers[providerKey] : ({
                        })
                        property real sessionPct: root.providerSessionPercent(providerKey)
                        readonly property real sessionBarPct: (root && root.showRemainingUsage && root.showRemainingUsage())
                            ? ((root.providerHasUsageLimit && root.providerHasUsageLimit(providerKey)) ? Math.max(0, 100 - sessionPct) : 0)
                            : sessionPct
                        readonly property bool hasSessionUsage: !!(root && root.providerHasUsageLimit && root.providerHasUsageLimit(providerKey))
                        readonly property string sessionUsageText: {
                            if (!providerTab.hasSessionUsage)
                                return "";
                            const showRem = !!(root && root.showRemainingUsage && root.showRemainingUsage());
                            const pctText = UIHelpers.displayQuotaPercent(providerTab.sessionPct, showRem);
                            return showRem ? i18n("%1% left", pctText) : i18n("%1% used", pctText);
                        }
                        readonly property real tabContentWidth: Math.max(root.switcherTabWidth(providerKey), root.scaledPx(54))
                        readonly property bool statusBad: root.tabStatusBad(providerTab.providerKey)
                        readonly property bool muted: root.providerMuted(providerTab.providerKey)
                        readonly property bool hasStatusTip: providerTab.statusBad || providerTab.muted
                        readonly property string statusTipText: providerTab.muted
                            ? i18n("Muted — alerts off")
                            : root.tabStatusMessage(providerTab.providerKey)
                        readonly property string shortcutKey: providerTab.index < 9 ? i18n("Alt+%1", providerTab.index + 1) : ""
                        readonly property string tabBaseTipText: providerTab.shortcutKey.length > 0
                            ? i18n("%1 (%2)", root.tabLabel(providerTab.providerKey), providerTab.shortcutKey)
                            : root.tabLabel(providerTab.providerKey)
                        readonly property string tabTipText: (providerTab.hasStatusTip && providerTab.statusTipText.length > 0)
                            ? i18n("%1 — %2", providerTab.tabBaseTipText, providerTab.statusTipText)
                            : providerTab.tabBaseTipText

                        width: root.switcherTabWidth(providerKey)
                        height: parent.height

                        // Surface the tab's Alt+1-9 shortcut hint and any bad/muted status message on hover or focus.
                        PlainToolTip {
                            id: tabTip
                            parent: providerTab
                            delay: 350
                            text: providerTab.tabTipText
                            coordinator: root.tooltipCoordinator
                            enabledCondition: providerTab.hasStatusTip || providerTab.shortcutKey.length > 0
                            triggerHovered: tabMouse.containsMouse
                            triggerFocused: tabMouse.keyboardFocused
                        }

                        Rectangle {
                            id: tabSurface

                            anchors.horizontalCenter: parent.horizontalCenter
                            anchors.top: parent.top
                            anchors.bottom: parent.bottom
                            anchors.topMargin: 6
                            anchors.bottomMargin: 6
                            width: providerTab.tabContentWidth
                            radius: 9
                            color: providerTab.selected ? root.selectedFillColor(0.18) : (tabMouse.containsMouse ? root.overlayColor(0.08) : "transparent")
                            border.width: 1
                            border.color: providerTab.selected ? root.overlayColor(0.12) : "transparent"

                            // Per-tab session-usage preview: faint track + a fill whose width is
                            // the provider's session percent, shown on every tab so usage is
                            // legible before selecting. Selected tab reads brightest.
                            Rectangle {
                                Accessible.ignored: true
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                anchors.leftMargin: 7
                                anchors.rightMargin: 7
                                anchors.bottomMargin: 4
                                height: 2
                                radius: height / 2
                                color: root.neutralUsageColor(providerTab.selected ? 0.22 : 0.14)

                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.top: parent.top
                                    anchors.bottom: parent.bottom
                                    width: providerTab.sessionBarPct > 0 ? Math.max(parent.height, parent.width * providerTab.sessionBarPct / 100) : 0
                                    radius: parent.radius
                                    color: root.tabUsageColor(providerTab.providerKey, providerTab.sessionPct, providerTab.selected)
                                    opacity: providerTab.selected ? 1.0 : 0.8

                                    Behavior on width {
                                        SpringAnimation {
                                            spring: 4.0
                                            damping: 0.85
                                            epsilon: 0.01
                                        }
                                    }
                                }
                            }

                            Behavior on color {
                                ColorAnimation {
                                    duration: 140
                                    easing.type: Easing.OutCubic
                                }
                            }
                        }

                        Kirigami.Icon {
                            id: providerIcon

                            anchors.horizontalCenter: tabSurface.horizontalCenter
                            anchors.top: tabSurface.top
                            anchors.topMargin: root.scaledPx(6)
                            width: root.logoPixelSize(providerTab.providerKey, root.scaledPx(16))
                            height: width
                            source: root.switcherIconSource(providerTab.providerKey, providerTab.selected)
                            // Recolor every provider glyph to the provider-name colour (white when
                            // selected, light grey otherwise) so the baked-in SVG tints never show.
                            isMask: true
                            color: providerTab.selected ? root.primaryTextColor(0.96) : root.mutedTextColor(tabMouse.containsMouse ? 0.82 : 0.68)
                            smooth: true
                        }

                        Text {
                            anchors.left: tabSurface.left
                            anchors.right: tabSurface.right
                            anchors.top: providerIcon.bottom
                            anchors.topMargin: 0
                            color: providerTab.selected ? root.primaryTextColor(0.96) : root.mutedTextColor(tabMouse.containsMouse ? 0.78 : 0.62)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.providerTabFontSize(providerTab.providerKey)
                            font.weight: providerTab.selected ? Font.DemiBold : Font.Medium
                            horizontalAlignment: Text.AlignHCenter
                            textFormat: Text.PlainText
                            text: root.tabLabel(providerTab.providerKey)
                        }

                        Kirigami.Icon {
                            anchors.right: tabSurface.right
                            anchors.top: tabSurface.top
                            anchors.rightMargin: 4
                            anchors.topMargin: 4
                            width: 11
                            height: 11
                            visible: providerTab.statusBad
                            source: "data-warning"
                            isMask: true
                            color: root.warningColor()
                        }

                        Kirigami.Icon {
                            anchors.right: tabSurface.right
                            anchors.top: tabSurface.top
                            anchors.rightMargin: 4
                            anchors.topMargin: 4
                            width: 11
                            height: 11
                            visible: providerTab.muted
                            source: "audio-volume-muted"
                            isMask: true
                            color: root.mutedTextColor(0.7)
                        }

                        AccessibleTabButton {
                            id: tabMouse

                            anchors.fill: tabSurface
                            keyNavHost: root
                            ringRadius: tabSurface.radius
                            ringColor: root.accentColor()
                            activateOnArrowStep: true
                            selected: providerTab.selected
                            accessibleName: i18n("%1 tab", root.tabLabel(providerTab.providerKey))
                            accessibleDescription: {
                                const parts = [i18n("Switch to the %1 provider tab", root.tabLabel(providerTab.providerKey))];
                                if (providerTab.shortcutKey.length > 0)
                                    parts.push(i18n("Shortcut: %1", providerTab.shortcutKey));
                                if (providerTab.sessionUsageText.length > 0)
                                    parts.push(providerTab.sessionUsageText);
                                if (providerTab.hasStatusTip && providerTab.statusTipText.length > 0)
                                    parts.push(providerTab.statusTipText);
                                return parts.join(". ");
                            }
                            Accessible.description: tabMouse.accessibleDescription
                            onActiveFocusChanged: {
                                if (tabMouse.activeFocus)
                                    providerDock.ensureItemVisible(providerTab);
                            }
                            onActivated: {
                                root.costDrawerOpen = false;
                                root.providerRequested(providerTab.providerKey);
                            }
                        }
                    }
                }

                Item {
                    id: addProviderButton

                    visible: root.switcherShowsAddButton()
                    width: root.switcherAddButtonWidth
                    height: parent.height

                    PlainToolTip {
                        id: addProviderTip
                        parent: addProviderButton
                        delay: 350
                        text: i18n("Add provider")
                        coordinator: root.tooltipCoordinator
                        triggerHovered: addMouse.containsMouse
                        triggerFocused: addMouse.keyboardFocused
                    }

                    Rectangle {
                        id: addSurface

                        anchors.centerIn: parent
                        width: root.scaledPx(34)
                        height: root.scaledPx(34)
                        radius: 9
                        color: addMouse.containsMouse ? root.overlayColor(0.14) : root.buttonFillColor(0.06)
                        border.width: 1
                        border.color: addMouse.containsMouse ? root.overlayColor(0.18) : root.overlayColor(0.10)

                        Behavior on color {
                            ColorAnimation {
                                duration: 140
                                easing.type: Easing.OutCubic
                            }
                        }

                        Kirigami.Icon {
                            anchors.centerIn: parent
                            width: root.scaledPx(16)
                            height: root.scaledPx(16)
                            source: "list-add"
                            isMask: true
                            color: addMouse.containsMouse ? root.primaryTextColor(0.96) : root.mutedTextColor(0.76)
                        }
                    }

                    ActivateArea {
                        id: addMouse

                        anchors.fill: addSurface
                        keyNavHost: root
                        ringRadius: addSurface.radius
                        ringColor: root.accentColor()
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Add provider")
                        Accessible.description: i18n("Open Settings to show or hide provider tabs")
                        onActiveFocusChanged: {
                            if (addMouse.activeFocus)
                                providerDock.ensureItemVisible(addProviderButton);
                        }
                        onActivated: root.toggleSettingsPopout(addMouse.lastActivatedByKeyboard)
                    }
                }
            }
        }

        StepTargetButton {
            id: rightChevron

            root: providerDock.root
            Layout.preferredWidth: Math.max(root.minPointerTargetSize, root.scaledPx(24))
            Layout.preferredHeight: root.scaledPx(36)
            Layout.alignment: Qt.AlignVCenter
            visible: providerDock.overflows
            controlEnabled: providerDock.canScrollRight
            keyNavHost: providerDock.root
            ringColor: root.accentColor()
            fillColor: "transparent"
            hoverColor: root.overlayColor(0.08)
            contentColor: root.mutedTextColor(0.65)
            contentHoverColor: root.primaryTextColor(0.95)
            iconSource: "arrow-right"
            iconSize: root.scaledPx(12)
            accessibleName: i18n("Scroll provider tabs right")
            onActivated: providerDock.scrollBy(root.scaledPx(64))

            PlainToolTip {
                id: rightChevronTip
                parent: rightChevron
                delay: 350
                text: i18n("Scroll provider tabs right")
                coordinator: root.tooltipCoordinator
                triggerHovered: rightChevron.hovered
                triggerFocused: rightChevron.keyboardFocused
            }
        }
    }
}
