import QtQuick
import QtQuick.Layouts
import "../lib/format.js" as Fmt

Item {
    id: costSection

    property var root
    property var cost: root.costSummary() || ({})
    property bool hasRealCost: root.hasCostSummary()
    property string breakdownLine: root.costBreakdownText()
    property bool hasBreakdown: costSection.breakdownLine.length > 0
    // Output tokens the backend estimated because the log had no final usage for them
    // (subagent turns from some Claude Code versions). Explained on hover only, so the
    // section's height — mirrored by costSectionHeight() — never changes.
    property real estimatedOutputTokens: Number(costSection.cost.estimatedOutputTokens || 0)
    readonly property string estimateNote: costSection.estimatedOutputTokens > 0
        ? i18n("Includes about %1 estimated output tokens: some subagent messages were logged without their final usage.", Fmt.compactCount(costSection.estimatedOutputTokens))
        : ""
    property string keyboardWindow: "30d"
    property string lastHoverWindow: ""
    // The window whose line the pointer is on: "today", "7d", or "30d" (the breakdown line
    // under the 30-day line belongs to it); "" over the title.
    readonly property string pointerWindow: {
        if (!costMouse.containsMouse || !costSection.hasRealCost)
            return "";
        const y = costMouse.mouseY;
        if (y >= monthText.y - 3)
            return "30d";
        if (weekText.visible && y >= weekText.y - 3)
            return "7d";
        return y >= todayText.y - 3 ? "today" : "";
    }
    onPointerWindowChanged: {
        if (costMouse.containsMouse)
            costSection.lastHoverWindow = costSection.pointerWindow;
    }
    // Active window for the tooltip: pointer position while hovered (latched while moving
    // onto the tooltip surface), or the keyboard-selected window while focused.
    readonly property string activeWindow: {
        if (!costSection.hasRealCost)
            return "";
        if (costMouse.containsMouse)
            return costSection.pointerWindow;
        if (costTip.tooltipHovered || costTip.hoverLatched)
            return costSection.lastHoverWindow;
        if (costMouse.activeFocus)
            return costSection.keyboardWindow;
        return "";
    }
    function availableWindows() {
        return weekText.visible ? ["today", "7d", "30d"] : ["today", "30d"];
    }
    function stepKeyboardWindow(delta) {
        const windows = costSection.availableWindows();
        const idx = windows.indexOf(costSection.keyboardWindow);
        const cur = idx >= 0 ? idx : windows.length - 1;
        costSection.keyboardWindow = windows[(cur + delta + windows.length) % windows.length];
    }
    // Hovering or focusing shows that window by type (tooltip only, so the height never changes);
    // the estimate note rides with the 30-day figures it is part of.
    readonly property string tipText: {
        const split = costSection.activeWindow.length > 0 ? root.costTypeTooltip(costSection.activeWindow) : "";
        if (costSection.estimateNote.length === 0 || costSection.activeWindow === "today" || costSection.activeWindow === "7d")
            return split;
        return split.length > 0 ? split + "\n\n" + costSection.estimateNote : costSection.estimateNote;
    }
    // Under the line it describes, so it never covers it.
    readonly property real tipY: {
        if (costSection.activeWindow === "today")
            return todayText.y + todayText.height + 4;
        if (costSection.activeWindow === "7d")
            return weekText.y + weekText.height + 4;
        if (costSection.activeWindow === "30d")
            return (breakdownText.visible ? breakdownText.y + breakdownText.height : monthText.y + monthText.height) + 4;
        return costTitle.y + costTitle.height + 4;
    }

    Layout.fillWidth: true
    Layout.preferredHeight: visible ? root.costSectionHeight() : 0
    visible: root.hasCostSection()

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: 1
        color: root.separatorColor(0.14)
    }

    Text {
        id: costTitle

        anchors.left: parent.left
        anchors.top: parent.top
        anchors.topMargin: root.scaledPx(18)
        color: root.primaryTextColor()
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(13)
        font.weight: Font.DemiBold
        textFormat: Text.PlainText
        text: root.costTitleText(costSection.cost)
        width: Math.min(implicitWidth, Math.max(0, costArrow.x - 8 - (costScope.visible ? costScope.implicitWidth + 7 : 0)))
    }

    // Grok's cost figures come from the Grok Build log alone; Grok Bot's share of the limit has
    // no token history.
    Text {
        id: costScope

        anchors.left: costTitle.right
        anchors.leftMargin: 7
        anchors.baseline: costTitle.baseline
        visible: text.length > 0
        color: root.mutedTextColor(0.55)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        font.weight: Font.Normal
        textFormat: Text.PlainText
        text: root.selectedProvider === "grok" ? i18n("Grok Build only") : ""
        width: Math.min(implicitWidth, Math.max(0, costArrow.x - 8 - costTitle.x - costTitle.width - 7))
    }

    Text {
        id: costArrow

        anchors.right: parent.right
        anchors.rightMargin: 2
        anchors.verticalCenter: costTitle.verticalCenter
        color: costMouse.containsMouse ? root.primaryTextColor() : root.mutedTextColor(0.58)
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(24)
        textFormat: Text.PlainText
        text: root.costDrawerOpen ? "‹" : "›"

        Behavior on color {
            ColorAnimation {
                duration: 120
            }
        }
    }

    MouseArea {
        id: costMouse
        Accessible.role: Accessible.Button
        Accessible.name: i18n("Cost details")
        Accessible.description: costSection.tipText.length > 0
            ? i18n("Toggle the cost graph drawer. %1", costSection.tipText.replace(/\n+/g, ". "))
            : i18n("Toggle the cost graph drawer")
        Accessible.checkable: true
        Accessible.checked: root.costDrawerOpen

        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        hoverEnabled: true
        activeFocusOnTab: true
        onActiveFocusChanged: {
            if (!activeFocus)
                costSection.keyboardWindow = "30d";
        }
        onClicked: {
            root.toggleCostPopout(false);
        }
        Keys.onPressed: (event) => {
            if (event.key === Qt.Key_Escape && (costTip.visible || costTip.shouldShow)) {
                event.accepted = true;
                costTip.dismiss();
            } else if (event.key === Qt.Key_Up) {
                event.accepted = true;
                costSection.stepKeyboardWindow(-1);
                costTip.resetDismissed();
            } else if (event.key === Qt.Key_Down) {
                event.accepted = true;
                costSection.stepKeyboardWindow(1);
                costTip.resetDismissed();
            } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
                event.accepted = true;
                root.toggleCostPopout(true);
            }
        }
    }

    PlainToolTip {
        id: costTip
        parent: costSection
        x: Math.round((costSection.width - width) / 2)
        y: costSection.tipY
        delay: 450
        text: costSection.tipText
        triggerHovered: costMouse.containsMouse
        triggerFocused: costMouse.activeFocus
        onHoverLatchedChanged: {
            if (!hoverLatched && !tooltipHovered)
                costSection.lastHoverWindow = "";
        }
    }

    Rectangle {
        anchors.fill: parent
        radius: 6
        color: "transparent"
        border.width: 2
        border.color: root.accentColor()
        visible: costMouse.activeFocus
    }

    Text {
        id: todayText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.top: costTitle.bottom
        anchors.topMargin: root.scaledPx(6)
        color: root.primaryTextColor(0.92)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        textFormat: Text.PlainText
        text: costSection.hasRealCost ? root.todayCostText(costSection.cost) : i18n("Local estimate unavailable")
    }

    Text {
        id: weekText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.top: todayText.bottom
        anchors.topMargin: root.scaledPx(6)
        color: root.primaryTextColor(0.86)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        textFormat: Text.PlainText
        text: costSection.hasRealCost ? root.weekCostText(costSection.cost) : ""
        visible: text.length > 0
    }

    Text {
        id: monthText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.top: weekText.visible ? weekText.bottom : todayText.bottom
        anchors.topMargin: root.scaledPx(6)
        color: root.primaryTextColor(0.8)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        textFormat: Text.PlainText
        text: costSection.hasRealCost ? root.monthCostText(costSection.cost) : i18n("No local token cost summary found")
        visible: text.length > 0
    }

    Text {
        id: breakdownText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.top: monthText.visible ? monthText.bottom : (weekText.visible ? weekText.bottom : todayText.bottom)
        anchors.topMargin: root.scaledPx(6)
        color: root.mutedTextColor(0.64)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(11)
        textFormat: Text.PlainText
        text: costSection.breakdownLine
        visible: costSection.hasBreakdown
    }

    // Models billed at an inherited or default rate, so the totals above are estimates.
    Text {
        id: unpricedText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.top: breakdownText.visible ? breakdownText.bottom : (monthText.visible ? monthText.bottom : (weekText.visible ? weekText.bottom : todayText.bottom))
        anchors.topMargin: root.scaledPx(5)
        color: root.mutedTextColor(0.55)
        elide: Text.ElideRight
        font.family: root.uiFont
        font.pixelSize: root.scaledPx(10)
        textFormat: Text.PlainText
        text: root.unpricedModelsText()
        visible: text.length > 0
    }
}
