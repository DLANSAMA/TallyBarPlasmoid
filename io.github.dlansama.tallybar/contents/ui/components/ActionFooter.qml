import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import "../lib/ui_helpers.js" as UIHelpers

ColumnLayout {
    id: actionFooter

    property var root

    Layout.fillWidth: true
    Layout.preferredHeight: root.actionFooterHeight()
    spacing: 0

    // Cross-provider "All AI" spend — in-scope providers' cost totals summed (hidden and
    // muted providers excluded, as the budget alert does). Shows the 30-day total (so it
    // adds up to each tab's "Last 30 days"), or month-to-date vs budget with a progress
    // track when a monthly budget is set. Hover shows a per-provider tooltip; click toggles
    // the inline breakdown. Heights are single-sourced in root.allAiSectionHeight().
    Item {
        id: allAiRow

        property var totals: root.allAiTotals()
        property real budget: root.monthlyBudgetValue()
        property bool hasBudget: allAiRow.budget > 0
        property real budgetPercent: allAiRow.hasBudget ? (allAiRow.totals.mtd / allAiRow.budget * 100) : 0
        property bool isOverrun: UIHelpers.budgetOverrun(allAiRow.totals.mtd, allAiRow.budget)
        property bool isWarning: allAiRow.hasBudget && !allAiRow.isOverrun && allAiRow.budgetPercent >= 80
        property string spendText: {
            const t = allAiRow.totals;
            // Default: the 30-day total (sums each provider's "Last 30 days", so
            // it adds up to the tabs). With a monthly budget set, switch to
            // month-to-date vs that budget — the window the budget alert tracks.
            if (allAiRow.hasBudget) {
                const pct = UIHelpers.displayPercent(t.mtd / allAiRow.budget * 100);
                const base = i18n("%1 of %2 this month · %3%", root.compactUsd(t.mtd), root.compactUsd(allAiRow.budget), pct);
                if (allAiRow.isOverrun)
                    return i18n("%1 · Over budget", base);
                if (allAiRow.isWarning)
                    return i18n("%1 · Near budget", base);
                return base;
            }
            return i18n("%1 · last 30 days", root.compactUsd(t.m30));
        }
        property string tooltipText: {
            const entries = allAiRow.totals.entries || [];
            const lines = [];
            for (let i = 0; i < entries.length; ++i) {
                const e = entries[i];
                const spend = allAiRow.hasBudget ? e.mtd : e.m30;
                lines.push(i18n("%1: %2 · %3%", e.label, root.compactUsd(spend), e.sharePct));
            }
            return lines.join("\n");
        }

        Layout.fillWidth: true
        Layout.preferredHeight: root.allAiSectionHeight()
        visible: allAiRow.totals.has

        Item {
            id: allAiHeader

            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: root.allAiHeaderHeight()

            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                height: 1
                color: root.separatorColor(0.14)
            }

            Rectangle {
                anchors.fill: parent
                anchors.topMargin: 2
                anchors.leftMargin: -4
                anchors.rightMargin: -4
                radius: 5
                color: allAiMouse.containsMouse ? root.overlayColor(0.08) : "transparent"

                Behavior on color {
                    ColorAnimation {
                        duration: 120
                        easing.type: Easing.OutCubic
                    }
                }
            }

            RowLayout {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.topMargin: 1
                height: allAiRow.hasBudget ? root.scaledPx(22) : root.allAiRowBaseHeight - 1
                spacing: 6

                Text {
                    Layout.alignment: Qt.AlignVCenter
                    color: root.mutedTextColor(0.72)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(11)
                    font.weight: Font.DemiBold
                    text: i18n("All AI")
                }

                Text {
                    Layout.alignment: Qt.AlignVCenter
                    color: allAiMouse.containsMouse ? root.primaryTextColor(0.9) : root.mutedTextColor(0.6)
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(10)
                    textFormat: Text.PlainText
                    text: root.allAiExpanded ? "▾" : "▸"
                }

                Text {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.alignment: Qt.AlignVCenter
                    color: allAiRow.isOverrun ? root.dangerColor() : (allAiRow.isWarning ? root.warningColor() : root.primaryTextColor(0.9))
                    elide: Text.ElideRight
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(11)
                    horizontalAlignment: Text.AlignRight
                    textFormat: Text.PlainText
                    text: allAiRow.spendText
                }
            }

            UsageProgressBar {
                id: budgetTrack

                visible: allAiRow.hasBudget
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 6
                barHeight: 4
                root: actionFooter.root
                pct: Math.max(0, Math.min(100, allAiRow.budgetPercent))
                barPct: Math.max(0, Math.min(100, allAiRow.budgetPercent))
                pulseEnabled: false
                fillColor: allAiRow.isOverrun ? root.dangerColor() : (allAiRow.isWarning ? root.warningColor() : root.accentColor())
                fillOpacity: 1.0
                accessibleName: i18n("Monthly AI budget")
                accessibleDescription: allAiRow.spendText
            }

            PlainToolTip {
                id: allAiTip
                parent: allAiHeader
                delay: 350
                text: allAiRow.tooltipText
                coordinator: root.tooltipCoordinator
                triggerHovered: allAiMouse.containsMouse
                triggerFocused: allAiMouse.keyboardFocused
            }

            ActivateArea {
                id: allAiMouse
                keyNavHost: root
                stepWithArrows: false
                ringRadius: 5
                ringColor: root.accentColor()
                Accessible.role: Accessible.Button
                Accessible.name: i18n("All AI spend breakdown")
                Accessible.description: {
                    const action = root.allAiExpanded
                        ? i18n("Collapse per-provider spend breakdown")
                        : i18n("Expand per-provider spend breakdown");
                    return i18n("%1. %2", allAiRow.spendText, action);
                }
                Accessible.checkable: true
                Accessible.checked: root.allAiExpanded

                anchors.fill: parent
                anchors.topMargin: 2
                anchors.leftMargin: -4
                anchors.rightMargin: -4
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                focusOnPress: false
                keyboardOnlyRing: true
                onActivated: root.allAiExpanded = !root.allAiExpanded
            }
        }

        // Inline per-provider breakdown, directly above the quick-action strip.
        Column {
            id: allAiBreakdown

            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: allAiHeader.bottom
            anchors.topMargin: 2
            height: root.allAiBreakdownHeight()
            spacing: 0
            visible: root.allAiExpanded && (allAiRow.totals.entries || []).length > 0
            readonly property var entries: allAiBreakdown.visible ? (allAiRow.totals.entries || []) : []

            Repeater {
                model: allAiBreakdown.entries.length

                delegate: Item {
                    id: entryRow

                    required property int index
                    readonly property var entry: allAiBreakdown.entries[index] || ({})

                    width: allAiBreakdown.width
                    height: actionFooter.root.allAiBreakdownRowHeight

                    Rectangle {
                        anchors.fill: parent
                        anchors.leftMargin: -4
                        anchors.rightMargin: -4
                        radius: 5
                        color: entryMouse.containsMouse ? root.overlayColor(0.08) : "transparent"
                    }

                    RowLayout {
                        anchors.fill: parent
                        spacing: 8

                        Rectangle {
                            Layout.preferredWidth: 7
                            Layout.preferredHeight: 7
                            Layout.alignment: Qt.AlignVCenter
                            radius: 3.5
                            color: entryRow.entry.accentColor || actionFooter.root.primaryTextColor(0.72)
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignVCenter
                            color: actionFooter.root.primaryTextColor(0.9)
                            elide: Text.ElideRight
                            font.family: actionFooter.root.uiFont
                            font.pixelSize: actionFooter.root.scaledPx(11)
                            textFormat: Text.PlainText
                            text: entryRow.entry.label || ""
                        }

                        Text {
                            Layout.alignment: Qt.AlignVCenter
                            color: actionFooter.root.mutedTextColor(0.72)
                            font.family: actionFooter.root.uiFont
                            font.pixelSize: actionFooter.root.scaledPx(11)
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: i18n("%1 · %2%",
                                actionFooter.root.compactUsd(allAiRow.hasBudget ? entryRow.entry.mtd : entryRow.entry.m30),
                                entryRow.entry.sharePct || 0)
                        }
                    }

                    ActivateArea {
                        id: entryMouse
                        keyNavHost: actionFooter.root
                        stepWithArrows: false
                        ringRadius: 5
                        ringColor: actionFooter.root.accentColor()
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Switch to %1", entryRow.entry.label || "")
                        Accessible.description: i18n("Switch to the %1 provider tab", entryRow.entry.label || "")

                        anchors.fill: parent
                        anchors.leftMargin: -4
                        anchors.rightMargin: -4
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        focusOnPress: false
                        keyboardOnlyRing: true
                        onActivated: {
                            actionFooter.root.costDrawerOpen = false;
                            actionFooter.root.providerRequested(entryRow.entry.key);
                            if (actionFooter.root.focusAfterProviderSwitch)
                                Qt.callLater(actionFooter.root.focusAfterProviderSwitch);
                        }
                    }
                }
            }
        }
    }

    Rectangle {
        Layout.fillWidth: true
        Layout.preferredHeight: 1
        color: root.separatorColor(0.14)
    }

    Item {
        id: quickActionStrip

        readonly property var actionRows: root.quickActionRows()

        Layout.fillWidth: true
        Layout.preferredHeight: root.quickActionStripHeight

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.verticalCenter: parent.verticalCenter
            height: root.scaledPx(34)
            spacing: root.scaledPx(16)

            Repeater {
                model: quickActionStrip.actionRows.length

                delegate: Item {
                    id: quickAction

                    required property int index
                    readonly property var action: quickActionStrip.actionRows[index] || ({})
                    readonly property bool isBusy: root.loading && String(quickAction.action.command || "") === "refresh"
                    readonly property string shortcutText: String(quickAction.action.shortcut || "")
                    readonly property string tooltipText: quickAction.isBusy
                        ? i18n("Refreshing…")
                        : (quickAction.shortcutText.length > 0
                            ? i18n("%1 (%2)", quickAction.action.label || "", quickAction.shortcutText)
                            : (quickAction.action.label || ""))

                    width: root.scaledPx(38)
                    height: parent.height

                    PlainToolTip {
                        id: quickActionTip
                        parent: quickAction
                        delay: 450
                        text: quickAction.tooltipText
                        coordinator: root.tooltipCoordinator
                        triggerHovered: quickActionMouse.containsMouse
                        triggerFocused: quickActionMouse.keyboardFocused
                    }

                    Rectangle {
                        anchors.fill: parent
                        radius: 8
                        color: (!quickAction.isBusy && quickActionMouse.containsMouse) ? root.overlayColor(0.12) : "transparent"
                        border.width: 0

                        Behavior on color {
                            ColorAnimation {
                                duration: 120
                                easing.type: Easing.OutCubic
                            }
                        }
                    }

                    Kirigami.Icon {
                        anchors.centerIn: parent
                        width: root.scaledPx(16)
                        height: root.scaledPx(16)
                        opacity: quickAction.isBusy ? 0.4 : 1.0
                        source: quickAction.action.icon || ""
                        color: (!quickAction.isBusy && quickActionMouse.containsMouse) ? root.accentColor() : root.primaryTextColor(0.78)
                    }

                    ActivateArea {
                        id: quickActionMouse
                        keyNavHost: root
                        ringRadius: 8
                        ringColor: root.accentColor()
                        Accessible.role: Accessible.Button
                        Accessible.name: quickAction.isBusy ? i18n("Refreshing…") : (quickAction.action.label || "")
                        Accessible.description: quickAction.isBusy
                            ? i18n("A refresh is already in progress")
                            : (quickAction.shortcutText.length > 0
                                ? i18n("Execute quick action: %1. Shortcut: %2", quickAction.action.label || "", quickAction.shortcutText)
                                : i18n("Execute quick action: %1", quickAction.action.label || ""))
                        Accessible.checkable: quickAction.action.command === "settings"
                        Accessible.checked: quickAction.action.command === "settings" && root.settingsDrawerOpen

                        anchors.fill: parent
                        busy: quickAction.isBusy
                        hoverEnabled: true
                        focusOnPress: false
                        keyboardOnlyRing: true
                        onActivated: root.triggerAction(quickAction.action, quickActionMouse.lastActivatedByKeyboard)
                    }
                }
            }
        }
    }

    Rectangle {
        Layout.fillWidth: true
        Layout.preferredHeight: 1
        color: root.separatorColor(0.12)
    }

    Repeater {
        model: root.systemActionRows()

        delegate: Item {
            id: actionRow

            required property int index
            required property var modelData

            Layout.fillWidth: true
            Layout.preferredHeight: root.actionRowHeight(actionRow.modelData, actionRow.index)

            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                height: 1
                visible: Boolean(actionRow.modelData.separator)
                color: root.separatorColor(0.14)
            }

            Rectangle {
                anchors.fill: parent
                anchors.leftMargin: -2
                anchors.rightMargin: -2
                radius: 5
                color: actionMouse.containsMouse ? root.overlayColor(0.12) : root.overlayColor(0)
            }

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 0
                anchors.rightMargin: 4
                spacing: 10

                Kirigami.Icon {
                    visible: String(actionRow.modelData.icon || "").length > 0
                    Layout.preferredWidth: visible ? root.scaledPx(18) : 0
                    Layout.preferredHeight: root.scaledPx(18)
                    Layout.alignment: Qt.AlignVCenter
                    source: actionRow.modelData.icon
                    color: actionMouse.containsMouse ? root.accentColor() : root.primaryTextColor(0.84)
                }

                Text {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    color: root.primaryTextColor()
                    elide: Text.ElideRight
                    font.family: root.uiFont
                    font.pixelSize: root.scaledPx(13)
                    textFormat: Text.PlainText
                    text: actionRow.modelData.label
                }
            }

            ActivateArea {
                id: actionMouse
                keyNavHost: root
                stepRow: false
                ringRadius: 5
                ringColor: root.accentColor()
                Accessible.role: Accessible.Button
                Accessible.name: actionRow.modelData.label
                Accessible.description: i18n("Activate %1", actionRow.modelData.label)

                anchors.fill: parent
                anchors.leftMargin: -2
                anchors.rightMargin: -2
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                stepWithArrows: false
                focusOnPress: false
                keyboardOnlyRing: true
                onActivated: root.triggerAction(actionRow.modelData)
            }
        }
    }
}
