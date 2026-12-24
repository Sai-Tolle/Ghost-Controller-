import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Strictly read-only physical RC transmitter monitor driven by MAVLink RC_CHANNELS.
// Zero GCS / USB MANUAL_CONTROL packets are ever transmitted, plus active PX4
// COM_RC_IN_MODE guard with one-click Lock RC Only (0).
Rectangle {
    id: root
    objectName: "rcMonitorPanel"

    readonly property bool hasRc: typeof RcMonitor !== "undefined" && RcMonitor !== null
    readonly property bool rcOk: hasRc && RcMonitor.rcConnected
    readonly property bool guarded: hasRc && RcMonitor.rcProtected
    readonly property bool warnMode: hasRc && RcMonitor.rcWarning
    readonly property string stkMode: hasRc ? RcMonitor.stickMode : "mode2"
    readonly property color okGreen: Token.color_status_ok
    readonly property color warnAmber: Token.color_status_warn

    width: 416
    height: col.implicitHeight + 28
    radius: Token.dimension_radius_xl
    color: Token.color_ui_glassStrong
    border.width: 1
    border.color: warnMode ? warnAmber : (guarded ? Qt.alpha(okGreen, 0.55) : Token.color_ui_lineStrong)
    SoftShadow { visible: true }

    component RcGimbal: Column {
        id: gRoot
        property string title: ""
        property real nx: 0.0
        property real ny: 0.0
        property string yLabel: ""
        property string xLabel: ""
        spacing: 5

        onNxChanged: gimbalCanvas.requestPaint()
        onNyChanged: gimbalCanvas.requestPaint()

        Rectangle {
            width: 162; height: 150; radius: 18
            color: Token.theme === "light" ? "#EAEAEF" : "#121316"
            border.width: 1
            border.color: root.rcOk ? Qt.alpha(root.okGreen, 0.45) : Token.color_ui_line

            Canvas {
                id: gimbalCanvas
                anchors.fill: parent
                onPaint: {
                    var ctx = getContext("2d")
                    ctx.reset()
                    var cx = width / 2, cy = height / 2, r = 56
                    var isLight = Token.theme === "light"
                    ctx.fillStyle = isLight ? "rgba(0,0,0,0.04)" : "rgba(255,255,255,0.035)"
                    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill()
                    ctx.strokeStyle = isLight ? "rgba(0,0,0,0.16)" : "rgba(255,255,255,0.16)"
                    ctx.lineWidth = 1.2; ctx.stroke()
                    ctx.setLineDash([3, 3])
                    ctx.strokeStyle = isLight ? "rgba(0,0,0,0.12)" : "rgba(255,255,255,0.12)"
                    ctx.beginPath(); ctx.arc(cx, cy, r * 0.5, 0, Math.PI * 2); ctx.stroke()
                    ctx.setLineDash([])
                    ctx.strokeStyle = isLight ? "rgba(0,0,0,0.20)" : "rgba(255,255,255,0.20)"
                    ctx.lineWidth = 1
                    ctx.beginPath()
                    ctx.moveTo(cx - r, cy); ctx.lineTo(cx + r, cy)
                    ctx.moveTo(cx, cy - r); ctx.lineTo(cx, cy + r)
                    ctx.stroke()
                    for (var t = -1; t <= 1; t += 0.5) {
                        if (t === 0) continue
                        ctx.beginPath()
                        ctx.moveTo(cx + t * r, cy - 3); ctx.lineTo(cx + t * r, cy + 3)
                        ctx.moveTo(cx - 3, cy + t * r); ctx.lineTo(cx + 3, cy + t * r)
                        ctx.stroke()
                    }
                    var px = cx + Math.max(-1, Math.min(1, gRoot.nx)) * (r - 12)
                    var py = cy - Math.max(-1, Math.min(1, gRoot.ny)) * (r - 12)
                    var puckCol = root.rcOk ? "#30D158" : "#8E8E93"
                    ctx.strokeStyle = puckCol; ctx.lineWidth = 2
                    ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(px, py); ctx.stroke()
                    ctx.fillStyle = puckCol
                    ctx.beginPath(); ctx.arc(px, py, 12, 0, Math.PI * 2); ctx.fill()
                    ctx.strokeStyle = "#FFFFFF"; ctx.lineWidth = 2; ctx.stroke()
                    ctx.fillStyle = "#FFFFFF"
                    ctx.beginPath(); ctx.arc(px, py, 3, 0, Math.PI * 2); ctx.fill()
                }
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.top: parent.top; anchors.topMargin: 5
                text: gRoot.title
                font.pixelSize: 8; font.weight: Font.Bold; color: Token.color_text_muted
            }
        }

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 8
            Text {
                text: gRoot.yLabel
                font.family: "JetBrains Mono"; font.pixelSize: 9; font.weight: Font.DemiBold
                color: root.rcOk ? root.okGreen : Token.color_text_muted
            }
            Text { text: "·"; font.pixelSize: 9; color: Token.color_text_muted }
            Text {
                text: gRoot.xLabel
                font.family: "JetBrains Mono"; font.pixelSize: 9; font.weight: Font.DemiBold
                color: Token.color_ui_textDim
            }
        }
    }

    Column {
        id: col
        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
        anchors.margins: 14
        spacing: 10

        // Header: Title + Zero-TX Guarantee Pill + Mode switcher + Close
        Item {
            width: parent.width; height: 24
            Row {
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "RC Radio Sticks"
                    font.pixelSize: 13; font.weight: Font.Bold; color: Token.color_ui_text
                }
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    height: 19; width: roTxt.implicitWidth + 14; radius: 9
                    color: Qt.alpha(root.okGreen, 0.16)
                    border.width: 1; border.color: Qt.alpha(root.okGreen, 0.5)
                    Text {
                        id: roTxt; anchors.centerIn: parent
                        text: "● RX TELEMETRY · 0 GCS TX"
                        font.pixelSize: 9; font.weight: Font.Bold; color: root.okGreen
                    }
                }
            }
            Row {
                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                spacing: 6
                SegControl {
                    width: 112
                    options: [{ id: "mode2", label: "M2" }, { id: "mode1", label: "M1" }]
                    current: root.stkMode
                    onPicked: function(id) { if (root.hasRc) RcMonitor.setStickMode(id) }
                }
                TextButton {
                    width: 24; height: 24; label: "×"
                    onClicked: if (root.hasRc) RcMonitor.setPanelOpen(false)
                }
            }
        }

        // PX4 COM_RC_IN_MODE Protection Guard Banner
        Rectangle {
            objectName: "px4RcGuardBanner"
            width: parent.width
            height: root.warnMode ? 52 : 34
            radius: 9
            color: root.warnMode ? Qt.alpha(root.warnAmber, 0.14)
                 : root.guarded ? Qt.alpha(root.okGreen, 0.12) : Token.color_ui_fill
            border.width: 1
            border.color: root.warnMode ? root.warnAmber
                        : root.guarded ? Qt.alpha(root.okGreen, 0.45) : Token.color_ui_line

            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10; spacing: 8
                Column {
                    Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 1
                    Text {
                        width: parent.width; elide: Text.ElideRight
                        text: root.warnMode
                              ? ("⚠ COM_RC_IN_MODE = " + RcMonitor.rcInMode + " (MAVLink override enabled)")
                              : root.guarded
                              ? "PX4 Guard: COM_RC_IN_MODE = 0 (RC Transmitter Only)"
                              : "PX4 Guard: Zero GCS stick TX enforced"
                        font.pixelSize: 10; font.weight: Font.Bold
                        color: root.warnMode ? root.warnAmber : (root.guarded ? root.okGreen : Token.color_ui_textDim)
                    }
                    Text {
                        visible: root.warnMode
                        width: parent.width; elide: Text.ElideRight
                        text: "Lock PX4 to RC Only so external GCS neutral packets are ignored."
                        font.pixelSize: 9; color: Token.color_ui_textDim
                    }
                }
                TextButton {
                    objectName: "lockRcOnlyBtn"
                    visible: root.warnMode
                    Layout.preferredWidth: 106; Layout.preferredHeight: 26
                    width: 106; height: 26; tone: "primary"
                    label: "Lock RC Only (0)"
                    onClicked: if (root.hasRc) RcMonitor.lockRcOnly()
                }
                Rectangle {
                    visible: root.guarded
                    Layout.preferredWidth: 64; Layout.preferredHeight: 20; radius: 10
                    color: Qt.alpha(root.okGreen, 0.22)
                    Text { anchors.centerIn: parent; text: "LOCKED"; font.pixelSize: 9; font.weight: Font.Bold; color: root.okGreen }
                }
            }
        }

        // Dual Aerospace Gimbals (Read-only mirror of physical transmitter RC_CHANNELS)
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 16
            RcGimbal {
                title: root.stkMode === "mode1" ? "LEFT · PIT / YAW (CH2/4)" : "LEFT · THR / YAW (CH3/4)"
                nx: root.hasRc ? RcMonitor.leftNormX : 0.0
                ny: root.hasRc ? RcMonitor.leftNormY : 0.0
                yLabel: root.stkMode === "mode1"
                        ? ("PIT " + (root.hasRc && RcMonitor.pitchUs > 0 ? RcMonitor.pitchUs + "µs" : "—"))
                        : ("THR " + (root.hasRc && RcMonitor.throttleUs > 0 ? RcMonitor.throttleUs + "µs" : "—"))
                xLabel: "YAW " + (root.hasRc && RcMonitor.yawUs > 0 ? RcMonitor.yawUs + "µs" : "—")
            }
            RcGimbal {
                title: root.stkMode === "mode1" ? "RIGHT · THR / ROL (CH3/1)" : "RIGHT · PIT / ROL (CH2/1)"
                nx: root.hasRc ? RcMonitor.rightNormX : 0.0
                ny: root.hasRc ? RcMonitor.rightNormY : 0.0
                yLabel: root.stkMode === "mode1"
                        ? ("THR " + (root.hasRc && RcMonitor.throttleUs > 0 ? RcMonitor.throttleUs + "µs" : "—"))
                        : ("PIT " + (root.hasRc && RcMonitor.pitchUs > 0 ? RcMonitor.pitchUs + "µs" : "—"))
                xLabel: "ROL " + (root.hasRc && RcMonitor.rollUs > 0 ? RcMonitor.rollUs + "µs" : "—")
            }
        }

        // AUX Switch & RSSI Strip
        Row {
            width: parent.width; spacing: 6
            Repeater {
                model: root.hasRc ? RcMonitor.auxChannels : []
                delegate: Rectangle {
                    required property var modelData
                    width: (parent.width - 18) / 4; height: 32; radius: 7
                    color: modelData.ok ? Qt.alpha(root.okGreen, 0.14) : Token.color_ui_fill
                    border.width: 1
                    border.color: modelData.ok ? Qt.alpha(root.okGreen, 0.45) : Token.color_ui_line
                    Column {
                        anchors.centerIn: parent; spacing: 1
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: modelData.label; font.pixelSize: 8; font.weight: Font.Bold
                            color: Token.color_text_muted
                        }
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: modelData.text; font.pixelSize: 9; font.weight: Font.Bold
                            color: modelData.ok ? root.okGreen : Token.color_ui_textDim
                        }
                    }
                }
            }
        }
    }
}
