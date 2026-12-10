import QtQuick

// Keyboard- and screen-reader-accessible tab control built on ActivateArea.
// Exposes PageTab semantics with checkable/checked state and shares the 2px focus ring.
ActivateArea {
    id: tabButton

    property bool selected: false
    required property string accessibleName
    property string accessibleDescription: ""

    hoverEnabled: true
    cursorShape: Qt.PointingHandCursor
    Accessible.role: Accessible.PageTab
    Accessible.name: tabButton.accessibleName
    Accessible.description: tabButton.accessibleDescription
    Accessible.checkable: true
    Accessible.checked: tabButton.selected
}
