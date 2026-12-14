import QtQuick
import QtQuick.Layouts

// Shared grouping container for radio-button option sets.
// Exposes AT-SPI2 Grouping semantics with a required localized name while keeping
// the inner Flow/Grid/Row as a direct child so ActivateArea.siblingAreas() works unchanged.
ColumnLayout {
    required property string accessibleName

    Layout.fillWidth: true
    spacing: 0
    Accessible.role: Accessible.Grouping
    Accessible.name: accessibleName
}
