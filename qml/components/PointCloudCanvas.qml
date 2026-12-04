import QtQuick
import QtQuick.Layouts

// Interactive 3D voxel point-cloud viewer (world ENU: X=East, Y=North, Z=Up metres).
// Supports drag-to-orbit azimuth/elevation, scroll/button zoom, Top-Down vs 3D Orbit
// presets, drone position/heading triad, trajectory breadcrumb, and live PLY export.
Rectangle {
    id: root
    objectName: "pointCloudCanvas"
    color: "#0E131A"
    clip: true

    property real azimuthDeg: 38.0
    property real elevationDeg: 32.0
    property real pxPerM: 22.0
    property bool followVehicle: true
    property real centerE: 0.0
    property real centerN: 0.0
    property real centerU: 1.0
    property bool compactMode: false

    readonly property var points: (typeof Vision !== "undefined" && Vision !== null) ? Vision.mapPoints : []
    readonly property var trail: (typeof Vision !== "undefined" && Vision !== null) ? Vision.mapTrail : []
    readonly property var depthSt: (typeof Vision !== "undefined" && Vision !== null) ? Vision.depthState : ({})
    readonly property var posNed: depthSt.pos_ned !== undefined && depthSt.pos_ned !== null ? depthSt.pos_ned : [0, 0, 0]
    readonly property real vehE: posNed.length >= 2 ? Number(posNed[1]) : 0.0
    readonly property real vehN: posNed.length >= 2 ? Number(posNed[0]) : 0.0
    readonly property real vehU: posNed.length >= 3 ? -Number(posNed[2]) : 0.0
    readonly property real vehYawDeg: depthSt.yaw !== undefined ? (Number(depthSt.yaw) * 180.0 / Math.PI) : 0.0
    readonly property int voxelCount: depthSt.voxels !== undefined ? Number(depthSt.voxels) : points.length

    onPointsChanged: canvas3d.requestPaint()
    onTrailChanged: canvas3d.requestPaint()
    onAzimuthDegChanged: canvas3d.requestPaint()
    onElevationDegChanged: canvas3d.requestPaint()
    onPxPerMChanged: canvas3d.requestPaint()
    onVehEChanged: if (followVehicle) canvas3d.requestPaint()
    onVehNChanged: if (followVehicle) canvas3d.requestPaint()
    onWidthChanged: canvas3d.requestPaint()
    onHeightChanged: canvas3d.requestPaint()

    function setOrbitPreset() {
        azimuthDeg = 38.0
        elevationDeg = 32.0
        canvas3d.requestPaint()
    }
    function setTopPreset() {
        azimuthDeg = 0.0
        elevationDeg = 88.0
        canvas3d.requestPaint()
    }
    function zoomIn()  { pxPerM = Math.min(90.0, pxPerM * 1.25); canvas3d.requestPaint() }
    function zoomOut() { pxPerM = Math.max(4.0, pxPerM * 0.80); canvas3d.requestPaint() }

    Canvas {
        id: canvas3d
        anchors.fill: parent
        renderStrategy: Canvas.Cooperative

        onPaint: {
            var ctx = getContext("2d")
            ctx.reset()
            var w = width, h = height
            if (w <= 0 || h <= 0) return

            ctx.fillStyle = "#0E131A"
            ctx.fillRect(0, 0, w, h)

            var cE = root.followVehicle ? root.vehE : root.centerE
            var cN = root.followVehicle ? root.vehN : root.centerN
            var cU = root.followVehicle ? Math.max(0.5, root.vehU * 0.6) : root.centerU

            var az = root.azimuthDeg * Math.PI / 180.0
            var el = root.elevationDeg * Math.PI / 180.0
            var caz = Math.cos(az), saz = Math.sin(az)
            var cel = Math.cos(el), sel = Math.sin(el)
            var scale = root.pxPerM
            var cx = w * 0.5
            var cy = h * 0.54
            var fovDist = 36.0

            function proj(e, n, u) {
                var dx = e - cE
                var dy = n - cN
                var dz = u - cU
                // Rotate around vertical Z by azimuth, then pitch by elevation
                var rx = dx * caz - dy * saz
                var ry = dx * saz + dy * caz
                var yCam = ry * cel + dz * sel     // depth away (+ = into screen)
                var zCam = -ry * sel + dz * cel    // screen up
                var denom = Math.max(2.5, fovDist + yCam * 0.55)
                var persp = fovDist / denom
                return {
                    x: cx + rx * scale * persp,
                    y: cy - zCam * scale * persp,
                    depth: yCam,
                    size: Math.max(1.5, 3.0 * persp)
                }
            }

            // Ground reference grid (Z = 0 plane) around current focus
            ctx.lineWidth = 1
            ctx.strokeStyle = "rgba(148, 163, 184, 0.14)"
            var gBaseE = Math.round(cE / 2.0) * 2.0
            var gBaseN = Math.round(cN / 2.0) * 2.0
            for (var gi = -10; gi <= 10; gi += 2) {
                var p1 = proj(gBaseE + gi, gBaseN - 10, 0.0)
                var p2 = proj(gBaseE + gi, gBaseN + 10, 0.0)
                ctx.beginPath(); ctx.moveTo(p1.x, p1.y); ctx.lineTo(p2.x, p2.y); ctx.stroke()

                var q1 = proj(gBaseE - 10, gBaseN + gi, 0.0)
                var q2 = proj(gBaseE + 10, gBaseN + gi, 0.0)
                ctx.beginPath(); ctx.moveTo(q1.x, q1.y); ctx.lineTo(q2.x, q2.y); ctx.stroke()
            }

            // Render subsampled live 3D map voxels sorted back-to-front by camera depth
            var pts = root.points
            if (pts && pts.length > 0) {
                var step = pts.length > 2000 ? Math.ceil(pts.length / 2000) : 1
                var projected = []
                for (var i = 0; i < pts.length; i += step) {
                    var pt = pts[i]
                    if (!pt || pt.length < 3) continue
                    var sp = proj(Number(pt[0]), Number(pt[1]), Number(pt[2]))
                    if (sp.x < -8 || sp.x > w + 8 || sp.y < -8 || sp.y > h + 8) continue
                    sp.pt = pt
                    projected.push(sp)
                }
                projected.sort(function(a, b) { return b.depth - a.depth })
                for (var j = 0; j < projected.length; ++j) {
                    var p = projected[j]
                    var q = p.pt
                    if (q.length >= 6) {
                        ctx.fillStyle = "rgb(" + q[3] + "," + q[4] + "," + q[5] + ")"
                    } else {
                        var hTone = Math.max(0, Math.min(255, Math.round((Number(q[2]) + 0.5) * 70)))
                        ctx.fillStyle = "rgb(" + hTone + ",210,255)"
                    }
                    var sz = p.size
                    ctx.fillRect(p.x - sz * 0.5, p.y - sz * 0.5, sz, sz)
                }
            }

            // Trajectory trail
            var tr = root.trail
            if (tr && tr.length >= 2) {
                ctx.strokeStyle = "#38BDF8"
                ctx.lineWidth = 2.0
                ctx.beginPath()
                for (var k = 0; k < tr.length; ++k) {
                    var tp = proj(Number(tr[k][0]), Number(tr[k][1]), Number(tr[k][2]))
                    if (k === 0) ctx.moveTo(tp.x, tp.y)
                    else ctx.lineTo(tp.x, tp.y)
                }
                ctx.stroke()
            }

            // Vehicle 3D marker & forward heading arrow (NED yaw: 0=North (+N), 90=East (+E))
            var dp = proj(root.vehE, root.vehN, root.vehU)
            var yawRad = root.vehYawDeg * Math.PI / 180.0
            var fwdE = root.vehE + Math.sin(yawRad) * 1.1
            var fwdN = root.vehN + Math.cos(yawRad) * 1.1
            var fp = proj(fwdE, fwdN, root.vehU)

            ctx.strokeStyle = "#FACC15"
            ctx.lineWidth = 2.5
            ctx.beginPath(); ctx.moveTo(dp.x, dp.y); ctx.lineTo(fp.x, fp.y); ctx.stroke()

            ctx.fillStyle = "#EF4444"
            ctx.beginPath(); ctx.arc(dp.x, dp.y, 4.5, 0, Math.PI * 2); ctx.fill()
            ctx.strokeStyle = "#FFFFFF"
            ctx.lineWidth = 1.2
            ctx.stroke()
        }
    }

    // Mouse / Touch drag-to-orbit 3D viewpoint & wheel zoom
    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        property real lastX: 0
        property real lastY: 0
        onPressed: function(mouse) {
            lastX = mouse.x
            lastY = mouse.y
        }
        onPositionChanged: function(mouse) {
            var dx = mouse.x - lastX
            var dy = mouse.y - lastY
            lastX = mouse.x
            lastY = mouse.y
            root.azimuthDeg = (root.azimuthDeg - dx * 0.45) % 360.0
            root.elevationDeg = Math.max(8.0, Math.min(89.0, root.elevationDeg + dy * 0.40))
            canvas3d.requestPaint()
        }
        onWheel: function(wheel) {
            if (wheel.angleDelta.y > 0) root.zoomIn()
            else if (wheel.angleDelta.y < 0) root.zoomOut()
        }
    }

    // Header badge
    Rectangle {
        anchors.left: parent.left; anchors.top: parent.top; anchors.margins: 8
        height: 24; width: hdrTxt.implicitWidth + 16; radius: 12
        color: Qt.rgba(0, 0, 0, 0.65)
        border.width: 1; border.color: Qt.rgba(1, 1, 1, 0.14)
        Text {
            id: hdrTxt
            anchors.centerIn: parent
            text: "3D MAP · " + root.voxelCount + " voxels"
            font.pixelSize: 11; font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
            color: "#E2E8F0"
        }
    }

    // View controls (bottom-right)
    Row {
        anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 8
        spacing: 4
        TextButton { height: 24; width: 44; label: "Orbit"; onClicked: root.setOrbitPreset() }
        TextButton { height: 24; width: 38; label: "Top"; onClicked: root.setTopPreset() }
        TextButton { height: 24; width: 26; label: "+"; onClicked: root.zoomIn() }
        TextButton { height: 24; width: 26; label: "−"; onClicked: root.zoomOut() }
        TextButton {
            visible: !root.compactMode && typeof Vision !== "undefined" && Vision !== null
            height: 24; width: 72; label: "Save .ply"
            tone: "primary"
            onClicked: Vision.saveDepthMap("")
        }
    }
}
