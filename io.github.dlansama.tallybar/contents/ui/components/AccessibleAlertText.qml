import QtQuick

// Shared plain-text alert label for validation errors, save/notification failures,
// and transient confirmations. Exposes AT-SPI2 AlertMessage semantics without moving
// keyboard focus, and optionally calls Qt 6.8+ Accessible.announce when available.
Text {
    id: alertText

    property string accessibleName: ""
    property string announceText: ""
    property bool active: true
    property bool hideWhenInactive: true
    property int politeness: Accessible.Polite !== undefined ? Accessible.Polite : 0
    property string lastAnnouncedMessage: ""
    readonly property bool alertActive: alertText.active && alertText.visible && alertText.text.length > 0

    textFormat: Text.PlainText
    Accessible.role: Accessible.AlertMessage
    Accessible.name: alertText.accessibleName.length > 0 ? alertText.accessibleName : alertText.text
    Accessible.ignored: alertText.hideWhenInactive && !alertText.alertActive

    function announceIfActive() {
        if (!alertText.alertActive) {
            alertText.lastAnnouncedMessage = "";
            return;
        }
        const msg = alertText.announceText.length > 0
            ? alertText.announceText
            : (alertText.accessibleName.length > 0 ? alertText.accessibleName : alertText.text);
        if (msg.length === 0 || msg === alertText.lastAnnouncedMessage)
            return;
        alertText.lastAnnouncedMessage = msg;
        if (typeof Accessible.announce === "function")
            Accessible.announce(msg, alertText.politeness);
    }

    onAlertActiveChanged: alertText.announceIfActive()
    onTextChanged: alertText.announceIfActive()
    onAccessibleNameChanged: alertText.announceIfActive()
    onAnnounceTextChanged: alertText.announceIfActive()
}
