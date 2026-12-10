import QtQuick

// Shared plain-text alert label for validation errors, save/notification failures,
// and transient confirmations. Exposes AT-SPI2 AlertMessage semantics without moving
// keyboard focus, and optionally calls Qt 6.8+ Accessible.announce when available.
Text {
    id: alertText

    property string accessibleName: ""
    property bool active: true
    property string lastAnnouncedMessage: ""
    readonly property bool alertActive: alertText.active && alertText.visible && alertText.text.length > 0

    textFormat: Text.PlainText
    Accessible.role: Accessible.AlertMessage
    Accessible.name: alertText.accessibleName.length > 0 ? alertText.accessibleName : alertText.text
    Accessible.ignored: !alertText.alertActive

    function announceIfActive() {
        if (!alertText.alertActive) {
            alertText.lastAnnouncedMessage = "";
            return;
        }
        const msg = alertText.accessibleName.length > 0 ? alertText.accessibleName : alertText.text;
        if (msg.length === 0 || msg === alertText.lastAnnouncedMessage)
            return;
        alertText.lastAnnouncedMessage = msg;
        if (typeof Accessible.announce === "function")
            Accessible.announce(msg, Accessible.Polite);
    }

    onAlertActiveChanged: alertText.announceIfActive()
    onTextChanged: alertText.announceIfActive()
    onAccessibleNameChanged: alertText.announceIfActive()
}
