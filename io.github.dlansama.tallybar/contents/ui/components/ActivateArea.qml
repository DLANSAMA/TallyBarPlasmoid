import QtQuick

// A MouseArea that is also a keyboard control: it takes Tab focus, activates on
// Space / Enter, steps along its row with Left / Right, and draws a focus ring.
// While the host window sets `keyNavigating` (SettingsPopout does) the ring stays
// hidden until a key is used, so the first focus on open doesn't read as a selected chip.
MouseArea {
    id: area

    signal activated()

    property int ringRadius: 7
    property color ringColor: Qt.rgba(1, 1, 1, 0.9)
    property bool stepWithArrows: true
    property bool focusOnPress: true
    property bool keyboardOnlyRing: false
    property bool pointerFocused: false
    // Untyped on purpose: the window is whatever hosts the control, and only SettingsPopout
    // has `keyNavigating`.
    readonly property var hostWindow: Window.window
    readonly property bool ringShown: area.activeFocus
                                      && (area.hostWindow && area.hostWindow.keyNavigating !== undefined
                                          ? area.hostWindow.keyNavigating !== false
                                          : (!area.keyboardOnlyRing || !area.pointerFocused))

    function noteKeyboard(used) {
        if (area.hostWindow && area.hostWindow.keyNavigating !== undefined)
            area.hostWindow.keyNavigating = used;
    }

    // Left / Right stay inside the row the control sits in (chip -> its Row); Tab crosses rows.
    function step(forward) {
        const next = area.nextItemInFocusChain(forward);
        if (next && next !== area && next.parent && area.parent
                && next.parent.parent === area.parent.parent)
            next.forceActiveFocus(forward ? Qt.TabFocusReason : Qt.BacktabFocusReason);
    }

    activeFocusOnTab: true
    onActiveFocusChanged: {
        if (!area.activeFocus)
            area.pointerFocused = false;
    }
    onClicked: (mouse) => {
        if (mouse.button === Qt.LeftButton)
            area.activated();
    }
    // A MouseArea takes no focus from a click, so without this focus (and the restore after a
    // config write) would stay on the previously focused control.
    onPressed: (mouse) => {
        area.pointerFocused = true;
        if (area.focusOnPress)
            area.forceActiveFocus(Qt.MouseFocusReason);
        area.noteKeyboard(false);
    }
    onReleased: {
        if (!area.activeFocus)
            area.pointerFocused = false;
    }
    onCanceled: {
        if (!area.activeFocus)
            area.pointerFocused = false;
    }
    Keys.onPressed: (event) => {
        area.pointerFocused = false;
        area.noteKeyboard(true);
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
            event.accepted = true;
            if (!event.isAutoRepeat)
                area.activated();
        } else if (area.stepWithArrows && (event.key === Qt.Key_Left || event.key === Qt.Key_Right)) {
            event.accepted = true;
            area.step(event.key === Qt.Key_Right);
        }
    }

    Rectangle {
        anchors.fill: parent
        radius: area.ringRadius
        color: "transparent"
        border.width: 2
        border.color: area.ringColor
        visible: area.ringShown
    }
}
