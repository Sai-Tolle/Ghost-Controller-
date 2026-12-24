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
    Rectangle { anchors.fill: parent; color: root.showVideo ? "#000000" : Token.color_hud_videoBg }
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

    // ---- heading tape + yaw turn trend + roll/slip scale (top centre) ----------------
    HeadingTape {
        id: headingTape
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 22
        width: Math.min(480, parent.width * 0.36)
        heading: root.tm.heading
        visible: root.link
    }
    // Dynamic yaw-rate turn trend ribbon growing left/right under HeadingTape center
    Item {
        id: yawTrendRibbon
        objectName: "yawTrendRibbon"
        visible: root.link && Math.abs(Number(root.tm.yawspeed || 0)) >= 0.8
        anchors.horizontalCenter: headingTape.horizontalCenter
        anchors.top: headingTape.bottom
        anchors.topMargin: 2
        width: headingTape.width
        height: 4

        readonly property real yawRate: Number(root.tm.yawspeed || 0)
        readonly property real norm: Math.max(-1, Math.min(1, yawRate / 60.0))
        property real barW: Math.max(4, Math.abs(norm) * Math.min(72, width * 0.25))
        Behavior on barW { NumberAnimation { duration: 75; easing.type: Easing.OutQuad } }

        Rectangle {
            height: 3; radius: 1.5
            width: parent.barW
            x: parent.norm >= 0 ? parent.width / 2 : (parent.width / 2 - width)
            color: Math.abs(parent.yawRate) >= 35 ? Token.color_status_warn : Token.color_accent_primary
        }
    }
    RollArc {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 104
        width: 300; height: 64
        roll: root.tm.roll
        yawRate: Number(root.tm.yawspeed || 0)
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
        id: pitchLadder
        anchors.centerIn: parent
        pitch: root.tm.pitch
        roll: root.tm.roll
        heading: root.tm.heading
        showReference: false
        visible: root.link
    }

    Canvas {                                         // compact nose datum + reactive Flight Path Vector
        id: boresightCanvas
        objectName: "boresightCanvas"
        anchors.centerIn: parent
        width: 140; height: 110
        visible: root.link
        property color ink: Token.hudInk
        property color shadow: Token.hudInkShadow
        property color fpvColor: Token.color_status_lime
        property real climb: Number(root.tm.climb || 0)
        property real speed: Number(root.tm.speed || 0)
        property real pitch: Number(root.tm.pitch || 0)
        property real roll: Number(root.tm.roll || 0)
        property real yawRate: Number(root.tm.yawspeed || 0)

        // Compute reactive Flight Path Vector offset:
        // forward flight uses glide/climb angle gamma = atan2(climb, speed);
        // hover/slow speed responds directly to climb & yaw turn rate.
        readonly property real fpvTargetDy: {
            if (speed >= 1.5) {
                var gamma = Math.atan2(climb, speed) * 180.0 / Math.PI
                return Math.max(-34, Math.min(34, (pitch - gamma) * 5.0))
            }
            return Math.max(-30, Math.min(30, -climb * 7.0))
        }
        readonly property real fpvTargetDx: Math.max(-26, Math.min(26, yawRate * 0.55))
        property real _fpvDx: fpvTargetDx
        property real _fpvDy: fpvTargetDy
        Behavior on _fpvDx { NumberAnimation { duration: 90; easing.type: Easing.OutQuad } }
        Behavior on _fpvDy { NumberAnimation { duration: 90; easing.type: Easing.OutQuad } }

        onInkChanged: requestPaint()
        onShadowChanged: requestPaint()
        on_FpvDxChanged: requestPaint()
        on_FpvDyChanged: requestPaint()
        onPaint: {
            var ctx = getContext("2d"); ctx.reset()
            ctx.shadowColor = shadow; ctx.shadowBlur = 5
            ctx.lineCap = "round"; ctx.lineJoin = "round"
            var cx = width / 2, cy = height / 2

            // Compact aircraft nose datum (- v -) kept strictly inside PitchLadder gap
            ctx.strokeStyle = ink; ctx.lineWidth = 2.0
            ctx.beginPath()
            ctx.moveTo(cx - 24, cy); ctx.lineTo(cx - 9, cy); ctx.lineTo(cx, cy + 7); ctx.lineTo(cx + 9, cy); ctx.lineTo(cx + 24, cy)
            ctx.stroke()

            // Reactive Flight Path Vector (- o -) responding to pitch, climb, and yaw rate
            var fx = cx + _fpvDx
            var fy = cy + _fpvDy
            ctx.strokeStyle = (Math.abs(_fpvDx) > 1.2 || Math.abs(_fpvDy) > 1.5) ? fpvColor : ink
            ctx.lineWidth = 1.9
            ctx.beginPath(); ctx.arc(fx, fy, 5.5, 0, Math.PI * 2); ctx.stroke()
            ctx.beginPath()
            ctx.moveTo(fx - 13, fy); ctx.lineTo(fx - 5.5, fy)
            ctx.moveTo(fx + 5.5, fy); ctx.lineTo(fx + 13, fy)
            ctx.moveTo(fx, fy - 5.5); ctx.lineTo(fx, fy - 11)
            ctx.stroke()
        }
    }

    // ---- tapes (optional via Ghost Controller ▾ → Speed / altitude tapes) ----------------
    EdgeTape {
        anchors { left: parent.left; leftMargin: 72; top: parent.top; bottom: parent.bottom; topMargin: root.topInset }
        width: Token.dimension_hud_tapeWidth
        value: root.tm.speed; step: 1
        minValue: 0
        title: "Speed"; readout: root.tm.speed.toFixed(1); unit: "m/s"
        side: "left"
        visible: root.link && Theme.hudTapes
    }
    EdgeTape {
        anchors { right: parent.right; top: parent.top; bottom: parent.bottom; topMargin: root.topInset }
        width: Token.dimension_hud_tapeWidth
        value: root.tm.altitude; step: 2
        title: "Altitude"; readout: root.tm.altitude.toFixed(1); unit: "m"
        side: "right"
        visible: root.link && Theme.hudTapes
    }

    // ---- top-right map button + inline mini-map card ------------------------------------
    property bool miniMapOpen: false
    Rectangle {
        id: mapBtn
        objectName: "mapBtn"
        width: 44; height: 44; radius: 22
        visible: !root.miniMapOpen
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 16
        anchors.right: parent.right
        anchors.rightMargin: Theme.hudTapes && root.link ? Token.dimension_hud_tapeWidth + 14 : 16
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
            onTapped: root.miniMapOpen = true
        }
    }

    Rectangle {
        id: miniMapCard
        objectName: "miniMapCard"
        visible: root.miniMapOpen
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 14
        anchors.right: parent.right
        anchors.rightMargin: Theme.hudTapes && root.link ? Token.dimension_hud_tapeWidth + 14 : 16
        width: 266; height: 172; radius: 14
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_lineStrong
        clip: true
        z: 13
        SoftShadow { visible: true }

        Loader {
            anchors.fill: parent
            active: root.miniMapOpen
            sourceComponent: MapView {
                enabled: false
                plannerMode: false
            }
        }
        Rectangle {
            x: 10; y: 10; width: 42; height: 22; radius: 11
            color: Qt.rgba(0.08, 0.09, 0.11, 0.85)
            Text { anchors.centerIn: parent; text: "MAP"; font.pixelSize: 10; font.weight: Font.Bold; color: "#FFFFFF" }
        }
        Rectangle {
            anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 8
            width: 24; height: 24; radius: 12
            color: Qt.rgba(0.08, 0.09, 0.11, 0.85)
            Icon { anchors.centerIn: parent; name: "xmark"; size: 11; color: "#FFFFFF" }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: root.miniMapOpen = false }
        }
        Rectangle {
            objectName: "miniMapFullBtn"
            anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 10
            width: 86; height: 26; radius: 13
            color: Qt.rgba(0.08, 0.09, 0.11, 0.88)
            border.width: 1; border.color: Qt.rgba(1, 1, 1, 0.25)
            Row {
                anchors.centerIn: parent; spacing: 5
                Icon { name: "expand"; size: 11; color: "#FFFFFF"; anchors.verticalCenter: parent.verticalCenter }
                Text { text: "FULL MAP"; font.pixelSize: 9; font.weight: Font.Bold; color: "#FFFFFF"; anchors.verticalCenter: parent.verticalCenter }
            }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: root.openMap() }
        }
    }

    // ---- Left Vertical Action Rail -------------------------------------------------------
    LeftActionRail {
        id: leftRail
        anchors.left: parent.left; anchors.leftMargin: 8
        anchors.top: parent.top; anchors.topMargin: root.topInset + 8
        anchors.bottom: parent.bottom; anchors.bottomMargin: 8
        z: 14
        linked: root.link
        armed: root.tm.armed
        mode: String(root.tm.mode || "STANDBY")
        guidedActive: root.guidedActive
        nudgeOpen: root.nudgeOpen
        takeoffOpen: takeoffPopover.opened
        onToggleTakeoff: {
            if (takeoffPopover.opened) {
                takeoffPopover.close()
            } else {
                root.nudgeOpen = false
                takeoffPopover.open()
            }
        }
        onToggleNudge: {
            takeoffPopover.close()
            if (typeof RcMonitor !== "undefined" && RcMonitor !== null) RcMonitor.setPanelOpen(false)
            root.nudgeOpen = !root.nudgeOpen
        }
    }

    RcMonitorPanel {
        id: rcMonitorOverlay
        visible: typeof RcMonitor !== "undefined" && RcMonitor !== null && RcMonitor.panelOpen
        anchors.left: parent.left; anchors.leftMargin: 82
        anchors.bottom: parent.bottom; anchors.bottomMargin: 16
        z: 15
    }

    TakeoffPopover {
        id: takeoffPopover
        x: 82
        y: root.topInset + 72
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
        anchors.left: parent.left; anchors.leftMargin: 82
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

    // ---- SPEED / COMPASS / ALTITUDE CAPSULE (bottom centre) ------------------------------
    BottomFlightPod {
        id: bottomFlightPod
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.horizontalCenterOffset: root.width < 1260 ? 24 : 34
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 16
        z: 12
        tm: root.tm
        linked: root.link
        heading: Number(root.tm.heading || 0)
        compact: root.width < 1260
    }

    // ---- live-stream status (top left beside rail, only while video is flowing) -----------
    Row {
        visible: root.showVideo
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.topMargin: root.topInset + 10
        anchors.leftMargin: (Theme.hudTapes && root.link) ? 172 : 88
        spacing: 6
        Rectangle { width: 6; height: 6; radius: 3; color: Token.color_status_ok; anchors.verticalCenter: parent.verticalCenter }
        Text {
            text: Video.fps.toFixed(0) + " fps" + (Video.resolution !== "" ? " · " + Video.resolution : "")
            font.pixelSize: 11; font.weight: Font.Medium
            color: Qt.alpha(Token.hudInk, 0.85)
            style: Text.Outline
            styleColor: Token.hudInkShadow
        }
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
        anchors.top: root.miniMapOpen ? miniMapCard.bottom : mapBtn.bottom
        anchors.topMargin: 10
        anchors.right: parent.right
        anchors.rightMargin: (Theme.hudTapes && root.link) ? Token.dimension_hud_tapeWidth + 14 : 16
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
        anchors.rightMargin: (Theme.hudTapes && root.link) ? Token.dimension_hud_tapeWidth + 14 : 16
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
        anchors.rightMargin: (Theme.hudTapes && root.link) ? Token.dimension_hud_tapeWidth + 14 : 16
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
        anchors.horizontalCenterOffset: 34
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 146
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
