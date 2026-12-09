import QtQuick

// A MouseArea that is also a keyboard control: it takes Tab focus, activates on
// Space / Enter, steps along its row with Left / Right (or 2D grid with Up / Down),
// triggers copyRequested on Ctrl+C / right-click, and draws a focus ring.
// While the nav host sets `keyNavigating` (SettingsPopout, CostPopout, FullRepresentation)
// the ring and `keyboardFocused` stay false until a key is used, so initial focus on open
// or mouse clicks don't leave persistent focus rings or open focus tooltips.
MouseArea {
    id: area

    signal activated()
    signal copyRequested()

    property int ringRadius: 7
    property color ringColor: Qt.rgba(1, 1, 1, 0.9)
    property bool stepRow: true
    property int gridColumns: 0
    // Optional host carrying `keyNavigating` (defaults to the enclosing Window, which is
    // SettingsPopout / CostPopout; main-popup controls pass `root` because Plasma owns
    // the popup window).
    property var keyNavHost: null
    // Untyped on purpose: the window is whatever hosts the control, and only popouts
    // have `keyNavigating` directly on the Window.
    readonly property var hostWindow: Window.window
    readonly property var navHost: area.keyNavHost || area.hostWindow
    readonly property bool keyboardFocused: area.activeFocus
                                            && (!area.navHost || area.navHost.keyNavigating !== false)
    readonly property bool ringShown: area.keyboardFocused

    function noteKeyboard(used) {
        const host = area.navHost;
        if (host && host.keyNavigating !== undefined)
            host.keyNavigating = used;
    }

    // Left / Right stay inside the row the control sits in (chip -> its Row); Tab crosses rows.
    function step(forward) {
        const next = area.nextItemInFocusChain(forward);
        if (next && next !== area && next.parent && area.parent
                && next.parent.parent === area.parent.parent)
            next.forceActiveFocus(forward ? Qt.TabFocusReason : Qt.BacktabFocusReason);
    }

    // Up / Down in a 2D grid (e.g. monthCalendar) step by `gridColumns` within the same grid.
    function stepGrid(forward) {
        if (area.gridColumns <= 0 || !area.parent)
            return;
        let cur = area;
        for (let i = 0; i < area.gridColumns; ++i) {
            const next = cur.nextItemInFocusChain(forward);
            if (!next || next === cur || next === area || !next.parent
                    || next.parent.parent !== area.parent.parent)
                return;
            cur = next;
        }
        cur.forceActiveFocus(forward ? Qt.TabFocusReason : Qt.BacktabFocusReason);
    }

    activeFocusOnTab: true
    onClicked: (mouse) => {
        if (mouse.button === Qt.RightButton)
            area.copyRequested();
        else
            area.activated();
    }
    // A MouseArea takes no focus from a click, so without this focus (and the restore after a
    // config write) would stay on the previously focused control.
    onPressed: {
        area.forceActiveFocus(Qt.MouseFocusReason);
        area.noteKeyboard(false);
    }
    Keys.onPressed: (event) => {
        area.noteKeyboard(true);
        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
            event.accepted = true;
            if (!event.isAutoRepeat)
                area.activated();
        } else if (area.stepRow && (event.key === Qt.Key_Left || event.key === Qt.Key_Right)) {
            event.accepted = true;
            area.step(event.key === Qt.Key_Right);
        } else if (area.gridColumns > 0 && (event.key === Qt.Key_Up || event.key === Qt.Key_Down)) {
            event.accepted = true;
            area.stepGrid(event.key === Qt.Key_Down);
        } else if ((event.modifiers & Qt.ControlModifier) && event.key === Qt.Key_C) {
            event.accepted = true;
            if (!event.isAutoRepeat)
                area.copyRequested();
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
