// Settings flyout — a separate floating glass window beside the widget (same
// macOS-submenu pattern as the cost popout). `root` is the FullRepresentation root (all the helper
// functions/colours/signals live there) and `anchorItem` is the invisible 1x1
// left-edge anchor KWin places this window against. Auto-closes on focus-out.
import QtQuick
import QtQuick.Layouts
import org.kde.plasma.core as PlasmaCore
import "components"
import "lib/ui_helpers.js" as UIHelpers

PlasmaCore.PopupPlasmaWindow {
    id: settingsPopout

    // The FullRepresentation root (helpers, colours, config state, signals) and the
    // invisible left-edge anchor this window is placed against.
    property var root
    property Item anchorItem

    // Free-entry monthly budget. The presets row stays; a "Custom…" chip morphs into a
    // full-width inline editor. budgetIsCustom is true when the saved value isn't a preset.
    readonly property var budgetPresets: [0, 50, 100, 250, 500]
    readonly property bool budgetIsCustom: root.monthlyBudgetValue() > 0
                                           && budgetPresets.indexOf(root.monthlyBudgetValue()) < 0
    property bool budgetEditing: false
    property string budgetError: ""

    visualParent: anchorItem
    popupDirection: Qt.LeftEdge
    floating: true
    animated: true
    margin: root.drawerGap
    width: settingsCard.implicitWidth + leftPadding + rightPadding
    height: settingsCard.implicitHeight + topPadding + bottomPadding
    visible: root.settingsDrawerOpen

    // False until a key is used in this window: ActivateArea hides its focus ring until then,
    // so the control focused on open doesn't look like a selected chip to a mouse user.
    property bool keyNavigating: false

    onActiveChanged: {
        if (!active)
            root.settingsDrawerOpen = false;
    }

    onVisibleChanged: {
        if (visible) {
            settingsPopout.keyNavigating = false;
            Qt.callLater(settingsPopout.focusFirstControl);
        } else {
            settingsPopout.budgetEditing = false;
            settingsPopout.budgetError = "";
            // Hand focus back to the control that opened Settings (the footer button when
            // opened from the keyboard) so the next Tab continues from there.
            const opener = root.settingsOpener;
            root.settingsOpener = null;
            if (opener)
                opener.forceActiveFocus(Qt.OtherFocusReason);
        }
    }

    function startBudgetEdit() {
        settingsPopout.budgetError = "";
        settingsPopout.budgetEditing = true;
        budgetField.text = settingsPopout.budgetIsCustom ? String(root.monthlyBudgetValue()) : "";
        budgetField.forceActiveFocus();
        budgetField.selectAll();
    }

    function cancelBudgetEdit() {
        settingsPopout.budgetEditing = false;
        settingsPopout.budgetError = "";
        if (settingsPopout.visible)
            customChipMouse.forceActiveFocus(Qt.OtherFocusReason);
    }

    function focusFirstControl() {
        const first = closeSettingsMouse.nextItemInFocusChain(true);
        if (settingsPopout.visible && first && first !== closeSettingsMouse)
            first.forceActiveFocus(Qt.TabFocusReason);
    }

    function inColumn(item) {
        for (let it = item; it; it = it.parent) {
            if (it === settingsColumn)
                return true;
        }
        return false;
    }

    // Scroll the card so the focused control is on screen (the card is height-capped).
    function reveal(item) {
        const view = settingsScroller;
        const top = item.mapToItem(view.contentItem, 0, 0).y;
        if (top < view.contentY)
            view.contentY = Math.max(0, top - 8);
        else if (top + item.height > view.contentY + view.height)
            view.contentY = Math.min(Math.max(0, view.contentHeight - view.height), top + item.height - view.height + 8);
    }

    onActiveFocusItemChanged: {
        const item = settingsPopout.activeFocusItem;
        if (item && settingsPopout.inColumn(item)) {
            settingsPopout.reveal(item);
        }
    }

    mainItem: Item {
        id: settingsCard

        implicitWidth: root.settingsWidth
        // Content-sized (+ 14px top/bottom margins), CAPPED to the screen: a popout taller
        // than the screen makes PopupPlasmaWindow collapse to just the header (observed live
        // 2026-07-06 when the mute row pushed it over 1080p). Overflow scrolls instead.
        implicitHeight: Math.min(settingsColumn.implicitHeight + 28,
                                 (Screen.desktopAvailableHeight > 0 ? Screen.desktopAvailableHeight : 1000) - 48)
        focus: true

        Keys.onEscapePressed: (event) => {
            root.settingsDrawerOpen = false;
            event.accepted = true;
        }

        Flickable {
            id: settingsScroller

            anchors.fill: parent
            contentWidth: width
            contentHeight: settingsColumn.implicitHeight + 28
            interactive: contentHeight > height
            clip: true
            boundsBehavior: Flickable.StopAtBounds

        ColumnLayout {
            id: settingsColumn

            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 14
            spacing: 11

            // Dim and disable every control while a config write is in flight.
            // Escape (settingsCard.Keys) and click-away (window onActiveChanged) still
            // dismiss the popout, so the close × being briefly inert is harmless.
            enabled: !root.configSaving
            opacity: root.configSaving ? 0.55 : 1.0

            // --- Header: title + saving/error status + close --------------------
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: 22

                Text {
                    Layout.fillWidth: true
                    color: root.primaryTextColor()
                    font.family: root.displayFont
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    text: i18n("Settings")
                }

                Text {
                    visible: root.configSaving
                    color: root.mutedTextColor(0.6)
                    font.family: root.uiFont
                    font.pixelSize: 11
                    text: i18n("Saving…")
                }

                Text {
                    visible: !root.configSaving && root.configError.length > 0
                    color: "#ff665d"
                    font.family: root.uiFont
                    font.pixelSize: 11
                    text: i18n("Save failed")
                }

                Text {
                    Layout.preferredWidth: 22
                    Layout.preferredHeight: 22
                    color: closeSettingsMouse.containsMouse ? root.primaryTextColor() : root.mutedTextColor(0.7)
                    font.family: root.uiFont
                    font.pixelSize: 21
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    text: "×"

                    ActivateArea {
                        id: closeSettingsMouse
                        ringRadius: 5
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onActivated: root.settingsDrawerOpen = false
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Close settings")
                    }
                }
            }

            // --- Panel icon shows ----------------------------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("PANEL ICON SHOWS")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: [{
                        "m": "percent", "l": i18n("Bars")
                    }, {
                        "m": "reset", "l": i18n("Reset")
                    }, {
                        "m": "cost", "l": i18n("Cost")
                    }, {
                        "m": "pace", "l": i18n("Pace")
                    }]

                    delegate: Rectangle {
                        required property var modelData

                        property bool sel: root.panelModeValue() === modelData.m

                        width: (root.settingsWidth - 28 - 18) / 4
                        height: 30
                        radius: 7
                        color: sel ? root.accentTintColor(0.22) : (pmMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: sel ? 1 : 0
                        border.color: root.accentTintColor(0.4)

                        Text {
                            anchors.centerIn: parent
                            color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: modelData.l
                        }

                        ActivateArea {
                            id: pmMouse
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: root.configChangeRequested({
                                "panelDisplayMode": modelData.m
                            })
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: i18n("Panel icon shows %1", modelData.l)
                            Accessible.checked: parent.sel
                        }
                    }
                }
            }

            // --- Refresh interval (moved here from the main footer) -------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("REFRESH EVERY")
            }

            Row {
                Layout.fillWidth: true
                spacing: 5

                Repeater {
                    model: root.refreshIntervalOptions

                    delegate: Rectangle {
                        required property var modelData

                        property bool sel: Number(modelData) === root.effectiveRefreshInterval()

                        width: (root.settingsWidth - 28 - 20) / 5
                        height: 30
                        radius: 7
                        color: sel ? root.accentTintColor(0.22) : (riMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: sel ? 1 : 0
                        border.color: root.accentTintColor(0.4)

                        Text {
                            anchors.centerIn: parent
                            color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: modelData + "m"
                        }

                        ActivateArea {
                            id: riMouse
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: root.selectRefreshInterval(Number(modelData))
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: i18n("Refresh every %1 minutes", modelData)
                            Accessible.checked: parent.sel
                        }
                    }
                }
            }

            // --- Provider visibility -------------------------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("SHOW PROVIDERS")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: root.allProviderKeys

                    delegate: Rectangle {
                        required property var modelData

                        property bool act: root.providerEnabled(modelData)

                        // Share the row with the Row's real gaps (spacing 6 × n-1), so an
                        // added provider doesn't push the last chip past the card edge.
                        width: (root.settingsWidth - 28 - 6 * (root.allProviderKeys.length - 1)) / root.allProviderKeys.length
                        height: 28
                        radius: 7
                        color: act ? root.tabAccentTintColor(modelData, 0.24) : (provMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: act ? 1 : 0
                        border.color: root.tabAccentTintColor(modelData, 0.45)

                        Text {
                            anchors.centerIn: parent
                            color: parent.act ? root.primaryTextColor() : root.primaryTextColor(0.55)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: root.providerShortLabel(modelData)
                        }

                        ActivateArea {
                            id: provMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            // The protected last-on provider reads as non-deselectable.
                            cursorShape: (parent.act && root.providersValue().length <= 1) ? Qt.ArrowCursor : Qt.PointingHandCursor
                            onActivated: root.toggleProvider(modelData)
                            Accessible.role: Accessible.CheckBox
                            Accessible.name: i18n("Show %1", root.providerShortLabel(modelData))
                            Accessible.checked: parent.act
                        }
                    }
                }
            }

            // --- Tab the widget opens on ---------------------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("OPENS ON")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: root.allProviderKeys

                    delegate: Rectangle {
                        required property var modelData

                        property bool act: root.defaultProviderValue() === modelData

                        width: (root.settingsWidth - 28 - 6 * (root.allProviderKeys.length - 1)) / root.allProviderKeys.length
                        height: 28
                        radius: 7
                        color: act ? root.accentTintColor(0.22) : (openMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: act ? 1 : 0
                        border.color: root.accentTintColor(0.4)

                        Text {
                            anchors.centerIn: parent
                            color: parent.act ? root.primaryTextColor() : root.primaryTextColor(0.7)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: root.providerShortLabel(modelData)
                        }

                        ActivateArea {
                            id: openMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            // Clicking the chosen one again clears it.
                            onActivated: root.configChangeRequested({
                                "defaultProvider": parent.act ? "" : modelData
                            })
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: i18n("Open on %1", root.providerShortLabel(modelData))
                            Accessible.checked: parent.act
                        }
                    }
                }
            }

            // --- Mute alerts per provider --------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("MUTE ALERTS")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: root.allProviderKeys

                    delegate: Rectangle {
                        required property var modelData

                        // Muted reads as the "active" (highlighted) chip here.
                        property bool act: root.providerMuted(modelData)

                        // Share the row with the Row's real gaps (spacing 6 × n-1), so an
                        // added provider doesn't push the last chip past the card edge.
                        width: (root.settingsWidth - 28 - 6 * (root.allProviderKeys.length - 1)) / root.allProviderKeys.length
                        height: 28
                        radius: 7
                        color: act ? root.accentTintColor(0.24) : (muteMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: act ? 1 : 0
                        border.color: root.accentTintColor(0.45)

                        Text {
                            anchors.centerIn: parent
                            color: parent.act ? root.primaryTextColor() : root.primaryTextColor(0.55)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: root.providerShortLabel(modelData)
                        }

                        ActivateArea {
                            id: muteMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onActivated: root.toggleMuted(modelData)
                            Accessible.role: Accessible.CheckBox
                            Accessible.name: i18n("Mute %1 alerts", root.providerShortLabel(modelData))
                            Accessible.checked: parent.act
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.topMargin: 2
                Layout.preferredHeight: 1
                color: root.separatorColor(0.12)
            }

            // --- Notifications on/off + test ------------------------------------
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: 24
                spacing: 10

                Text {
                    Layout.fillWidth: true
                    color: root.primaryTextColor(0.92)
                    font.family: root.uiFont
                    font.pixelSize: 13
                    text: i18n("Usage notifications")
                }

                Rectangle {
                    Layout.preferredWidth: 50
                    Layout.preferredHeight: 24
                    radius: 7
                    opacity: root.notificationsEnabledValue() ? 1.0 : 0.4
                    color: testMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.06)
                    border.width: 1
                    border.color: Qt.rgba(1, 1, 1, 0.1)

                    Text {
                        anchors.centerIn: parent
                        color: root.primaryTextColor(0.82)
                        font.family: root.uiFont
                        font.pixelSize: 11
                        text: i18n("Test")
                    }

                    ActivateArea {
                        id: testMouse
                        anchors.fill: parent
                        enabled: root.notificationsEnabledValue()
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onActivated: root.testNotificationRequested()
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Send a test notification")
                    }
                }

                Rectangle {
                    id: notifToggle

                    property bool on: root.notificationsEnabledValue()

                    // Layout.preferred*, not width/height: this Rectangle is a direct child of
                    // the RowLayout above, which owns its geometry — setting width/height on a
                    // layout-managed item is undefined behaviour (Quick.layout-positioning).
                    // Matches the sibling toggle at the "50 x 24" pill above. The knob below
                    // reads parent.width, which the layout still resolves to 40 at runtime.
                    Layout.preferredWidth: 40
                    Layout.preferredHeight: 22
                    radius: 11
                    color: notifToggle.on ? root.accentTintColor(0.55) : Qt.rgba(1, 1, 1, 0.12)

                    Behavior on color {
                        ColorAnimation { duration: 140 }
                    }

                    Rectangle {
                        width: 18
                        height: 18
                        radius: 9
                        y: 2
                        x: notifToggle.on ? parent.width - width - 2 : 2
                        color: "#f5f6f8"

                        Behavior on x {
                            NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                        }
                    }

                    ActivateArea {
                        anchors.fill: parent
                        ringRadius: 11
                        cursorShape: Qt.PointingHandCursor
                        onActivated: root.configChangeRequested({
                            "notificationsEnabled": !notifToggle.on
                        })
                        Accessible.role: Accessible.CheckBox
                        Accessible.name: i18n("Usage notifications")
                        Accessible.checked: notifToggle.on
                    }
                }
            }

            // --- Alert thresholds ----------------------------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                opacity: root.notificationsEnabledValue() ? 1.0 : 0.4
                text: i18n("ALERT WHEN USAGE PASSES")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6
                opacity: root.notificationsEnabledValue() ? 1.0 : 0.4

                Repeater {
                    model: [80, 90, 95, 100]

                    delegate: Rectangle {
                        required property int modelData

                        property bool act: root.thresholdActive(modelData)

                        width: (root.settingsWidth - 28 - 18) / 4  // fill the row like the segmented controls above
                        height: 28
                        radius: 7
                        color: act ? root.accentTintColor(0.22) : (thMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: act ? 1 : 0
                        border.color: root.accentTintColor(0.4)

                        Text {
                            anchors.centerIn: parent
                            color: parent.act ? root.primaryTextColor() : root.primaryTextColor(0.6)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: modelData + "%"
                        }

                        ActivateArea {
                            id: thMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            enabled: root.notificationsEnabledValue()
                            // The protected last-on threshold reads as non-deselectable.
                            cursorShape: (parent.act && root.thresholdsValue().length <= 1) ? Qt.ArrowCursor : Qt.PointingHandCursor
                            onActivated: root.toggleThreshold(modelData)
                            Accessible.role: Accessible.CheckBox
                            Accessible.name: i18n("Alert at %1 percent usage", modelData)
                            Accessible.checked: parent.act
                        }
                    }
                }
            }

            // --- Monthly cost budget -------------------------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("MONTHLY BUDGET")
            }

            Row {
                Layout.fillWidth: true
                spacing: 5

                Repeater {
                    model: [{ "v": 0, "l": i18n("Off") }, { "v": 50, "l": "$50" },
                            { "v": 100, "l": "$100" }, { "v": 250, "l": "$250" },
                            { "v": 500, "l": "$500" }]

                    delegate: Rectangle {
                        required property var modelData

                        property bool sel: root.monthlyBudgetValue() === modelData.v

                        width: (root.settingsWidth - 28 - 20) / 5
                        height: 30
                        radius: 7
                        color: sel ? root.accentTintColor(0.22) : (budgetMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: sel ? 1 : 0
                        border.color: root.accentTintColor(0.4)

                        Text {
                            anchors.centerIn: parent
                            color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: modelData.l
                        }

                        ActivateArea {
                            id: budgetMouse
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: {
                                settingsPopout.budgetEditing = false;
                                settingsPopout.budgetError = "";
                                root.configChangeRequested({ "monthlyBudget": modelData.v });
                            }
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: modelData.v === 0 ? i18n("No monthly budget") : i18n("Monthly budget %1", modelData.l)
                            Accessible.checked: parent.sel
                        }
                    }
                }
            }

            // Custom… chip that morphs in place into a full-width inline editor with
            // explicit Apply/Cancel controls and inline validation feedback.
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 4

                Rectangle {
                    id: customBudgetChip

                    property bool sel: settingsPopout.budgetIsCustom

                    visible: !settingsPopout.budgetEditing
                    Layout.preferredWidth: 84
                    Layout.preferredHeight: 30
                    radius: 7
                    color: sel ? root.accentTintColor(0.22) : (customChipMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                    border.width: sel ? 1 : 0
                    border.color: root.accentTintColor(0.4)

                    Text {
                        anchors.centerIn: parent
                        color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                        font.family: root.uiFont
                        font.pixelSize: 11
                        textFormat: Text.PlainText
                        text: settingsPopout.budgetIsCustom ? ("$" + root.monthlyBudgetValue()) : i18n("Custom…")
                    }

                    ActivateArea {
                        id: customChipMouse
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onActivated: settingsPopout.startBudgetEdit()
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Set a custom monthly budget")
                    }
                }

                RowLayout {
                    id: budgetEditorRow

                    visible: settingsPopout.budgetEditing
                    Layout.fillWidth: true
                    spacing: 6

                    Keys.onEscapePressed: (event) => {
                        if (settingsPopout.budgetEditing) {
                            settingsPopout.cancelBudgetEdit();
                            event.accepted = true;
                        }
                    }

                    Rectangle {
                        id: budgetInputBox

                        Layout.fillWidth: true
                        Layout.preferredHeight: 30
                        radius: 7
                        color: Qt.rgba(1, 1, 1, 0.06)
                        border.width: 1
                        border.color: settingsPopout.budgetError.length > 0
                                      ? "#ff665d"
                                      : (budgetField.activeFocus ? root.accentTintColor(0.55) : Qt.rgba(1, 1, 1, 0.14))

                        Text {
                            id: dollarSign
                            anchors.left: parent.left
                            anchors.leftMargin: 9
                            anchors.verticalCenter: parent.verticalCenter
                            text: "$"
                            color: root.primaryTextColor(0.6)
                            font.family: root.uiFont
                            font.pixelSize: 12
                        }

                        Text {
                            id: budgetPlaceholder
                            anchors.left: dollarSign.right
                            anchors.leftMargin: 3
                            anchors.right: parent.right
                            anchors.rightMargin: 9
                            anchors.verticalCenter: parent.verticalCenter
                            visible: budgetField.text.length === 0
                            color: root.mutedTextColor(0.45)
                            font.family: root.uiFont
                            font.pixelSize: 12
                            elide: Text.ElideRight
                            text: i18n("0–1,000,000")
                        }

                        TextInput {
                            id: budgetField
                            anchors.left: dollarSign.right
                            anchors.leftMargin: 3
                            anchors.right: parent.right
                            anchors.rightMargin: 9
                            anchors.top: parent.top
                            anchors.bottom: parent.bottom
                            verticalAlignment: TextInput.AlignVCenter
                            activeFocusOnTab: true
                            color: root.primaryTextColor()
                            font.family: root.uiFont
                            font.pixelSize: 12
                            selectByMouse: true
                            clip: true
                            inputMethodHints: Qt.ImhFormattedNumbersOnly
                            Accessible.role: Accessible.EditableText
                            Accessible.name: i18n("Custom monthly budget")
                            Accessible.description: i18n("Enter a monthly budget in US dollars between 0 and 1,000,000")

                            function commit() {
                                const loc = Qt.locale();
                                const v = UIHelpers.parseLocaleAmount(budgetField.text, loc.decimalPoint, loc.groupSeparator);
                                if (isNaN(v) || v < 0 || v > 1000000) {
                                    settingsPopout.budgetError = i18n("Enter a number between 0 and 1,000,000");
                                    return;
                                }
                                settingsPopout.budgetError = "";
                                settingsPopout.budgetEditing = false;
                                root.configChangeRequested({ "monthlyBudget": v });
                                if (settingsPopout.visible)
                                    customChipMouse.forceActiveFocus(Qt.OtherFocusReason);
                            }

                            onTextEdited: settingsPopout.budgetError = ""
                            onAccepted: budgetField.commit()
                            Keys.onEscapePressed: (event) => {
                                settingsPopout.cancelBudgetEdit();
                                event.accepted = true;
                            }
                        }
                    }

                    Rectangle {
                        id: budgetApplyButton

                        Layout.preferredWidth: 30
                        Layout.preferredHeight: 30
                        radius: 7
                        color: budgetApplyMouse.containsMouse ? root.accentTintColor(0.45) : root.accentTintColor(0.32)
                        border.width: 1
                        border.color: root.accentTintColor(0.5)

                        Text {
                            anchors.centerIn: parent
                            color: root.primaryTextColor()
                            font.family: root.uiFont
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                            text: "✓"
                        }

                        ActivateArea {
                            id: budgetApplyMouse
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: budgetField.commit()
                            Accessible.role: Accessible.Button
                            Accessible.name: i18n("Apply custom monthly budget")
                            Accessible.description: i18n("Save the entered monthly budget")
                        }
                    }

                    Rectangle {
                        id: budgetCancelButton

                        Layout.preferredWidth: 30
                        Layout.preferredHeight: 30
                        radius: 7
                        color: budgetCancelMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.06)
                        border.width: 1
                        border.color: Qt.rgba(1, 1, 1, 0.1)

                        Text {
                            anchors.centerIn: parent
                            color: budgetCancelMouse.containsMouse ? root.primaryTextColor() : root.mutedTextColor(0.78)
                            font.family: root.uiFont
                            font.pixelSize: 16
                            text: "×"
                        }

                        ActivateArea {
                            id: budgetCancelMouse
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: settingsPopout.cancelBudgetEdit()
                            Accessible.role: Accessible.Button
                            Accessible.name: i18n("Cancel custom monthly budget")
                            Accessible.description: i18n("Discard changes and keep the current monthly budget")
                        }
                    }
                }

                Text {
                    id: budgetErrorText
                    visible: settingsPopout.budgetEditing && settingsPopout.budgetError.length > 0
                    Layout.fillWidth: true
                    color: "#ff665d"
                    font.family: root.uiFont
                    font.pixelSize: 10
                    wrapMode: Text.WordWrap
                    textFormat: Text.PlainText
                    text: settingsPopout.budgetError
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.topMargin: 2
                Layout.preferredHeight: 1
                color: root.separatorColor(0.12)
            }

            // --- Claude Code sign-in fallback (off by default) -------------------
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: 24
                spacing: 10

                Text {
                    Layout.fillWidth: true
                    color: root.primaryTextColor(0.92)
                    elide: Text.ElideRight
                    font.family: root.uiFont
                    font.pixelSize: 13
                    text: i18n("Claude Code sign-in fallback")
                }

                Rectangle {
                    id: signInToggle

                    property bool on: root.claudeSignInFallbackValue()

                    Layout.preferredWidth: 40
                    Layout.preferredHeight: 22
                    radius: 11
                    color: signInToggle.on ? root.accentTintColor(0.55) : Qt.rgba(1, 1, 1, 0.12)

                    Behavior on color {
                        ColorAnimation { duration: 140 }
                    }

                    Rectangle {
                        width: 18
                        height: 18
                        radius: 9
                        y: 2
                        x: signInToggle.on ? parent.width - width - 2 : 2
                        color: "#f5f6f8"

                        Behavior on x {
                            NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                        }
                    }

                    ActivateArea {
                        anchors.fill: parent
                        ringRadius: 11
                        cursorShape: Qt.PointingHandCursor
                        onActivated: root.configChangeRequested({
                            "claudeSignInFallback": !signInToggle.on
                        })
                        Accessible.role: Accessible.CheckBox
                        Accessible.name: i18n("Claude Code sign-in fallback")
                        Accessible.checked: signInToggle.on
                    }
                }
            }

            Text {
                Layout.fillWidth: true
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                wrapMode: Text.WordWrap
                text: i18n("When the browser route has no Claude reading, ask Anthropic's usage endpoint with the access token Claude Code keeps on this computer. Anthropic's terms limit plan sign-in to its own apps, so this is off unless you turn it on.")
            }
        }
        }
    }
}
