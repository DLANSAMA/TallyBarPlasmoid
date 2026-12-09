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

    // Free-entry monthly budget. The presets row stays; a "Custom…" chip reveals a
    // numeric field. budgetIsCustom is true when the saved value isn't one of the presets.
    readonly property var budgetPresets: [0, 50, 100, 250, 500]
    readonly property bool budgetIsCustom: root.monthlyBudgetValue() > 0
                                           && budgetPresets.indexOf(root.monthlyBudgetValue()) < 0
    property bool budgetEditing: false
    // Provider currently selected in the BROWSER PROFILES picker.
    property string profileProvider: "claude"

    function profileOptions() {
        const opts = [{
            "auto": true,
            "browser": "",
            "profile": "",
            "displayName": "",
            "label": i18n("Auto")
        }];
        const stores = root.availableBrowserStores();
        const pin = root.cookieSourceFor(settingsPopout.profileProvider);
        let pinSeen = (pin === "auto");
        for (let i = 0; i < stores.length; ++i) {
            const s = stores[i];
            if (!pinSeen && s.browser === pin.browser && s.profile === pin.profile)
                pinSeen = true;
            opts.push({
                "auto": false,
                "browser": s.browser,
                "profile": s.profile,
                "displayName": s.displayName,
                "label": UIHelpers.formatBrowserChipLabel(s.browser, s.profile, s.displayName)
            });
        }
        if (!pinSeen) {
            opts.push({
                "auto": false,
                "browser": pin.browser,
                "profile": pin.profile,
                "displayName": pin.profile,
                "label": UIHelpers.formatBrowserChipLabel(pin.browser, pin.profile, pin.profile)
            });
        }
        return opts;
    }

    function isProfileOptionSelected(opt) {
        const cur = root.cookieSourceFor(settingsPopout.profileProvider);
        if (opt.auto)
            return cur === "auto";
        return cur !== "auto" && cur.browser === opt.browser && cur.profile === opt.profile;
    }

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
            if (root.cookieSourceProviderKeys.indexOf(root.selectedProvider) >= 0)
                settingsPopout.profileProvider = root.selectedProvider;
            settingsPopout.keyNavigating = false;
            Qt.callLater(settingsPopout.focusFirstControl);
        } else {
            // Hand focus back to the control that opened Settings (the footer button when
            // opened from the keyboard) so the next Tab continues from there.
            const opener = root.settingsOpener;
            root.settingsOpener = null;
            if (opener)
                opener.forceActiveFocus(Qt.OtherFocusReason);
        }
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

            // --- Quota display mode --------------------------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("QUOTA DISPLAY")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: [{
                        "m": "used", "l": i18n("Used")
                    }, {
                        "m": "remaining", "l": i18n("Remaining")
                    }]

                    delegate: Rectangle {
                        required property var modelData

                        property bool sel: root.usageDisplayModeValue() === modelData.m

                        width: (root.settingsWidth - 28 - 6) / 2
                        height: 30
                        radius: 7
                        color: sel ? root.accentTintColor(0.22) : (udMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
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
                            id: udMouse
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            hoverEnabled: true
                            onActivated: root.configChangeRequested({
                                "usageDisplayMode": modelData.m
                            })
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: i18n("Quota display %1", modelData.l)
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

            Text {
                Layout.fillWidth: true
                visible: root.notifyError.length > 0
                color: "#ff665d"
                font.family: root.uiFont
                font.pixelSize: 11
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: root.notifyError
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
                                root.configChangeRequested({ "monthlyBudget": modelData.v });
                            }
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: modelData.v === 0 ? i18n("No monthly budget") : i18n("Monthly budget %1", modelData.l)
                            Accessible.checked: parent.sel
                        }
                    }
                }
            }

            // Custom… chip + inline numeric field. The chip reads selected when a
            // non-preset value is saved (and shows it).
            Row {
                Layout.fillWidth: true
                spacing: 8

                Rectangle {
                    id: customBudgetChip

                    property bool sel: settingsPopout.budgetIsCustom

                    width: 84
                    height: 30
                    radius: 7
                    color: sel ? root.accentTintColor(0.22) : (customChipMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                    border.width: (sel || settingsPopout.budgetEditing) ? 1 : 0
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
                        onActivated: {
                            settingsPopout.budgetEditing = true;
                            budgetField.text = settingsPopout.budgetIsCustom ? String(root.monthlyBudgetValue()) : "";
                            budgetField.forceActiveFocus();
                        }
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Set a custom monthly budget")
                    }
                }

                Rectangle {
                    // The editor: visible while editing or when a custom value is already set.
                    width: root.settingsWidth - 28 - 84 - 8
                    height: 30
                    radius: 7
                    visible: settingsPopout.budgetEditing || settingsPopout.budgetIsCustom
                    color: Qt.rgba(1, 1, 1, 0.06)
                    border.width: budgetField.activeFocus ? 1 : 0
                    border.color: root.accentTintColor(0.4)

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

                    TextInput {
                        id: budgetField
                        anchors.left: dollarSign.right
                        anchors.leftMargin: 3
                        anchors.right: parent.right
                        anchors.rightMargin: 9
                        anchors.verticalCenter: parent.verticalCenter
                        color: root.primaryTextColor()
                        font.family: root.uiFont
                        font.pixelSize: 12
                        selectByMouse: true
                        clip: true
                        inputMethodHints: Qt.ImhFormattedNumbersOnly
                        validator: DoubleValidator { bottom: 0; top: 1000000; decimals: 2; notation: DoubleValidator.StandardNotation }
                        text: settingsPopout.budgetIsCustom ? String(root.monthlyBudgetValue()) : ""

                        function commit() {
                            // Parse with the RUNTIME locale's separators — the same locale the
                            // DoubleValidator accepted the text under.
                            const loc = Qt.locale();
                            const v = UIHelpers.parseLocaleAmount(budgetField.text, loc.decimalPoint, loc.groupSeparator);
                            if (!isNaN(v) && v >= 0 && v <= 1000000)
                                root.configChangeRequested({ "monthlyBudget": v });
                            settingsPopout.budgetEditing = false;
                        }

                        onAccepted: budgetField.commit()
                        onActiveFocusChanged: {
                            if (!activeFocus && settingsPopout.budgetEditing)
                                budgetField.commit();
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

            // --- Browser profiles (per-provider pinning) -------------------------
            Text {
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                font.weight: Font.DemiBold
                text: i18n("BROWSER PROFILES")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: root.cookieSourceProviderKeys

                    delegate: Rectangle {
                        required property string modelData

                        property bool sel: settingsPopout.profileProvider === modelData

                        width: (root.settingsWidth - 28 - 12) / 3
                        height: 28
                        radius: 7
                        color: sel ? root.tabAccentTintColor(modelData, 0.24) : (bpProvMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: sel ? 1 : 0
                        border.color: root.tabAccentTintColor(modelData, 0.45)

                        Text {
                            anchors.centerIn: parent
                            color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: root.providerShortLabel(modelData)
                        }

                        ActivateArea {
                            id: bpProvMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onActivated: settingsPopout.profileProvider = modelData
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: i18n("Browser profile for %1", root.providerShortLabel(modelData))
                            Accessible.checked: parent.sel
                        }
                    }
                }
            }

            Grid {
                Layout.fillWidth: true
                columns: 2
                columnSpacing: 6
                rowSpacing: 6

                Repeater {
                    model: settingsPopout.profileOptions()

                    delegate: Rectangle {
                        required property var modelData

                        property bool sel: settingsPopout.isProfileOptionSelected(modelData)

                        width: (root.settingsWidth - 28 - 6) / 2
                        height: 28
                        radius: 7
                        color: sel ? root.tabAccentTintColor(settingsPopout.profileProvider, 0.24) : (bpChipMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
                        border.width: sel ? 1 : 0
                        border.color: root.tabAccentTintColor(settingsPopout.profileProvider, 0.45)

                        Text {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.leftMargin: 9
                            anchors.rightMargin: 9
                            anchors.verticalCenter: parent.verticalCenter
                            color: parent.sel ? root.primaryTextColor() : root.primaryTextColor(0.7)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: modelData.label
                        }

                        ActivateArea {
                            id: bpChipMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onActivated: root.setCookieSource(
                                settingsPopout.profileProvider,
                                modelData.auto ? "auto" : {
                                    "browser": modelData.browser,
                                    "profile": modelData.profile
                                }
                            )
                            Accessible.role: Accessible.RadioButton
                            Accessible.name: modelData.auto
                                ? i18n("Auto browser profile for %1", root.providerShortLabel(settingsPopout.profileProvider))
                                : i18n("Use %1 for %2", modelData.label, root.providerShortLabel(settingsPopout.profileProvider))
                            Accessible.checked: parent.sel
                        }
                    }
                }
            }

            Text {
                Layout.fillWidth: true
                color: root.mutedTextColor(0.55)
                font.family: root.uiFont
                font.pixelSize: 10
                wrapMode: Text.WordWrap
                text: i18n("Pinned per provider. Never switches silently.")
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
