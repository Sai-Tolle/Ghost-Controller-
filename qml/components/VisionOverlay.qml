import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Camera-view HUD overlays + UI mouse/touch gesture layer + floating control / live 3D map card
// for PX4 OFFBOARD Vision Modes (Person Detection & Tracking, Monocular Depth Estimation).
Item {
    id: root
    objectName: "visionOverlay"

    property real topInset: Token.dimension_hud_topBarHeight
    property bool link: false
    property bool expanded3D: false
    property real videoX: 0
    property real videoY: 0
    property real videoW: width
    property real videoH: height
    signal openFull3DMap()

    readonly property bool hasVision: typeof Vision !== "undefined" && Vision !== null
    visible: hasVision
    readonly property string vMode: hasVision ? Vision.visionMode : "off"
    readonly property bool activeMode: vMode !== "off"
    readonly property bool gesturesOn: activeMode && hasVision && Vision.gesturesArmed
    readonly property var pSt: hasVision ? Vision.personState : ({})
    readonly property var dSt: hasVision ? Vision.depthState : ({})

    property string toastText: ""
    Timer {
        id: toastTimer
        interval: 2200
        onTriggered: root.toastText = ""
    }
    Connections {
        target: root.hasVision ? Vision : null
        function onGestureFeedback(text) {
            root.toastText = text
            toastTimer.restart()
        }
    }

    // ---- Camera-View Interactive Gesture Surface & Vector Overlays -----------------------
    Item {
        id: gestureSurface
        objectName: "visionGestureSurface"
        x: root.videoW > 0 ? root.videoX : 0
        y: root.videoH > 0 ? root.videoY : 0
        width: root.videoW > 0 ? root.videoW : parent.width
        height: root.videoH > 0 ? root.videoH : parent.height
        visible: root.activeMode

        property real pressX: 0
        property real pressY: 0
        property real curX: 0
        property real curY: 0
        property bool dragging: false
        property real rippleX: -1
        property real rippleY: -1

        // YOLO candidate boxes + locked target reticle (Person Tracking)
        Repeater {
            model: (root.vMode === "person_track" && root.pSt.candidates) ? root.pSt.candidates : []
            delegate: Rectangle {
                required property var modelData
                readonly property var b: modelData.bbox || [0, 0, 0, 0]
                x: Number(b[0]) * gestureSurface.width
                y: Number(b[1]) * gestureSurface.height
                width: Math.max(4, (Number(b[2]) - Number(b[0])) * gestureSurface.width)
                height: Math.max(4, (Number(b[3]) - Number(b[1])) * gestureSurface.height)
                color: "transparent"
                border.width: 1.5
                border.color: "#38BDF8"
                radius: 4
                opacity: 0.78
                Text {
                    anchors.left: parent.left; anchors.bottom: parent.top; anchors.bottomMargin: 2
                    text: Math.round(Number(modelData.conf || 0) * 100) + "%"
                    font.pixelSize: 10; font.weight: Font.DemiBold
                    color: "#38BDF8"
                }
            }
        }

        // Active locked person bounding box
        Rectangle {
            id: lockedTargetBox
            readonly property var tb: (root.vMode === "person_track" && root.pSt.target_bbox) ? root.pSt.target_bbox : null
            visible: tb !== null && tb.length === 4
            x: tb ? Number(tb[0]) * gestureSurface.width : 0
            y: tb ? Number(tb[1]) * gestureSurface.height : 0
            width: tb ? Math.max(6, (Number(tb[2]) - Number(tb[0])) * gestureSurface.width) : 0
            height: tb ? Math.max(6, (Number(tb[3]) - Number(tb[1])) * gestureSurface.height) : 0
            color: Qt.rgba(0.13, 0.77, 0.37, 0.10)
            border.width: 2.5
            border.color: (root.pSt.track_active) ? "#22C55E" : "#F59E0B"
            radius: 6
            Rectangle {
                anchors.left: parent.left; anchors.bottom: parent.top; anchors.bottomMargin: 4
                height: 20; width: lockLbl.implicitWidth + 12; radius: 4
                color: (root.pSt.track_active) ? "#22C55E" : "#F59E0B"
                Text {
                    id: lockLbl
                    anchors.centerIn: parent
                    text: (root.pSt.state || "TRACK") + " · " + Math.round(Number(root.pSt.track_conf || 0) * 100) + "%"
                    font.pixelSize: 10; font.weight: Font.Bold; color: "#0B1117"
                }
            }
        }

        // Depth 5-sector clearance HUD across bottom of camera view
        Row {
            id: sectorBars
            visible: root.vMode === "depth" && root.dSt.sectors_m !== undefined
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 78
            spacing: 8
            Repeater {
                model: ["far_left", "left", "center", "right", "far_right"]
                delegate: Column {
                    required property string modelData
                    readonly property var sm: root.dSt.sectors_m || ({})
                    readonly property real distM: sm[modelData] !== undefined ? Number(sm[modelData]) : 0.0
                    readonly property color barCol: distM >= 1.75 ? "#22C55E"
                                                  : distM >= 1.25 ? "#F59E0B" : "#EF4444"
                    spacing: 2
                    width: 68
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: distM > 0 ? distM.toFixed(1) + "m" : "--"
                        font.pixelSize: 11; font.weight: Font.Bold
                        font.features: { "tnum": 1 }
                        color: barCol
                        style: Text.Outline; styleColor: "#000000"
                    }
                    Rectangle {
                        width: 68; height: 10; radius: 5
                        color: Qt.rgba(0, 0, 0, 0.55)
                        border.width: 1; border.color: Qt.rgba(1, 1, 1, 0.16)
                        Rectangle {
                            anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom
                            radius: 5
                            width: Math.max(6, Math.min(parent.width, (distM / 6.0) * parent.width))
                            color: barCol
                        }
                    }
                }
            }
        }

        // Drag preview rectangle (Person Track) or vector arrow (Depth Explorer)
        Rectangle {
            visible: gestureSurface.dragging && root.vMode === "person_track"
            x: Math.min(gestureSurface.pressX, gestureSurface.curX)
            y: Math.min(gestureSurface.pressY, gestureSurface.curY)
            width: Math.abs(gestureSurface.curX - gestureSurface.pressX)
            height: Math.abs(gestureSurface.curY - gestureSurface.pressY)
            color: Qt.rgba(0.22, 0.74, 0.97, 0.15)
            border.width: 2; border.color: "#38BDF8"; radius: 4
        }
        Canvas {
            visible: gestureSurface.dragging && root.vMode === "depth"
            anchors.fill: parent
            onVisibleChanged: if (visible) requestPaint()
            property real x1: gestureSurface.pressX
            property real y1: gestureSurface.pressY
            property real x2: gestureSurface.curX
            property real y2: gestureSurface.curY
            onX2Changed: if (visible) requestPaint()
            onY2Changed: if (visible) requestPaint()
            onPaint: {
                var ctx = getContext("2d")
                ctx.reset()
                ctx.strokeStyle = "#38BDF8"
                ctx.lineWidth = 3
                ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke()
                ctx.fillStyle = "#38BDF8"
                ctx.beginPath(); ctx.arc(x2, y2, 6, 0, Math.PI * 2); ctx.fill()
            }
        }

        // Click target reticle ripple
        Rectangle {
            visible: gestureSurface.rippleX >= 0
            x: gestureSurface.rippleX - width * 0.5
            y: gestureSurface.rippleY - height * 0.5
            width: 34; height: 34; radius: 17
            color: "transparent"; border.width: 2; border.color: "#22C55E"
            Timer { id: rippleClear; interval: 900; onTriggered: gestureSurface.rippleX = -1 }
        }

        MouseArea {
            anchors.fill: parent
            enabled: root.gesturesOn
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            cursorShape: root.gesturesOn ? Qt.CrossCursor : Qt.ArrowCursor

            onPressed: function(mouse) {
                if (mouse.button === Qt.RightButton) {
                    if (root.vMode === "person_track") Vision.sendPersonUnlock()
                    else if (root.vMode === "depth") Vision.sendDepthBrake()
                    return
                }
                gestureSurface.pressX = mouse.x
                gestureSurface.pressY = mouse.y
                gestureSurface.curX = mouse.x
                gestureSurface.curY = mouse.y
                gestureSurface.dragging = false
            }
            onPositionChanged: function(mouse) {
                if (!(mouse.buttons & Qt.LeftButton)) return
                gestureSurface.curX = mouse.x
                gestureSurface.curY = mouse.y
                if (Math.hypot(mouse.x - gestureSurface.pressX, mouse.y - gestureSurface.pressY) >= 14) {
                    gestureSurface.dragging = true
                }
            }
            onReleased: function(mouse) {
                if (mouse.button !== Qt.LeftButton) return
                var w = Math.max(1, gestureSurface.width)
                var h = Math.max(1, gestureSurface.height)
                if (gestureSurface.dragging) {
                    gestureSurface.dragging = false
                    if (root.vMode === "person_track") {
                        Vision.sendPersonBox(
                            gestureSurface.pressX / w, gestureSurface.pressY / h,
                            mouse.x / w, mouse.y / h
                        )
                    } else if (root.vMode === "depth") {
                        Vision.sendDepthDrag(
                            (mouse.x - gestureSurface.pressX) / w,
                            (mouse.y - gestureSurface.pressY) / h
                        )
                    }
                } else {
                    gestureSurface.rippleX = mouse.x
                    gestureSurface.rippleY = mouse.y
                    rippleClear.restart()
                    var u = mouse.x / w
                    var v = mouse.y / h
                    if (root.vMode === "person_track") Vision.sendPersonClick(u, v)
                    else if (root.vMode === "depth") Vision.sendDepthClickSteer(u, v)
                }
            }
            onDoubleClicked: function(mouse) {
                if (mouse.button === Qt.LeftButton && root.vMode === "depth") {
                    Vision.sendDepthBrake()
                }
            }
        }
    }

    // Gesture feedback toast (top-center below TopBar)
    Rectangle {
        visible: root.toastText !== ""
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top; anchors.topMargin: root.topInset + 14
        width: toastLbl.implicitWidth + 24; height: 28; radius: 14
        color: Qt.rgba(0.06, 0.09, 0.14, 0.88)
        border.width: 1; border.color: Token.color_accent_primary
        Text {
            id: toastLbl
            anchors.centerIn: parent
            text: root.toastText
            font.pixelSize: 12; font.weight: Font.DemiBold; color: "#E2E8F0"
        }
    }

    // ---- Floating Vision Mode, Manual Teleop & Live 3D Map Card (bottom-right) ----------
    Rectangle {
        id: visionCard
        objectName: "visionControlCard"
        anchors.right: parent.right
        anchors.rightMargin: (typeof Theme !== "undefined" && Theme !== null && Theme.hudTapes && root.link)
                             ? Token.dimension_hud_tapeWidth + 14 : 16
        anchors.bottom: parent.bottom
        anchors.bottomMargin: (typeof Video !== "undefined" && Video !== null && Video.pipEnabled) ? 186 : 16
        width: root.vMode === "depth" ? 310 : (parent.width < 1260 ? 248 : 276)
        height: cardCol.implicitHeight + 24
        radius: Token.dimension_radius_xl
        color: Token.color_ui_glassStrong
        border.width: 1
        border.color: (root.hasVision && Vision.engaged) ? Token.color_status_ok
                    : root.activeMode ? Token.color_accent_primary
                    : Token.color_ui_line
        z: 16
        SoftShadow { visible: true }

        Column {
            id: cardCol
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: 12
            spacing: 7

            Item {
                width: parent.width; height: 22
                Row {
                    anchors.verticalCenter: parent.verticalCenter; spacing: 6
                    Rectangle {
                        width: 7; height: 7; radius: 3.5; anchors.verticalCenter: parent.verticalCenter
                        color: (root.hasVision && Vision.engaged) ? Token.color_status_ok
                             : (root.hasVision && Vision.connected) ? Token.color_accent_primary
                             : Token.color_text_muted
                    }
                    Text {
                        text: "Vision Offboard"
                        font.pixelSize: 13; font.weight: Font.DemiBold; color: Token.color_ui_text
                        anchors.verticalCenter: parent.verticalCenter
                    }
                }
                Rectangle {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    width: vStatusTxt.implicitWidth + 14; height: 18; radius: 9
                    color: Qt.alpha(root.hasVision && Vision.connected ? Token.color_status_ok : Token.color_text_muted, 0.18)
                    Text {
                        id: vStatusTxt
                        anchors.centerIn: parent
                        text: root.hasVision && Vision.connected
                              ? (Vision.px4ModesRegistered ? "PX4 + ROS2" : "ROS2 Live")
                              : "Standby"
                        font.pixelSize: 10; font.weight: Font.DemiBold
                        color: root.hasVision && Vision.connected ? Token.color_status_ok : Token.color_text_muted
                    }
                }
            }

            Text {
                width: parent.width
                elide: Text.ElideRight
                text: root.vMode === "person_track"
                      ? "ROS2 /vision/target_lock · YOLO Tracker"
                      : root.vMode === "depth"
                      ? "ROS2 /depth/map_cloud · Trajectory"
                      : "Micro-XRCE-DDS · /fmu/out/* synced"
                font.family: "JetBrains Mono"
                font.pixelSize: 9
                color: Token.color_text_muted
            }

            SegControl {
                width: parent.width
                options: [
                    { id: "off", label: "Off" },
                    { id: "person_track", label: "Track" },
                    { id: "depth", label: "Depth" }
                ]
                current: root.vMode
                onPicked: function(id) {
                    if (root.hasVision) Vision.setVisionMode(id)
                }
            }

            RowLayout {
                visible: root.activeMode
                width: parent.width
                spacing: 6
                HudCmdButton {
                    objectName: "visionEngageBtn"
                    Layout.fillWidth: true; Layout.preferredHeight: 34
                    label: (root.hasVision && Vision.engaged)
                           ? "Disengage"
                           : (root.hasVision && Vision.px4ModesRegistered ? "Activate Mode" : "Engage Offboard")
                    tone: (root.hasVision && Vision.engaged) ? "danger" : "primary"
                    onClicked: if (root.hasVision) Vision.setEngaged(!Vision.engaged)
                }
                TextButton {
                    visible: root.hasVision && !Vision.connected
                    Layout.preferredHeight: 34; Layout.preferredWidth: 70
                    height: 34; width: 70
                    label: "Launch"
                    onClicked: Vision.launchStack(root.vMode, "gz", root.vMode === "depth" ? 1.5 : 2.0)
                }
            }

            // Person Tracking summary row
            Column {
                visible: root.vMode === "person_track"
                width: parent.width; spacing: 6
                Text {
                    width: parent.width; wrapMode: Text.Wrap
                    text: "Click person or drag box on video to lock target. Right-click unlocks."
                    font.pixelSize: 11; color: Token.color_ui_textDim
                }
                RowLayout {
                    width: parent.width; spacing: 6
                    Text {
                        objectName: "personStateText"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        elide: Text.ElideRight
                        text: "State: " + (root.pSt.state || "IDLE") + " · Dets: " + (root.pSt.detections || 0)
                        font.pixelSize: 11; font.weight: Font.Medium; color: Token.color_ui_text
                    }
                    TextButton {
                        objectName: "personUnlockBtn"
                        Layout.preferredHeight: 26; Layout.preferredWidth: 64
                        height: 26; width: 64; label: "Unlock"
                        onClicked: if (root.hasVision) Vision.sendPersonUnlock()
                    }
                }
            }

            // Monocular Depth submodes + Manual teleop pad + Live 3D map
            Column {
                visible: root.vMode === "depth"
                width: parent.width; spacing: 6

                SegControl {
                    width: parent.width
                    options: [
                        { id: "MANUAL", label: "Manual" },
                        { id: "EXPLORE", label: "Explore" },
                        { id: "HOVER", label: "Brake" }
                    ]
                    current: root.dSt.submode || (root.hasVision ? Vision.depthSubmode : "MANUAL")
                    onPicked: function(id) {
                        if (!root.hasVision) return
                        if (id === "EXPLORE") Vision.sendDepthExplore(true)
                        else if (id === "HOVER") Vision.sendDepthBrake()
                        else Vision.setDepthSubmode("MANUAL")
                    }
                }

                Text {
                    width: parent.width; wrapMode: Text.Wrap
                    text: "Gestures: Click = steer · Drag = yaw/alt · 2×Click = brake"
                    font.pixelSize: 10; color: Token.color_ui_textDim
                }

                // Compact operator manual flight pad while building live 3D map
                GridLayout {
                    visible: (root.dSt.submode || (root.hasVision ? Vision.depthSubmode : "MANUAL")) === "MANUAL"
                    width: parent.width; columns: 4; columnSpacing: 4; rowSpacing: 4
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "YawL"; onClicked: Vision.sendDepthTeleop(0, 0, 0, 0.45) }
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "Fwd"; tone: "primary"; onClicked: Vision.sendDepthTeleop(0.55, 0, 0, 0) }
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "YawR"; onClicked: Vision.sendDepthTeleop(0, 0, 0, -0.45) }
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "Up+"; onClicked: Vision.sendDepthTeleop(0, 0, 0.35, 0) }
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "Left"; onClicked: Vision.sendDepthTeleop(0, 0.40, 0, 0) }
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "Back"; onClicked: Vision.sendDepthTeleop(-0.45, 0, 0, 0) }
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "Right"; onClicked: Vision.sendDepthTeleop(0, -0.40, 0, 0) }
                    HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 28; label: "Dn−"; onClicked: Vision.sendDepthTeleop(0, 0, -0.35, 0) }
                }

                // Live 3D Map preview inside FlightView
                PointCloudCanvas {
                    width: parent.width
                    height: 158
                    radius: Token.dimension_radius_md
                    compactMode: true
                    border.width: 1; border.color: Token.color_ui_line
                }

                RowLayout {
                    width: parent.width; spacing: 6
                    HudCmdButton {
                        objectName: "savePlyBtn"
                        Layout.fillWidth: true; Layout.preferredHeight: 30
                        label: "Save 3D (.ply)"
                        tone: "primary"
                        onClicked: if (root.hasVision) Vision.saveDepthMap("")
                    }
                    TextButton {
                        Layout.preferredHeight: 30; Layout.preferredWidth: 62
                        height: 30; width: 62; label: "3D View"
                        onClicked: root.openFull3DMap()
                    }
                    TextButton {
                        Layout.preferredHeight: 30; Layout.preferredWidth: 48
                        height: 30; width: 48; label: "Clear"
                        onClicked: if (root.hasVision) Vision.clearDepthMap()
                    }
                }
            }
        }
    }
}
