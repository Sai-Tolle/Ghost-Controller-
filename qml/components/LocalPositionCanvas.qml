import QtQuick
import QtQuick.Layouts

// Relative local-NED (North/East in metres) indoor/GPS-denied plotter & tap-to-Go-To radar.
// Renders metric grid lines, concentric distance rings around Home (0, 0), live LOCAL_POSITION_NED
// breadcrumb trajectory (`Telemetry.localTrack`), vehicle heading marker, and active Go-To reticle.
Rectangle {
    id: root
    objectName: "localPositionCanvas"
    color: "#141820"

    property bool gotoArmed: false
    property real zoomRadiusM: 12.0      // half-height scale in metres (2m .. 120m)
    property bool followVehicle: true
    property real panNorthM: 0.0
    property real panEastM: 0.0
    property var activeTarget: null      // { north: real, east: real, alt: real } | null

    signal localClicked(real northM, real eastM)

    readonly property var tm: Telemetry.telemetry
    readonly property var track: Telemetry.localTrack
    readonly property bool hasLocal: tm.local_x !== null && tm.local_x !== undefined
                                     && tm.local_y !== null && tm.local_y !== undefined
    readonly property real vehNorth: hasLocal ? Number(tm.local_x) : 0.0
    readonly property real vehEast:  hasLocal ? Number(tm.local_y) : 0.0
    readonly property real vehHeadingDeg: tm.heading !== undefined ? Number(tm.heading) : 0.0

    readonly property real centerNorth: followVehicle ? vehNorth : panNorthM
    readonly property real centerEast:  followVehicle ? vehEast  : panEastM
    readonly property real pxPerM: Math.max(2.0, Math.min(width, height) / (2.0 * Math.max(2.0, zoomRadiusM)))

    function toScreen(northM, eastM) {
        return {
            x: width / 2.0 + (eastM - centerEast) * pxPerM,
            y: height / 2.0 - (northM - centerNorth) * pxPerM
        }
    }

    function toLocal(px, py) {
        return {
            north: centerNorth - (py - height / 2.0) / pxPerM,
            east:  centerEast  + (px - width / 2.0) / pxPerM
        }
    }

    function zoomIn()  { zoomRadiusM = Math.max(2.0, zoomRadiusM * 0.65); radarCanvas.requestPaint() }
    function zoomOut() { zoomRadiusM = Math.min(120.0, zoomRadiusM * 1.5); radarCanvas.requestPaint() }
    function recenter() {
        followVehicle = true
        panNorthM = vehNorth
        panEastM = vehEast
        radarCanvas.requestPaint()
    }
    function setTarget(northM, eastM, altM) {
        activeTarget = { north: northM, east: eastM, alt: altM }
        radarCanvas.requestPaint()
    }
    function clearTarget() {
        activeTarget = null
        radarCanvas.requestPaint()
    }

    onWidthChanged: radarCanvas.requestPaint()
    onHeightChanged: radarCanvas.requestPaint()
    onTrackChanged: radarCanvas.requestPaint()
    onVehNorthChanged: radarCanvas.requestPaint()
    onVehEastChanged: radarCanvas.requestPaint()
    onVehHeadingDegChanged: radarCanvas.requestPaint()
    onCenterNorthChanged: radarCanvas.requestPaint()
    onCenterEastChanged: radarCanvas.requestPaint()
    onZoomRadiusMChanged: radarCanvas.requestPaint()

    Canvas {
        id: radarCanvas
        anchors.fill: parent
        renderStrategy: Canvas.Threaded

        onPaint: {
            var ctx = getContext("2d")
            ctx.reset()
            var w = width, h = height
            if (w <= 0 || h <= 0) return

            // Background
            ctx.fillStyle = "#141820"
            ctx.fillRect(0, 0, w, h)

            var scale = root.pxPerM
            // Pick tidy grid spacing in metres based on zoom scale
            var stepM = 1.0
            if (root.zoomRadiusM > 70) stepM = 20.0
            else if (root.zoomRadiusM > 32) stepM = 10.0
            else if (root.zoomRadiusM > 14) stepM = 5.0
            else if (root.zoomRadiusM > 6)  stepM = 2.0

            var tl = root.toLocal(0, 0)
            var br = root.toLocal(w, h)
            var minN = Math.floor(br.north / stepM) * stepM
            var maxN = Math.ceil(tl.north / stepM) * stepM
            var minE = Math.floor(tl.east / stepM) * stepM
            var maxE = Math.ceil(br.east / stepM) * stepM

            // Minor metric grid lines
            ctx.lineWidth = 1
            for (var e = minE; e <= maxE; e += stepM) {
                var sx = root.toScreen(0, e).x
                ctx.strokeStyle = Math.abs(e) < 1e-6 ? "rgba(56, 189, 248, 0.25)" : "rgba(255, 255, 255, 0.06)"
                ctx.beginPath(); ctx.moveTo(sx, 0); ctx.lineTo(sx, h); ctx.stroke()
            }
            for (var n = minN; n <= maxN; n += stepM) {
                var sy = root.toScreen(n, 0).y
                ctx.strokeStyle = Math.abs(n) < 1e-6 ? "rgba(56, 189, 248, 0.25)" : "rgba(255, 255, 255, 0.06)"
                ctx.beginPath(); ctx.moveTo(0, sy); ctx.lineTo(w, sy); ctx.stroke()
            }

            // Concentric range rings centred at Home origin (0, 0)
            var orig = root.toScreen(0, 0)
            var ringRadii = [2, 5, 10, 20, 40, 80]
            ctx.font = "11px sans-serif"
            ctx.textAlign = "left"
            ctx.textBaseline = "bottom"
            for (var ri = 0; ri < ringRadii.length; ++ri) {
                var rm = ringRadii[ri]
                var rpx = rm * scale
                if (rpx < 22 || rpx > Math.max(w, h) * 1.4) continue
                ctx.strokeStyle = "rgba(148, 163, 184, 0.20)"
                ctx.setLineDash([4, 4])
                ctx.beginPath()
                ctx.arc(orig.x, orig.y, rpx, 0, Math.PI * 2)
                ctx.stroke()
                ctx.setLineDash([])
                ctx.fillStyle = "rgba(148, 163, 184, 0.65)"
                ctx.fillText(rm + " m", orig.x + 4, orig.y - rpx + 13)
            }

            // Home Origin crosshair (0, 0)
            ctx.strokeStyle = "#22C55E"
            ctx.lineWidth = 1.6
            ctx.beginPath()
            ctx.arc(orig.x, orig.y, 7, 0, Math.PI * 2)
            ctx.moveTo(orig.x - 11, orig.y); ctx.lineTo(orig.x + 11, orig.y)
            ctx.moveTo(orig.x, orig.y - 11); ctx.lineTo(orig.x, orig.y + 11)
            ctx.stroke()
            ctx.fillStyle = "#4ADE80"
            ctx.font = "bold 11px sans-serif"
            ctx.fillText("HOME (0,0)", orig.x + 10, orig.y - 4)

            // Flown trajectory polyline
            var trk = root.track || []
            if (trk.length > 0) {
                ctx.strokeStyle = "rgba(56, 189, 248, 0.35)"
                ctx.lineWidth = 5
                ctx.lineCap = "round"
                ctx.lineJoin = "round"
                ctx.beginPath()
                for (var ti = 0; ti < trk.length; ++ti) {
                    var pt = root.toScreen(trk[ti][0], trk[ti][1])
                    if (ti === 0) ctx.moveTo(pt.x, pt.y)
                    else ctx.lineTo(pt.x, pt.y)
                }
                ctx.stroke()

                ctx.strokeStyle = "#38BDF8"
                ctx.lineWidth = 2.2
                ctx.beginPath()
                for (var tj = 0; tj < trk.length; ++tj) {
                    var pt2 = root.toScreen(trk[tj][0], trk[tj][1])
                    if (tj === 0) ctx.moveTo(pt2.x, pt2.y)
                    else ctx.lineTo(pt2.x, pt2.y)
                }
                ctx.stroke()
            }

            // Vehicle screen pos
            var vp = root.toScreen(root.vehNorth, root.vehEast)

            // Dashed tether from origin (0,0) to vehicle
            if (root.hasLocal) {
                ctx.strokeStyle = "rgba(255, 255, 255, 0.16)"
                ctx.lineWidth = 1
                ctx.setLineDash([3, 5])
                ctx.beginPath(); ctx.moveTo(orig.x, orig.y); ctx.lineTo(vp.x, vp.y); ctx.stroke()
                ctx.setLineDash([])
            }

            // Active local Go-To target reticle
            if (root.activeTarget) {
                var tp = root.toScreen(root.activeTarget.north, root.activeTarget.east)
                ctx.strokeStyle = "#F59E0B"
                ctx.lineWidth = 1.6
                ctx.setLineDash([5, 4])
                ctx.beginPath(); ctx.moveTo(vp.x, vp.y); ctx.lineTo(tp.x, tp.y); ctx.stroke()
                ctx.setLineDash([])
                ctx.beginPath(); ctx.arc(tp.x, tp.y, 10, 0, Math.PI * 2); ctx.stroke()
                ctx.beginPath(); ctx.arc(tp.x, tp.y, 3, 0, Math.PI * 2); ctx.fillStyle = "#F59E0B"; ctx.fill()
                ctx.font = "bold 11px sans-serif"
                ctx.fillText("GO (" + root.activeTarget.north.toFixed(1) + "N, " + root.activeTarget.east.toFixed(1) + "E)",
                             tp.x + 13, tp.y + 4)
            }

            // Vehicle chevron at (vehNorth, vehEast) rotated clockwise by heading
            if (root.hasLocal) {
                ctx.save()
                ctx.translate(vp.x, vp.y)
                ctx.rotate(root.vehHeadingDeg * Math.PI / 180.0)
                ctx.fillStyle = "#F97316"
                ctx.strokeStyle = "#FFFFFF"
                ctx.lineWidth = 1.8
                ctx.beginPath()
                ctx.moveTo(0, -14)
                ctx.lineTo(10, 10)
                ctx.lineTo(0, 5)
                ctx.lineTo(-10, 10)
                ctx.closePath()
                ctx.fill()
                ctx.stroke()
                ctx.restore()
            }
        }
    }

    // Pan, wheel zoom, pinch zoom, and tap-to-Go-To
    MouseArea {
        anchors.fill: parent
        cursorShape: root.gotoArmed ? Qt.CrossCursor : Qt.OpenHandCursor
        property real pressX: 0
        property real pressY: 0
        property real startPanN: 0
        property real startPanE: 0
        property bool dragged: false

        onPressed: function(mouse) {
            pressX = mouse.x; pressY = mouse.y
            dragged = false
            if (root.followVehicle) {
                root.panNorthM = root.vehNorth
                root.panEastM = root.vehEast
            }
            startPanN = root.panNorthM
            startPanE = root.panEastM
        }
        onPositionChanged: function(mouse) {
            var dx = mouse.x - pressX
            var dy = mouse.y - pressY
            if (!dragged && (dx * dx + dy * dy) > 36) {
                dragged = true
                root.followVehicle = false
            }
            if (dragged) {
                root.panNorthM = startPanN + dy / root.pxPerM
                root.panEastM  = startPanE - dx / root.pxPerM
            }
        }
        onReleased: function(mouse) {
            if (!dragged) {
                var loc = root.toLocal(mouse.x, mouse.y)
                root.localClicked(loc.north, loc.east)
            }
        }
        onWheel: function(wheel) {
            if (wheel.angleDelta.y > 0) root.zoomIn()
            else if (wheel.angleDelta.y < 0) root.zoomOut()
        }
    }

    PinchHandler {
        id: localPinch
        target: null
        property real startRadius: 12.0
        onActiveChanged: if (active) startRadius = root.zoomRadiusM
        onActiveScaleChanged: {
            if (active && activeScale > 0.05) {
                root.zoomRadiusM = Math.max(2.0, Math.min(120.0, startRadius / activeScale))
            }
        }
    }

    // Top-centre status & North arrow badge
    Rectangle {
        anchors.top: parent.top; anchors.topMargin: Token.dimension_hud_topBarHeight + 12
        anchors.horizontalCenter: parent.horizontalCenter
        width: localStatusRow.implicitWidth + 24; height: 30; radius: 15
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        z: 6
        Row {
            id: localStatusRow
            anchors.centerIn: parent
            spacing: 8
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "N↑  LOCAL NED RADAR · " + (root.tm.nav_source || "FLOW")
                      + (root.tm.flow_quality >= 0 ? " · Q " + root.tm.flow_quality : "")
                font.pixelSize: 11; font.weight: Font.DemiBold
                color: Token.color_accent_primary
            }
        }
    }

    // Center-vehicle pill when panned away
    Rectangle {
        objectName: "localRecenterBtn"
        visible: !root.followVehicle
        anchors.left: parent.left; anchors.leftMargin: 12
        anchors.bottom: parent.bottom; anchors.bottomMargin: 60
        width: recLbl.implicitWidth + 24; height: 34; radius: 17
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        z: 6
        Text {
            id: recLbl
            anchors.centerIn: parent
            text: "Center Vehicle"
            font.pixelSize: 12; font.weight: Font.Medium
            color: Token.color_accent_primary
        }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.recenter() }
    }

    // Touch zoom & Clear Trail controls (bottom-right)
    readonly property bool _touchOn: typeof Touch !== "undefined" && Touch !== null && Touch.touchMode
    Row {
        anchors.right: parent.right; anchors.rightMargin: 14
        anchors.bottom: parent.bottom; anchors.bottomMargin: 28
        spacing: 6
        z: 6
        Rectangle {
            objectName: "localClearBtn"
            height: root._touchOn ? 42 : 32
            width: clrText.implicitWidth + 20
            radius: height / 2
            color: Token.color_ui_glassStrong
            border.width: 1; border.color: Token.color_ui_line
            Text { id: clrText; anchors.centerIn: parent; text: "Clear Trail"
                   font.pixelSize: 12; color: Token.color_ui_text }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: { Telemetry.clearLocalTrack(); root.clearTarget() } }
        }
        Column {
            spacing: 6
            Rectangle {
                objectName: "localZoomIn"
                width: root._touchOn ? 44 : 34; height: width; radius: width / 2
                color: Token.color_ui_glassStrong; border.width: 1; border.color: Token.color_ui_line
                Text { anchors.centerIn: parent; text: "+"; font.pixelSize: 18; font.weight: Font.Bold; color: Token.color_ui_text }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.zoomIn() }
            }
            Rectangle {
                objectName: "localZoomOut"
                width: root._touchOn ? 44 : 34; height: width; radius: width / 2
                color: Token.color_ui_glassStrong; border.width: 1; border.color: Token.color_ui_line
                Text { anchors.centerIn: parent; text: "−"; font.pixelSize: 18; font.weight: Font.Bold; color: Token.color_ui_text }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.zoomOut() }
            }
        }
    }
}
