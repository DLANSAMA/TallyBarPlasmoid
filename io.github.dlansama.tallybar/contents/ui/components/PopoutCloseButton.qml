import QtQuick
import QtQuick.Layouts

// Shared 24x24 close ("×") button for floating popout windows (CostPopout, SettingsPopout).
Text {
    id: closeButton

    required property var root
    required property string accessibleName
    property string accessibleDescription: ""
    readonly property alias focusTarget: closeArea
    readonly property alias hovered: closeArea.containsMouse

    signal activated()

    Layout.preferredWidth: closeButton.root.scaledPx(24)
    Layout.preferredHeight: closeButton.root.scaledPx(24)
    color: closeArea.containsMouse
        ? closeButton.root.primaryTextColor()
        : closeButton.root.mutedTextColor(0.7)
    font.family: closeButton.root.uiFont
    font.pixelSize: closeButton.root.scaledPx(21)
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    textFormat: Text.PlainText
    text: "×"

    ActivateArea {
        id: closeArea

        anchors.fill: parent
        ringRadius: 5
        cursorShape: Qt.PointingHandCursor
        hoverEnabled: true
        Accessible.role: Accessible.Button
        Accessible.name: closeButton.accessibleName
        Accessible.description: closeButton.accessibleDescription
        onActivated: closeButton.activated()
    }
}
