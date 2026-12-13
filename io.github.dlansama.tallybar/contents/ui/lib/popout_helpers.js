// Shared popout lifecycle, height-capping, and focus-triggered scroll-reveal helpers.
//
// Imported by CostPopout.qml, SettingsPopout.qml, and FullRepresentation.qml
// (`import "lib/popout_helpers.js" as PopoutHelpers`).
//
// Kept separate from lib/ui_helpers.js so pure formatting/state helpers remain free of
// QtQuick Item / Flickable assumptions.
//
// The trailing CommonJS export exists only so Node unit tests can require() this file;
// QML ignores it (`module` is undefined there).

function isDescendantOf(item, container) {
    if (!item || !container)
        return false;
    for (let it = item; it; it = it.parent) {
        if (it === container)
            return true;
    }
    return false;
}

function revealItemInFlickable(view, item, edgeMargin, padding) {
    if (!item || !view || view.height <= 0 || !view.interactive)
        return false;
    if (typeof item.mapToItem !== "function")
        return false;
    const maxY = Math.max(0, view.contentHeight - view.height);
    if (maxY <= 0)
        return false;
    const margin = (edgeMargin !== undefined && edgeMargin !== null && isFinite(Number(edgeMargin)))
        ? Math.max(0, Number(edgeMargin))
        : 0;
    const pad = (padding !== undefined && padding !== null && isFinite(Number(padding)))
        ? Math.max(0, Number(padding))
        : 8;
    const top = item.mapToItem(view.contentItem, 0, 0).y;
    const itemHeight = Number(item.height || 0);
    if (top < view.contentY + margin) {
        view.contentY = Math.max(0, Math.min(maxY, top - pad));
        return true;
    }
    if (top + itemHeight > view.contentY + view.height - margin) {
        view.contentY = Math.max(0, Math.min(maxY, top + itemHeight - view.height + pad));
        return true;
    }
    return false;
}

function cappedPopoutHeight(desiredHeight, availableHeight) {
    const avail = Number(availableHeight);
    const maxHeight = (isFinite(avail) && avail > 0 ? avail : 1000) - 48;
    const desired = Number(desiredHeight);
    if (!isFinite(desired))
        return Math.max(0, maxHeight);
    return Math.min(desired, maxHeight);
}

function handoffPopoutOpen(popout, root, keyboardFlagProp) {
    if (!popout || !root || !keyboardFlagProp)
        return false;
    const fromKeyboard = root[keyboardFlagProp] === true;
    popout.keyNavigating = fromKeyboard;
    root[keyboardFlagProp] = false;
    return fromKeyboard;
}

function restorePopoutOpener(root, openerProp, focusReason) {
    if (!root || !openerProp)
        return false;
    const opener = root[openerProp];
    root[openerProp] = null;
    if (typeof root.restoreFocusOrFallback === "function")
        return root.restoreFocusOrFallback(opener) !== false;
    if (opener && typeof opener.forceActiveFocus === "function") {
        const reason = focusReason !== undefined
            ? focusReason
            : (typeof Qt !== "undefined" ? Qt.OtherFocusReason : 7);
        opener.forceActiveFocus(reason);
        return true;
    }
    return false;
}

if (typeof module !== "undefined") {
    module.exports = {
        isDescendantOf: isDescendantOf,
        revealItemInFlickable: revealItemInFlickable,
        cappedPopoutHeight: cappedPopoutHeight,
        handoffPopoutOpen: handoffPopoutOpen,
        restorePopoutOpener: restorePopoutOpener
    };
}
