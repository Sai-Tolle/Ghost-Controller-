import QtQuick

// Unified Bottom-Center Aerospace Flight Pod:
// [SPEED + VS ▲/▼]  (  Rotating Circular Compass + Home Bearing  )  [ALT · AGL + HOME M]
// Shared between FlightView and MapScreen.
Item {
    id: pod
    objectName: "bottomFlightPod"

    required property var tm
    property bool linked: false
    property real heading: 0.0
    property bool compact: false

    readonly property bool hasHome: typeof Mission !== "undefined" && Mission !== null && Mission.hasHome
    readonly property var homeCoord: hasHome ? Mission.home : ({})
    readonly property bool hasPos: linked && typeof tm.lat === "number" && typeof tm.lon === "number"
    readonly property bool light: Token.theme === "light"
    readonly property color limeCol: Token.color_status_lime

    // Great-circle distance & initial bearing from vehicle to Home
    readonly property real homeDistanceM: {
        if (!hasHome || !hasPos) return -1
        var lat1 = tm.lat * Math.PI / 180.0, lon1 = tm.lon * Math.PI / 180.0
        var lat2 = Number(homeCoord.lat) * Math.PI / 180.0, lon2 = Number(homeCoord.lon) * Math.PI / 180.0
        var dlat = lat2 - lat1, dlon = lon2 - lon1
        var a = Math.sin(dlat / 2) * Math.sin(dlat / 2) + Math.cos(lat1) * Math.cos(lat2) * Math.sin(dlon / 2) * Math.sin(dlon / 2)
        return 6371000.0 * 2.0 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)))
    }
    readonly property real homeBearingDeg: {
        if (!hasHome || !hasPos) return -1
        var lat1 = tm.lat * Math.PI / 180.0, lon1 = tm.lon * Math.PI / 180.0
        var lat2 = Number(homeCoord.lat) * Math.PI / 180.0, lon2 = Number(homeCoord.lon) * Math.PI / 180.0
        var dlon = lon2 - lon1
        var y = Math.sin(dlon) * Math.cos(lat2)
        var x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dlon)
        return (Math.atan2(y, x) * 180.0 / Math.PI + 360.0) % 360.0
    }
    readonly property string cardinalLabel: {
        var dirs = ["N","NNE","NE","ENE","E","ESE","SE","SSE","S","SSW","SW","WSW","W","WNW","NW","NNW"]
        var h = ((heading % 360) + 360) % 360
        return dirs[Math.round(h / 22.5) % 16]
    }

    onHeadingChanged: compassCanvas.requestPaint()
    onHomeBearingDegChanged: compassCanvas.requestPaint()
    onLightChanged: compassCanvas.requestPaint()

    width: compact ? 428 : 472
    height: 120

    // Outer glass wings capsule
    Rectangle {
        anchors.centerIn: parent
        anchors.verticalCenterOffset: 10
        width: pod.width
        height: 82
        radius: 16
        color: Token.color_ui_glassStrong
        border.width: 1
        border.color: Token.color_ui_line
        SoftShadow { visible: true }

        // Left Wing: SPEED + VS
        Column {
            anchors.left: parent.left; anchors.leftMargin: pod.compact ? 16 : 22
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2
            Text { text: "SPEED"; font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted }
            Row {
                spacing: 4
                Text {
                    text: pod.linked ? Number(pod.tm.speed || 0).toFixed(1) : "—"
                    font.features: { "tnum": 1 }; font.pixelSize: pod.compact ? 24 : 28; font.weight: Font.Bold
                    color: Token.color_ui_text
                }
                Text {
                    text: "M/S"; font.pixelSize: 10; font.weight: Font.DemiBold
                    color: Token.color_ui_textDim; y: pod.compact ? 11 : 14
                }
            }
            Text {
                readonly property real vs: Number(pod.tm.climb || 0)
                text: pod.linked ? ("VS " + (vs >= 0 ? "▲ " : "▼ ") + Math.abs(vs).toFixed(1)) : "VS —"
                font.features: { "tnum": 1 }; font.pixelSize: 10; font.weight: Font.DemiBold
                color: !pod.linked ? Token.color_text_muted : (vs >= -0.05 ? pod.limeCol : Token.color_status_warn)
            }
        }

        // Right Wing: ALT · AGL + HOME Distance
        Column {
            anchors.right: parent.right; anchors.rightMargin: pod.compact ? 16 : 22
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2
            Text {
                anchors.right: parent.right
                text: "ALT · AGL"; font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted
            }
            Row {
                anchors.right: parent.right; spacing: 4
                Text {
                    text: pod.linked ? Number(pod.tm.altitude || 0).toFixed(1) : "—"
                    font.features: { "tnum": 1 }; font.pixelSize: pod.compact ? 24 : 28; font.weight: Font.Bold
                    color: Token.color_ui_text
                }
                Text {
                    text: "M"; font.pixelSize: 10; font.weight: Font.DemiBold
                    color: Token.color_ui_textDim; y: pod.compact ? 11 : 14
                }
            }
            Text {
                anchors.right: parent.right
                text: pod.homeDistanceM >= 0 ? ("HOME " + Math.round(pod.homeDistanceM) + " M")
                    : (pod.tm.local_pos_ok ? "LOCAL NAV" : "NO HOME")
                font.features: { "tnum": 1 }; font.pixelSize: 10; font.weight: Font.DemiBold
                color: Token.color_ui_textDim
            }
        }
    }

    // Center Circular Compass Dial
    Rectangle {
        anchors.centerIn: parent
        width: 118; height: 118; radius: 59
        color: pod.light ? "#FFFFFF" : "#1E1F23"
        border.width: 1.5; border.color: Token.color_ui_lineStrong
        SoftShadow { visible: true }

        Canvas {
            id: compassCanvas
            anchors.fill: parent
            onPaint: {
                var ctx = getContext("2d")
                ctx.reset()
                var cx = width / 2, cy = height / 2, r = 52
                var isLight = pod.light
                ctx.save()
                ctx.translate(cx, cy)
                ctx.rotate(-pod.heading * Math.PI / 180)
                for (var d = 0; d < 360; d += 10) {
                    var a = (d - 90) * Math.PI / 180
                    var maj = (d % 30 === 0)
                    ctx.strokeStyle = isLight ? "rgba(0,0,0,0.35)" : "rgba(255,255,255,0.45)"
                    ctx.lineWidth = maj ? 1.5 : 1.0
                    ctx.beginPath()
                    ctx.moveTo(Math.cos(a) * r, Math.sin(a) * r)
                    ctx.lineTo(Math.cos(a) * (r - (maj ? 6 : 3)), Math.sin(a) * (r - (maj ? 6 : 3)))
                    ctx.stroke()
                    if (maj) {
                        var lbl = d === 0 ? "N" : d === 90 ? "E" : d === 180 ? "S" : d === 270 ? "W" : String(d / 10)
                        ctx.save()
                        ctx.translate(Math.cos(a) * (r - 13), Math.sin(a) * (r - 13))
                        ctx.rotate(a + Math.PI / 2)
                        ctx.font = (d % 90 === 0) ? "700 10px Inter" : "500 8px Inter"
                        ctx.fillStyle = (d === 0) ? (isLight ? "#1E8E3E" : "#C8FF00") : (isLight ? "#1C1C1E" : "#E5E5EA")
                        ctx.textAlign = "center"; ctx.textBaseline = "middle"
                        ctx.fillText(lbl, 0, 0)
                        ctx.restore()
                    }
                }
                if (pod.homeBearingDeg >= 0) {
                    var ha = (pod.homeBearingDeg - 90) * Math.PI / 180
                    ctx.fillStyle = "#0A84FF"
                    ctx.beginPath()
                    ctx.arc(Math.cos(ha) * (r - 3), Math.sin(ha) * (r - 3), 4, 0, Math.PI * 2)
                    ctx.fill()
                }
                ctx.restore()
                ctx.fillStyle = isLight ? "#1E8E3E" : "#C8FF00"
                ctx.beginPath()
                ctx.moveTo(cx, 6); ctx.lineTo(cx - 5, 0); ctx.lineTo(cx + 5, 0); ctx.closePath()
                ctx.fill()
            }
        }

        Column {
            anchors.centerIn: parent; spacing: 0
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: pod.linked ? ("000" + Math.round(((pod.heading % 360) + 360) % 360)).slice(-3) + "°" : "—°"
                font.features: { "tnum": 1 }; font.pixelSize: 20; font.weight: Font.Bold
                color: Token.color_ui_text
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: pod.linked ? pod.cardinalLabel : "HDG"
                font.pixelSize: 9; font.weight: Font.Bold; color: Token.color_text_muted
            }
        }
    }
}
