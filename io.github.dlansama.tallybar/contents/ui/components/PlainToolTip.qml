import QtQuick
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami

// The desktop style paints ToolTip.text in a Label and never sets textFormat
// (Qt Basic's Text doesn't either). There is no textFormat attached property,
// and "<img src>" in that string is fetched on hover.
// → tests/test_qml_text_format.py::test_dynamic_tooltips_are_plain_text
QQC2.ToolTip {
    id: tip

    property var coordinator: null
    property var _registeredCoordinator: null
    property bool triggerHovered: false
    property bool triggerFocused: false
    property bool enabledCondition: true
    property bool dismissed: false
    property bool hoverLatched: false

    readonly property bool tooltipHovered: tipHover.hovered
    readonly property bool shouldShow: !tip.dismissed
        && tip.enabledCondition
        && tip.text.length > 0
        && (tip.triggerFocused || tip.triggerHovered || tip.tooltipHovered || tip.hoverLatched)

    function _syncCoordinator() {
        if (tip._registeredCoordinator === tip.coordinator)
            return;
        if (tip._registeredCoordinator && tip._registeredCoordinator.unregisterTooltip)
            tip._registeredCoordinator.unregisterTooltip(tip);
        tip._registeredCoordinator = tip.coordinator;
        if (tip._registeredCoordinator && tip._registeredCoordinator.registerTooltip)
            tip._registeredCoordinator.registerTooltip(tip);
    }

    function dismiss() {
        tip.dismissed = true;
        tip.hoverLatched = false;
        hideTimer.stop();
    }

    function resetDismissed() {
        tip.dismissed = false;
    }

    onCoordinatorChanged: tip._syncCoordinator()
    Component.onCompleted: tip._syncCoordinator()
    Component.onDestruction: {
        if (tip._registeredCoordinator && tip._registeredCoordinator.unregisterTooltip)
            tip._registeredCoordinator.unregisterTooltip(tip);
        tip._registeredCoordinator = null;
    }

    closePolicy: QQC2.Popup.NoAutoClose
    visible: tip.shouldShow

    onTriggerHoveredChanged: {
        if (tip.triggerHovered) {
            hideTimer.stop();
            tip.hoverLatched = true;
        } else if (!tip.tooltipHovered) {
            hideTimer.restart();
        }
        if (!tip.triggerHovered && !tip.triggerFocused && !tip.tooltipHovered)
            tip.dismissed = false;
    }

    onTriggerFocusedChanged: {
        if (!tip.triggerHovered && !tip.triggerFocused && !tip.tooltipHovered)
            tip.dismissed = false;
    }

    Timer {
        id: hideTimer
        interval: 150
        repeat: false
        onTriggered: {
            if (!tip.triggerHovered && !tip.tooltipHovered) {
                tip.hoverLatched = false;
                if (!tip.triggerFocused)
                    tip.dismissed = false;
            }
        }
    }

    contentItem: Item {
        implicitWidth: Math.min(label.maxTextLength, label.contentWidth)
        implicitHeight: label.implicitHeight

        HoverHandler {
            id: tipHover
            margin: 8
            onHoveredChanged: {
                if (hovered) {
                    hideTimer.stop();
                    tip.hoverLatched = true;
                } else if (!tip.triggerHovered) {
                    hideTimer.restart();
                }
                if (!tip.triggerHovered && !tip.triggerFocused && !hovered)
                    tip.dismissed = false;
            }
        }

        Text {
            id: label

            readonly property real maxTextLength: Kirigami.Units.gridUnit * 14

            text: tip.text
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            font: tip.font
            // Kirigami.Theme throws in this applet, so use the tooltip palette role.
            color: tip.palette.toolTipText

            onLineLaidOut: (line) => {
                if (line.implicitWidth > label.maxTextLength)
                    line.width = label.maxTextLength
            }
        }
    }
}
