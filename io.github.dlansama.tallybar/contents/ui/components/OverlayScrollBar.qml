import QtQuick

Rectangle {
    id: bar

    required property Flickable flickable
    property bool hovered: false
    property real restingOpacity: 0
    property bool siblingOfFlickable: true
    property bool lightTheme: false

    readonly property bool active: bar.flickable.moving || bar.hovered

    x: (bar.siblingOfFlickable ? bar.flickable.x : 0) + bar.flickable.width - bar.width - 1
    y: (bar.siblingOfFlickable ? bar.flickable.y : 0)
        + Math.max(0, Math.min(bar.flickable.height - bar.height, bar.flickable.visibleArea.yPosition * bar.flickable.height))
    width: 3
    height: Math.max(28, bar.flickable.visibleArea.heightRatio * bar.flickable.height)
    radius: bar.width / 2
    visible: bar.flickable.interactive
    color: bar.lightTheme ? Qt.rgba(0.09, 0.1, 0.13, bar.active ? 0.5 : 0.36) : Qt.rgba(1, 1, 1, bar.active ? 0.32 : 0.24)
    opacity: bar.active ? 0.85 : bar.restingOpacity

    Behavior on opacity {
        NumberAnimation {
            duration: bar.flickable.moving ? 120 : 450
            easing.type: Easing.OutCubic
        }
    }

    Behavior on color {
        ColorAnimation {
            duration: 160
            easing.type: Easing.OutCubic
        }
    }
}
