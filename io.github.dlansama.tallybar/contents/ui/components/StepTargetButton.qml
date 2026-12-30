import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

// Shared stepper/chevron button enforcing WCAG 2.2 SC 2.5.8 (24x24px minimum target size)
// via Technique C42 implicit/minimum layout dimensions and ActivateArea keyboard/a11y semantics.
Rectangle {
    id: btn

    property var root
    property string glyph: ""
    property string iconSource: ""
    property int iconSize: 12
    property int glyphPixelSize: btn.root && btn.root.scaledPx ? btn.root.scaledPx(12) : 12
    property bool controlEnabled: true
    property bool busy: false
    property var keyNavHost: null
    property int ringRadius: 5
    property color ringColor: btn.root && btn.root.focusRingColor ? btn.root.focusRingColor() : Qt.rgba(1, 1, 1, 0.9)
    property color fillColor: btn.root && btn.root.buttonFillColor ? btn.root.buttonFillColor(0.04) : Qt.rgba(1, 1, 1, 0.04)
    property color hoverColor: btn.root && btn.root.overlayColor ? btn.root.overlayColor(0.14) : Qt.rgba(1, 1, 1, 0.14)
    property real disabledOpacity: 0.28
    property color contentColor: btn.root ? btn.root.primaryTextColor(0.82) : Qt.rgba(0.96, 0.97, 1, 0.82)
    property color contentHoverColor: btn.root ? btn.root.primaryTextColor(0.95) : Qt.rgba(0.96, 0.97, 1, 0.95)
    property string accessibleName: ""
    property string accessibleDescription: ""
    property bool stepRow: true

    readonly property bool hovered: stepMouse.containsMouse
    readonly property bool keyboardFocused: stepMouse.keyboardFocused

    signal activated()

    function takeFocus() {
        stepMouse.forceActiveFocus(Qt.OtherFocusReason);
    }

    implicitWidth: root.minPointerTargetSize
    implicitHeight: root.minPointerTargetSize
    Layout.minimumWidth: root.minPointerTargetSize
    Layout.minimumHeight: root.minPointerTargetSize
    radius: btn.ringRadius
    opacity: btn.controlEnabled ? 1.0 : btn.disabledOpacity
    color: (btn.controlEnabled && stepMouse.containsMouse && !btn.busy) ? btn.hoverColor : btn.fillColor

    Kirigami.Icon {
        anchors.centerIn: parent
        visible: btn.iconSource.length > 0
        width: btn.iconSize
        height: btn.iconSize
        source: btn.iconSource
        isMask: true
        color: (btn.controlEnabled && stepMouse.containsMouse) ? btn.contentHoverColor : btn.contentColor
    }

    Text {
        anchors.centerIn: parent
        visible: btn.iconSource.length === 0 && btn.glyph.length > 0
        color: (btn.controlEnabled && stepMouse.containsMouse) ? btn.contentHoverColor : btn.contentColor
        font.family: btn.root ? btn.root.uiFont : ""
        font.pixelSize: btn.glyphPixelSize
        textFormat: Text.PlainText
        text: btn.glyph
    }

    ActivateArea {
        id: stepMouse

        anchors.fill: parent
        keyNavHost: btn.keyNavHost
        ringRadius: btn.ringRadius
        ringColor: btn.ringColor
        stepRow: btn.stepRow
        hoverEnabled: true
        busy: btn.busy
        enabled: btn.controlEnabled
        idleCursorShape: btn.controlEnabled ? Qt.PointingHandCursor : Qt.ArrowCursor
        Accessible.role: Accessible.Button
        Accessible.name: btn.accessibleName
        Accessible.description: btn.accessibleDescription
        onActivated: btn.activated()
    }
}
