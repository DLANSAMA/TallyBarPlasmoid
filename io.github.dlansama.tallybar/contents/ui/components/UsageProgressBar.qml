import QtQuick
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami

QQC2.ProgressBar {
    id: bar

    required property var root
    property real pct: 0
    property real barPct: 0
    property string severity: ""
    property bool pulseEnabled: true
    property color fillColor: "#3daee9"
    property real pacePct: -1
    property real barHeight: 5
    property real fillOpacity: -1
    property string accessibleName: ""
    property string accessibleDescription: ""

    // Claude sends its own severity per window; it can flag a bar below these thresholds.
    readonly property bool warning: bar.pulseEnabled
        && (bar.pct >= 72 || bar.severity === "warning" || bar.severity === "critical")
    readonly property bool critical: bar.pulseEnabled
        && (bar.pct >= 90 || bar.severity === "critical")
    readonly property bool pulseActive: bar.warning
        && Kirigami.Units.longDuration > 0
        && (!root || !root.warningPulseEnabledValue || root.warningPulseEnabledValue())
    property real pulse: 1.0

    from: 0
    to: 100
    value: bar.barPct
    padding: 0
    topInset: 0
    bottomInset: 0
    leftInset: 0
    rightInset: 0
    implicitWidth: 0
    implicitHeight: bar.barHeight
    height: bar.barHeight

    Accessible.role: Accessible.ProgressBar
    Accessible.name: bar.accessibleName
    Accessible.description: bar.accessibleDescription

    SequentialAnimation {
        id: rowPulseAnim

        running: !!(root && root.visible && root.hostExpanded && bar.pulseActive)
        loops: Animation.Infinite

        onRunningChanged: {
            if (!running)
                bar.pulse = 1.0;
        }

        NumberAnimation {
            target: bar
            property: "pulse"
            to: 0.62
            duration: bar.critical ? 450 : 1250
            easing.type: Easing.InOutSine
        }

        NumberAnimation {
            target: bar
            property: "pulse"
            to: 1.0
            duration: bar.critical ? 450 : 1250
            easing.type: Easing.InOutSine
        }
    }

    background: Rectangle {
        implicitWidth: 0
        implicitHeight: bar.barHeight
        radius: bar.barHeight / 2
        color: (bar.root && bar.root.neutralUsageColor) ? bar.root.neutralUsageColor(0.2) : "#333333"
    }

    contentItem: Item {
        implicitWidth: 0
        implicitHeight: bar.barHeight

        Rectangle {
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            height: parent.height
            width: bar.barPct > 0 ? Math.max(parent.height, parent.width * bar.barPct / 100) : 0
            radius: bar.barHeight / 2
            color: bar.fillColor
            opacity: bar.fillOpacity >= 0
                ? bar.fillOpacity
                : (bar.warning
                    ? bar.pulse
                    : ((bar.root && bar.root.usageOpacityFromPercent) ? bar.root.usageOpacityFromPercent(bar.pct, 0.72, 0.96) : 0.8))

            Behavior on width {
                SpringAnimation {
                    spring: 4.0
                    damping: 0.85
                    epsilon: 0.01
                }
            }
        }

        // Elapsed-time marker. Drawn after the fill so it stays
        // legible over it; taller than the track so it reads as a
        // tick rather than a gap in the bar.
        Rectangle {
            id: paceMarker

            Accessible.ignored: true
            visible: bar.pacePct >= 0
            anchors.verticalCenter: parent.verticalCenter
            x: Math.round(parent.width * bar.pacePct / 100) - (width / 2)
            width: 2
            height: parent.height + 5
            radius: 1
            color: (bar.root && bar.root.primaryTextColor) ? bar.root.primaryTextColor(0.58) : "#ffffff"

            Behavior on x {
                SpringAnimation {
                    spring: 4.0
                    damping: 0.85
                    epsilon: 0.01
                }
            }
        }
    }
}
