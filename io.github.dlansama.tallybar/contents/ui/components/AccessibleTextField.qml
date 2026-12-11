import QtQuick
import "../lib/format.js" as Fmt

// Styled dark-palette text input with required screen-reader semantics and a
// high-contrast 2px focus ring matching ActivateArea.
FocusScope {
    id: field

    signal accepted()
    signal textEdited()

    required property string accessibleName
    property string accessibleDescription: ""
    property string errorText: ""
    property string prefixText: ""
    property color fillColor: Qt.rgba(1, 1, 1, 0.06)
    property color textColor: "#f5f6f8"
    property color prefixColor: Qt.rgba(1, 1, 1, 0.6)
    property string placeholderText: ""
    property color placeholderColor: Qt.rgba(1, 1, 1, 0.55)
    property color borderColor: Qt.rgba(1, 1, 1, 0.48)
    property string fontFamily: ""
    property real textScale: 1.0
    property int fontPixelSize: Fmt.scaledPx(12, field.textScale)
    property int horizontalPadding: Fmt.scaledPx(9, field.textScale)
    property int prefixGap: Fmt.scaledPx(3, field.textScale)
    property int radius: 7
    property int ringRadius: radius
    property color ringColor: Qt.rgba(1, 1, 1, 0.9)

    implicitHeight: Fmt.scaledPx(30, field.textScale)

    property int inputMethodHints: Qt.ImhNone

    property alias text: input.text
    property alias validator: input.validator
    property alias selectByMouse: input.selectByMouse
    property alias echoMode: input.echoMode

    function selectAll() {
        input.selectAll();
    }

    // Qt's TextInput.copy() is intentionally disabled under TextInput.Password; stage through
    // a hidden Normal TextInput so Save can hand off to --from-clipboard without argv secrets.
    function copyPlaintextToClipboard() {
        clipboardBridge.text = input.text;
        clipboardBridge.selectAll();
        clipboardBridge.copy();
        clipboardBridge.text = "";
    }

    TextInput {
        id: clipboardBridge
        visible: false
        width: 0
        height: 0
        echoMode: TextInput.Normal
    }

    Rectangle {
        anchors.fill: parent
        radius: field.radius
        color: field.fillColor
        border.width: 1
        border.color: field.borderColor

        Text {
            id: prefixLabel
            visible: field.prefixText.length > 0
            anchors.left: parent.left
            anchors.leftMargin: visible ? field.horizontalPadding : 0
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            text: field.prefixText
            color: field.prefixColor
            font.family: field.fontFamily
            font.pixelSize: field.fontPixelSize
        }

        Text {
            visible: input.text.length === 0 && field.placeholderText.length > 0
            anchors.left: input.left
            anchors.right: input.right
            anchors.verticalCenter: parent.verticalCenter
            textFormat: Text.PlainText
            elide: Text.ElideRight
            text: field.placeholderText
            color: field.placeholderColor
            font.family: field.fontFamily
            font.pixelSize: field.fontPixelSize
        }

        TextInput {
            id: input
            focus: true
            activeFocusOnTab: true
            anchors.left: prefixLabel.visible ? prefixLabel.right : parent.left
            anchors.leftMargin: prefixLabel.visible ? field.prefixGap : field.horizontalPadding
            anchors.right: parent.right
            anchors.rightMargin: field.horizontalPadding
            anchors.verticalCenter: parent.verticalCenter
            color: field.textColor
            font.family: field.fontFamily
            font.pixelSize: field.fontPixelSize
            selectByMouse: true
            clip: true
            inputMethodHints: field.inputMethodHints
            Accessible.role: Accessible.EditableText
            Accessible.name: field.accessibleName
            Accessible.description: field.errorText.length > 0
                ? (field.accessibleDescription.length > 0
                    ? field.errorText + ". " + field.accessibleDescription
                    : field.errorText)
                : field.accessibleDescription
            onAccepted: field.accepted()
            onTextEdited: field.textEdited()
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
