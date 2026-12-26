import QtQuick

Item {
    id: root
    width: 280
    height: 96

    property string messageText: ""
    property real usagePct: 0
    property color primaryTextColor: "#f0f0f0"
    property color accentColor: "#38bdf8"

    // TODO: display messageText and draw a usage progress bar for usagePct (0-100)
}
