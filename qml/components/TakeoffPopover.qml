import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Interactive takeoff altitude selector popover (scrollable, +/- stepper,
// direct numeric entry, and quick presets 5/10/20/30/50 m) for FlightView.
Popup {
    id: root
    objectName: "takeoffPopover"

    property int altitude: Math.round(Vehicle.takeoffAltitude)
    readonly property var presets: [5, 10, 20, 30, 50]

    signal takeoffRequested(int altMetres)

    function setAlt(val) {
        var clamped = Math.max(1, Math.min(120, Math.round(val)))
        altitude = clamped
        Vehicle.setTakeoffAltitude(clamped)
    }

    onOpened: {
        altitude = Math.max(1, Math.min(120, Math.round(Vehicle.takeoffAltitude)))
    }

    width: 288
    padding: 14
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    enter: Transition {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Token.motion_fast; easing.type: Easing.OutCubic }
        NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: Token.motion_normal; easing.type: Easing.OutBack; easing.overshoot: 1.08 }
    }
    exit: Transition {
        NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Token.motion_fast; easing.type: Easing.InCubic }
    }

    background: Rectangle {
        radius: Token.dimension_radius_xl
        color: Token.color_ui_glassStrong
        border.width: 1
        border.color: Token.color_ui_line
        SoftShadow { visible: true }
    }

    contentItem: Column {
        id: col
        width: root.availableWidth
        spacing: 12

        // Header: TAKEOFF ALTITUDE + close button
        Item {
            width: parent.width
            height: 20
            Text {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: "TAKEOFF ALTITUDE"
                font.pixelSize: 11
                font.weight: Font.DemiBold
                font.letterSpacing: 0.8
                color: Token.color_ui_textDim
            }
            Rectangle {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: 22; height: 22; radius: 11
                color: closeHover.hovered ? Token.color_ui_fillHover : "transparent"
                Text {
                    anchors.centerIn: parent
                    text: "×"
                    font.pixelSize: 16
                    font.weight: Font.Medium
                    color: closeHover.hovered ? Token.color_ui_text : Token.color_ui_textDim
                }
                HoverHandler { id: closeHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: root.close() }
            }
        }

        // Scrollable + Stepper altitude control (-  [25 M]  +)
        Item {
            width: parent.width
            height: 52

            WheelHandler {
                acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                onWheel: function(event) {
                    var step = (event.modifiers & Qt.ShiftModifier) ? 5 : 1
                    root.setAlt(root.altitude + (event.angleDelta.y > 0 ? step : -step))
                }
            }

            // Minus button
            Rectangle {
                id: minusBtn
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: 38; height: 38; radius: 19
                color: minusTap.pressed ? Token.color_ui_fillPressed
                     : minusHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill
                border.width: 1; border.color: Token.color_ui_line
                Text {
                    anchors.centerIn: parent
                    text: "−"
                    font.pixelSize: 18; font.weight: Font.Medium
                    color: root.altitude > 1 ? Token.color_ui_text : Token.color_ui_textTertiary
                }
                HoverHandler { id: minusHover; cursorShape: Qt.PointingHandCursor }
                TapHandler {
                    id: minusTap
                    onTapped: root.setAlt(root.altitude - 1)
                }
                Timer {
                    interval: 90; repeat: true
                    running: minusTap.pressed
                    onTriggered: root.setAlt(root.altitude - 1)
                }
            }

            // Center editable + scrollable readout
            Row {
                anchors.centerIn: parent
                spacing: 4
                TextInput {
                    id: altInput
                    objectName: "takeoffAltInput"
                    anchors.baseline: unitLbl.baseline
                    width: Math.max(36, contentWidth + 6)
                    horizontalAlignment: TextInput.AlignHCenter
                    text: String(root.altitude)
                    font.pixelSize: 34
                    font.weight: Font.Bold
                    font.features: { "tnum": 1 }
                    color: Token.color_ui_text
                    selectByMouse: true
                    inputMethodHints: Qt.ImhDigitsOnly
                    validator: IntValidator { bottom: 1; top: 120 }
                    onEditingFinished: {
                        var v = parseInt(text, 10)
                        if (!isNaN(v)) root.setAlt(v)
                        else text = String(root.altitude)
                    }
                    Keys.onReturnPressed: {
                        editingFinished()
                        focus = false
                    }
                    Keys.onUpPressed: root.setAlt(root.altitude + 1)
                    Keys.onDownPressed: root.setAlt(root.altitude - 1)
                }
                Text {
                    id: unitLbl
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.verticalCenterOffset: 5
                    text: "M"
                    font.pixelSize: 13
                    font.weight: Font.Bold
                    color: Token.color_accent_primary
                }
            }

            // Plus button
            Rectangle {
                id: plusBtn
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: 38; height: 38; radius: 19
                color: plusTap.pressed ? Token.color_ui_fillPressed
                     : plusHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill
                border.width: 1; border.color: Token.color_ui_line
                Text {
                    anchors.centerIn: parent
                    text: "+"
                    font.pixelSize: 18; font.weight: Font.Medium
                    color: root.altitude < 120 ? Token.color_ui_text : Token.color_ui_textTertiary
                }
                HoverHandler { id: plusHover; cursorShape: Qt.PointingHandCursor }
                TapHandler {
                    id: plusTap
                    onTapped: root.setAlt(root.altitude + 1)
                }
                Timer {
                    interval: 90; repeat: true
                    running: plusTap.pressed
                    onTriggered: root.setAlt(root.altitude + 1)
                }
            }
        }

        // Quick preset pills: 5, 10, 20, 30, 50
        Row {
            width: parent.width
            spacing: 6
            Repeater {
                model: root.presets
                delegate: Rectangle {
                    required property int modelData
                    readonly property bool selected: root.altitude === modelData
                    width: (col.width - 6 * (root.presets.length - 1)) / root.presets.length
                    height: 30
                    radius: 15
                    color: selected ? Qt.alpha(Token.color_accent_primary, 0.22)
                         : pillHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill
                    border.width: 1
                    border.color: selected ? Token.color_accent_primary : Token.color_ui_line
                    Behavior on color { ColorAnimation { duration: Token.motion_fast } }

                    Text {
                        anchors.centerIn: parent
                        text: String(modelData)
                        font.pixelSize: 12
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                        color: selected ? Token.color_accent_primary : Token.color_ui_text
                    }
                    HoverHandler { id: pillHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: root.setAlt(modelData) }
                }
            }
        }

        // Range hint
        Text {
            width: parent.width
            text: "Above the take-off point · 1 – 120 m (scroll to adjust)"
            font.pixelSize: 11
            color: Token.color_ui_textDim
        }

        // Primary CTA: TAKE OFF TO <N> M
        Rectangle {
            objectName: "confirmTakeoffBtn"
            width: parent.width
            height: 42
            radius: 21
            color: ctaTap.pressed ? Qt.darker(Token.color_accent_primary, 1.15)
                 : ctaHover.hovered ? Qt.lighter(Token.color_accent_primary, 1.10)
                 : Token.color_accent_primary
            scale: ctaTap.pressed ? 0.98 : 1.0
            Behavior on color { ColorAnimation { duration: Token.motion_fast } }
            Behavior on scale { NumberAnimation { duration: Token.motion_fast; easing.type: Easing.OutCubic } }

            Row {
                anchors.centerIn: parent
                spacing: 8
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "↑"
                    font.pixelSize: 15
                    font.weight: Font.Bold
                    color: Token.color_ui_onTint
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "TAKE OFF TO " + root.altitude + " M"
                    font.pixelSize: 13
                    font.weight: Font.Bold
                    font.letterSpacing: 0.4
                    color: Token.color_ui_onTint
                }
            }
            HoverHandler { id: ctaHover; cursorShape: Qt.PointingHandCursor }
            TapHandler {
                id: ctaTap
                onTapped: {
                    root.setAlt(root.altitude)
                    root.takeoffRequested(root.altitude)
                    root.close()
                }
            }
        }
    }
}
