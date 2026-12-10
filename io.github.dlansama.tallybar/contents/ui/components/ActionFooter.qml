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

    // Cross-provider "All AI" spend — in-scope providers' cost totals summed (excluding
    // hidden and muted providers). Shows the 30-day total, or month-to-date vs budget with
    // near/over-budget emphasis and a 3px progress track when a monthly budget is set.
    // Hover shows a per-provider tooltip; click toggles the inline breakdown. Height is
    // single-sourced in root.allAiSectionHeight() and mirrored in actionFooterHeight().
    Item {
        id: allAiRow

        property var totals: root.allAiTotals()
        property real budget: root.monthlyBudgetValue()
        property string budgetStatus: UIHelpers.allAiBudgetStatus(allAiRow.totals.mtd, allAiRow.budget)
        property real budgetRatio: allAiRow.budget > 0
            ? Math.max(0, Math.min(1, Number(allAiRow.totals.mtd || 0) / allAiRow.budget))
            : 0
        property string tooltipText: {
            const entries = allAiRow.totals.entries || [];
            if (entries.length === 0)
                return "";
            const lines = [];
            for (let i = 0; i < entries.length; ++i) {
                const e = entries[i];
                const spend = allAiRow.budget > 0 ? e.mtd : e.m30;
                lines.push(i18n("%1: %2 · %3%", e.label, root.compactUsd(spend), e.sharePct));
            }
            return lines.join("\n");
        }

        Layout.fillWidth: true
        Layout.preferredHeight: visible ? root.allAiSectionHeight() : 0
        visible: allAiRow.totals.has

        ColumnLayout {
            anchors.fill: parent
            spacing: 0

            Item {
                id: allAiHeader

                Layout.fillWidth: true
                Layout.preferredHeight: root.allAiHeaderHeight()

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
                    height: root.allAiRowBaseHeight - 1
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
                        color: allAiRow.budgetStatus === "over"
                            ? "#e88358"
                            : (allAiRow.budgetStatus === "near" ? "#e0a23c" : root.primaryTextColor(0.9))
                        elide: Text.ElideRight
                        font.family: root.uiFont
                        font.pixelSize: 11
                        font.weight: allAiRow.budgetStatus !== "normal" ? Font.DemiBold : Font.Normal
                        horizontalAlignment: Text.AlignRight
                        textFormat: Text.PlainText
                        text: {
                            const t = allAiRow.totals;
                            // Default: the 30-day total (sums each provider's "Last 30 days", so
                            // it adds up to the tabs). With a monthly budget set, switch to
                            // month-to-date vs that budget — the window the budget alert tracks.
                            if (allAiRow.budget > 0) {
                                const pct = UIHelpers.displayPercent(t.mtd / allAiRow.budget * 100);
                                return i18n("%1 of %2 this month · %3%", root.compactUsd(t.mtd), root.compactUsd(allAiRow.budget), pct);
                            }
                            return i18n("%1 · last 30 days", root.compactUsd(t.m30));
                        }
                    }
                }

                // 3px monthly budget progress track — shown only when monthlyBudget > 0.
                Rectangle {
                    visible: allAiRow.budget > 0
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 4
                    height: 3
                    radius: 1.5
                    color: root.neutralUsageColor(0.15)

                    Rectangle {
                        anchors.left: parent.left
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        width: allAiRow.budgetRatio > 0 ? Math.max(parent.height, parent.width * allAiRow.budgetRatio) : 0
                        radius: parent.radius
                        color: allAiRow.budgetStatus === "over"
                            ? "#e88358"
                            : (allAiRow.budgetStatus === "near" ? "#e0a23c" : root.primaryTextColor(0.55))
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

                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    activeFocusOnTab: true
                    onClicked: {
                        root.allAiExpanded = !root.allAiExpanded;
                    }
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

            // Inline per-provider breakdown — expands directly above the quick-action strip.
            Item {
                id: allAiBreakdown

                Layout.fillWidth: true
                Layout.preferredHeight: root.allAiBreakdownHeight()
                visible: root.allAiExpanded && (allAiRow.totals.entries || []).length > 0

                Column {
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.topMargin: 2
                    spacing: 0

                    Repeater {
                        model: allAiRow.totals.entries || []

                        delegate: Item {
                            id: entryRow

                            required property var modelData

                            width: parent.width
                            height: actionFooter.root.allAiBreakdownRowHeight

                            Rectangle {
                                anchors.fill: parent
                                anchors.leftMargin: -4
                                anchors.rightMargin: -4
                                radius: 5
                                color: entryMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.08) : "transparent"

                                Behavior on color {
                                    ColorAnimation {
                                        duration: 120
                                        easing.type: Easing.OutCubic
                                    }
                                }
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
                                        actionFooter.root.compactUsd(allAiRow.budget > 0 ? entryRow.modelData.mtd : entryRow.modelData.m30),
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

                    width: 38
                    height: parent.height
                    PlainToolTip {
                        id: quickActionTip
                        parent: quickAction
                        delay: 450
                        text: quickAction.modelData.label
                        triggerHovered: quickActionMouse.containsMouse
                        triggerFocused: quickActionMouse.activeFocus
                    }

                    Rectangle {
                        anchors.fill: parent
                        radius: 8
                        color: quickActionMouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : "transparent"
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
                        source: quickAction.modelData.icon
                        color: quickActionMouse.containsMouse ? root.accentColor() : root.primaryTextColor(0.78)
                    }

                    MouseArea {
                        id: quickActionMouse
                        Accessible.role: Accessible.Button
                        Accessible.name: modelData.label
                        Accessible.description: i18n("Execute quick action: %1", modelData.label)

                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        activeFocusOnTab: true
                        onClicked: {
                            root.triggerAction(quickAction.modelData);
                        }
                        Keys.onPressed: (event) => {
                            if (event.key === Qt.Key_Escape && (quickActionTip.visible || quickActionTip.shouldShow)) {
                                event.accepted = true;
                                quickActionTip.dismiss();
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
