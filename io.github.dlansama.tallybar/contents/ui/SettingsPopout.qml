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

    component SectionHeader: Text {
        color: settingsPopout.root.mutedTextColor(0.55)
        font.family: settingsPopout.root.uiFont
        font.pixelSize: 10
        font.weight: Font.DemiBold
        textFormat: Text.PlainText
    }

    component OptionChip: Rectangle {
        id: chip

        property string label: ""
        property bool selected: false
        property bool highlightedBorder: chip.selected
        property int chipHeight: 30
        property color activeColor: settingsPopout.root.accentTintColor(0.22)
        property color activeBorderColor: settingsPopout.root.accentTintColor(0.4)
        property real inactiveTextAlpha: 0.7
        property bool controlEnabled: true
        property int controlCursorShape: Qt.PointingHandCursor
        property int accessibleRole: Accessible.RadioButton
        property string accessibleName: ""
        property bool accessibleChecked: chip.selected

        signal activated()

        height: chip.chipHeight
        radius: 7
        color: chip.selected
               ? chip.activeColor
               : (chipArea.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.04))
        border.width: chip.highlightedBorder ? 1 : 0
        border.color: chip.activeBorderColor

        Text {
            anchors.centerIn: parent
            color: chip.selected
                   ? settingsPopout.root.primaryTextColor()
                   : settingsPopout.root.primaryTextColor(chip.inactiveTextAlpha)
            font.family: settingsPopout.root.uiFont
            font.pixelSize: 11
            textFormat: Text.PlainText
            text: chip.label
        }

        ActivateArea {
            id: chipArea
            anchors.fill: parent
            enabled: chip.controlEnabled
            cursorShape: chip.controlCursorShape
            hoverEnabled: true
            onActivated: chip.activated()
            Accessible.role: chip.accessibleRole
            Accessible.name: chip.accessibleName
            Accessible.checked: chip.accessibleChecked
        }
    }

    component ToggleSwitch: Rectangle {
        id: toggle

        property bool checked: false
        property string accessibleName: ""

        signal activated()

        radius: 11
        color: toggle.checked ? settingsPopout.root.accentTintColor(0.55) : Qt.rgba(1, 1, 1, 0.12)

        Behavior on color {
            ColorAnimation { duration: 140 }
        }

        Rectangle {
            width: 18
            height: 18
            radius: 9
            y: 2
            x: toggle.checked ? parent.width - width - 2 : 2
            color: "#f5f6f8"

            Behavior on x {
                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
            }
        }

        ActivateArea {
            anchors.fill: parent
            ringRadius: 11
            cursorShape: Qt.PointingHandCursor
            onActivated: toggle.activated()
            Accessible.role: Accessible.CheckBox
            Accessible.name: toggle.accessibleName
            Accessible.checked: toggle.checked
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
            SectionHeader {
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

                    delegate: OptionChip {
                        required property var modelData

                        width: (root.settingsWidth - 28 - 18) / 4
                        label: modelData.l
                        selected: root.panelModeValue() === modelData.m
                        accessibleRole: Accessible.RadioButton
                        accessibleName: i18n("Panel icon shows %1", modelData.l)
                        onActivated: root.configChangeRequested({
                            "panelDisplayMode": modelData.m
                        })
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
            SectionHeader {
                text: i18n("REFRESH EVERY")
            }

            Row {
                Layout.fillWidth: true
                spacing: 5

                Repeater {
                    model: root.refreshIntervalOptions

                    delegate: OptionChip {
                        required property var modelData

                        width: (root.settingsWidth - 28 - 20) / 5
                        label: modelData + "m"
                        selected: Number(modelData) === root.effectiveRefreshInterval()
                        accessibleRole: Accessible.RadioButton
                        accessibleName: i18n("Refresh every %1 minutes", modelData)
                        onActivated: root.selectRefreshInterval(Number(modelData))
                    }
                }
            }

            // --- Provider visibility -------------------------------------------
            SectionHeader {
                text: i18n("SHOW PROVIDERS")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: root.allProviderKeys

                    delegate: OptionChip {
                        id: provChip
                        required property var modelData

                        // Share the row with the Row's real gaps (spacing 6 × n-1), so an
                        // added provider doesn't push the last chip past the card edge.
                        width: (root.settingsWidth - 28 - 6 * (root.allProviderKeys.length - 1)) / root.allProviderKeys.length
                        chipHeight: 28
                        label: root.providerShortLabel(modelData)
                        selected: root.providerEnabled(modelData)
                        activeColor: root.tabAccentTintColor(modelData, 0.24)
                        activeBorderColor: root.tabAccentTintColor(modelData, 0.45)
                        inactiveTextAlpha: 0.55
                        // The protected last-on provider reads as non-deselectable.
                        controlCursorShape: (provChip.selected && root.providersValue().length <= 1) ? Qt.ArrowCursor : Qt.PointingHandCursor
                        accessibleRole: Accessible.CheckBox
                        accessibleName: i18n("Show %1", root.providerShortLabel(modelData))
                        onActivated: root.toggleProvider(modelData)
                    }
                }
            }

            // --- Tab the widget opens on ---------------------------------------
            SectionHeader {
                text: i18n("OPENS ON")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: root.allProviderKeys

                    delegate: OptionChip {
                        id: openChip
                        required property var modelData

                        width: (root.settingsWidth - 28 - 6 * (root.allProviderKeys.length - 1)) / root.allProviderKeys.length
                        chipHeight: 28
                        label: root.providerShortLabel(modelData)
                        selected: root.defaultProviderValue() === modelData
                        accessibleRole: Accessible.RadioButton
                        accessibleName: i18n("Open on %1", root.providerShortLabel(modelData))
                        // Clicking the chosen one again clears it.
                        onActivated: root.configChangeRequested({
                            "defaultProvider": openChip.selected ? "" : modelData
                        })
                    }
                }
            }

            // --- Mute alerts per provider --------------------------
            SectionHeader {
                text: i18n("MUTE ALERTS")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6

                Repeater {
                    model: root.allProviderKeys

                    delegate: OptionChip {
                        required property var modelData

                        // Share the row with the Row's real gaps (spacing 6 × n-1), so an
                        // added provider doesn't push the last chip past the card edge.
                        width: (root.settingsWidth - 28 - 6 * (root.allProviderKeys.length - 1)) / root.allProviderKeys.length
                        chipHeight: 28
                        label: root.providerShortLabel(modelData)
                        // Muted reads as the "active" (highlighted) chip here.
                        selected: root.providerMuted(modelData)
                        activeColor: root.accentTintColor(0.24)
                        activeBorderColor: root.accentTintColor(0.45)
                        inactiveTextAlpha: 0.55
                        accessibleRole: Accessible.CheckBox
                        accessibleName: i18n("Mute %1 alerts", root.providerShortLabel(modelData))
                        onActivated: root.toggleMuted(modelData)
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

                ToggleSwitch {
                    id: notifToggle

                    // Layout.preferred*, not width/height: this ToggleSwitch is a direct child of
                    // the RowLayout above, which owns its geometry — setting width/height on a
                    // layout-managed item is undefined behaviour (Quick.layout-positioning).
                    // Matches the sibling toggle at the "50 x 24" pill above. The knob inside
                    // reads parent.width, which the layout still resolves to 40 at runtime.
                    Layout.preferredWidth: 40
                    Layout.preferredHeight: 22
                    checked: root.notificationsEnabledValue()
                    accessibleName: i18n("Usage notifications")
                    onActivated: root.configChangeRequested({
                        "notificationsEnabled": !notifToggle.checked
                    })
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
            SectionHeader {
                opacity: root.notificationsEnabledValue() ? 1.0 : 0.4
                text: i18n("ALERT WHEN USAGE PASSES")
            }

            Row {
                Layout.fillWidth: true
                spacing: 6
                opacity: root.notificationsEnabledValue() ? 1.0 : 0.4

                Repeater {
                    model: [80, 90, 95, 100]

                    delegate: OptionChip {
                        id: thChip
                        required property int modelData

                        width: (root.settingsWidth - 28 - 18) / 4  // fill the row like the segmented controls above
                        chipHeight: 28
                        label: modelData + "%"
                        selected: root.thresholdActive(modelData)
                        inactiveTextAlpha: 0.6
                        controlEnabled: root.notificationsEnabledValue()
                        // The protected last-on threshold reads as non-deselectable.
                        controlCursorShape: (thChip.selected && root.thresholdsValue().length <= 1) ? Qt.ArrowCursor : Qt.PointingHandCursor
                        accessibleRole: Accessible.CheckBox
                        accessibleName: i18n("Alert at %1 percent usage", modelData)
                        onActivated: root.toggleThreshold(modelData)
                    }
                }
            }

            // --- Monthly cost budget -------------------------------------------
            SectionHeader {
                text: i18n("MONTHLY BUDGET")
            }

            Row {
                Layout.fillWidth: true
                spacing: 5

                Repeater {
                    model: [{ "v": 0, "l": i18n("Off") }, { "v": 50, "l": "$50" },
                            { "v": 100, "l": "$100" }, { "v": 250, "l": "$250" },
                            { "v": 500, "l": "$500" }]

                    delegate: OptionChip {
                        required property var modelData

                        width: (root.settingsWidth - 28 - 20) / 5
                        label: modelData.l
                        selected: root.monthlyBudgetValue() === modelData.v
                        accessibleRole: Accessible.RadioButton
                        accessibleName: modelData.v === 0 ? i18n("No monthly budget") : i18n("Monthly budget %1", modelData.l)
                        onActivated: {
                            settingsPopout.budgetEditing = false;
                            root.configChangeRequested({ "monthlyBudget": modelData.v });
                        }
                    }
                }
            }

            // Custom… chip + inline numeric field. The chip reads selected when a
            // non-preset value is saved (and shows it).
            Row {
                Layout.fillWidth: true
                spacing: 8

                OptionChip {
                    id: customBudgetChip

                    width: 84
                    label: settingsPopout.budgetIsCustom ? ("$" + root.monthlyBudgetValue()) : i18n("Custom…")
                    selected: settingsPopout.budgetIsCustom
                    highlightedBorder: customBudgetChip.selected || settingsPopout.budgetEditing
                    accessibleRole: Accessible.Button
                    accessibleName: i18n("Set a custom monthly budget")
                    accessibleChecked: false
                    onActivated: {
                        settingsPopout.budgetEditing = true;
                        budgetField.text = settingsPopout.budgetIsCustom ? String(root.monthlyBudgetValue()) : "";
                        budgetField.forceActiveFocus();
                    }
                }

                AccessibleTextField {
                    id: budgetField
                    // The editor: visible while editing or when a custom value is already set.
                    width: root.settingsWidth - 28 - 84 - 8
                    height: 30
                    visible: settingsPopout.budgetEditing || settingsPopout.budgetIsCustom
                    prefixText: "$"
                    prefixColor: root.primaryTextColor(0.6)
                    textColor: root.primaryTextColor()
                    fontFamily: root.uiFont
                    fontPixelSize: 12
                    accessibleName: i18n("Custom monthly budget")
                    accessibleDescription: i18n("Enter a custom monthly budget amount in dollars")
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

                ToggleSwitch {
                    id: signInToggle

                    Layout.preferredWidth: 40
                    Layout.preferredHeight: 22
                    checked: root.claudeSignInFallbackValue()
                    accessibleName: i18n("Claude Code sign-in fallback")
                    onActivated: root.configChangeRequested({
                        "claudeSignInFallback": !signInToggle.checked
                    })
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
