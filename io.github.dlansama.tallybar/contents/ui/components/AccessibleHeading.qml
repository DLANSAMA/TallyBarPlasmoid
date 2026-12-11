import QtQuick

// Shared plain-text heading for popout titles and section headers.
// Exposes AT-SPI2 Heading semantics so screen readers can list and jump between sections.
Text {
    textFormat: Text.PlainText
    Accessible.role: Accessible.Heading
    Accessible.name: text
}
