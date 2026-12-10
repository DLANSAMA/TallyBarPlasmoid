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
                color: allAiMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : "transparent"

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
                height: allAiRow.hasBudget ? 22 : root.allAiRowBaseHeight - 1
                spacing: 6

                Text {
                    Layout.alignment: Qt.AlignVCenter
                    color: root.mutedTextColor(0.72)
                    font.family: root.uiFont
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                    text: i18n("All AI")
                }

                Text {
                    Layout.alignment: Qt.AlignVCenter
                    color: allAiMouse.containsMouse ? root.primaryTextColor(0.9) : root.mutedTextColor(0.6)
                    font.family: root.uiFont
                    font.pixelSize: 10
                    textFormat: Text.PlainText
                    text: root.allAiExpanded ? "▾" : "▸"
                }

                Item { Layout.fillWidth: true }

                Text {
                    Layout.alignment: Qt.AlignVCenter
                    color: allAiRow.isOverrun ? "#ff665d" : (allAiRow.isWarning ? "#e0a23c" : root.primaryTextColor(0.9))
                    elide: Text.ElideRight
                    font.family: root.uiFont
                    font.pixelSize: 11
                    horizontalAlignment: Text.AlignRight
                    textFormat: Text.PlainText
                    text: {
                        const t = allAiRow.totals;
                        // Default: the 30-day total (sums each provider's "Last 30 days", so
                        // it adds up to the tabs). With a monthly budget set, switch to
                        // month-to-date vs that budget — the window the budget alert tracks.
                        if (allAiRow.hasBudget) {
                            const pct = UIHelpers.displayPercent(t.mtd / allAiRow.budget * 100);
                            return i18n("%1 of %2 this month · %3%", root.compactUsd(t.mtd), root.compactUsd(allAiRow.budget), pct);
                        }
                        return i18n("%1 · last 30 days", root.compactUsd(t.m30));
                    }
                }
            }

            Rectangle {
                id: budgetTrack

                visible: allAiRow.hasBudget
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 6
                height: 4
                radius: 2
                color: root.neutralUsageColor(0.2)

                Rectangle {
                    property real fillRatio: allAiRow.hasBudget ? Math.max(0, Math.min(1, allAiRow.totals.mtd / allAiRow.budget)) : 0

                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    height: parent.height
                    width: fillRatio > 0 ? Math.max(parent.height, parent.width * fillRatio) : 0
                    radius: parent.radius
                    color: allAiRow.isOverrun ? "#ff665d" : (allAiRow.isWarning ? "#e0a23c" : root.accentColor())
                }
            }

            PlainToolTip {
                id: allAiTip
                parent: allAiHeader
                delay: 350
                text: allAiRow.tooltipText
                triggerHovered: allAiMouse.containsMouse
                triggerFocused: allAiMouse.activeFocus
            }

            MouseArea {
                id: allAiMouse
                Accessible.role: Accessible.Button
                Accessible.name: i18n("All AI spend breakdown")
                Accessible.description: root.allAiExpanded
                    ? i18n("Collapse per-provider spend breakdown")
                    : i18n("Expand per-provider spend breakdown")
                Accessible.checkable: true
                Accessible.checked: root.allAiExpanded

                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                activeFocusOnTab: true
                onClicked: root.allAiExpanded = !root.allAiExpanded
                Keys.onPressed: (event) => {
                    if (event.key === Qt.Key_Escape && (allAiTip.visible || allAiTip.shouldShow)) {
                        event.accepted = true;
                        allAiTip.dismiss();
                    } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                        event.accepted = true;
                        root.allAiExpanded = !root.allAiExpanded;
                    }
                }
            }

            Rectangle {
                anchors.fill: parent
                anchors.topMargin: 2
                anchors.leftMargin: -4
                anchors.rightMargin: -4
                radius: 5
                color: "transparent"
                border.width: 2
                border.color: root.accentColor()
                visible: allAiMouse.activeFocus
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

            Repeater {
                model: allAiRow.totals.entries || []

                delegate: Item {
                    id: entryRow

                    required property var modelData

                    width: allAiBreakdown.width
                    height: actionFooter.root.allAiBreakdownRowHeight

                    Rectangle {
                        anchors.fill: parent
                        anchors.leftMargin: -4
                        anchors.rightMargin: -4
                        radius: 5
                        color: entryMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : "transparent"
                    }

                    RowLayout {
                        anchors.fill: parent
                        spacing: 8

                        Rectangle {
                            Layout.preferredWidth: 7
                            Layout.preferredHeight: 7
                            Layout.alignment: Qt.AlignVCenter
                            radius: 3.5
                            color: entryRow.modelData.accentColor || actionFooter.root.primaryTextColor(0.72)
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignVCenter
                            color: actionFooter.root.primaryTextColor(0.9)
                            elide: Text.ElideRight
                            font.family: actionFooter.root.uiFont
                            font.pixelSize: 11
                            textFormat: Text.PlainText
                            text: entryRow.modelData.label
                        }

                        Text {
                            Layout.alignment: Qt.AlignVCenter
                            color: actionFooter.root.mutedTextColor(0.72)
                            font.family: actionFooter.root.uiFont
                            font.pixelSize: 11
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: i18n("%1 · %2%",
                                actionFooter.root.compactUsd(allAiRow.hasBudget ? entryRow.modelData.mtd : entryRow.modelData.m30),
                                entryRow.modelData.sharePct)
                        }
                    }

                    MouseArea {
                        id: entryMouse
                        Accessible.role: Accessible.Button
                        Accessible.name: i18n("Switch to %1", entryRow.modelData.label)
                        Accessible.description: i18n("Switch to the %1 provider tab", entryRow.modelData.label)

                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        activeFocusOnTab: true
                        onClicked: {
                            actionFooter.root.costDrawerOpen = false;
                            actionFooter.root.providerRequested(entryRow.modelData.key);
                        }
                        Keys.onPressed: (event) => {
                            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                                event.accepted = true;
                                actionFooter.root.costDrawerOpen = false;
                                actionFooter.root.providerRequested(entryRow.modelData.key);
                            }
                        }
                    }

                    Rectangle {
                        anchors.fill: parent
                        anchors.leftMargin: -4
                        anchors.rightMargin: -4
                        radius: 5
                        color: "transparent"
                        border.width: 2
                        border.color: actionFooter.root.accentColor()
                        visible: entryMouse.activeFocus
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

        Layout.fillWidth: true
        Layout.preferredHeight: 44

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.verticalCenter: parent.verticalCenter
            height: 34
            spacing: 16

            Repeater {
                model: root.quickActionRows()

                delegate: Item {
                    id: quickAction

                    required property int index
                    required property var modelData
                    readonly property bool isBusy: root.loading && String(quickAction.modelData.command || "") === "refresh"

                    width: 38
                    height: parent.height

                    HoverHandler {
                        id: quickActionHover
                        cursorShape: quickAction.isBusy ? Qt.ArrowCursor : Qt.PointingHandCursor
                    }

                    PlainToolTip {
                        id: quickActionTip
                        parent: quickAction
                        delay: 450
                        text: quickAction.isBusy ? i18n("Refreshing…") : quickAction.modelData.label
                        triggerHovered: quickActionMouse.containsMouse || quickActionHover.hovered
                        triggerFocused: quickActionMouse.activeFocus
                    }

                    Rectangle {
                        anchors.fill: parent
                        radius: 8
                        color: (!quickAction.isBusy && quickActionMouse.containsMouse) ? Qt.rgba(1, 1, 1, 0.12) : "transparent"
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
                        width: 16
                        height: 16
                        opacity: quickAction.isBusy ? 0.4 : 1.0
                        source: quickAction.modelData.icon
                        color: (!quickAction.isBusy && quickActionMouse.containsMouse) ? root.accentColor() : root.primaryTextColor(0.78)
                    }

                    MouseArea {
                        id: quickActionMouse
                        Accessible.role: Accessible.Button
                        Accessible.name: quickAction.isBusy ? i18n("Refreshing…") : quickAction.modelData.label
                        Accessible.description: quickAction.isBusy
                            ? i18n("A refresh is already in progress")
                            : i18n("Execute quick action: %1", quickAction.modelData.label)
                        Accessible.checkable: quickAction.modelData.command === "settings"
                        Accessible.checked: quickAction.modelData.command === "settings" && root.settingsDrawerOpen

                        anchors.fill: parent
                        enabled: !quickAction.isBusy
                        cursorShape: quickAction.isBusy ? Qt.ArrowCursor : Qt.PointingHandCursor
                        hoverEnabled: true
                        activeFocusOnTab: !quickAction.isBusy
                        onClicked: {
                            if (quickAction.isBusy)
                                return;
                            root.triggerAction(quickAction.modelData);
                        }
                        Keys.onPressed: (event) => {
                            if (event.key === Qt.Key_Escape && (quickActionTip.visible || quickActionTip.shouldShow)) {
                                event.accepted = true;
                                quickActionTip.dismiss();
                            } else if (quickAction.isBusy) {
                                return;
                            } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                                event.accepted = true;
                                root.triggerAction(quickAction.modelData);
                            }
                        }
                    }

                    Rectangle {
                        anchors.fill: parent
                        radius: 8
                        color: "transparent"
                        border.width: 2
                        border.color: root.accentColor()
                        visible: quickActionMouse.activeFocus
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
                color: actionMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0)
            }

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 0
                anchors.rightMargin: 4
                spacing: 10

                Kirigami.Icon {
                    visible: String(actionRow.modelData.icon || "").length > 0
                    Layout.preferredWidth: visible ? 18 : 0
                    Layout.preferredHeight: 18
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
                    font.pixelSize: 13
                    textFormat: Text.PlainText
                    text: actionRow.modelData.label
                }
            }

            MouseArea {
                id: actionMouse
                Accessible.role: Accessible.Button
                Accessible.name: actionRow.modelData.label
                Accessible.description: i18n("Activate %1", actionRow.modelData.label)

                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                activeFocusOnTab: true
                onClicked: (mouse) => {
                    root.triggerAction(actionRow.modelData);
                }
                Keys.onPressed: (event) => {
                    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                        event.accepted = true;
                        root.triggerAction(actionRow.modelData);
                    }
                }
            }

            Rectangle {
                anchors.fill: parent
                anchors.leftMargin: -2
                anchors.rightMargin: -2
                radius: 5
                color: "transparent"
                border.width: 2
                border.color: root.accentColor()
                visible: actionMouse.activeFocus
            }
        }
    }
}
