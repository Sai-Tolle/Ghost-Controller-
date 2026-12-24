import QtQuick

// Dynamic Artificial Horizon & Pitch Ladder:
// Rotates smoothly with bank angle (roll) and translates perpendicular to the
// horizon with pitch, using an extended 0° horizon bar and horizon-pointing
// end ticks (standard aviation PFD / HUD convention).
Canvas {
    id: root

    property real pitch: 0    // deg, nose up = positive
    property real roll: 0     // deg, right wing down = positive
    property real heading: 0  // deg, slides yaw ticks along the 0° horizon bar
    property real pxPerDeg: 8
    // FlightView draws its own bore-sight / flight-path reticle.
    property bool showReference: true

    property real _animPitch: pitch
    property real _animRoll: roll
    Behavior on _animPitch { NumberAnimation { duration: 75; easing.type: Easing.OutQuad } }
    Behavior on _animRoll { NumberAnimation { duration: 75; easing.type: Easing.OutQuad } }

    width: 600
    height: 440

    // Operator-chosen HUD ink (Theme ▸ HUD colour) with a contrasting soft
    // outline so symbology stays readable over sky, cloud, or terrain.
    property color ink: Token.hudInk
    property color shadow: Token.hudInkShadow
    onInkChanged: requestPaint()
    onShadowChanged: requestPaint()
    onHeadingChanged: requestPaint()
    on_AnimPitchChanged: requestPaint()
    on_AnimRollChanged: requestPaint()

    onPaint: {
        var ctx = getContext("2d")
        ctx.reset()
        ctx.strokeStyle = ink
        ctx.fillStyle = ink
        ctx.lineWidth = 1.5
        ctx.lineCap = "round"
        ctx.lineJoin = "round"
        ctx.shadowColor = shadow
        ctx.shadowBlur = 4
        ctx.font = "600 11px '" + Token.typography_familyUi + "', sans-serif"

        var mid = width / 2
        var centerY = height / 2
        var clipR = Math.min(width, height) * 0.49
        var gap = 58          // half-gap around center reticle (clear of rungs)
        var major = 64        // half-width of major (labelled) bars

        ctx.save()
        // Circular HUD field-of-view mask so rotated rungs dissolve smoothly at edges
        ctx.beginPath()
        ctx.arc(mid, centerY, clipR, 0, Math.PI * 2)
        ctx.clip()

        // Rotate world horizon frame opposite to aircraft bank angle
        ctx.translate(mid, centerY)
        ctx.rotate(-_animRoll * Math.PI / 180)
        ctx.translate(-mid, -centerY)

        var cy = centerY + _animPitch * pxPerDeg

        // ---- 0° Extended Artificial Horizon Line + Yaw Ticks ----
        var ha = Math.max(0, 1 - Math.abs(cy - centerY) / (height * 0.56))
        if (ha > 0.04) {
            ctx.globalAlpha = Math.min(0.92, ha * 1.15)
            ctx.lineWidth = 2.0
            ctx.setLineDash([])
            var hInner = gap + 8
            var hOuter = hInner + major + 48
            ctx.beginPath()
            ctx.moveTo(mid - hOuter, cy)
            ctx.lineTo(mid - hInner, cy)
            ctx.moveTo(mid + hInner, cy)
            ctx.lineTo(mid + hOuter, cy)
            ctx.stroke()

            // Scrolling 15° heading ticks along the 0° horizon bar
            var hdgPxPerDeg = 4.5
            var hdg = ((root.heading % 360) + 360) % 360
            var baseDeg = Math.floor((hdg - 45) / 15) * 15
            ctx.lineWidth = 1.25
            for (var hd = baseDeg; hd <= hdg + 45; hd += 15) {
                var diff = hd - hdg
                var hx = mid + diff * hdgPxPerDeg
                var absOff = Math.abs(hx - mid)
                if (absOff >= hInner + 4 && absOff <= hOuter - 6) {
                    var normDeg = ((hd % 360) + 360) % 360
                    var card = normDeg % 90 === 0
                    ctx.beginPath()
                    ctx.moveTo(hx, cy)
                    ctx.lineTo(hx, cy - (card ? 7 : 4))
                    ctx.stroke()
                }
            }
        }

        function bar(deg, halfWidth) {
            var y = cy - deg * pxPerDeg
            var dist = Math.abs(y - centerY)
            var a = 1 - dist / (height * 0.50)
            if (a <= 0.03) return
            ctx.globalAlpha = Math.min(0.92, a * 1.25)
            ctx.lineWidth = 1.5
            ctx.setLineDash(deg < 0 ? [7, 5] : [])

            var innerX = gap + 14
            var outerX = innerX + halfWidth
            // End-ticks point back toward the horizon line (down for +pitch, up for -pitch)
            var tickDir = deg > 0 ? 6 : -6

            ctx.beginPath()
            ctx.moveTo(mid - innerX, y + tickDir)
            ctx.lineTo(mid - innerX, y)
            ctx.lineTo(mid - outerX, y)
            ctx.moveTo(mid + innerX, y + tickDir)
            ctx.lineTo(mid + innerX, y)
            ctx.lineTo(mid + outerX, y)
            ctx.stroke()
            ctx.setLineDash([])

            if (halfWidth >= major) {
                var lbl = (deg > 0 ? "+" : "-") + Math.abs(deg)
                ctx.textAlign = "right"
                ctx.fillText(lbl, mid - outerX - 8, y + 4)
                ctx.textAlign = "left"
                ctx.fillText(lbl, mid + outerX + 8, y + 4)
            }
        }

        for (var d = -45; d <= 45; d += 5) {
            if (d === 0) continue
            bar(d, d % 10 === 0 ? major : major * 0.45)
        }
        ctx.globalAlpha = 0.9

        // Zenith arrow above the +45 bar
        var zy = cy - 45 * pxPerDeg
        if (zy > -20 && zy < height + 20) {
            ctx.beginPath()
            ctx.moveTo(mid, zy - 26)
            ctx.lineTo(mid - 7, zy - 12)
            ctx.lineTo(mid + 7, zy - 12)
            ctx.closePath()
            ctx.fill()
        }

        ctx.restore()
    }

    // ---- fixed aircraft reference: circle + wing bars -----------------
    Rectangle {
        visible: root.showReference
        anchors.centerIn: parent
        width: 14; height: 14; radius: 7
        color: "transparent"
        border.width: 2
        border.color: Token.color_gauge_ladder
    }
    Rectangle {
        visible: root.showReference
        anchors.verticalCenter: parent.verticalCenter
        anchors.right: centerDot.left
        anchors.rightMargin: 10
        width: 90; height: 2
        color: Token.color_gauge_ladder
        Rectangle {
            anchors.right: parent.right
            anchors.verticalCenter: parent.bottom
            width: 2; height: 10
            color: parent.color
        }
    }
    Rectangle {
        id: centerDot
        anchors.centerIn: parent
        width: 1; height: 1
    }
    Rectangle {
        visible: root.showReference
        anchors.verticalCenter: parent.verticalCenter
        anchors.left: centerDot.right
        anchors.leftMargin: 10
        width: 90; height: 2
        color: Token.color_gauge_ladder
        Rectangle {
            anchors.left: parent.left
            anchors.verticalCenter: parent.bottom
            width: 2; height: 10
            color: parent.color
        }
    }
}
