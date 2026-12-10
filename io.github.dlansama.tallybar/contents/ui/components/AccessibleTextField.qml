import QtQuick

// Styled dark-palette text input with required screen-reader semantics and a
// high-contrast 2px focus ring matching ActivateArea.
FocusScope {
    id: field

    signal accepted()

    required property string accessibleName
    property string accessibleDescription: ""
    property string prefixText: ""
    property color fillColor: Qt.rgba(1, 1, 1, 0.06)
    property color textColor: "#f5f6f8"
    property color prefixColor: Qt.rgba(1, 1, 1, 0.6)
    property string fontFamily: ""
    property int fontPixelSize: 12
    property int radius: 7
    property int ringRadius: radius
    property color ringColor: Qt.rgba(1, 1, 1, 0.9)

    property int inputMethodHints: Qt.ImhNone

    property alias text: input.text
    property alias validator: input.validator
    property alias selectByMouse: input.selectByMouse

    Rectangle {
        anchors.fill: parent
        radius: field.radius
        color: field.fillColor

        Text {
            id: prefixLabel
            visible: field.prefixText.length > 0
            anchors.left: parent.left
            anchors.leftMargin: visible ? 9 : 0
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            text: field.prefixText
            color: field.prefixColor
            font.family: field.fontFamily
            font.pixelSize: field.fontPixelSize
        }

        TextInput {
            id: input
            focus: true
            activeFocusOnTab: true
            anchors.left: prefixLabel.visible ? prefixLabel.right : parent.left
            anchors.leftMargin: prefixLabel.visible ? 3 : 9
            anchors.right: parent.right
            anchors.rightMargin: 9
            anchors.verticalCenter: parent.verticalCenter
            color: field.textColor
            font.family: field.fontFamily
            font.pixelSize: field.fontPixelSize
            selectByMouse: true
            clip: true
            inputMethodHints: field.inputMethodHints
            Accessible.role: Accessible.EditableText
            Accessible.name: field.accessibleName
            Accessible.description: field.accessibleDescription
            onAccepted: field.accepted()
        }
    }

    Rectangle {
        anchors.fill: parent
        radius: field.ringRadius
        color: "transparent"
        border.width: 2
        border.color: field.ringColor
        visible: input.activeFocus
    }
}
