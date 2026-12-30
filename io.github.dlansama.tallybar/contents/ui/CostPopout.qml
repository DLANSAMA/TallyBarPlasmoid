// Token-usage graph as a SEPARATE floating glass window beside the widget (the macOS-
// submenu look — Day / Week / Month tabs, per-bucket hover tooltips that expand with a
// per-model breakdown on CLICK only, a close x). `root` is the FullRepresentation root (all the helper
// functions / cost data / costGraphMode state live there) and `anchorItem` is the invisible
// 1x1 LEFT-EDGE anchor (flyoutAnchor) KWin places this window against so it opens leftward,
// beside the Cost row, never over the body. Auto-closes on focus-out.
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.core as PlasmaCore
import "components"
import "lib/format.js" as Fmt
import "lib/popout_helpers.js" as PopoutHelpers

PlasmaCore.PopupPlasmaWindow {
    id: costPopout

    // The FullRepresentation root (helpers, cost data, costGraphMode state, signals) and the
    // invisible left-edge anchor this window is placed against.
    property var root
    property Item anchorItem
    // ActivateArea reads this off its window to pick its default focus ring.
    readonly property bool lightTheme: root.lightTheme

    visualParent: anchorItem
    popupDirection: Qt.LeftEdge
    floating: true
    animated: true
    margin: root.drawerGap
    width: tokenCard.implicitWidth + leftPadding + rightPadding
    height: tokenCard.implicitHeight + topPadding + bottomPadding
    // visualParent is assigned declaratively (always present) and drawerExpanded
    // starts false, so binding visible here can't flash before placement.
    visible: root.drawerExpanded

    // False until a key is used in this window: ActivateArea hides its focus ring until then,
    // so the tab focused on open doesn't show a focus ring to a mouse user.
    property bool keyNavigating: false
    readonly property alias tooltipCoordinator: tooltipRegistry

    TooltipCoordinator {
        id: tooltipRegistry
    }

    // Close when the popout loses focus (click on the body/elsewhere) so it
    // behaves like a normal flyout. costDrawerOpen is the single source of truth.
    onActiveChanged: {
        if (!active)
            root.costDrawerOpen = false;
    }

    // Inline components use their own scope in Qt 6, so chartArea is passed in explicitly.
    component ChartBucketMouse: ActivateArea {
        id: bucketMouse

        signal focusIndexUpdated()

        required property var chartHost
        required property string bucketKey
        required property var bucketData
        required property string baseText
        required property string totalLabel
        property bool interactive: true

        anchors.fill: parent
        enabled: bucketMouse.interactive
        hoverEnabled: bucketMouse.interactive
        cursorShape: bucketMouse.interactive ? Qt.PointingHandCursor : Qt.ArrowCursor
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        Accessible.ignored: !bucketMouse.interactive
        Accessible.role: bucketMouse.interactive ? Accessible.Button : Accessible.NoRole
        Accessible.name: bucketMouse.interactive ? bucketMouse.baseText.replace(/\n/g, ", ") : ""
        Accessible.checkable: bucketMouse.interactive
        Accessible.checked: bucketMouse.interactive && bucketMouse.chartHost.expandedKey === bucketMouse.bucketKey
        Accessible.description: (bucketMouse.interactive && bucketMouse.chartHost.expandedKey === bucketMouse.bucketKey)
            ? bucketMouse.chartHost.expandedBucketText(bucketMouse.baseText, bucketMouse.bucketData, bucketMouse.totalLabel).replace(/\n/g, ", ")
            : ""

        function tipKey() {
            return bucketMouse.bucketKey;
        }

        function updateTipPosition(fromCenter) {
            bucketMouse.chartHost.updateBucketTipPosition(
                bucketMouse,
                fromCenter ? bucketMouse.width / 2 : bucketMouse.mouseX,
                fromCenter ? bucketMouse.height / 2 : bucketMouse.mouseY);
        }

        function updateTipContent() {
            bucketMouse.chartHost.updateBucketTipContent(
                bucketMouse.bucketKey, bucketMouse.bucketData,
                bucketMouse.baseText, bucketMouse.totalLabel);
        }

        onEntered: bucketMouse.chartHost.enterBucket(
            bucketMouse, bucketMouse.mouseX, bucketMouse.mouseY,
            bucketMouse.bucketKey, bucketMouse.bucketData,
            bucketMouse.baseText, bucketMouse.totalLabel)
        onPositionChanged: bucketMouse.updateTipPosition()
        onExited: bucketMouse.chartHost.exitBucket(bucketMouse.bucketKey)
        onActiveFocusChanged: {
            if (bucketMouse.activeFocus) {
                if (!bucketMouse.interactive)
                    return;
                bucketMouse.focusIndexUpdated();
                bucketMouse.chartHost.focusBucket(
                    bucketMouse, bucketMouse.width / 2, bucketMouse.height / 2,
                    bucketMouse.bucketKey, bucketMouse.bucketData,
                    bucketMouse.baseText, bucketMouse.totalLabel);
            } else {
                bucketMouse.chartHost.blurBucket(bucketMouse.bucketKey);
            }
        }
        onActivated: bucketMouse.chartHost.activateBucket(
            bucketMouse, bucketMouse.mouseX, bucketMouse.mouseY,
            bucketMouse.width / 2, bucketMouse.height / 2,
            bucketMouse.bucketKey, bucketMouse.bucketData,
            bucketMouse.baseText, bucketMouse.totalLabel)
        onCopyRequested: bucketMouse.chartHost.copyBucket(
            bucketMouse.bucketData, bucketMouse.baseText, bucketMouse.totalLabel)
    }

    // Shared toolbar/stepper button for periodControlRow and hourStepperRow.
    // uiRoot is passed explicitly because Qt 6 inline components have their own scope.
    // ActivateArea stays a direct child so ActivateArea.siblingAreas() discovers row siblings.
    component CostControlButton: Rectangle {
        id: controlBtn

        signal activated()
        signal entered()
        signal exited()

        required property var uiRoot
        required property string label
        property bool active: true
        property int fontSize: 11
        property int fontWeight: Font.Medium
        property bool elideLabel: false
        property int minButtonWidth: 28
        property bool autoWidth: false
        required property string accessibleName
        property string accessibleDescription: ""
        property bool toggleable: false
        property bool checked: false
        property Item focusFallback: null
        readonly property alias hovered: controlArea.containsMouse
        readonly property alias controlFocused: controlArea.activeFocus
        readonly property alias focusTarget: controlArea

        Layout.preferredWidth: controlBtn.autoWidth
            ? Math.max(controlBtn.uiRoot.scaledPx(controlBtn.minButtonWidth), Math.ceil(controlLabel.implicitWidth) + 14)
            : controlBtn.uiRoot.scaledPx(controlBtn.minButtonWidth)
        Layout.preferredHeight: controlBtn.uiRoot.scaledPx(24)
        radius: 6
        // On the Item itself: MouseArea.enabled leaves a disabled control in the Tab chain, where
        // focusFallback would send Tab back to where it came from.
        // → tests/test_qml_render.py::test_cost_popout_keyboard_navigation_and_copy
        enabled: controlBtn.active
        opacity: controlBtn.active ? 1.0 : 0.45
        color: (controlArea.containsMouse && controlBtn.active)
            ? controlBtn.uiRoot.overlayColor(0.14)
            : controlBtn.uiRoot.buttonFillColor(0.06)
        border.width: 1
        border.color: controlBtn.active ? controlBtn.uiRoot.overlayColor(0.14) : controlBtn.uiRoot.overlayColor(0.08)

        Text {
            id: controlLabel

            anchors.fill: parent
            anchors.leftMargin: controlBtn.elideLabel ? 8 : 0
            anchors.rightMargin: controlBtn.elideLabel ? 8 : 0
            color: controlBtn.active
                ? controlBtn.uiRoot.primaryTextColor(0.9)
                : controlBtn.uiRoot.mutedTextColor(0.68)
            elide: controlBtn.elideLabel ? Text.ElideRight : Text.ElideNone
            font.family: controlBtn.uiRoot.uiFont
            font.pixelSize: controlBtn.uiRoot.scaledPx(controlBtn.fontSize)
            font.weight: controlBtn.fontWeight
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            textFormat: Text.PlainText
            text: controlBtn.label
        }

        ActivateArea {
            id: controlArea

            anchors.fill: parent
            ringRadius: 6
            enabled: controlBtn.active
            focusFallback: controlBtn.focusFallback
            hoverEnabled: true
            cursorShape: controlBtn.active ? Qt.PointingHandCursor : Qt.ArrowCursor
            toggleable: controlBtn.toggleable
            checked: controlBtn.checked
            Accessible.role: Accessible.Button
            Accessible.name: controlBtn.accessibleName
            Accessible.description: controlBtn.accessibleDescription
            onEntered: controlBtn.entered()
            onExited: controlBtn.exited()
            onActivated: controlBtn.activated()
        }
    }

    // Shared bar track + provider-accent fill + spring height animation for Week and Day charts.
    component UsageChartBar: Rectangle {
        id: usageBar

        required property var uiRoot
        required property real tokens
        required property real usageRatio
        property bool hovered: false

        // Hover lift: brighten the neutral track a touch so the bar reads as interactive
        // (the click-to-expand breakdown is otherwise undiscoverable). Stays within the neutral palette.
        color: usageBar.uiRoot.neutralUsageColor((usageBar.tokens > 0 ? 0.1 : 0.16) + (usageBar.hovered ? 0.06 : 0))

        // Clean, near-solid provider-tinted fill (matches the macOS reference). Lower-usage
        // buckets stay slightly muted via opacity so the neutral track shows through.
        Rectangle {
            anchors.fill: parent
            radius: usageBar.radius
            visible: usageBar.tokens > 0
            color: usageBar.uiRoot.accentColor()
            // Hover bumps the accent fill brighter (clamped) — same provider accent, no new colour.
            opacity: Math.min(1, usageBar.uiRoot.usageOpacityFromRatio(usageBar.usageRatio, 0.7, 1.0) + (usageBar.hovered ? 0.15 : 0))
        }

        Behavior on height {
            SpringAnimation {
                spring: 4.0
                damping: 0.85
                epsilon: 0.01
            }
        }
    }

    onVisibleChanged: {
        if (visible) {
            PopoutHelpers.handoffPopoutOpen(costPopout, root, "costOpenedByKeyboard");
            chartArea.weekFocusIndex = 0;
            chartArea.hourFocusIndex = 0;
            chartArea.monthFocusIndex = -1;
            Qt.callLater(costPopout.focusSelectedTab);
        } else {
            chartArea.clearTip();
            tokenCard.copiedVisible = false;
            copiedTimer.stop();
            // Hand focus back to the control that opened the popout (CostSection when opened
            // from the keyboard) or a visible fallback so the next Tab continues in order.
            PopoutHelpers.restorePopoutOpener(root, "costOpener", Qt.OtherFocusReason);
        }
    }

    signal selectedTabFocusRequested()

    function focusSelectedTab() {
        if (costPopout.visible)
            costPopout.selectedTabFocusRequested();
    }

    function inColumn(item) {
        return PopoutHelpers.isDescendantOf(item, costColumn);
    }

    function reveal(item) {
        PopoutHelpers.revealItemInFlickable(costScroller, item, 0, 8);
    }

    onActiveFocusItemChanged: {
        const item = costPopout.activeFocusItem;
        if (item && costPopout.inColumn(item))
            costPopout.reveal(item);
    }

    function restoreFocusOrFallback(preferredItem) {
        if (!costPopout.visible)
            return false;
        if (root && root.isItemFocusable && root.isItemFocusable(preferredItem)) {
            preferredItem.forceActiveFocus(Qt.OtherFocusReason);
            return true;
        }
        if (root && root.isItemFocusable && root.isItemFocusable(prevPeriodButton.focusTarget)) {
            prevPeriodButton.focusTarget.forceActiveFocus(Qt.OtherFocusReason);
            return true;
        }
        costPopout.focusSelectedTab();
        return true;
    }

    mainItem: Item {
        id: tokenCard

        // Empty while the popout is hidden so background refreshes and tab switches
        // instantiate no footer rows or evaluate cost summaries.
        readonly property var activeCostSummary: costPopout.visible ? (root.costSummary() || ({})) : ({})
        readonly property var typeRows: costPopout.visible ? root.costTypeRows(root.costTypePeriod()) : []
        readonly property var modelRows: costPopout.visible ? root.costModelBreakdown(4) : []
        readonly property bool hasProjectTab: costPopout.visible && root.costProjectBreakdown(1).length > 0
        readonly property bool hasSessionTab: costPopout.visible && root.costSessionBreakdown(1).length > 0
        readonly property string activeBreakdownTab: costPopout.visible ? root.effectiveCostBreakdownTab() : "models"

        implicitWidth: root.drawerWidth
        implicitHeight: PopoutHelpers.cappedPopoutHeight(root.drawerHeight, Screen.desktopAvailableHeight)
        focus: true

        Keys.onEscapePressed: (event) => {
            const dismissedRegistered = costPopout.tooltipCoordinator.dismissActiveTooltips();
            if (dismissedRegistered || chartArea.tipShown || chartTipTimer.running || chartArea.expandedKey.length > 0 || hourStepperRow.anyTipActive) {
                chartTipTimer.stop();
                chartTipHideTimer.stop();
                chartArea.expandedKey = "";
                chartArea.hoverKey = "";
                chartArea.focusKey = "";
                chartArea.pendingTip = "";
                chartArea.tipShown = false;
                hourStepperRow.dismissTips();
                event.accepted = true;
                return;
            }
            root.costDrawerOpen = false;
            event.accepted = true;
        }

        Keys.onPressed: (event) => {
            if (root && root.handlePopupShortcut)
                root.handlePopupShortcut(event, costPopout);
        }

        property bool copiedVisible: false

        Timer {
            id: copiedTimer
            interval: 1200
            repeat: false
            onTriggered: tokenCard.copiedVisible = false
        }

        // Copy a bucket's full breakdown (date + total + per-model rows) to the
        // clipboard via FullRepresentation's shared clipboardHelper.
        function copyBucketText(text) {
            if (!root || !root.copyToClipboard(text))
                return;
            copiedVisible = true;
            copiedTimer.restart();
        }

        Flickable {
            id: costScroller

            anchors.fill: parent
            activeFocusOnTab: costScroller.interactive
            Accessible.role: Accessible.Pane
            Accessible.name: i18n("Token usage details")
            contentWidth: width
            contentHeight: Math.max(root.drawerHeight, costColumn.implicitHeight + 24)
            flickableDirection: Flickable.VerticalFlick
            interactive: contentHeight > height
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            onContentHeightChanged: {
                const maxY = Math.max(0, contentHeight - height);
                if (contentY > maxY)
                    contentY = maxY;
            }
            onHeightChanged: {
                const maxY = Math.max(0, contentHeight - height);
                if (contentY > maxY)
                    contentY = maxY;
            }

            Keys.onPressed: (event) => {
                if (!costScroller.interactive)
                    return;
                const maxY = Math.max(0, costScroller.contentHeight - costScroller.height);
                const step = 40;
                const pageStep = Math.max(step, costScroller.height - 24);
                if (event.key === Qt.Key_Up) {
                    costScroller.contentY = Math.max(0, costScroller.contentY - step);
                    event.accepted = true;
                } else if (event.key === Qt.Key_Down) {
                    costScroller.contentY = Math.min(maxY, costScroller.contentY + step);
                    event.accepted = true;
                } else if (event.key === Qt.Key_PageUp) {
                    costScroller.contentY = Math.max(0, costScroller.contentY - pageStep);
                    event.accepted = true;
                } else if (event.key === Qt.Key_PageDown) {
                    costScroller.contentY = Math.min(maxY, costScroller.contentY + pageStep);
                    event.accepted = true;
                } else if (event.key === Qt.Key_Home) {
                    costScroller.contentY = 0;
                    event.accepted = true;
                } else if (event.key === Qt.Key_End) {
                    costScroller.contentY = maxY;
                    event.accepted = true;
                }
            }

            HoverHandler {
                id: costHover
            }

        ColumnLayout {
            id: costColumn

            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 12
            spacing: 10

            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: root.scaledPx(34)
                spacing: 8

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1

	                        AccessibleHeading {
	                            Layout.fillWidth: true
	                            color: root.primaryTextColor()
	                            elide: Text.ElideRight
	                            font.family: root.displayFont
	                            font.pixelSize: root.scaledPx(13)
	                            font.weight: Font.DemiBold
	                            text: i18n("Token usage")
	                        }

                    AccessibleAlertText {
                        id: costSubtitleLabel

                        Layout.fillWidth: true
                        color: root.mutedTextColor(0.64)
                        elide: Text.ElideRight
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(11)
                        textFormat: Text.PlainText
                        text: costPopout.visible ? root.costGraphSubtitle() : ""
                        hideWhenInactive: false
                        active: root.drawerExpanded
                    }

                }

                PopoutCloseButton {
                    id: closeCostDrawerButton
                    root: costPopout.root
                    accessibleName: i18n("Close token usage")
                    accessibleDescription: i18n("Close the token usage graph")
                    onActivated: root.costDrawerOpen = false
                }

	                }

                Item {
                    Layout.fillWidth: true
                    Layout.preferredHeight: root.scaledPx(26)

                    RowLayout {
                        id: periodTabRow

                        Accessible.role: Accessible.PageTabList
                        Accessible.name: i18n("Token usage period")
                        anchors.horizontalCenter: parent.horizontalCenter
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        width: Math.min(parent.width, implicitWidth)
                        spacing: 6

                        Repeater {
                            id: modeRepeater
                            model: [{
                                "mode": "day",
                                "label": i18n("Day")
                            }, {
                                "mode": "week",
                                "label": i18n("Week")
                            }, {
                                "mode": "month",
                                "label": i18n("Month")
                            }]

                            delegate: Rectangle {
                                id: modeTab

                                required property var modelData

                                property bool selected: root.costGraphMode === modelData.mode
                                required property int index
                                // Repeater.itemAt() is typed QQuickItem, so the popout asks the delegates instead.
                                readonly property bool isFocusTarget: selected
                                    || (index === 0 && !["day", "week", "month"].includes(root.costGraphMode))

                                Connections {
                                    target: costPopout
                                    function onSelectedTabFocusRequested() {
                                        if (modeTab.isFocusTarget)
                                            graphModeMouse.forceActiveFocus(Qt.TabFocusReason);
                                    }
                                }

                                Layout.fillHeight: true
                                Layout.minimumWidth: Math.min(root.scaledPx(96), Math.max(root.scaledPx(56), Math.ceil(graphModeLabel.implicitWidth) + 16))
                                Layout.preferredWidth: Math.max(root.scaledPx(84), Math.ceil(graphModeLabel.implicitWidth) + 16)
                                radius: 7
                                color: selected ? root.selectedFillColor(0.18) : (graphModeMouse.containsMouse ? root.overlayColor(0.1) : root.overlayColor(0.04))
                                border.width: selected ? 1 : 0
                                border.color: root.overlayColor(0.18)

                                Text {
                                    id: graphModeLabel
                                    anchors.centerIn: parent
                                    width: Math.min(implicitWidth, parent.width - 16)
                                    color: parent.selected ? root.primaryTextColor(0.96) : root.mutedTextColor(0.72)
                                    elide: Text.ElideRight
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(11)
                                    font.weight: parent.selected ? Font.DemiBold : Font.Medium
                                    horizontalAlignment: Text.AlignHCenter
                                    textFormat: Text.PlainText
                                    text: modelData.label
                                }

                                AccessibleTabButton {
                                    id: graphModeMouse

                                    anchors.fill: parent
                                    ringRadius: 7
                                    selected: parent.selected
                                    accessibleName: modelData.label
                                    accessibleDescription: i18n("Show %1 token usage", modelData.label)
                                    onActivated: root.costGraphMode = modelData.mode
                                }

                                Behavior on color {
                                    ColorAnimation {
                                        duration: 120
                                    }

                                }

                            }

                        }

                    }

                }

                // Period navigation (Previous / Current / Next) and Copy CSV controls,
                // mirrored deterministically in FullRepresentation.drawerHeightFor().
                RowLayout {
                    id: periodControlRow

                    Layout.fillWidth: true
                    Layout.preferredHeight: root.costPeriodControlHeight
                    spacing: 6

                    CostControlButton {
                        id: prevPeriodButton

                        uiRoot: root
                        label: "‹"
                        fontSize: 13
                        fontWeight: Font.DemiBold
                        accessibleName: i18n("Previous period")
                        accessibleDescription: i18n("View the previous day, week, or month")
                        onActivated: root.stepCostPeriod(-1)
                    }

                    CostControlButton {
                        id: currentPeriodButton

                        uiRoot: root
                        label: i18n("Current")
                        active: root.isViewingHistory()
                        autoWidth: true
                        minButtonWidth: 54
                        focusFallback: prevPeriodButton.focusTarget
                        accessibleName: i18n("Current period")
                        accessibleDescription: i18n("Return to the current day, week, or month")
                        onActivated: root.resetCostPeriod()
                    }

                    CostControlButton {
                        id: nextPeriodButton

                        uiRoot: root
                        label: "›"
                        active: root.isViewingHistory()
                        fontSize: 13
                        fontWeight: Font.DemiBold
                        focusFallback: prevPeriodButton.focusTarget
                        accessibleName: i18n("Next period")
                        accessibleDescription: i18n("View the next day, week, or month")
                        onActivated: root.stepCostPeriod(1)
                    }

                    Item {
                        Layout.fillWidth: true
                    }

                    CostControlButton {
                        id: copyCsvButton

                        uiRoot: root
                        label: i18n("Copy CSV")
                        active: root.canCopyCostCsv()
                        autoWidth: true
                        minButtonWidth: 66
                        accessibleName: i18n("Copy CSV")
                        accessibleDescription: i18n("Copy the displayed period usage as CSV")
                        onActivated: tokenCard.copyBucketText(root.costCsvForCurrentPeriod())
                    }
                }

                Item {
                    id: chartArea

                    readonly property int chartHeight: root.scaledPx(150) + (root.costGraphMode === "month" ? root.costMonthHeaderHeight : 0)

                    Layout.fillWidth: true
                    Layout.fillHeight: false
                    Layout.minimumHeight: chartHeight
                    Layout.preferredHeight: chartHeight
                    Layout.maximumHeight: chartHeight

                    // Hover tooltip shared by the weekly bars and the month calendar.
                    // The per-cell MouseAreas set pendingTip + the pointer position (mapped
                    // into chartArea) and restart chartTipTimer; the tip is only REVEALED
                    // (tipShown) once the timer fires — i.e. after the pointer rests ~0.7s, so
                    // it doesn't flash on pass-over — then fades/scales in. tipText latches the
                    // displayed string (kept during fade-out so the box doesn't collapse).
                    // Gated by visibility and tab so hidden charts instantiate nothing; peaks are
                    // scanned once per list instead of once per delegate.
                    readonly property var weekHistory: (costPopout.visible && root.costGraphMode === "week") ? root.costWeekHistory() : []
                    readonly property var hourHistory: (costPopout.visible && root.costGraphMode === "day") ? root.costHourHistory() : []
                    readonly property var monthHistory: (costPopout.visible && root.costGraphMode === "month") ? root.costMonthHistory() : []
                    readonly property real weekMaxTokens: weekHistory.length > 0 ? root.maxCostTokens(weekHistory, false) : 1
                    readonly property real hourMaxTokens: hourHistory.length > 0 ? root.maxCostTokens(hourHistory, false) : 1
                    readonly property real monthMaxTokens: monthHistory.length > 0 ? root.maxCostTokens(monthHistory, true) : 1
                    readonly property bool showChartLoading: root.isViewingHistory() ? root.costHistoryLoading : root.chartHistoryLoading
                    readonly property bool showChartError: !showChartLoading && (root.isViewingHistory() ? root.costHistoryError.length > 0 : root.chartHistoryError.length > 0)
                    readonly property string activeChartError: root.isViewingHistory() ? root.costHistoryError : root.chartHistoryError
                    readonly property bool showArchivedAggregate: !showChartLoading && !showChartError && root.isHistoryAggregateOnly()
                    readonly property bool hasInlineState: showChartLoading || showChartError || showArchivedAggregate
                    readonly property bool isEmptyChart: !hasInlineState && (
                        (root.costGraphMode === "day" && hourHistory.length === 0)
                        || (root.costGraphMode === "week" && weekHistory.length === 0)
                        || (root.costGraphMode === "month" && monthHistory.length === 0))
                    readonly property string archivedSummaryLine: {
                        if (!chartArea.showArchivedAggregate)
                            return "";
                        const match = root.activeHistoryMatch();
                        if (!match)
                            return "";
                        const tokens = Number(match.totalTokens || 0);
                        const cost = Number(match.totalCost || 0);
                        const tokText = i18n("%1 tok", Fmt.compactCount(tokens));
                        return cost > 0 ? (root.formatTooltipUsd(cost) + " · " + tokText) : tokText;
                    }
                    onHasInlineStateChanged: {
                        if (hasInlineState)
                            chartArea.clearTip();
                    }

                    property string tipText: ""
                    property string pendingTip: ""
                    property bool tipShown: false
                    property real tipX: 0
                    property real tipY: 0
                    // Identity of the bucket whose tip is click-EXPANDED with the
                    // per-model breakdown ("w:<date>" / "h:<hour>" / "m:<date>"). NOT a
                    // pin: the tip still follows hover and hides on exit — leaving the
                    // bucket (or clicking it again) collapses back to the two base lines.
                    property string expandedKey: ""
                    // The bucket the pointer is in (same keys). When the pointer jumps straight
                    // from one bar into the next, past the gap between them, Qt delivers the new
                    // bar's enter BEFORE the old bar's exit — so an exit only tears the tip down
                    // while its bucket still owns it, else it stops the timer the new bar just
                    // started and the tip never shows. Entering a bucket starts it collapsed.
                    property string hoverKey: ""
                    // The bucket currently showing a keyboard-driven tooltip (same keys as hoverKey,
                    // guarding focus-out teardown when focus moves directly between buckets).
                    property string focusKey: ""
                    // Roving Tab-stop indices: each chart contributes a single Tab stop.
                    property int weekFocusIndex: 0
                    property int hourFocusIndex: 0
                    property int monthFocusIndex: -1
                    readonly property int resolvedMonthFocusIndex: {
                        const cells = chartArea.monthHistory;
                        if (chartArea.monthFocusIndex >= 0 && chartArea.monthFocusIndex < cells.length
                                && cells[chartArea.monthFocusIndex]
                                && cells[chartArea.monthFocusIndex].inMonth === true)
                            return chartArea.monthFocusIndex;
                        for (let i = 0; i < cells.length; ++i) {
                            if (cells[i] && cells[i].inMonth === true)
                                return i;
                        }
                        return -1;
                    }

                    function clearTip() {
                        chartArea.expandedKey = "";
                        chartArea.hoverKey = "";
                        chartArea.focusKey = "";
                        chartArea.pendingTip = "";
                        chartArea.tipShown = false;
                        chartTipTimer.stop();
                        chartTipHideTimer.stop();
                    }
                    Connections {
                        target: root
                        function onCostGraphModeChanged() {
                            chartArea.clearTip();
                            chartArea.selectedHourIndex = chartArea.defaultHourIndex();
                        }
                        function onSelectedProviderChanged() {
                            chartArea.clearTip();
                            chartArea.selectedHourIndex = chartArea.defaultHourIndex();
                        }
                        function onCostHistoryDateChanged() {
                            chartArea.clearTip();
                            chartArea.selectedHourIndex = chartArea.defaultHourIndex();
                        }
                        function onCostHistoryDataChanged() {
                            chartArea.clearTip();
                            chartArea.selectedHourIndex = chartArea.defaultHourIndex();
                        }
                    }

                    // Day mode's stepper below the chart: the hour bars are too thin for a 24 px
                    // pointer target, so the stepper offers the same reading at full size.
                    property int selectedHourIndex: defaultHourIndex()
                    // Bucket text lives in the hour delegates, so the stepper asks the one at idx.
                    signal hourTipRequested(int idx, bool toggleExpanded)
                    signal hourCopyRequested(int idx)

                    // The busiest hour, else the current one.
                    function defaultHourIndex() {
                        const history = chartArea.hourHistory;
                        if (history.length === 0)
                            return -1;
                        let best = -1;
                        let bestTokens = 0;
                        for (let i = 0; i < history.length; ++i) {
                            const t = Number(history[i].tokens || 0);
                            if (t > bestTokens) {
                                bestTokens = t;
                                best = i;
                            }
                        }
                        if (best >= 0)
                            return best;
                        const nowHour = new Date().getHours();
                        for (let i = 0; i < history.length; ++i) {
                            if (Number(history[i].hour) === nowHour)
                                return i;
                        }
                        return Math.max(0, Math.min(history.length - 1, nowHour));
                    }

                    function effectiveHourIndex() {
                        if (chartArea.selectedHourIndex >= 0 && chartArea.selectedHourIndex < chartArea.hourHistory.length)
                            return chartArea.selectedHourIndex;
                        return chartArea.defaultHourIndex();
                    }

                    function selectedHourBucket() {
                        const idx = chartArea.effectiveHourIndex();
                        return idx >= 0 ? chartArea.hourHistory[idx] : null;
                    }

                    function stepHour(delta) {
                        const count = chartArea.hourHistory.length;
                        if (count <= 0)
                            return;
                        const next = ((chartArea.effectiveHourIndex() + delta) % count + count) % count;
                        chartArea.selectedHourIndex = next;
                        chartArea.hourTipRequested(next, false);
                    }

                    Timer {
                        id: chartTipTimer
                        interval: 700
                        repeat: false
                        onTriggered: {
                            chartArea.tipText = chartArea.pendingTip;
                            chartArea.tipShown = chartArea.pendingTip.length > 0;
                        }
                    }
                    Timer {
                        id: chartTipHideTimer
                        interval: 120
                        onTriggered: {
                            if (!chartTipHover.hovered
                                    && chartArea.hoverKey.length === 0
                                    && chartArea.focusKey.length === 0
                                    && !hourStepperRow.anyHovered
                                    && !hourStepperRow.anyKeyFocused) {
                                chartArea.expandedKey = "";
                                chartArea.tipShown = false;
                            }
                        }
                    }

                    function expandedBucketText(baseText, data, totalLabel) {
                        const base = String(baseText || "");
                        return base.length > 0 ? root.withModelLines(base, data, totalLabel) : "";
                    }

                    function updateBucketTipPosition(sourceItem, localX, localY) {
                        const p = sourceItem.mapToItem(chartArea, localX, localY);
                        chartArea.tipX = p.x;
                        chartArea.tipY = p.y;
                    }

                    function updateBucketTipContent(key, data, baseText, totalLabel) {
                        const base = String(baseText || "");
                        chartArea.pendingTip = (base.length > 0 && chartArea.expandedKey === key)
                            ? root.withModelLines(base, data, totalLabel) : base;
                        if (chartArea.tipShown)
                            chartArea.tipText = chartArea.pendingTip;
                    }

                    function enterBucket(sourceItem, localX, localY, key, data, baseText, totalLabel) {
                        chartArea.hoverKey = key;
                        chartArea.focusKey = "";
                        chartArea.expandedKey = "";
                        updateBucketTipPosition(sourceItem, localX, localY);
                        updateBucketTipContent(key, data, baseText, totalLabel);
                        chartTipHideTimer.stop();
                        chartTipTimer.restart();
                    }

                    function exitBucket(key) {
                        if (chartArea.hoverKey !== key)
                            return;
                        chartArea.hoverKey = "";
                        if (chartArea.focusKey !== key) {
                            chartTipTimer.stop();
                            chartTipHideTimer.restart();
                        }
                    }

                    function focusBucket(sourceItem, centerX, centerY, key, data, baseText, totalLabel) {
                        if (!costPopout.keyNavigating)
                            return;
                        chartArea.focusKey = key;
                        chartArea.hoverKey = "";
                        chartArea.expandedKey = "";
                        updateBucketTipPosition(sourceItem, centerX, centerY);
                        updateBucketTipContent(key, data, baseText, totalLabel);
                        chartTipHideTimer.stop();
                        chartTipTimer.stop();
                        chartArea.tipText = chartArea.pendingTip;
                        chartArea.tipShown = chartArea.pendingTip.length > 0;
                    }

                    function blurBucket(key) {
                        if (chartArea.focusKey !== key)
                            return;
                        chartArea.focusKey = "";
                        if (chartArea.hoverKey.length === 0 && !chartTipHover.hovered) {
                            chartArea.expandedKey = "";
                            chartTipTimer.stop();
                            chartTipHideTimer.restart();
                        }
                    }

                    function activateBucket(sourceItem, localX, localY, centerX, centerY, key, data, baseText, totalLabel) {
                        const base = String(baseText || "");
                        if (base.length === 0)
                            return;
                        chartArea.expandedKey = (chartArea.expandedKey === key) ? "" : key;
                        const fromCenter = costPopout.keyNavigating;
                        updateBucketTipPosition(sourceItem, fromCenter ? centerX : localX, fromCenter ? centerY : localY);
                        updateBucketTipContent(key, data, base, totalLabel);
                        // Reveal immediately on click or keyboard activation — no 700ms hover-rest wait.
                        chartTipTimer.stop();
                        chartTipHideTimer.stop();
                        chartArea.tipText = chartArea.pendingTip;
                        chartArea.tipShown = chartArea.pendingTip.length > 0;
                    }

                    function copyBucket(data, baseText, totalLabel) {
                        const base = String(baseText || "");
                        if (base.length > 0)
                            tokenCard.copyBucketText(root.withModelLines(base, data, totalLabel));
                    }

                    Rectangle {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        anchors.bottomMargin: root.scaledPx(root.costGraphMode === "day" ? 19 : 21)
                        height: 1
                        // Sits at the bar baseline above dayLabel (Week) and hourLabel (Day).
                        visible: !chartArea.hasInlineState && root.costGraphMode !== "month" && !chartArea.isEmptyChart
                        color: root.separatorColor(0.11)
                    }

                    Row {
                        id: barBase

                        visible: !chartArea.hasInlineState && root.costGraphMode === "week"
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        spacing: 9

                        Repeater {
                            model: chartArea.weekHistory.length
                            id: weekRepeater

                            delegate: Item {
                                id: dayColumn

                                required property int index
                                readonly property var bucket: chartArea.weekHistory[index] || ({})
                                readonly property string baseTip: index < chartArea.weekHistory.length ? root.weekDayTooltipText(bucket) : ""
                                onBaseTipChanged: {
                                    if (chartArea.hoverKey === weekBarMouse.tipKey() || chartArea.focusKey === weekBarMouse.tipKey())
                                        weekBarMouse.updateTipContent();
                                }
                                property real tokens: Number(dayColumn.bucket.tokens || 0)
                                property real usageRatio: tokens > 0 ? Math.max(0, Math.min(1, tokens / chartArea.weekMaxTokens)) : 0
                                property real barRatio: Math.max(0.025, usageRatio)

                                width: (barBase.width - barBase.spacing * 6) / 7
                                height: barBase.height

                                Text {
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.bottom: tokenBar.top
                                    anchors.bottomMargin: root.scaledPx(6)
                                    color: root.mutedTextColor(0.68)
                                    elide: Text.ElideRight
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(11)
                                    horizontalAlignment: Text.AlignHCenter
                                    textFormat: Text.PlainText
                                    text: dayColumn.tokens > 0 ? Fmt.compactCount(dayColumn.tokens) : ""
                                }

                                UsageChartBar {
                                    id: tokenBar

                                    uiRoot: root
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    anchors.bottom: dayLabel.top
                                    anchors.bottomMargin: root.scaledPx(8)
                                    width: Math.max(10, parent.width - 6)
                                    height: Math.max(5, (parent.height - root.scaledPx(44)) * dayColumn.barRatio)
                                    radius: 3
                                    tokens: dayColumn.tokens
                                    usageRatio: dayColumn.usageRatio
                                    hovered: weekBarMouse.containsMouse
                                }

                                Text {
                                    id: dayLabel

                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.bottom: parent.bottom
                                    color: root.primaryTextColor(0.82)
                                    elide: Text.ElideRight
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(11)
                                    font.weight: Font.Medium
                                    horizontalAlignment: Text.AlignHCenter
                                    textFormat: Text.PlainText
                                    text: root.shortWeekday(dayColumn.bucket.date, dayColumn.bucket.day)
                                }

                                ChartBucketMouse {
                                    id: weekBarMouse
                                    chartHost: chartArea
                                    ringRadius: 4
                                    activeFocusOnTab: dayColumn.index === Math.min(chartArea.weekFocusIndex, Math.max(0, weekRepeater.count - 1))
                                    bucketKey: "w:" + String(dayColumn.bucket.date)
                                    bucketData: dayColumn.bucket
                                    baseText: dayColumn.baseTip
                                    totalLabel: i18n("Daily total")
                                    onFocusIndexUpdated: chartArea.weekFocusIndex = dayColumn.index
                                }

                            }

                        }

                    }

                    // Day view: today broken down by local hour (24 thin bars), same
                    // visual language as the weekly bars. Empty hours render as a faint
                    // track; only every 6th hour is labelled (12a / 6a / 12p / 6p) so the
                    // axis stays legible across 24 columns. Hover reuses the shared chartTip.
                    Row {
                        id: hourBase

                        visible: !chartArea.hasInlineState && root.costGraphMode === "day"
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        spacing: 2

                        Repeater {
                            model: chartArea.hourHistory.length
                            id: hourRepeater

                            delegate: Item {
                                id: hourColumn

                                required property int index
                                readonly property var bucket: chartArea.hourHistory[index] || ({})
                                readonly property string baseTip: index < chartArea.hourHistory.length ? root.hourTooltipText(bucket) : ""
                                onBaseTipChanged: {
                                    if (chartArea.hoverKey === hourBarMouse.tipKey() || chartArea.focusKey === hourBarMouse.tipKey())
                                        hourBarMouse.updateTipContent();
                                }
                                property real tokens: Number(hourColumn.bucket.tokens || 0)
                                property int hour: Number(hourColumn.bucket.hour || 0)
                                property real usageRatio: tokens > 0 ? Math.max(0, Math.min(1, tokens / chartArea.hourMaxTokens)) : 0
                                property real barRatio: Math.max(0.02, usageRatio)
                                property bool tick: (hour % 6) === 0

                                width: (hourBase.width - hourBase.spacing * 23) / 24
                                height: hourBase.height

                                UsageChartBar {
                                    id: hourBar

                                    uiRoot: root
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    anchors.bottom: parent.bottom
                                    anchors.bottomMargin: root.scaledPx(20)
                                    width: Math.max(4, parent.width - 1)
                                    height: Math.max(3, (parent.height - root.scaledPx(30)) * hourColumn.barRatio)
                                    radius: 2
                                    tokens: hourColumn.tokens
                                    usageRatio: hourColumn.usageRatio
                                    hovered: hourBarMouse.containsMouse
                                }

                                Text {
                                    id: hourLabel

                                    anchors.horizontalCenter: parent.horizontalCenter
                                    anchors.bottom: parent.bottom
                                    anchors.bottomMargin: 2
                                    color: root.primaryTextColor(0.7)
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(11)
                                    font.weight: Font.Medium
                                    horizontalAlignment: Text.AlignHCenter
                                    // Unconstrained width centred on the column so the label can
                                    // overflow into the (blank) neighbouring columns without eliding.
                                    textFormat: Text.PlainText
                                    text: hourColumn.tick ? String(hourColumn.bucket.label || "") : ""
                                }

                                ChartBucketMouse {
                                    id: hourBarMouse
                                    chartHost: chartArea
                                    ringRadius: 3
                                    activeFocusOnTab: hourColumn.index === Math.min(chartArea.hourFocusIndex, Math.max(0, hourRepeater.count - 1))
                                    bucketKey: "h:" + String(hourColumn.bucket.hour)
                                    bucketData: hourColumn.bucket
                                    baseText: hourColumn.baseTip
                                    totalLabel: i18n("Hourly total")
                                    onFocusIndexUpdated: chartArea.hourFocusIndex = hourColumn.index
                                    onActivated: chartArea.selectedHourIndex = hourColumn.index
                                    onCopyRequested: chartArea.selectedHourIndex = hourColumn.index
                                }

                                Connections {
                                    target: chartArea
                                    function onHourTipRequested(idx, toggleExpanded) {
                                        if (idx !== hourColumn.index)
                                            return;
                                        const key = hourBarMouse.tipKey();
                                        chartArea.expandedKey = (toggleExpanded && chartArea.expandedKey !== key) ? key : "";
                                        chartArea.hoverKey = "";
                                        hourBarMouse.updateTipPosition(true);
                                        hourBarMouse.updateTipContent();
                                        chartTipHideTimer.stop();
                                        chartTipTimer.stop();
                                        chartArea.tipText = chartArea.pendingTip;
                                        chartArea.tipShown = chartArea.pendingTip.length > 0;
                                    }
                                    function onHourCopyRequested(idx) {
                                        if (idx === hourColumn.index)
                                            hourBarMouse.copyRequested();
                                    }
                                }

                            }

                        }

                    }

                    Item {
                        id: monthView

                        visible: !chartArea.hasInlineState && root.costGraphMode === "month"
                        anchors.fill: parent

                        Row {
                            id: monthWeekdayHeader

                            visible: !chartArea.isEmptyChart
                            anchors.top: parent.top
                            anchors.horizontalCenter: parent.horizontalCenter
                            width: monthCalendar.width
                            height: root.costMonthHeaderHeight
                            spacing: monthCalendar.columnSpacing

                            Repeater {
                                model: (costPopout.visible && root.costGraphMode === "month") ? [Locale.Sunday, Locale.Monday, Locale.Tuesday, Locale.Wednesday, Locale.Thursday, Locale.Friday, Locale.Saturday] : []

                                delegate: Text {
                                    required property int modelData

                                    width: monthCalendar.cellW
                                    height: monthWeekdayHeader.height
                                    color: root.mutedTextColor(0.56)
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(10)
                                    font.weight: Font.Medium
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    textFormat: Text.PlainText
                                    text: Qt.locale().dayName(modelData, Locale.NarrowFormat)
                                }
                            }
                        }

                        Item {
                            id: monthGridHolder

                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: monthWeekdayHeader.bottom
                            anchors.bottom: parent.bottom
                            anchors.topMargin: 5
                            anchors.bottomMargin: 5

                            Grid {
                                id: monthCalendar

                                // Fill the holder's full width across 7 columns so the calendar spans
                                // the card instead of leaving side gaps, while cell height fills the 6
                                // rows.
                                readonly property real cellH: (parent.height - rowSpacing * 5) / 6
                                // widthFill = cell width that fully fills the holder across 7 columns.
                                // fillFraction tunes how much of that width to use: 1.0 = edge-to-edge
                                // (looked a smidge too wide), lower leaves a centered side margin.
                                readonly property real widthFill: (parent.width - columnSpacing * 6) / 7
                                readonly property real fillFraction: 0.96
                                readonly property real cellW: widthFill * fillFraction

                                anchors.centerIn: parent
                                width: cellW * 7 + columnSpacing * 6
                                height: cellH * 6 + rowSpacing * 5
                                columns: 7
                                columnSpacing: 5
                                rowSpacing: 5

                                Repeater {
                                    model: chartArea.monthHistory.length

                                    delegate: Item {
                                        id: monthCell

                                        required property int index
                                        readonly property var bucket: chartArea.monthHistory[index] || ({})
                                        readonly property string baseTip: index < chartArea.monthHistory.length ? root.monthCellTooltipText(bucket) : ""
                                        readonly property bool isToday: root.monthCellIsToday(bucket)
                                        // Hover lift: brighten the in-month cell a touch so it reads
                                        // as clickable. Out-of-month padding cells stay at 0 opacity
                                        // (transparent colour) — the bump can't reveal them.
                                        readonly property real fillOpacity: Math.min(1, root.monthCellOpacity(bucket, chartArea.monthMaxTokens) + (monthCellMouse.containsMouse && monthCell.bucket.inMonth === true ? 0.12 : 0))
                                        onBaseTipChanged: {
                                            if (chartArea.hoverKey === monthCellMouse.tipKey() || chartArea.focusKey === monthCellMouse.tipKey())
                                                monthCellMouse.updateTipContent();
                                        }

                                        width: monthCalendar.cellW
                                        height: monthCalendar.cellH

                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 3
                                            color: root.monthCellColor(monthCell.bucket)
                                            opacity: monthCell.fillOpacity
                                        }

                                        Text {
                                            anchors.centerIn: parent
                                            visible: monthCell.bucket.inMonth === true
                                            color: root.monthCellTextColor(monthCell.bucket, monthCell.fillOpacity)
                                            font.family: root.uiFont
                                            font.pixelSize: root.scaledPx(10)
                                            font.weight: monthCell.isToday ? Font.Medium : Font.Normal
                                            horizontalAlignment: Text.AlignHCenter
                                            verticalAlignment: Text.AlignVCenter
                                            textFormat: Text.PlainText
                                            text: root.monthCellDayText(monthCell.bucket)
                                        }

                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 3
                                            visible: monthCell.isToday
                                            color: "transparent"
                                            border.width: 1.5
                                            border.color: root.primaryTextColor(0.92)
                                        }

                                        ChartBucketMouse {
                                            id: monthCellMouse
                                            readonly property bool inMonthCell: Boolean(monthCell.bucket && monthCell.bucket.inMonth === true)
                                            chartHost: chartArea
                                            gridColumns: 7
                                            ringRadius: 3
                                            // Only the real month days are interactive; blank padding
                                            // cells stay disabled and out of keyboard/screen-reader reach.
                                            interactive: inMonthCell
                                            activeFocusOnTab: inMonthCell && monthCell.index === chartArea.resolvedMonthFocusIndex
                                            bucketKey: "m:" + String(monthCell.bucket.date)
                                            bucketData: monthCell.bucket
                                            baseText: monthCell.baseTip
                                            totalLabel: i18n("Daily total")
                                            onFocusIndexUpdated: chartArea.monthFocusIndex = monthCell.index
                                        }
                                    }

                                }

                            }

                        }

                    }

                    Text {
                        id: emptyChartText

                        visible: chartArea.isEmptyChart
                        anchors.centerIn: parent
                        width: Math.max(0, parent.width - 24)
                        color: root.mutedTextColor(0.68)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(12)
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                        text: root.costGraphMode === "day"
                            ? i18n("No hourly usage recorded yet")
                            : (root.costGraphMode === "week"
                                ? i18n("No usage recorded in the last 7 days")
                                : i18n("No usage recorded this month"))
                    }

                    // Mutually exclusive inline overlays for chart loading, errors,
                    // and archived aggregate-only periods (no per-bucket breakdown).
                    Rectangle {
                        id: historyLoadingOverlay

                        visible: chartArea.showChartLoading
                        anchors.fill: parent
                        radius: 8
                        color: root.overlayColor(0.03)
                        border.width: 1
                        border.color: root.overlayColor(0.08)

                        ColumnLayout {
                            anchors.centerIn: parent
                            width: Math.max(0, parent.width - 24)
                            spacing: 8

                            Rectangle {
                                id: historyLoadingDot

                                readonly property bool pulseActive: costPopout.visible
                                    && historyLoadingOverlay.visible
                                    && Kirigami.Units.longDuration > 0
                                    && (!root || !root.warningPulseEnabledValue || root.warningPulseEnabledValue())

                                Layout.alignment: Qt.AlignHCenter
                                width: 8
                                height: 8
                                radius: 4
                                opacity: 1.0
                                color: root.accentColor()

                                SequentialAnimation on opacity {
                                    running: historyLoadingDot.pulseActive
                                    loops: Animation.Infinite

                                    onRunningChanged: {
                                        if (!running)
                                            historyLoadingDot.opacity = 1.0;
                                    }

                                    NumberAnimation { from: 0.35; to: 1.0; duration: 550; easing.type: Easing.InOutSine }
                                    NumberAnimation { from: 1.0; to: 0.35; duration: 550; easing.type: Easing.InOutSine }
                                }
                            }

                            Text {
                                id: historyLoadingLabel

                                Layout.fillWidth: true
                                color: root.mutedTextColor(0.76)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: Font.Medium
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                                textFormat: Text.PlainText
                                text: root.isViewingHistory() ? i18n("Loading historical usage…") : i18n("Loading chart data…")
                            }
                        }
                    }

                    Rectangle {
                        id: historyErrorOverlay

                        visible: chartArea.showChartError
                        anchors.fill: parent
                        radius: 8
                        color: root.overlayColor(0.03)
                        border.width: 1
                        border.color: root.overlayColor(0.1)

                        ColumnLayout {
                            anchors.centerIn: parent
                            width: Math.max(0, parent.width - 24)
                            spacing: 10

                            Text {
                                id: historyErrorText

                                Layout.fillWidth: true
                                Layout.maximumHeight: Math.max(root.scaledPx(24), chartArea.height - root.scaledPx(54))
                                color: root.primaryTextColor(0.88)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                lineHeight: 1.3
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                                elide: Text.ElideRight
                                maximumLineCount: 4
                                textFormat: Text.PlainText
                                text: chartArea.activeChartError
                            }

                            Rectangle {
                                id: retryHistoryButton

                                Layout.alignment: Qt.AlignHCenter
                                Layout.preferredWidth: Math.max(root.scaledPx(68), Math.ceil(retryHistoryLabel.implicitWidth) + 20)
                                Layout.preferredHeight: root.scaledPx(26)
                                radius: 6
                                color: retryHistoryMouse.containsMouse ? root.overlayColor(0.16) : root.buttonFillColor(0.08)
                                border.width: 1
                                border.color: root.overlayColor(0.2)

                                Text {
                                    id: retryHistoryLabel

                                    anchors.centerIn: parent
                                    color: root.primaryTextColor(0.92)
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(11)
                                    font.weight: Font.Medium
                                    text: i18n("Retry")
                                }

                                ActivateArea {
                                    id: retryHistoryMouse

                                    anchors.fill: parent
                                    ringRadius: 6
                                    focusFallback: prevPeriodButton.focusTarget
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    Accessible.role: Accessible.Button
                                    Accessible.name: i18n("Retry")
                                    Accessible.description: root.isViewingHistory() ? i18n("Retry loading historical token usage") : i18n("Retry loading live chart data")
                                    onActivated: root.isViewingHistory() ? root.retryCostHistory() : root.retryChartHistory()
                                }
                            }
                        }
                    }

                    Rectangle {
                        id: historyArchivedOverlay

                        visible: chartArea.showArchivedAggregate
                        anchors.fill: parent
                        radius: 8
                        color: root.overlayColor(0.03)
                        border.width: 1
                        border.color: root.overlayColor(0.1)

                        ColumnLayout {
                            anchors.centerIn: parent
                            width: Math.max(0, parent.width - 28)
                            spacing: 5

                            Text {
                                id: historyArchivedTitle

                                Layout.fillWidth: true
                                color: root.primaryTextColor(0.92)
                                font.family: root.displayFont
                                font.pixelSize: root.scaledPx(12)
                                font.weight: Font.DemiBold
                                horizontalAlignment: Text.AlignHCenter
                                text: i18n("Archived summary")
                            }

                            Text {
                                id: historyArchivedTotals

                                Layout.fillWidth: true
                                visible: chartArea.archivedSummaryLine.length > 0
                                color: root.primaryTextColor(0.84)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                font.weight: Font.Medium
                                horizontalAlignment: Text.AlignHCenter
                                textFormat: Text.PlainText
                                text: chartArea.archivedSummaryLine
                            }

                            Text {
                                id: historyArchivedNote

                                Layout.fillWidth: true
                                color: root.mutedTextColor(0.68)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                lineHeight: 1.3
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                                textFormat: Text.PlainText
                                text: root.costGraphMode === "day"
                                    ? i18n("Hourly breakdown is unavailable for this archived period.")
                                    : i18n("Daily breakdown is unavailable for this archived period.")
                            }
                        }
                    }

                    // Measures unwrapped tip width so chartTip can cap width and wrap
                    // chartTipLabel without a width <-> implicitWidth binding loop.
                    Text {
                        id: chartTipMeasure

                        visible: false
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(11)
                        lineHeight: 1.25
                        textFormat: Text.PlainText
                        text: chartArea.tipText
                    }

                    Rectangle {
                        id: chartTip

                        // Smooth fade + subtle grow-in on reveal (and fade-out on leave),
                        // driven by tipShown. visible tracks opacity so the fade-out renders.
                        visible: opacity > 0
                        opacity: chartArea.tipShown ? 1 : 0
                        scale: chartArea.tipShown ? 1 : 0.92
                        z: 50
                        radius: 5
                        color: root.tone(Qt.rgba(0.1, 0.11, 0.13, 0.96), "#ffffff")
                        border.width: 1
                        border.color: root.separatorColor(0.18)
                        width: Math.min(Math.max(0, chartArea.width + 20), chartTipMeasure.implicitWidth + 16)
                        height: chartTipLabel.implicitHeight + 10
                        // Follow the pointer (right-of-cursor on the chart's left half,
                        // left-of-cursor on the right half, so the edge days stay visible),
                        // but BACKSTOP-clamp to the popout window — the chart plus the card's
                        // ~12px side margins — so a tip can never be cut off at the window
                        // edge (it "only shows where the popout is" and clips otherwise). The
                        // two-line tips are narrow enough that this clamp almost never engages,
                        // so it keeps the smooth following. Vertically it sits above the
                        // cursor, dropping below near the top.
                        x: Math.max(-10, Math.min(chartArea.width - width + 10,
                               (chartArea.tipX < chartArea.width / 2)
                               ? chartArea.tipX + 12
                               : chartArea.tipX - 12 - width))
                        // Click-expanded tips grow taller with the per-model lines, so the
                        // vertical position gets the same backstop clamp as x — a breakdown
                        // opened near the chart bottom must not run past the popout edge.
                        y: Math.max(-6, Math.min(chartArea.height - height + 10,
                               (chartArea.tipY - height - 8 >= 0)
                               ? chartArea.tipY - height - 8
                               : chartArea.tipY + 14))

                        Behavior on opacity {
                            NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                        }

                        Behavior on scale {
                            NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
                        }

                        HoverHandler {
                            id: chartTipHover
                            enabled: chartArea.tipShown
                            onHoveredChanged: {
                                if (hovered) {
                                    chartTipHideTimer.stop();
                                } else if (chartArea.hoverKey.length === 0
                                        && chartArea.focusKey.length === 0
                                        && !hourStepperRow.anyHovered
                                        && !hourStepperRow.anyKeyFocused) {
                                    chartTipHideTimer.restart();
                                }
                            }
                        }

                        Text {
                            id: chartTipLabel

                            anchors.centerIn: parent
                            width: Math.max(0, chartTip.width - 16)
                            wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                            color: root.primaryTextColor(0.95)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            // Two-line tips (date + total) stay centred; once the per-model
                            // rows are appended the ragged list reads better left-aligned.
                            horizontalAlignment: chartArea.tipText.split("\n").length > 2
                                                 ? Text.AlignLeft : Text.AlignHCenter
                            lineHeight: 1.25
                            textFormat: Text.PlainText
                            text: chartArea.tipText
                        }

                    }

                }

                // 24 px targets for Day mode's thin hour bars (WCAG 2.5.8).
                RowLayout {
                    id: hourStepperRow

                    readonly property bool hasHours: !chartArea.hasInlineState && chartArea.hourHistory.length > 0
                    readonly property var activeBucket: chartArea.selectedHourBucket()
                    readonly property string activeHourLabel: (hasHours && activeBucket)
                        ? root.formatHourLong(activeBucket.hour)
                        : i18n("No hourly data")
                    readonly property bool activeHourExpanded: hourStepperRow.hasHours
                        && Boolean(hourStepperRow.activeBucket)
                        && chartArea.expandedKey === ("h:" + String(hourStepperRow.activeBucket.hour))
                    readonly property bool anyHovered: prevHourButton.hovered
                        || inspectHourButton.hovered
                        || nextHourButton.hovered
                        || copyHourButton.hovered
                    readonly property bool anyKeyFocused: costPopout.keyNavigating
                        && (prevHourButton.controlFocused
                            || inspectHourButton.controlFocused
                            || nextHourButton.controlFocused
                            || copyHourButton.controlFocused)
                    readonly property bool anyTipActive: prevHourTip.visible || prevHourTip.shouldShow
                        || inspectHourTip.visible || inspectHourTip.shouldShow
                        || nextHourTip.visible || nextHourTip.shouldShow
                        || copyHourTip.visible || copyHourTip.shouldShow

                    function scheduleTipHideIfIdle() {
                        if (chartArea.hoverKey.length === 0
                                && chartArea.focusKey.length === 0
                                && !chartTipHover.hovered
                                && !hourStepperRow.anyHovered
                                && !hourStepperRow.anyKeyFocused) {
                            chartTipHideTimer.restart();
                        }
                    }

                    function dismissTips() {
                        if (prevHourTip.visible || prevHourTip.shouldShow)
                            prevHourTip.dismiss();
                        if (inspectHourTip.visible || inspectHourTip.shouldShow)
                            inspectHourTip.dismiss();
                        if (nextHourTip.visible || nextHourTip.shouldShow)
                            nextHourTip.dismiss();
                        if (copyHourTip.visible || copyHourTip.shouldShow)
                            copyHourTip.dismiss();
                    }

                    visible: root.costGraphMode === "day"
                    Layout.fillWidth: true
                    Layout.preferredHeight: root.costHourControlHeight  // mirrored in drawerHeightFor()
                    spacing: 6

                    CostControlButton {
                        id: prevHourButton

                        uiRoot: root
                        label: "‹"
                        active: hourStepperRow.hasHours
                        fontSize: 13
                        fontWeight: Font.DemiBold
                        accessibleName: i18n("Previous hour")
                        accessibleDescription: i18n("Inspect the previous hour")
                        onEntered: chartTipHideTimer.stop()
                        onExited: hourStepperRow.scheduleTipHideIfIdle()
                        onControlFocusedChanged: {
                            if (controlFocused) {
                                if (costPopout.keyNavigating)
                                    chartTipHideTimer.stop();
                            } else {
                                hourStepperRow.scheduleTipHideIfIdle();
                            }
                        }
                        onActivated: {
                            prevHourTip.dismiss();
                            chartArea.stepHour(-1);
                        }

                        PlainToolTip {
                            id: prevHourTip
                            parent: prevHourButton
                            delay: 450
                            text: i18n("Previous hour")
                            coordinator: costPopout.tooltipCoordinator
                            triggerHovered: prevHourButton.hovered
                            triggerFocused: costPopout.keyNavigating && prevHourButton.controlFocused
                            enabledCondition: hourStepperRow.hasHours
                        }
                    }

                    CostControlButton {
                        id: inspectHourButton

                        uiRoot: root
                        Layout.fillWidth: true
                        Layout.minimumWidth: root.scaledPx(24)
                        minButtonWidth: 120
                        label: hourStepperRow.activeHourLabel
                        active: hourStepperRow.hasHours
                        elideLabel: true
                        accessibleName: hourStepperRow.hasHours
                            ? i18n("Inspect %1 breakdown", hourStepperRow.activeHourLabel)
                            : i18n("No hourly data")
                        accessibleDescription: i18n("Toggle the per-model breakdown for the selected hour")
                        toggleable: hourStepperRow.hasHours
                        checked: hourStepperRow.activeHourExpanded
                        onEntered: chartTipHideTimer.stop()
                        onExited: hourStepperRow.scheduleTipHideIfIdle()
                        onControlFocusedChanged: {
                            if (controlFocused) {
                                if (costPopout.keyNavigating)
                                    chartTipHideTimer.stop();
                            } else {
                                hourStepperRow.scheduleTipHideIfIdle();
                            }
                        }
                        onActivated: {
                            inspectHourTip.dismiss();
                            chartArea.hourTipRequested(chartArea.effectiveHourIndex(), true);
                        }

                        PlainToolTip {
                            id: inspectHourTip
                            parent: inspectHourButton
                            delay: 450
                            text: i18n("Inspect %1 breakdown", hourStepperRow.activeHourLabel)
                            coordinator: costPopout.tooltipCoordinator
                            triggerHovered: inspectHourButton.hovered
                            triggerFocused: costPopout.keyNavigating && inspectHourButton.controlFocused
                            enabledCondition: hourStepperRow.hasHours
                        }
                    }

                    CostControlButton {
                        id: nextHourButton

                        uiRoot: root
                        label: "›"
                        active: hourStepperRow.hasHours
                        fontSize: 13
                        fontWeight: Font.DemiBold
                        accessibleName: i18n("Next hour")
                        accessibleDescription: i18n("Inspect the next hour")
                        onEntered: chartTipHideTimer.stop()
                        onExited: hourStepperRow.scheduleTipHideIfIdle()
                        onControlFocusedChanged: {
                            if (controlFocused) {
                                if (costPopout.keyNavigating)
                                    chartTipHideTimer.stop();
                            } else {
                                hourStepperRow.scheduleTipHideIfIdle();
                            }
                        }
                        onActivated: {
                            nextHourTip.dismiss();
                            chartArea.stepHour(1);
                        }

                        PlainToolTip {
                            id: nextHourTip
                            parent: nextHourButton
                            delay: 450
                            text: i18n("Next hour")
                            coordinator: costPopout.tooltipCoordinator
                            triggerHovered: nextHourButton.hovered
                            triggerFocused: costPopout.keyNavigating && nextHourButton.controlFocused
                            enabledCondition: hourStepperRow.hasHours
                        }
                    }

                    CostControlButton {
                        id: copyHourButton

                        uiRoot: root
                        label: "⧉"
                        active: hourStepperRow.hasHours
                        fontSize: 12
                        accessibleName: i18n("Copy hourly breakdown")
                        accessibleDescription: i18n("Copy the selected hour usage breakdown to the clipboard")
                        onEntered: chartTipHideTimer.stop()
                        onExited: hourStepperRow.scheduleTipHideIfIdle()
                        onControlFocusedChanged: {
                            if (controlFocused) {
                                if (costPopout.keyNavigating)
                                    chartTipHideTimer.stop();
                            } else {
                                hourStepperRow.scheduleTipHideIfIdle();
                            }
                        }
                        onActivated: {
                            copyHourTip.dismiss();
                            chartArea.hourCopyRequested(chartArea.effectiveHourIndex());
                        }

                        PlainToolTip {
                            id: copyHourTip
                            parent: copyHourButton
                            delay: 450
                            text: i18n("Copy hourly breakdown")
                            coordinator: costPopout.tooltipCoordinator
                            triggerHovered: copyHourButton.hovered
                            triggerFocused: costPopout.keyNavigating && copyHourButton.controlFocused
                            enabledCondition: hourStepperRow.hasHours
                        }
                    }
                }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 1
                color: root.separatorColor(0.12)
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: root.costFooterSpacing

                ColumnLayout {
                    id: liveFooterSection

                    Layout.fillWidth: true
                    spacing: root.costFooterSpacing
                    visible: !root.isViewingHistory()

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costSummaryRowHeight
                        spacing: 10

                        Text {
                            Layout.minimumWidth: root.scaledPx(64)
                            Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))
                            Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.52)
                            color: root.mutedTextColor(0.68)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            text: i18n("Today")
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.minimumWidth: root.scaledPx(80)
                            color: root.primaryTextColor(0.92)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(13)
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: costPopout.visible ? root.todayCostValue(tokenCard.activeCostSummary) : ""
                        }

                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costSummaryRowHeight
                        spacing: 10

                        Text {
                            Layout.minimumWidth: root.scaledPx(64)
                            Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))
                            Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.52)
                            color: root.mutedTextColor(0.68)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            text: i18n("Last 7 days")
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.minimumWidth: root.scaledPx(80)
                            color: root.primaryTextColor(0.86)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(13)
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: costPopout.visible ? root.weekCostValue(tokenCard.activeCostSummary) : ""
                        }

                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costSummaryRowHeight
                        spacing: 10

                        Text {
                            Layout.minimumWidth: root.scaledPx(64)
                            Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))
                            Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.52)
                            color: root.mutedTextColor(0.68)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            text: i18n("Last 30 days")
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.minimumWidth: root.scaledPx(80)
                            color: root.primaryTextColor(0.8)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(13)
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: costPopout.visible ? root.monthCostValue(tokenCard.activeCostSummary) : ""
                        }

                    }

                    // Active 5h block: live spend, token volume, countdown, progress bar, hourly burn & projection.
                    ColumnLayout {
                        id: activeBlockSection

                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costActiveBlockRowHeight  // mirrored in drawerHeightFor()
                        spacing: root.scaledPx(4)
                        visible: costPopout.visible && root.hasActiveBlock(tokenCard.activeCostSummary)

                        RowLayout {
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(18)
                            spacing: 8

                            Text {
                                Layout.minimumWidth: root.scaledPx(64)
                                Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))
                                Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.44)
                                color: root.mutedTextColor(0.68)
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                text: i18n("Active 5h block")
                            }

                            Text {
                                Layout.fillWidth: true
                                Layout.minimumWidth: root.scaledPx(80)
                                color: root.primaryTextColor(0.92)
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(12)
                                font.weight: Font.Medium
                                horizontalAlignment: Text.AlignRight
                                textFormat: Text.PlainText
                                text: activeBlockSection.visible ? root.activeBlockValueText(tokenCard.activeCostSummary.activeBlock) : ""
                            }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(5)
                            radius: root.scaledPx(5) / 2
                            color: root.separatorColor(0.14)
                            clip: true

                            Rectangle {
                                anchors.left: parent.left
                                anchors.top: parent.top
                                anchors.bottom: parent.bottom
                                width: Math.round(parent.width * (activeBlockSection.visible ? root.activeBlockProgress(tokenCard.activeCostSummary.activeBlock) : 0))
                                radius: parent.radius
                                color: root.accentColor()
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.preferredHeight: root.scaledPx(16)
                            color: costPopout.visible ? root.accentTextColor() : root.primaryTextColor(0.86)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: activeBlockSection.visible ? root.activeBlockBurnText(tokenCard.activeCostSummary.activeBlock) : ""
                        }
                    }

                    // Burn rate: trailing-7-day average $/day + projected month at that rate.
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costBurnRowHeight  // mirrored in drawerHeightFor()
                        spacing: 10
                        visible: costPopout.visible && Number(tokenCard.activeCostSummary.burnRatePerDay || 0) > 0

                        Text {
                            Layout.minimumWidth: root.scaledPx(64)
                            Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))
                            Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.52)
                            color: root.mutedTextColor(0.68)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            text: i18n("Burn rate")
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.minimumWidth: root.scaledPx(80)
                            color: costPopout.visible ? root.accentTextColor() : root.primaryTextColor(0.86)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(13)
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: {
                                if (!costPopout.visible)
                                    return "";
                                const c = tokenCard.activeCostSummary;
                                return i18n("%1/day · ~%2/mo",
                                    root.compactUsd(Number(c.burnRatePerDay || 0)),
                                    root.compactUsd(Number(c.projectedMonthlyCost || 0)));
                            }
                        }

                    }

                    // Budget pace: calendar-month All-AI projection vs budget with reserved-width status cue and keyboard-focusable breakdown tooltip.
                    Item {
                        id: budgetPaceRow

                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costBudgetPaceRowHeight  // mirrored in drawerHeightFor()
                        visible: root.monthlyBudgetValue() > 0

                        Rectangle {
                            anchors.fill: parent
                            anchors.leftMargin: -4
                            anchors.rightMargin: -4
                            radius: 5
                            color: budgetPaceMouse.containsMouse ? root.overlayColor(0.08) : "transparent"
                        }

                        RowLayout {
                            anchors.fill: parent
                            spacing: 6

                            Text {
                                Layout.minimumWidth: root.scaledPx(64)
                                Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))
                                Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.52)
                                Layout.alignment: Qt.AlignVCenter
                                color: root.mutedTextColor(0.68)
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                text: i18n("Budget pace")
                            }

                            Text {
                                id: budgetPaceValue
                                Layout.fillWidth: true
                                Layout.minimumWidth: root.scaledPx(80)
                                Layout.alignment: Qt.AlignVCenter
                                color: {
                                    if (!costPopout.visible)
                                        return root.primaryTextColor(0.86);
                                    const status = root.budgetPaceStatus();
                                    if (status === "over")
                                        return root.tone("#e88358", "#a63c0c");
                                    if (status === "near")
                                        return root.warningColor();
                                    return root.primaryTextColor(0.86);
                                }
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(13)
                                horizontalAlignment: Text.AlignRight
                                textFormat: Text.PlainText
                                text: costPopout.visible ? root.budgetPaceText() : ""
                            }

                            Rectangle {
                                id: budgetPaceStatusBadge

                                readonly property string paceStatus: costPopout.visible ? root.budgetPaceStatus() : "normal"

                                visible: costPopout.visible && budgetPaceStatusLabel.text.length > 0
                                Layout.fillWidth: false
                                Layout.minimumWidth: implicitWidth
                                Layout.preferredWidth: implicitWidth
                                Layout.alignment: Qt.AlignVCenter
                                implicitWidth: Math.ceil(budgetPaceStatusLabel.implicitWidth) + root.scaledPx(10)
                                implicitHeight: root.scaledPx(16)
                                radius: 4
                                color: budgetPaceStatusBadge.paceStatus === "over"
                                    ? Qt.rgba(232 / 255, 131 / 255, 88 / 255, 0.18)
                                    : Qt.rgba(224 / 255, 162 / 255, 60 / 255, 0.18)
                                border.width: 1
                                border.color: budgetPaceStatusBadge.paceStatus === "over"
                                    ? Qt.rgba(232 / 255, 131 / 255, 88 / 255, 0.45)
                                    : Qt.rgba(224 / 255, 162 / 255, 60 / 255, 0.45)

                                Text {
                                    id: budgetPaceStatusLabel
                                    anchors.centerIn: parent
                                    color: budgetPaceStatusBadge.paceStatus === "over" ? root.tone("#e88358", "#a63c0c") : root.warningColor()
                                    font.family: root.uiFont
                                    font.pixelSize: root.scaledPx(10)
                                    font.weight: Font.DemiBold
                                    textFormat: Text.PlainText
                                    text: costPopout.visible ? root.budgetPaceStatusText() : ""
                                    Accessible.ignored: true
                                }
                            }
                        }

                        PlainToolTip {
                            id: budgetPaceTip
                            parent: budgetPaceRow
                            delay: 300
                            text: costPopout.visible ? root.budgetPaceTooltipText() : ""
                            coordinator: costPopout.tooltipCoordinator
                            enabledCondition: budgetPaceRow.visible && budgetPaceTip.text.length > 0
                            triggerHovered: budgetPaceMouse.containsMouse
                            triggerFocused: budgetPaceMouse.keyboardFocused
                        }

                        ActivateArea {
                            id: budgetPaceMouse
                            keyNavHost: costPopout
                            stepWithArrows: false
                            ringRadius: 5
                            ringColor: root.accentColor()
                            anchors.fill: parent
                            anchors.leftMargin: -4
                            anchors.rightMargin: -4
                            enabled: budgetPaceRow.visible && budgetPaceValue.text.length > 0
                            hoverEnabled: true
                            idleCursorShape: Qt.ArrowCursor
                            focusOnPress: false
                            keyboardOnlyRing: true
                            Accessible.role: Accessible.StaticText
                            Accessible.name: {
                                if (!costPopout.visible)
                                    return i18n("Budget pace");
                                const statusText = root.budgetPaceStatusText();
                                if (statusText.length > 0)
                                    return i18n("Budget pace: %1, %2", budgetPaceValue.text, statusText);
                                return i18n("Budget pace: %1", budgetPaceValue.text);
                            }
                            Accessible.description: costPopout.visible ? budgetPaceTip.text.replace(/\n/g, ". ") : ""
                        }
                    }

                    // Usage by type (uncached input, output, cache reads, cache writes) for the
                    // window the Day / Week / Month switch shows.
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.topMargin: 3
                        Layout.preferredHeight: 1
                        color: root.separatorColor(0.1)
                        visible: tokenCard.typeRows.length > 0
                    }

                    AccessibleHeading {
                        Layout.fillWidth: true
                        color: root.mutedTextColor(0.55)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        font.weight: Font.DemiBold
                        text: root.costTypePeriod() === "today"
                            ? i18n("BY TYPE · TODAY")
                            : (root.costTypePeriod() === "7d"
                                ? i18n("BY TYPE · 7 DAYS")
                                : i18n("BY TYPE · 30 DAYS"))
                        visible: tokenCard.typeRows.length > 0
                    }

                    Repeater {
                        model: tokenCard.typeRows.length

                        delegate: RowLayout {
                            id: typeRow

                            required property int index
                            readonly property var row: tokenCard.typeRows[index] || ({})

                            Layout.fillWidth: true
                            Layout.preferredHeight: root.costTypeRowHeight  // mirrored in drawerHeightFor()
                            spacing: 10

                            Text {
                                Layout.fillWidth: true
                                color: root.primaryTextColor(0.86)
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                textFormat: Text.PlainText
                                text: root.costTypeLabel(typeRow.row.kind)
                            }

                            Text {
                                color: root.mutedTextColor(0.72)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                horizontalAlignment: Text.AlignRight
                                textFormat: Text.PlainText
                                text: root.compactUsd(Number(typeRow.row.cost || 0)) + " · "
                                    + i18n("%1 tok", Fmt.compactCount(Number(typeRow.row.tokens || 0)))
                            }
                        }
                    }

                }

                ColumnLayout {
                    id: historyFooterSection

                    Layout.fillWidth: true
                    spacing: root.costFooterSpacing
                    visible: root.isViewingHistory()

                    RowLayout {
                        id: historySummaryRow

                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costSummaryRowHeight  // mirrored in drawerHeightFor()
                        spacing: 10

                        Text {
                            Layout.minimumWidth: root.scaledPx(64)
                            Layout.preferredWidth: Math.max(root.scaledPx(82), Math.ceil(implicitWidth))
                            Layout.maximumWidth: Math.round((root.drawerWidth - 24) * 0.52)
                            color: root.mutedTextColor(0.68)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(11)
                            textFormat: Text.PlainText
                            text: root.costHistoryPeriodLabel()
                        }

                        Text {
                            Layout.fillWidth: true
                            Layout.minimumWidth: root.scaledPx(80)
                            color: root.primaryTextColor(0.92)
                            elide: Text.ElideRight
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(13)
                            horizontalAlignment: Text.AlignRight
                            textFormat: Text.PlainText
                            text: root.costHistorySummaryValue()
                        }

                    }

                    Text {
                        id: historyProvenanceNote

                        readonly property string noteText: root.costHistoryProvenanceNote()

                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costHistoryNoteHeight  // mirrored in drawerHeightFor()
                        color: root.mutedTextColor(0.55)
                        elide: Text.ElideRight
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        textFormat: Text.PlainText
                        text: noteText
                        visible: noteText.length > 0
                    }

                }

                // Breakdown attribution (Models | Projects | Sessions for live periods;
                // top models scoped to the selected historical period when viewing history).
                Rectangle {
                    Layout.fillWidth: true
                    Layout.topMargin: 3
                    Layout.preferredHeight: 1
                    color: root.separatorColor(0.1)
                    visible: tokenCard.modelRows.length > 0
                }

                Flow {
                    id: breakdownHeaderRow

                    Accessible.role: Accessible.PageTabList
                    Accessible.name: i18n("Cost breakdown")

                    readonly property real tabsRowWidth: {
                        let w = 0;
                        let count = 0;
                        if (breakdownModelsTab.visible) {
                            w += breakdownModelsTab.width;
                            count += 1;
                        }
                        if (breakdownProjectsTab.visible) {
                            w += breakdownProjectsTab.width;
                            count += 1;
                        }
                        if (breakdownSessionsTab.visible) {
                            w += breakdownSessionsTab.width;
                            count += 1;
                        }
                        return w + Math.max(0, count - 1) * breakdownHeaderRow.spacing;
                    }

                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(root.costModelHeaderHeight, implicitHeight)  // mirrored in drawerHeightFor()
                    spacing: 4
                    visible: tokenCard.modelRows.length > 0

                    AccessibleHeading {
                        width: breakdownHeaderRow.width
                        height: root.costModelHeaderHeight
                        verticalAlignment: Text.AlignVCenter
                        color: root.mutedTextColor(0.55)
                        elide: Text.ElideRight
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        font.weight: Font.DemiBold
                        text: root.costModelBreakdownHeader()
                        visible: root.isViewingHistory()
                    }

                    Rectangle {
                        id: breakdownModelsTab

                        readonly property bool selected: tokenCard.activeBreakdownTab === "models"

                        visible: !root.isViewingHistory()
                        height: root.costModelHeaderHeight
                        width: Math.min(breakdownHeaderRow.width, Math.max(root.minPointerTargetSize, breakdownModelsLabel.implicitWidth + 10))
                        radius: 4
                        color: selected ? root.selectedFillColor(0.16) : (breakdownModelsMouse.containsMouse ? root.overlayColor(0.09) : "transparent")

                        Text {
                            id: breakdownModelsLabel
                            anchors.centerIn: parent
                            width: Math.min(implicitWidth, Math.max(0, parent.width - 8))
                            elide: Text.ElideRight
                            color: parent.selected ? root.primaryTextColor(0.94) : root.mutedTextColor(0.6)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(10)
                            font.weight: parent.selected ? Font.DemiBold : Font.Medium
                            textFormat: Text.PlainText
                            text: i18n("Models")
                        }

                        AccessibleTabButton {
                            id: breakdownModelsMouse
                            anchors.fill: parent
                            ringRadius: 4
                            selected: parent.selected
                            accessibleName: i18n("Models")
                            accessibleDescription: i18n("Show top models")
                            onActivated: root.costBreakdownTab = "models"
                        }
                    }

                    Rectangle {
                        id: breakdownProjectsTab

                        readonly property bool selected: tokenCard.activeBreakdownTab === "projects"

                        visible: tokenCard.hasProjectTab
                        height: root.costModelHeaderHeight
                        width: Math.min(breakdownHeaderRow.width, Math.max(root.minPointerTargetSize, breakdownProjectsLabel.implicitWidth + 10))
                        radius: 4
                        color: selected ? root.selectedFillColor(0.16) : (breakdownProjectsMouse.containsMouse ? root.overlayColor(0.09) : "transparent")

                        Text {
                            id: breakdownProjectsLabel
                            anchors.centerIn: parent
                            width: Math.min(implicitWidth, Math.max(0, parent.width - 8))
                            elide: Text.ElideRight
                            color: parent.selected ? root.primaryTextColor(0.94) : root.mutedTextColor(0.6)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(10)
                            font.weight: parent.selected ? Font.DemiBold : Font.Medium
                            textFormat: Text.PlainText
                            text: i18n("Projects")
                        }

                        AccessibleTabButton {
                            id: breakdownProjectsMouse
                            anchors.fill: parent
                            ringRadius: 4
                            selected: parent.selected
                            accessibleName: i18n("Projects")
                            accessibleDescription: i18n("Show top projects")
                            onActivated: root.costBreakdownTab = "projects"
                        }
                    }

                    Rectangle {
                        id: breakdownSessionsTab

                        readonly property bool selected: tokenCard.activeBreakdownTab === "sessions"

                        visible: tokenCard.hasSessionTab
                        height: root.costModelHeaderHeight
                        width: Math.min(breakdownHeaderRow.width, Math.max(root.minPointerTargetSize, breakdownSessionsLabel.implicitWidth + 10))
                        radius: 4
                        color: selected ? root.selectedFillColor(0.16) : (breakdownSessionsMouse.containsMouse ? root.overlayColor(0.09) : "transparent")

                        Text {
                            id: breakdownSessionsLabel
                            anchors.centerIn: parent
                            width: Math.min(implicitWidth, Math.max(0, parent.width - 8))
                            elide: Text.ElideRight
                            color: parent.selected ? root.primaryTextColor(0.94) : root.mutedTextColor(0.6)
                            font.family: root.uiFont
                            font.pixelSize: root.scaledPx(10)
                            font.weight: parent.selected ? Font.DemiBold : Font.Medium
                            textFormat: Text.PlainText
                            text: i18n("Sessions")
                        }

                        AccessibleTabButton {
                            id: breakdownSessionsMouse
                            anchors.fill: parent
                            ringRadius: 4
                            selected: parent.selected
                            accessibleName: i18n("Sessions")
                            accessibleDescription: i18n("Show top sessions")
                            onActivated: root.costBreakdownTab = "sessions"
                        }
                    }

                    Text {
                        id: breakdownPeriodLabel
                        height: root.costModelHeaderHeight
                        width: Math.max(implicitWidth, Math.floor(breakdownHeaderRow.width - breakdownHeaderRow.tabsRowWidth - breakdownHeaderRow.spacing))
                        horizontalAlignment: Text.AlignRight
                        verticalAlignment: Text.AlignVCenter
                        color: root.mutedTextColor(0.55)
                        font.family: root.uiFont
                        font.pixelSize: root.scaledPx(10)
                        font.weight: Font.DemiBold
                        textFormat: Text.PlainText
                        visible: !root.isViewingHistory()
                        text: root.costModelBreakdownPeriod() === "day"
                            ? i18n("TODAY")
                            : (root.costModelBreakdownPeriod() === "week"
                                ? i18n("7 DAYS")
                                : i18n("30 DAYS"))
                    }
                }

                Repeater {
                    model: tokenCard.modelRows.length

                    delegate: Item {
                        id: modelRow

                        required property int index
                        readonly property var row: tokenCard.modelRows[index] || ({})
                        readonly property string tipText: root.costBreakdownRowTooltip(modelRow.row)
                        readonly property string rowLabel: root.costBreakdownRowLabel(modelRow.row)
                        readonly property string rowMetrics: root.compactUsd(Number(modelRow.row.cost || 0)) + " · "
                            + i18n("%1 tok", Fmt.compactCount(Number(modelRow.row.tokens || 0)))

                        Layout.fillWidth: true
                        Layout.preferredHeight: root.costModelRowHeight  // mirrored in drawerHeightFor()

                        PlainToolTip {
                            id: breakdownRowTip
                            parent: modelRow
                            delay: 300
                            text: modelRow.tipText
                            coordinator: costPopout.tooltipCoordinator
                            enabledCondition: modelRow.tipText.length > 0
                            triggerHovered: breakdownRowArea.containsMouse
                            triggerFocused: breakdownRowArea.keyboardFocused
                        }

                        RowLayout {
                            anchors.fill: parent
                            spacing: 10

                            Text {
                                Layout.fillWidth: true
                                color: root.primaryTextColor(0.86)
                                elide: Text.ElideRight
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                textFormat: Text.PlainText
                                text: modelRow.rowLabel
                            }

                            Text {
                                color: root.mutedTextColor(0.72)
                                font.family: root.uiFont
                                font.pixelSize: root.scaledPx(11)
                                horizontalAlignment: Text.AlignRight
                                textFormat: Text.PlainText
                                text: modelRow.rowMetrics
                            }
                        }

                        ActivateArea {
                            id: breakdownRowArea

                            anchors.fill: parent
                            ringRadius: 4
                            enabled: modelRow.tipText.length > 0
                            activeFocusOnTab: modelRow.tipText.length > 0
                            hoverEnabled: modelRow.tipText.length > 0
                            idleCursorShape: Qt.ArrowCursor
                            stepRow: false
                            focusOnPress: false
                            Accessible.ignored: modelRow.tipText.length === 0
                            Accessible.role: modelRow.tipText.length > 0 ? Accessible.ListItem : Accessible.NoRole
                            Accessible.name: modelRow.tipText.length > 0 ? (modelRow.rowLabel + ", " + modelRow.rowMetrics) : ""
                            Accessible.description: modelRow.tipText.replace(/\n/g, ", ")
                        }
                    }
                }

            }

            Text {
                Layout.fillWidth: true
                Layout.preferredHeight: root.costEstimateNoteHeight  // mirrored in drawerHeightFor()
                color: root.mutedTextColor(0.55)
                elide: Text.ElideRight
                font.family: root.uiFont
                font.pixelSize: root.scaledPx(10)
                textFormat: Text.PlainText
                text: i18n("Estimates at list prices, not a bill")
            }

        }

            Rectangle {
                x: 0
                y: costScroller.contentY
                width: costScroller.width
                height: costScroller.height
                radius: 8
                color: "transparent"
                border.width: 2
                border.color: root.accentColor()
                visible: costScroller.activeFocus
                z: 10
            }
        }

        // A sibling of the Flickable, not a child: children land in its contentItem and
        // would scroll away with the content.
        OverlayScrollBar {
            lightTheme: root.lightTheme
            flickable: costScroller
            hovered: costHover.hovered
            restingOpacity: 0
        }

        // Transient confirmation badge for right-click bucket copy. Lives outside
        // ColumnLayout so it never affects drawerHeightFor() or chartTipTimer.
        Rectangle {
            id: copiedBadge

            visible: opacity > 0
            opacity: tokenCard.copiedVisible ? 1 : 0
            z: 60
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.top: parent.top
            anchors.topMargin: 12
            width: copiedLabel.implicitWidth + 16
            height: copiedLabel.implicitHeight + 8
            radius: 5
            color: root.tone(Qt.rgba(0.1, 0.11, 0.13, 0.96), "#ffffff")
            border.width: 1
            border.color: root.separatorColor(0.22)

            Behavior on opacity {
                NumberAnimation { duration: 140; easing.type: Easing.OutCubic }
            }

            AccessibleAlertText {
                id: copiedLabel

                anchors.centerIn: parent
                color: root.primaryTextColor(0.95)
                font.family: root.uiFont
                font.pixelSize: root.scaledPx(11)
                font.weight: Font.Medium
                text: i18n("Copied")
                active: tokenCard.copiedVisible
            }
        }

    }

}
