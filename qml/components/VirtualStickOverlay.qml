import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Opt-in MAVLink MANUAL_CONTROL panel (USB joystick + virtual dual sticks).
// Transmits ONLY when Joystick.txEnabled is explicitly enabled so an idle GCS
// never overrides physical RC sticks under COM_RC_IN_MODE=3.
Rectangle {
    id: root
    objectName: "virtualStickOverlay"
    readonly property bool hasJoystick: typeof Joystick !== "undefined" && Joystick !== null
    readonly property bool txOn: hasJoystick && Joystick.txEnabled
    readonly property string srcMode: hasJoystick ? Joystick.sourceMode : "off"
    readonly property string stkMode: hasJoystick ? Joystick.stickMode : "mode2"

    width: 416
    height: col.implicitHeight + 28
    radius: Token.dimension_radius_xl
    color: Token.color_ui_glassStrong
    border.width: 1
    border.color: txOn ? Token.color_status_warn : Token.color_ui_line
    SoftShadow { visible: true }

    component StickPad: Item {
        id: pad
        property string title: ""
        property real normX: 0.0   // [-1, 1]
        property real normY: 0.0   // [-1, 1] (up = +1)
        property bool centerYOnRelease: true
        signal moved(real nx, real ny)

        width: 148
        height: 148

        Rectangle {
            anchors.fill: parent
            radius: width / 2
            color: Qt.rgba(0, 0, 0, 0.28)
            border.width: 1.5
            border.color: root.txOn ? Token.color_status_warn : Token.color_ui_lineStrong
        }
        // Center crosshairs
        Rectangle {
            anchors.centerIn: parent
            width: parent.width - 24; height: 1
            color: Token.color_ui_line
        }
        Rectangle {
            anchors.centerIn: parent
            width: 1; height: parent.height - 24
            color: Token.color_ui_line
        }
        // Thumbstick puck
        Rectangle {
            id: puck
            width: 34; height: 34; radius: 17
            x: (pad.width / 2) + pad.normX * (pad.width / 2 - 20) - width / 2
            y: (pad.height / 2) - pad.normY * (pad.height / 2 - 20) - height / 2
            color: dragArea.pressed ? Token.color_status_warn : Token.color_accent_primary
            border.width: 2; border.color: "#FFFFFF"
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 6
            text: pad.title
            font.pixelSize: 10; font.weight: Font.DemiBold
            color: Token.color_ui_textDim
        }
        MouseArea {
            id: dragArea
            anchors.fill: parent
            preventStealing: true
            function updateFromPos(mx, my) {
                var r = pad.width / 2 - 20
                var dx = (mx - pad.width / 2) / r
                var dy = (pad.height / 2 - my) / r
                var len = Math.sqrt(dx * dx + dy * dy)
                if (len > 1.0) { dx /= len; dy /= len }
                pad.normX = Math.max(-1, Math.min(1, dx))
                pad.normY = Math.max(-1, Math.min(1, dy))
                pad.moved(pad.normX, pad.normY)
            }
            onPressed: function(m) { updateFromPos(m.x, m.y) }
            onPositionChanged: function(m) { if (pressed) updateFromPos(m.x, m.y) }
            onReleased: {
                pad.normX = 0.0
                if (pad.centerYOnRelease) pad.normY = 0.0
                pad.moved(pad.normX, pad.normY)
            }
            onCanceled: {
                pad.normX = 0.0
                if (pad.centerYOnRelease) pad.normY = 0.0
                pad.moved(pad.normX, pad.normY)
            }
        }
    }

    component AxisBar: Row {
        property string label: ""
        property int val: 0
        property int minVal: -1000
        property int maxVal: 1000
        width: parent ? parent.width : 380
        height: 20
        spacing: 8
        Text {
            width: 58; anchors.verticalCenter: parent.verticalCenter
            text: parent.label; font.pixelSize: 11; color: Token.color_ui_textDim
        }
        Rectangle {
            width: parent.width - 118; height: 8; radius: 4
            anchors.verticalCenter: parent.verticalCenter
            color: Token.color_ui_fillPressed
            Rectangle {
                readonly property real frac: (parent.parent.val - parent.parent.minVal) / Math.max(1, parent.parent.maxVal - parent.parent.minVal)
                width: Math.max(4, parent.width * Math.max(0, Math.min(1, frac)))
                height: parent.height; radius: 4
                color: root.txOn ? Token.color_status_warn : Token.color_accent_primary
            }
        }
        Text {
            width: 44; horizontalAlignment: Text.AlignRight
            anchors.verticalCenter: parent.verticalCenter
            text: String(parent.val)
            font.features: { "tnum": 1 }; font.pixelSize: 11; font.weight: Font.DemiBold
            color: Token.color_ui_text
        }
    }

    Column {
        id: col
        anchors.fill: parent
        anchors.margins: 14
        spacing: 10

        Item {
            width: parent.width; height: 24
            Row {
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "Manual Control"
                    font.pixelSize: 14; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    width: txLbl.implicitWidth + 14; height: 20; radius: 10
                    color: root.txOn ? Token.color_ui_warnSoft : Token.color_ui_fill
                    Text {
                        id: txLbl
                        anchors.centerIn: parent
                        text: root.txOn ? "TX ON · 25Hz" : "TX OFF (RC Safe)"
                        font.pixelSize: 10; font.weight: Font.DemiBold
                        color: root.txOn ? Token.color_status_warn : Token.color_text_muted
                    }
                }
            }
            TextButton {
                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                width: 24; height: 24; label: "×"
                onClicked: if (root.hasJoystick) Joystick.setPanelOpen(false)
            }
        }

        Row {
            width: parent.width
            spacing: 8
            SegControl {
                width: 230
                options: [
                    { id: "off", label: "Off" },
                    { id: "hardware", label: "USB Stick" },
                    { id: "virtual", label: "Virtual" }
                ]
                current: root.srcMode
                onPicked: function(id) { if (root.hasJoystick) Joystick.setSourceMode(id) }
            }
            SegControl {
                width: parent.width - 238
                options: [{ id: "mode2", label: "Mode 2" }, { id: "mode1", label: "Mode 1" }]
                current: root.stkMode
                onPicked: function(id) { if (root.hasJoystick) Joystick.setStickMode(id) }
            }
        }

        // Hardware USB joystick readout
        Column {
            visible: root.srcMode === "hardware"
            width: parent.width
            spacing: 6
            Row {
                width: parent.width; spacing: 8
                Text {
                    width: parent.width - 78
                    anchors.verticalCenter: parent.verticalCenter
                    elide: Text.ElideRight
                    text: root.hasJoystick && Joystick.deviceConnected
                          ? ("USB: " + (Joystick.devices.length > 0 ? Joystick.devices[0].name : Joystick.selectedDevice))
                          : "No USB joystick detected"
                    font.pixelSize: 12
                    color: root.hasJoystick && Joystick.deviceConnected ? Token.color_status_ok : Token.color_status_warn
                }
                TextButton {
                    width: 70; height: 26; label: "Scan"
                    onClicked: if (root.hasJoystick) Joystick.refreshDevices()
                }
            }
            AxisBar { label: "Pitch X"; val: root.hasJoystick ? Joystick.x : 0; minVal: -1000; maxVal: 1000 }
            AxisBar { label: "Roll Y";  val: root.hasJoystick ? Joystick.y : 0; minVal: -1000; maxVal: 1000 }
            AxisBar { label: "Thr Z";   val: root.hasJoystick ? Joystick.z : 500; minVal: 0; maxVal: 1000 }
            AxisBar { label: "Yaw R";   val: root.hasJoystick ? Joystick.r : 0; minVal: -1000; maxVal: 1000 }
        }

        // Virtual dual thumbsticks
        Row {
            visible: root.srcMode === "virtual"
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24
            StickPad {
                id: leftPad
                title: root.stkMode === "mode1" ? "PITCH / YAW" : "THR / YAW"
                centerYOnRelease: true
                onMoved: function(nx, ny) {
                    if (root.hasJoystick) Joystick.setVirtualSticks(nx, ny, rightPad.normX, rightPad.normY)
                }
            }
            StickPad {
                id: rightPad
                title: root.stkMode === "mode1" ? "THR / ROLL" : "PITCH / ROLL"
                centerYOnRelease: true
                onMoved: function(nx, ny) {
                    if (root.hasJoystick) Joystick.setVirtualSticks(leftPad.normX, leftPad.normY, nx, ny)
                }
            }
        }

        Row {
            width: parent.width
            spacing: 8
            HudCmdButton {
                objectName: "joystickTxToggleBtn"
                width: 148; height: 34
                label: root.txOn ? "Stop TX" : "Enable TX"
                tone: root.txOn ? "danger" : "primary"
                enabled: root.hasJoystick && Joystick.available
                         && (root.srcMode !== "hardware" || Joystick.deviceConnected)
                onClicked: if (root.hasJoystick) Joystick.setTxEnabled(!Joystick.txEnabled)
            }
            HudCmdButton {
                objectName: "takeAltctlBtn"
                width: (parent.width - 164) / 2; height: 34
                label: "ALTCTL"
                enabled: root.hasJoystick && Telemetry.telemetry.connected
                onClicked: if (root.hasJoystick) Joystick.takeManualControl("ALTCTL")
            }
            HudCmdButton {
                objectName: "takeStabilizedBtn"
                width: (parent.width - 164) / 2; height: 34
                label: "STAB"
                enabled: root.hasJoystick && Telemetry.telemetry.connected
                onClicked: if (root.hasJoystick) Joystick.takeManualControl("STABILIZED")
            }
        }
    }
}
