import QtQuick

// A MouseArea that is also a keyboard control: it takes Tab focus, activates on
// Space / Enter, steps along its row with Left / Right (and 2D grids with Up / Down
// when gridColumns > 0), emits copyRequested on Ctrl+C / right-click, and draws a focus ring.
// While the nav host sets `keyNavigating` (SettingsPopout, CostPopout, FullRepresentation)
// the ring and `keyboardFocused` stay false until a key is used, so initial focus on open
// or mouse clicks don't leave persistent focus rings or open focus tooltips.
MouseArea {
    id: area

    signal activated()
    signal copyRequested()

    readonly property bool isActivateArea: true
    property int ringRadius: 7
    property color ringColor: (area.navHost && area.navHost.lightTheme === true)
                              ? Qt.rgba(0.09, 0.1, 0.13, 0.9) : Qt.rgba(1, 1, 1, 0.9)
    property bool stepRow: true
    // Non-zero enables Up / Down stepping by `gridColumns` in a Grid container.
    property int gridColumns: 0
    property bool stepWithArrows: true
    property bool activateOnArrowStep: false
    property bool focusOnPress: true
    property bool keyboardOnlyRing: false
    property bool pointerFocused: false
    // Optional host carrying `keyNavigating` (defaults to the enclosing Window, which is
    // SettingsPopout / CostPopout; main-popup controls pass `root` because Plasma owns
    // the popup window).
    property var keyNavHost: null
    // Optional replacement control to focus if this ActivateArea loses activeFocus
    // because it (or an ancestor) becomes hidden or disabled.
    property Item focusFallback: null
    property bool busy: false
    property bool toggleable: false
    property bool checked: false
    property int idleCursorShape: Qt.PointingHandCursor
    property bool lastActivatedByKeyboard: false
    property bool _hadActiveFocus: false
    property bool _handoffScheduled: false
    // Untyped on purpose: the window is whatever hosts the control, and only flyouts
    // define `keyNavigating` directly on the Window.
    readonly property var hostWindow: Window.window
    readonly property var navHost: area.keyNavHost || area.hostWindow
    readonly property bool keyboardFocused: area.activeFocus
                                            && (area.navHost && area.navHost.keyNavigating !== undefined
                                                ? area.navHost.keyNavigating !== false
                                                : (!area.keyboardOnlyRing || !area.pointerFocused))
    readonly property bool ringShown: area.keyboardFocused

    function noteKeyboard(used) {
        const host = area.navHost;
        if (host && host.keyNavigating !== undefined)
            host.keyNavigating = used;
        if (area.hostWindow && area.hostWindow.lastInputKeyboard !== undefined)
            area.hostWindow.lastInputKeyboard = used;
    }

    function isItemFocusable(item) {
        if (!item || !item.visible || !item.enabled)
            return false;
        for (let it = item.parent; it; it = it.parent) {
            if (!it.visible || !it.enabled)
                return false;
        }
        return true;
    }

    function isContainerFocusFallback(item) {
        if (!item)
            return true;
        if (area.hostWindow && (item === area.hostWindow.contentItem
                                || (area.hostWindow.mainItem !== undefined && item === area.hostWindow.mainItem)))
            return true;
        if (area.navHost && item === area.navHost)
            return true;
        if (!item.activeFocusOnTab) {
            for (let it = area.parent; it; it = it.parent) {
                if (it === item)
                    return true;
            }
        }
        return false;
    }

    function scheduleHandoff() {
        if (!area._hadActiveFocus || area._handoffScheduled)
            return;
        area._hadActiveFocus = false;
        area._handoffScheduled = true;
        Qt.callLater(area.handoffFocus);
    }

    function handoffFocus() {
        area._handoffScheduled = false;
        // Qt 6.12 keeps activeFocus true on hidden/disabled items without firing activeFocusChanged. → tests/test_qml_render.py::test_activate_area_focus_handoff_qml_probe
        if (area.isItemFocusable(area))
            return false;
        const win = area.hostWindow;
        const host = area.navHost;
        if (!win || !win.visible || win.active === false) {
            area._hadActiveFocus = area.activeFocus;
            return false;
        }
        if (host && (host.visible === false || host.hostExpanded === false || host.active === false)) {
            area._hadActiveFocus = area.activeFocus;
            return false;
        }
        const cur = win.activeFocusItem;
        if (cur && area.isItemFocusable(cur) && !area.isContainerFocusFallback(cur))
            return false;
        if (area.focusFallback && area.focusFallback !== area && area.isItemFocusable(area.focusFallback)) {
            area.focusFallback.forceActiveFocus(Qt.OtherFocusReason);
            return true;
        }
        if (host && host.restoreFocusOrFallback)
            return host.restoreFocusOrFallback(null) === true;
        return false;
    }

    // Collect sibling ActivateAreas inside the same Row/Grid container in visual order,
    // keeping disabled/padding slots so 2D grid offsets (idx +/- gridColumns) stay aligned.
    function siblingAreas() {
        const container = (area.parent && area.parent.parent) ? area.parent.parent : null;
        if (!container || !container.children)
            return [];
        const list = [];
        for (let i = 0; i < container.children.length; ++i) {
            const slot = container.children[i];
            if (!slot || !slot.children)
                continue;
            for (let j = 0; j < slot.children.length; ++j) {
                const child = slot.children[j];
                if (child && child.isActivateArea === true) {
                    list.push(child);
                    break;
                }
            }
        }
        return list;
    }

    // Step across sibling ActivateAreas by `delta`, skipping disabled/hidden padding cells.
    // Works with roving activeFocusOnTab where siblings aren't in the Tab chain.
    function stepBy(delta) {
        if (delta === 0)
            return false;
        const siblings = area.siblingAreas();
        const idx = siblings.indexOf(area);
        if (idx < 0)
            return false;
        const reason = delta > 0 ? Qt.TabFocusReason : Qt.BacktabFocusReason;
        for (let i = idx + delta; i >= 0 && i < siblings.length; i += delta) {
            const cand = siblings[i];
            if (cand && cand !== area && cand.enabled && !cand.busy && cand.visible && cand.parent && cand.parent.visible) {
                cand.forceActiveFocus(reason);
                if (cand.activateOnArrowStep) {
                    cand.lastActivatedByKeyboard = true;
                    cand.activated();
                }
                return true;
            }
        }
        return false;
    }

    // Left / Right stay inside the row the control sits in (chip -> its Row); Tab crosses rows.
    function step(forward) {
        if (area.stepBy(forward ? 1 : -1))
            return;
        const next = area.nextItemInFocusChain(forward);
        if (next && next !== area && next.parent && area.parent
                && next.parent.parent === area.parent.parent)
            next.forceActiveFocus(forward ? Qt.TabFocusReason : Qt.BacktabFocusReason);
    }

    activeFocusOnTab: true
    cursorShape: area.busy ? Qt.ArrowCursor : area.idleCursorShape
    Accessible.checkable: area.toggleable
                          || Accessible.role === Accessible.CheckBox
                          || Accessible.role === Accessible.RadioButton
                          || Accessible.role === Accessible.PageTab
    Accessible.checked: area.checked
    onActiveFocusChanged: {
        if (area.activeFocus) {
            area._hadActiveFocus = true;
            area._handoffScheduled = false;
        } else {
            area.pointerFocused = false;
            area.scheduleHandoff();
        }
    }
    onVisibleChanged: {
        if (!area.isItemFocusable(area))
            area.scheduleHandoff();
    }
    onEnabledChanged: {
        if (!area.isItemFocusable(area))
            area.scheduleHandoff();
    }
    onClicked: (mouse) => {
        if (area.busy)
            return;
        if (mouse && mouse.button === Qt.RightButton)
            area.copyRequested();
        else if (!mouse || mouse.button === Qt.LeftButton) {
            area.lastActivatedByKeyboard = false;
            area.activated();
        }
    }
    // A MouseArea takes no focus from a click, so without this focus (and the restore after a
    // config write) would stay on the previously focused control. Note mouse mode first so
    // onActiveFocusChanged handlers see keyNavigating === false.
    onPressed: {
        area.pointerFocused = true;
        area.noteKeyboard(false);
        if (area.focusOnPress)
            area.forceActiveFocus(Qt.MouseFocusReason);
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
        if (event.matches(StandardKey.Copy)) {
            event.accepted = true;
            if (!event.isAutoRepeat && !area.busy)
                area.copyRequested();
        } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) {
            event.accepted = true;
            if (!event.isAutoRepeat && !area.busy) {
                area.lastActivatedByKeyboard = true;
                area.activated();
            }
        } else if (area.stepWithArrows && area.stepRow && (event.key === Qt.Key_Left || event.key === Qt.Key_Right)) {
            event.accepted = true;
            area.step(event.key === Qt.Key_Right);
        } else if (area.gridColumns > 0 && (event.key === Qt.Key_Up || event.key === Qt.Key_Down)) {
            event.accepted = true;
            area.stepBy(event.key === Qt.Key_Down ? area.gridColumns : -area.gridColumns);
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
