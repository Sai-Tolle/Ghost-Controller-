import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"

// Video-first flight HUD. Full-bleed live video with NO overlay effects
// (no vignette, no tint); HUD linework is white with a soft shadow so it stays
// legible on any footage. Layout (unchanged): SPEED tape left edge, ALT tape
// right edge, heading + roll arc top-centre, pitch ladder + bore-sight centre,
// YAW/PITCH/CLIMB chips bottom-centre, command dock bottom-left, map button
// top-right.
Item {
    id: root
    signal openMap()
    signal openLink()
    signal openVideo()

    readonly property var tm: Telemetry.telemetry
    readonly property bool link: tm.connected
    readonly property bool guidedActive: link && tm.armed && (tm.mode === "GUIDED" || tm.mode === "GUIDED_NOGPS")
    property bool nudgeOpen: false
    onGuidedActiveChanged: if (!guidedActive) nudgeOpen = false
    readonly property bool showVideo: Video.hasFrame
    property bool wasLive: false          // latches once frames were seen
    onShowVideoChanged: if (showVideo) wasLive = true
    onLinkChanged: if (link) wasLive = showVideo        // new link session: forget the previous vehicle's camera
    readonly property real topInset: Token.dimension_hud_topBarHeight

    // ---- video layer ---------------------------------------------------------
    readonly property bool camAvailable: typeof Camera !== "undefined" && Camera !== null && Camera.available
    readonly property var activePaletteObj: {
        var pals = Video.thermalPalettes || []
        for (var i = 0; i < pals.length; ++i) {
            if (pals[i].id === Video.thermalPalette) return pals[i]
        }
        return null
    }
    Rectangle { anchors.fill: parent; color: Token.color_hud_videoBg }
    Image {
        id: videoImg
        anchors.fill: parent
        visible: root.showVideo
        source: root.showVideo ? "image://video/" + Video.frameSeq : ""
        fillMode: Image.PreserveAspectFit        // never crop or stretch the camera image
        cache: false
        asynchronous: false

        // Radiometric Min/Max temperature spot markers aligned to fitted image rect
        Item {
            id: radiometricOverlay
            objectName: "radiometricOverlay"
            readonly property bool ok: root.showVideo && root.camAvailable && Camera.radiometric
            visible: ok
            x: (videoImg.width - videoImg.paintedWidth) / 2
            y: (videoImg.height - videoImg.paintedHeight) / 2
            width: videoImg.paintedWidth
            height: videoImg.paintedHeight

            // Hot spot (max)
            Item {
                id: hotSpot
                readonly property var th: root.camAvailable ? Camera.thermal : ({})
                visible: typeof th.max_x === "number" && typeof th.max_y === "number"
                x: (th.max_x || 0) * parent.width
                y: (th.max_y || 0) * parent.height
                Rectangle {
                    anchors.centerIn: parent
                    width: 14; height: 14; radius: 7
                    color: "transparent"; border.width: 2; border.color: "#FF453A"
                }
                Rectangle {
                    x: 10; y: -10
                    width: maxLbl.implicitWidth + 10; height: 18; radius: 4
                    color: Qt.rgba(0, 0, 0, 0.72)
                    Text {
                        id: maxLbl
                        anchors.centerIn: parent
                        text: typeof hotSpot.th.max === "number" ? hotSpot.th.max.toFixed(1) + "°C" : ""
                        font.pixelSize: 10; font.weight: Font.Bold; color: "#FF6961"
                    }
                }
            }
            // Cold spot (min)
            Item {
                id: coldSpot
                readonly property var th: root.camAvailable ? Camera.thermal : ({})
                visible: typeof th.min_x === "number" && typeof th.min_y === "number"
                x: (th.min_x || 0) * parent.width
                y: (th.min_y || 0) * parent.height
                Rectangle {
                    anchors.centerIn: parent
                    width: 14; height: 14; radius: 7
                    color: "transparent"; border.width: 2; border.color: "#38BDF8"
                }
                Rectangle {
                    x: 10; y: -10
                    width: minLbl.implicitWidth + 10; height: 18; radius: 4
                    color: Qt.rgba(0, 0, 0, 0.72)
                    Text {
                        id: minLbl
                        anchors.centerIn: parent
                        text: typeof coldSpot.th.min === "number" ? coldSpot.th.min.toFixed(1) + "°C" : ""
                        font.pixelSize: 10; font.weight: Font.Bold; color: "#7DD3FC"
                    }
                }
            }
        }
    }

    // ---- heading tape + roll scale (top centre; clears the alert banner) --------------
    HeadingTape {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 56
        width: Math.min(480, parent.width * 0.36)
        heading: root.tm.heading
        visible: root.link
    }
    RollArc {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 140
        width: 300; height: 64
        roll: root.tm.roll
        visible: root.link
    }

    VisionOverlay {
        id: visionOverlay
        anchors.fill: parent
        visible: typeof Vision !== "undefined" && Vision !== null
        topInset: root.topInset
        link: root.link
        videoX: (root.showVideo && videoImg.paintedWidth > 0) ? (videoImg.width - videoImg.paintedWidth) * 0.5 : 0
        videoY: (root.showVideo && videoImg.paintedHeight > 0) ? (videoImg.height - videoImg.paintedHeight) * 0.5 : 0
        videoW: (root.showVideo && videoImg.paintedWidth > 0) ? videoImg.paintedWidth : width
        videoH: (root.showVideo && videoImg.paintedHeight > 0) ? videoImg.paintedHeight : height
        onOpenFull3DMap: root.openMap()
    }

    PitchLadder {
        anchors.centerIn: parent
        pitch: root.tm.pitch
        showReference: false
        visible: root.link
    }

    Canvas {                                         // bore-sight
        anchors.centerIn: parent
        width: 220; height: 40
        visible: root.link
        property color ink: Token.hudInk
        property color shadow: Token.hudInkShadow
        onInkChanged: requestPaint()
        onShadowChanged: requestPaint()
        onPaint: {
            var ctx = getContext("2d"); ctx.reset()
            ctx.shadowColor = shadow; ctx.shadowBlur = 5
            ctx.strokeStyle = ink; ctx.lineWidth = 2.25
            ctx.lineCap = "round"; ctx.lineJoin = "round"
            var cx = width / 2, cy = height / 2
            ctx.beginPath(); ctx.arc(cx, cy, 6, 0, Math.PI * 2); ctx.stroke()
            ctx.beginPath()
            ctx.moveTo(cx - 100, cy); ctx.lineTo(cx - 50, cy); ctx.lineTo(cx - 50, cy + 10)
            ctx.moveTo(cx + 100, cy); ctx.lineTo(cx + 50, cy); ctx.lineTo(cx + 50, cy + 10)
            ctx.stroke()
        }
    }

    // ---- tapes ---------------------------------------------------------------------------
    EdgeTape {
        anchors { left: parent.left; top: parent.top; bottom: parent.bottom; topMargin: root.topInset }
        width: Token.dimension_hud_tapeWidth
        value: root.tm.speed; step: 1
        minValue: 0
        title: "Speed"; readout: root.tm.speed.toFixed(1); unit: "m/s"
        side: "left"
        visible: root.link
    }
    EdgeTape {
        anchors { right: parent.right; top: parent.top; bottom: parent.bottom; topMargin: root.topInset }
        width: Token.dimension_hud_tapeWidth
        value: root.tm.altitude; step: 2
        title: "Altitude"; readout: root.tm.altitude.toFixed(1); unit: "m"
        side: "right"
        visible: root.link
    }

    // ---- map button (top right) -------------------------------------------------------------
    Rectangle {
        id: mapBtn
        objectName: "mapBtn"
        width: 44; height: 44; radius: 22
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 16
        anchors.right: parent.right
        anchors.rightMargin: 16
        color: mapTap.pressed ? Token.color_ui_glassStrong : Token.color_ui_glass
        border.width: 1
        border.color: mapHover.hovered ? Token.color_ui_lineStrong : Token.color_ui_line
        scale: mapTap.pressed ? 0.94 : 1
        Behavior on scale { NumberAnimation { duration: Token.motion_fast } }
        Behavior on color { ColorAnimation { duration: Token.motion_fast } }
        Icon { anchors.centerIn: parent; name: "map"; size: 20; color: Token.color_ui_text }
        HoverHandler { id: mapHover; cursorShape: Qt.PointingHandCursor }
        TapHandler {
            id: mapTap
            gesturePolicy: TapHandler.ReleaseWithinBounds
            onTapped: root.openMap()          // was `Window.window.viewMode = "map"`, which is null inside a handler
        }
    }

    // ---- command dock (bottom left) ----------------------------------------------------------
    Rectangle {
        anchors.left: parent.left
        anchors.bottom: parent.bottom
        anchors.leftMargin: 16
        anchors.bottomMargin: 16
        width: 264
        height: dock.implicitHeight + 28
        radius: Token.dimension_radius_xl
        color: Token.color_ui_glass
        border.width: 1
        border.color: Token.color_ui_line
        SoftShadow { visible: true }
    }
    Column {
        id: dock
        anchors.left: parent.left
        anchors.bottom: parent.bottom
        anchors.leftMargin: 30
        anchors.bottomMargin: 30
        width: 236
        spacing: 8
        enabled: root.link

        Item {                                        // dock header: title + armed state
            width: parent.width; height: 24
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Commands"
                font.pixelSize: Token.typography_size_lg; font.weight: Font.DemiBold
                color: Token.color_ui_text
            }
            Rectangle {
                id: dockState
                readonly property color tone: !root.link ? Token.color_text_muted
                                            : root.tm.armed ? Token.color_status_warn : Token.color_status_ok
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: dockStateText.implicitWidth + 16; height: 20; radius: 10
                color: Qt.alpha(tone, 0.18)
                Text {
                    id: dockStateText
                    anchors.centerIn: parent
                    text: !root.link ? "Offline" : root.tm.armed ? "Armed" : "Safe"
                    font.pixelSize: 11; font.weight: Font.DemiBold
                    color: dockState.tone
                }
            }
        }

        GridLayout {
            width: parent.width
            columns: 2
            columnSpacing: 8
            rowSpacing: 8
            HudCmdButton {
                objectName: "armBtn"
                Layout.fillWidth: true; Layout.preferredHeight: 40
                label: root.tm.armed ? "Disarm" : "Arm"
                onClicked: root.tm.armed ? Vehicle.disarm() : Vehicle.arm()
            }
            HudCmdButton {
                objectName: "takeoffBtn"
                Layout.fillWidth: true; Layout.preferredHeight: 40
                label: "Takeoff"
                sublabel: Vehicle.takeoffAltitude.toFixed(0) + " m"
                onClicked: {
                    if (takeoffPopover.opened) {
                        takeoffPopover.close()
                    } else {
                        root.nudgeOpen = false
                        takeoffPopover.open()
                    }
                }
            }
            HudCmdButton {
                Layout.fillWidth: true; Layout.preferredHeight: 40
                label: "Land"
                onClicked: Vehicle.land()
            }
            HudCmdButton {
                Layout.fillWidth: true; Layout.preferredHeight: 40
                label: "RTL"
                onClicked: Vehicle.rtl()
            }
            HudCmdButton {
                objectName: "holdBtn"
                readonly property bool hasTb: typeof Vehicle !== "undefined" && Vehicle !== null && Vehicle.tracebackAvailable
                Layout.fillWidth: true; Layout.preferredHeight: 40
                Layout.columnSpan: hasTb ? 1 : 2
                label: "Hold"
                onClicked: Vehicle.hold()
            }
            HudCmdButton {
                objectName: "tracebackBtn"
                visible: typeof Vehicle !== "undefined" && Vehicle !== null && Vehicle.tracebackAvailable
                Layout.fillWidth: true; Layout.preferredHeight: 40
                label: "Traceback"
                tone: "primary"
                onClicked: Vehicle.traceback()
            }
        }
        HudCmdButton {
            objectName: "nudgeToggleBtn"
            visible: root.guidedActive
            width: parent.width
            label: nudgePad.visible ? "Hide Guided Move" : "Guided Move (Nudge) ›"
            onClicked: {
                takeoffPopover.close()
                if (typeof Joystick !== "undefined" && Joystick !== null) Joystick.setPanelOpen(false)
                root.nudgeOpen = !root.nudgeOpen
            }
        }
        HudCmdButton {
            objectName: "manualStickToggleBtn"
            visible: typeof Joystick !== "undefined" && Joystick !== null
            width: parent.width
            label: (typeof Joystick !== "undefined" && Joystick !== null && Joystick.txEnabled)
                   ? "Manual Stick · TX ON"
                   : (typeof Joystick !== "undefined" && Joystick !== null && Joystick.panelOpen)
                     ? "Hide Manual Stick" : "Manual Stick ›"
            tone: (typeof Joystick !== "undefined" && Joystick !== null && Joystick.txEnabled) ? "danger" : "neutral"
            onClicked: {
                takeoffPopover.close()
                root.nudgeOpen = false
                if (typeof Joystick !== "undefined" && Joystick !== null) {
                    Joystick.setPanelOpen(!Joystick.panelOpen)
                }
            }
        }
        HudCmdButton {
            width: parent.width
            label: "Start Mission"
            tone: "primary"
            enabled: root.link && Mission.commandable && Mission.waypoints.length > 0
            onClicked: Mission.startMission()
        }
        HudCmdButton {
            width: parent.width
            label: "Kill Switch"
            tone: "danger"
            onDoubleClicked: Vehicle.kill()
        }
    }

    VirtualStickOverlay {
        id: virtualStickOverlay
        visible: typeof Joystick !== "undefined" && Joystick !== null && Joystick.panelOpen
        anchors.left: parent.left; anchors.leftMargin: 292
        anchors.bottom: parent.bottom; anchors.bottomMargin: 16
        z: 15
    }

    TakeoffPopover {
        id: takeoffPopover
        x: 292
        y: Math.max(16, root.height - height - 16)
        onTakeoffRequested: function(altMetres) {
            Vehicle.takeoff(altMetres)
        }
    }

    // ---- Guided local nudge pad (works in both GUIDED and GUIDED_NOGPS) ----
    Rectangle {
        id: nudgePad
        objectName: "nudgePad"
        visible: root.guidedActive && root.nudgeOpen
        enabled: root.guidedActive
        anchors.left: parent.left; anchors.leftMargin: 292
        anchors.bottom: parent.bottom; anchors.bottomMargin: 16
        width: 232
        height: nudgeCol.implicitHeight + 28
        radius: Token.dimension_radius_xl
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        property real stepM: 2.0
        SoftShadow { visible: true }

        Column {
            id: nudgeCol
            anchors.fill: parent; anchors.margins: 14
            spacing: 8
            Item {
                width: parent.width; height: 22
                Text { anchors.verticalCenter: parent.verticalCenter; text: "Guided Move"; font.pixelSize: 13; font.weight: Font.DemiBold; color: Token.color_ui_text }
                SegControl {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    width: 112
                    options: [{ id: "1", label: "1m" }, { id: "2", label: "2m" }, { id: "5", label: "5m" }]
                    current: String(nudgePad.stepM)
                    onPicked: function(id) { nudgePad.stepM = Number(id) }
                }
            }
            GridLayout {
                width: parent.width; columns: 3; columnSpacing: 6; rowSpacing: 6
                HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 38; label: "Up +" + nudgePad.stepM + "m"; onClicked: Vehicle.nudge(0, 0, Math.min(2, nudgePad.stepM)) }
                HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 38; label: "Fwd"; tone: "primary"; onClicked: Vehicle.nudge(nudgePad.stepM, 0, 0) }
                HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 38; label: "Dn -" + nudgePad.stepM + "m"; onClicked: Vehicle.nudge(0, 0, -Math.min(2, nudgePad.stepM)) }
                HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 38; label: "Left"; onClicked: Vehicle.nudge(0, -nudgePad.stepM, 0) }
                HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 38; label: "Back"; onClicked: Vehicle.nudge(-nudgePad.stepM, 0, 0) }
                HudCmdButton { Layout.fillWidth: true; Layout.preferredHeight: 38; label: "Right"; onClicked: Vehicle.nudge(0, nudgePad.stepM, 0) }
            }
        }
    }

    // ---- YAW / PITCH / CLIMB (bottom centre): one capsule, hairline-divided ----------------
    Rectangle {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 16
        visible: root.link
        width: attRow.implicitWidth
        height: 52
        radius: Token.dimension_radius_lg
        color: Token.color_ui_glass
        border.width: 1
        border.color: Token.color_ui_line
        Row {
            id: attRow
            anchors.verticalCenter: parent.verticalCenter
            Repeater {
                model: [
                    { label: "Yaw",   value: root.tm.heading.toFixed(1) + "°" },
                    { label: "Pitch", value: root.tm.pitch.toFixed(1) + "°" },
                    { label: "Climb", value: (root.tm.climb >= 0 ? "+" : "") + root.tm.climb.toFixed(1) + " m/s" },
                ]
                delegate: Item {
                    id: chip
                    required property var modelData
                    required property int index
                    width: Math.max(92, chipCol.implicitWidth + 32)
                    height: 52
                    Rectangle {
                        visible: chip.index > 0
                        width: 1; height: 26
                        anchors.verticalCenter: parent.verticalCenter
                        color: Token.color_ui_line
                    }
                    Column {
                        id: chipCol
                        anchors.centerIn: parent
                        spacing: 1
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: chip.modelData.label
                            font.pixelSize: 11
                            color: Token.color_ui_textDim
                        }
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: chip.modelData.value
                            font.features: { "tnum": 1 }
                            font.pixelSize: 17; font.weight: Font.DemiBold
                            color: Token.color_ui_text
                        }
                    }
                }
            }
            Item {
                visible: root.tm.connected && root.tm.rangefinder_m !== null && root.tm.rangefinder_m !== undefined
                width: visible ? Math.max(92, rngCol.implicitWidth + 32) : 0
                height: 52
                Rectangle {
                    width: 1; height: 26
                    anchors.verticalCenter: parent.verticalCenter
                    color: Token.color_ui_line
                }
                Column {
                    id: rngCol
                    anchors.centerIn: parent
                    spacing: 1
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "AGL"
                        font.pixelSize: 11
                        color: Token.color_ui_textDim
                    }
                    Text {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: root.tm.rangefinder_m !== null && root.tm.rangefinder_m !== undefined
                              ? Number(root.tm.rangefinder_m).toFixed(2) + " m" : "—"
                        font.features: { "tnum": 1 }
                        font.pixelSize: 17; font.weight: Font.DemiBold
                        color: root.tm.rangefinder_ok ? Token.color_ui_text : Token.color_status_warn
                    }
                }
            }
        }
    }

    // ---- live-stream FPS (top left, only while video is flowing) ----------------------
    Text {
        visible: root.showVideo
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 10
        anchors.leftMargin: 100
        text: Video.fps.toFixed(0) + " fps"
        font.pixelSize: 11; font.weight: Font.Medium
        color: Qt.alpha(Token.hudInk, 0.85)
        style: Text.Outline
        styleColor: Token.hudInkShadow
    }

    // ---- honest centre states -----------------------------------------------------------------------
    component StateCard: Rectangle {
        id: sc
        property color tone: Token.color_status_danger
        property string heading: ""
        property string detail: ""
        property string note: ""
        default property alias actions: actionRow.data
        width: Math.max(380, Math.min(520, scCol.implicitWidth + 64))
        height: scCol.implicitHeight + 56
        radius: Token.dimension_radius_xl
        color: Token.color_ui_glass
        border.width: 1
        border.color: Token.color_ui_line
        SoftShadow { visible: true }
        Column {
            id: scCol
            anchors.centerIn: parent
            spacing: 8
            Item {                                    // status glyph with a slow "searching" pulse
                anchors.horizontalCenter: parent.horizontalCenter
                width: 56; height: 64
                Rectangle {
                    id: pulse
                    anchors.centerIn: parent
                    width: 56; height: 56; radius: 28
                    color: "transparent"
                    border.width: 2; border.color: sc.tone
                    opacity: 0
                    SequentialAnimation on scale {
                        running: sc.visible; loops: Animation.Infinite
                        NumberAnimation { from: 0.45; to: 1.0; duration: 1600; easing.type: Easing.OutCubic }
                        PauseAnimation { duration: 400 }
                    }
                    SequentialAnimation on opacity {
                        running: sc.visible; loops: Animation.Infinite
                        NumberAnimation { from: 0.7; to: 0; duration: 1600; easing.type: Easing.OutCubic }
                        PauseAnimation { duration: 400 }
                    }
                }
                Rectangle {
                    anchors.centerIn: parent
                    width: 36; height: 36; radius: 18
                    color: Qt.alpha(sc.tone, 0.18)
                    Rectangle { anchors.centerIn: parent; width: 12; height: 12; radius: 6; color: sc.tone }
                }
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: sc.heading
                font.pixelSize: Token.typography_size_title; font.weight: Font.DemiBold
                color: Token.color_ui_text
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: sc.detail !== ""
                width: Math.min(implicitWidth, 440)
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideMiddle
                text: sc.detail
                font.pixelSize: 14
                color: Token.color_text_secondary
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: sc.note !== ""
                width: Math.min(implicitWidth, 440)
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideRight
                text: sc.note
                font.pixelSize: 11
                color: sc.tone
            }
            Row {
                id: actionRow
                anchors.horizontalCenter: parent.horizontalCenter
                topPadding: 12
                spacing: 10
            }
        }
    }

    // ---- Camera controls HUD (shown only when MAVLink camera answers) -----------------
    Rectangle {
        id: cameraHud
        objectName: "cameraHud"
        visible: root.camAvailable
        anchors.top: mapBtn.bottom
        anchors.topMargin: 10
        anchors.right: parent.right
        anchors.rightMargin: root.link ? Token.dimension_hud_tapeWidth + 12 : 16
        width: camHudCol.implicitWidth + 20
        height: camHudCol.implicitHeight + 16
        radius: Token.dimension_radius_lg
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        z: 12
        SoftShadow {}

        Column {
            id: camHudCol
            anchors.centerIn: parent
            spacing: 6
            Row {
                spacing: 6
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.camAvailable ? Camera.name : ""
                    font.pixelSize: 11; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
                TextButton {
                    visible: root.camAvailable && Camera.cameras.length > 1
                    height: 20; width: 46; label: "Next"
                    onClicked: {
                        var cams = Camera.cameras
                        var cur = Camera.activeComponent
                        for (var i = 0; i < cams.length; ++i) {
                            if (cams[i].comp === cur) {
                                Camera.selectCamera(cams[(i + 1) % cams.length].comp)
                                return
                            }
                        }
                    }
                }
            }
            Row {
                spacing: 6
                TextButton {
                    objectName: "camPhotoBtn"
                    visible: root.camAvailable && Camera.canPhoto
                    height: 26; width: 62
                    label: (root.camAvailable && Camera.imageCount > 0) ? ("Photo " + Camera.imageCount) : "Photo"
                    onClicked: Camera.takePhoto()
                }
                TextButton {
                    objectName: "camRecBtn"
                    visible: root.camAvailable && Camera.canVideo
                    height: 26; width: 58
                    label: (root.camAvailable && Camera.recording) ? "● Rec" : "Rec"
                    tone: (root.camAvailable && Camera.recording) ? "danger" : "neutral"
                    onClicked: Camera.toggleRecording()
                }
                TextButton {
                    objectName: "camZoomOutBtn"
                    visible: root.camAvailable && Camera.canZoom
                    height: 26; width: 28; label: "−"
                    onClicked: Camera.setZoom(Math.max(0, (Camera.zoom >= 0 ? Camera.zoom : 20) - 20))
                }
                Text {
                    visible: root.camAvailable && Camera.canZoom && Camera.zoom >= 0
                    anchors.verticalCenter: parent.verticalCenter
                    text: (root.camAvailable && Camera.zoom >= 0) ? (Math.round(Camera.zoom) + "%") : ""
                    font.pixelSize: 11; font.features: { "tnum": 1 }
                    color: Token.color_ui_text
                }
                TextButton {
                    objectName: "camZoomInBtn"
                    visible: root.camAvailable && Camera.canZoom
                    height: 26; width: 28; label: "+"
                    onClicked: Camera.setZoom(Math.min(100, (Camera.zoom >= 0 ? Camera.zoom : 0) + 20))
                }
            }
        }
    }

    // ---- Thermal palette scale bar --------------------------------------------------------
    Rectangle {
        id: thermalScaleBar
        objectName: "thermalScaleBar"
        visible: Video.thermal || (root.camAvailable && Camera.radiometric)
        anchors.right: parent.right
        anchors.rightMargin: root.link ? Token.dimension_hud_tapeWidth + 14 : 16
        anchors.verticalCenter: parent.verticalCenter
        width: 50
        height: 146
        radius: 10
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        z: 10

        readonly property var grad: (root.activePaletteObj && root.activePaletteObj.gradient.length > 0)
                                    ? root.activePaletteObj.gradient : ["#000000", "#888888", "#FFFFFF"]
        readonly property var th: root.camAvailable ? Camera.thermal : ({})

        Column {
            anchors.fill: parent; anchors.margins: 6; spacing: 4
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: typeof thermalScaleBar.th.max === "number" ? thermalScaleBar.th.max.toFixed(0) + "°" : "HIGH"
                font.pixelSize: 10; font.weight: Font.Bold; color: "#FF6961"
            }
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                width: 12; height: parent.height - 34; radius: 4
                gradient: Gradient {
                    GradientStop { position: 0.0; color: thermalScaleBar.grad[thermalScaleBar.grad.length - 1] }
                    GradientStop { position: 0.5; color: thermalScaleBar.grad[Math.floor(thermalScaleBar.grad.length / 2)] }
                    GradientStop { position: 1.0; color: thermalScaleBar.grad[0] }
                }
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: typeof thermalScaleBar.th.min === "number" ? thermalScaleBar.th.min.toFixed(0) + "°" : "LOW"
                font.pixelSize: 10; font.weight: Font.Bold; color: "#7DD3FC"
            }
        }
    }

    // ---- Dual-Stream Picture-in-Picture (PiP) card ---------------------------------------
    Rectangle {
        id: videoPipCard
        objectName: "videoPipCard"
        visible: Video.pipEnabled
        anchors.right: parent.right
        anchors.rightMargin: root.link ? Token.dimension_hud_tapeWidth + 14 : 16
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 16
        width: Math.min(240, parent.width * 0.28)
        height: Math.round(width * 0.62)
        radius: Token.dimension_radius_md
        color: "#0D1117"
        border.width: 1.5; border.color: Token.color_accent_primary
        clip: true
        z: 14
        SoftShadow {}

        Image {
            anchors.fill: parent
            visible: Video.pipHasFrame
            source: Video.pipHasFrame ? "image://video_pip/" + Video.pipFrameSeq : ""
            fillMode: Image.PreserveAspectCrop
            cache: false
            asynchronous: false
        }
        Text {
            visible: !Video.pipHasFrame
            anchors.centerIn: parent
            text: "PiP connecting…"
            font.pixelSize: 11; color: Token.color_text_muted
        }
        TextButton {
            id: pipCloseBtn
            objectName: "pipCloseBtn"
            anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 6
            height: 20; width: 22; label: "✕"
            onClicked: Video.setPipSource("off", "")
        }
        Rectangle {
            id: pipLabelPill
            objectName: "pipLabelPill"
            anchors.left: parent.left; anchors.top: parent.top; anchors.margins: 6
            height: 20
            width: Math.min(pipLblTxt.implicitWidth + 12, Math.max(40, parent.width - pipCloseBtn.width - 18))
            radius: 4
            color: Qt.rgba(0, 0, 0, 0.68)
            Text {
                id: pipLblTxt
                anchors.left: parent.left; anchors.right: parent.right
                anchors.leftMargin: 6; anchors.rightMargin: 6
                anchors.verticalCenter: parent.verticalCenter
                elide: Text.ElideRight
                text: Video.pipLabel
                font.pixelSize: 10; color: "#FFFFFF"
            }
        }
    }

    StateCard {                                       // link down (or video dropped mid-session)
        anchors.centerIn: parent
        visible: root.wasLive && (!root.link || !root.showVideo)
        heading: root.link ? qsTr("Video signal lost") : qsTr("Connection Lost")
        TextButton {
            label: root.link ? qsTr("Video Source") : qsTr("Connection")
            onClicked: root.link ? root.openVideo() : root.openLink()
        }
    }
    Rectangle {                                       // link up, no camera on this vehicle
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 84
        visible: root.link && !root.showVideo && !root.wasLive
        width: camRow.implicitWidth + 32; height: 34; radius: 17
        color: camHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass
        border.width: 1
        border.color: Token.color_ui_line
        Row {
            id: camRow
            anchors.centerIn: parent
            spacing: 8
            Rectangle { width: 8; height: 8; radius: 4; color: Token.color_status_warn; anchors.verticalCenter: parent.verticalCenter }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: qsTr("No camera source")
                font.pixelSize: 13; font.weight: Font.Medium
                color: Token.color_ui_text
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: qsTr("Set Up Video ›")
                font.pixelSize: 13; font.weight: Font.Medium
                color: Token.color_accent_primary
            }
        }
        HoverHandler { id: camHover; cursorShape: Qt.PointingHandCursor }
        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.openVideo() }
    }
    StateCard {                                       // nothing connected yet
        id: noLinkCard
        anchors.centerIn: parent
        anchors.verticalCenterOffset: -parent.height * 0.06
        visible: !root.link && !root.wasLive
        readonly property string _linkStatus: typeof Link !== "undefined" && Link !== null ? Link.status : "disconnected"
        readonly property bool _linkAvail: typeof Link !== "undefined" && Link !== null && Link.available
        readonly property bool off: _linkStatus === "disconnected"
        readonly property bool none: _linkStatus === "unavailable"
        tone: off || none ? Token.color_text_muted
            : _linkStatus === "retrying" ? Token.color_status_danger : Token.color_status_warn
        heading: off ? qsTr("Disconnected") : none ? qsTr("No vehicle backend") : qsTr("No vehicle link")
        TextButton {
            visible: noLinkCard._linkAvail && noLinkCard.off
            label: qsTr("Connect"); tone: "primary"
            onClicked: Link.connectLink()
        }
        TextButton {
            visible: noLinkCard._linkAvail
            label: qsTr("Connection Settings")
            onClicked: root.openLink()
        }
    }
}
