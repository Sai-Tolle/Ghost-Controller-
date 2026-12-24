import QtQuick
import QtQuick.Layouts
import "../components"

// Slippy-map engine (offline tiles / grid fallback) with mission overlays.
// Pure presentation + pan/zoom; planning interactions are exposed as signals
// and driven by MissionPlanner. Vehicle track/position come from Telemetry.
GlassPanel {
    id: mapPanel
    objectName: "mapView"
    accentBorder: false
    radius: 0
    color: "#1C1C1E"
    border.width: 0

    // ---- API ---------------------------------------------------------------
    property bool plannerMode: false          // render mission plan + fence
    property bool showCompass: true           // disabled inside FlightView's compact mini-map
    property bool compactMode: false          // compact prompt layout inside FlightView's mini-map
    property bool addWaypointArmed: false     // next map click adds a waypoint
    property bool addFenceArmed: false        // next map click adds a fence point
    property bool deleteArmed: false          // next marker click deletes it
    signal mapClicked(real lat, real lon)
    signal waypointClicked(int seq)
    signal fencePointClicked(int index)
    signal uploadOverlayRequested()
    signal loadTileArchiveRequested()

    // ---- view state ------------------------------------------------------
    property real centerLat: 0
    property real centerLon: 0
    // Start inside the tile source's zoom range so offline tiles show at boot.
    property int zoom: 13
    property var track: Telemetry.positionTrack
    property bool hasVehicle: typeof Telemetry.telemetry.lat === "number"
                              && typeof Telemetry.telemetry.lon === "number"
    readonly property bool hasRawGpsOffset: hasVehicle
                              && typeof Telemetry.telemetry.raw_lat === "number"
                              && typeof Telemetry.telemetry.raw_lon === "number"
                              && ((Telemetry.telemetry.ekf_gps_diff_m || 0) >= 5.0
                                  || Telemetry.telemetry.ekf_gps_fused === false)
    readonly property bool hasMapDisplay: hasVehicle
                                          || MapBridge.overlayActive
                                          || MapBridge.offlineActive
                                          || Mission.hasHome
    property bool followVehicle: true
    property bool markerDragging: false        // a waypoint/fence drag must not pan the map
    property var gotoTarget: null              // { lat: real, lon: real, alt: real } | null
    property string _tileRangeKey: ""
    onHasMapDisplayChanged: updateWorld()
    onHasVehicleChanged: {
        if (hasVehicle && (followVehicle || (centerLat === 0 && centerLon === 0))) {
            centerLat = Telemetry.telemetry.lat
            centerLon = Telemetry.telemetry.lon
            updateWorld()
        }
    }
    function setGotoTarget(lat, lon, alt) {
        gotoTarget = { lat: lat, lon: lon, alt: alt }
        linesCanvas.repaintAll()
    }
    function clearGotoTarget() {
        if (gotoTarget !== null) {
            gotoTarget = null
            linesCanvas.repaintAll()
        }
    }

    // ---- slippy math (fractional tile units) ------------------------------
    function lngToTileX(lng, z) { return (lng + 180.0) / 360.0 * Math.pow(2, z) }
    function latToTileY(lat, z) {
        var latRad = Math.max(-85.05112878, Math.min(85.05112878, lat)) * Math.PI / 180
        return (1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2 * Math.pow(2, z)
    }
    function tileXToLng(x, z) { return x / Math.pow(2, z) * 360.0 - 180.0 }
    function tileYToLat(y, z) {
        var n = Math.PI - 2 * Math.PI * y / Math.pow(2, z)
        return 180 / Math.PI * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)))
    }
    function clampZoom(z) {
        return Math.max(MapBridge.minZoom(), Math.min(MapBridge.maxZoom(), z))
    }
    function zoomAt(targetZoom, px, py) {
        var nz = clampZoom(targetZoom)
        if (nz === zoom) return
        if (!followVehicle && px !== undefined && py !== undefined) {
            var ll = toLatLon(px, py)
            zoom = nz
            centerLon = tileXToLng(lngToTileX(ll.lon, nz) - (px - width / 2) / 256, nz)
            centerLat = tileYToLat(latToTileY(ll.lat, nz) - (py - height / 2) / 256, nz)
        } else {
            zoom = nz
        }
        updateWorld()
    }
    function centerOnOverlay() {
        var cfg = MapBridge.overlay
        if (!MapBridge.overlayActive || cfg.swLat === undefined) return false
        followVehicle = false
        centerLat = (cfg.swLat + cfg.neLat) / 2.0
        centerLon = (cfg.swLon + cfg.neLon) / 2.0
        var latSpan = Math.max(1e-5, Math.abs(cfg.neLat - cfg.swLat))
        var lonSpan = Math.max(1e-5, Math.abs(cfg.neLon - cfg.swLon))
        var targetZ = Math.round(Math.log2(360.0 / Math.max(latSpan, lonSpan)))
        zoom = clampZoom(Math.max(10, Math.min(18, targetZ)))
        updateWorld()
        return true
    }
    function centerOnOfflineSource() {
        var info = MapBridge.offlineInfo
        if (!MapBridge.offlineActive || info.centerLat === undefined) return false
        followVehicle = false
        centerLat = info.centerLat
        centerLon = info.centerLon
        if (info.centerZoom !== undefined) zoom = clampZoom(info.centerZoom)
        updateWorld()
        return true
    }

    // lat/lon → screen px
    function toScreen(lat, lon) {
        var originX = width / 2 - lngToTileX(centerLon, zoom) * 256
        var originY = height / 2 - latToTileY(centerLat, zoom) * 256
        return {
            x: lngToTileX(lon, zoom) * 256 + originX,
            y: latToTileY(lat, zoom) * 256 + originY
        }
    }
    function toLatLon(x, y) {
        var originX = width / 2 - lngToTileX(centerLon, zoom) * 256
        var originY = height / 2 - latToTileY(centerLat, zoom) * 256
        return {
            lat: tileYToLat((y - originY) / 256, zoom),
            lon: tileXToLng((x - originX) / 256, zoom)
        }
    }

    function markerNear(px, py) {
        var wps = Mission.waypoints
        for (var i = 0; i < wps.length; i++) {
            var p = toScreen(wps[i].lat, wps[i].lon)
            if (Math.abs(p.x - px) < 16 && Math.abs(p.y - py) < 16) return true
        }
        var fp = Mission.fencePoints
        for (var j = 0; j < fp.length; j++) {
            var q = toScreen(fp[j][0], fp[j][1])
            if (Math.abs(q.x - px) < 12 && Math.abs(q.y - py) < 12) return true
        }
        return false
    }

    function pad3(n) {
        var s = "" + Math.round(n)
        while (s.length < 3) s = "0" + s
        return s
    }

    // ---- world-anchored tile layer ----------------------------------------------
    // Each tile shows, bottom to top: coarser cached tiles scaled up (zoom-in) or
    // finer cached tiles scaled down (zoom-out) as an instant placeholder, then the
    // sharp tile itself. Zooming therefore never goes blank, and sharp tiles pop in
    // as the parallel downloads finish (MapBridge.tileReady).
    property int retryGen: 0          // bumped when the network comes back (retries misses)
    property int ghostGen: 0          // bumped per zoom (cache-buster for placeholder URLs)
    property string ghostMode: "parent"
    property int _lastZoom: -1
    property var _tiles: ({})         // "z/x/y" -> delegate, for tileReady dispatch

    ListModel { id: tileModel }
    ListModel { id: oldModel }          // snapshot of the previous zoom's tiles, kept while the new ones load
    Timer { id: oldTimer; interval: 900; onTriggered: { oldWorld.visible = false; oldModel.clear() } }

    Connections {
        target: MapBridge
        function onTileReady(z, x, y) {
            var t = mapPanel._tiles[z + "/" + x + "/" + y]
            if (t) t.ver++
        }
        function onOnlineChanged() { if (MapBridge.online) mapPanel.retryGen++ }
        function onOverlayChanged() {
            if (MapBridge.overlayActive && !mapPanel.hasVehicle) {
                mapPanel.centerOnOverlay()
            } else {
                mapPanel.updateWorld()
            }
        }
        function onSourceChanged() {
            mapPanel._tileRangeKey = ""
            mapPanel._lastZoom = -1
            tileModel.clear()
            oldModel.clear()
            oldWorld.visible = false
            if (MapBridge.offlineActive && !mapPanel.hasVehicle && !MapBridge.overlayActive) {
                if (!mapPanel.centerOnOfflineSource()) mapPanel.updateWorld()
            } else {
                mapPanel.updateWorld()
            }
        }
    }
    Connections {
        target: Mission
        function onHomeChanged() {
            if (Mission.hasHome && !mapPanel.hasVehicle && !MapBridge.overlayActive && !MapBridge.offlineActive) {
                mapPanel.centerLat = Mission.home[0]
                mapPanel.centerLon = Mission.home[1]
            }
            mapPanel.updateWorld()
        }
    }

    Item {
        id: worldItem
        visible: mapPanel.hasMapDisplay
        z: 0
        Item {                                       // previous zoom, scaled onto the new one
            id: oldWorld
            visible: false
            transformOrigin: Item.TopLeft
            Repeater {
                model: oldModel
                delegate: Image {
                    required property int tx
                    required property int ty
                    required property int tz
                    required property int ver
                    x: tx * 256; y: ty * 256; width: 256; height: 256
                    // identical URL to the tile as it was shown -> served from QML's pixmap
                    // cache instantly (no async gap, no flash)
                    source: { ver; return MapBridge.tileUrl(tz, tx, ty, false) }
                }
            }
        }
        Repeater {
            id: tilesRepeater
            model: tileModel
            delegate: Item {
                id: tile
                required property int tx
                required property int ty
                required property int tz
                property int ver: 0
                x: tx * 256; y: ty * 256
                width: 256; height: 256

                Image {                                   // z-2 placeholder
                    visible: tile.tz >= 2
                    width: 256; height: 256
                    asynchronous: true; fillMode: Image.Stretch
                    source: { mapPanel.ghostGen; return tile.tz >= 2 ? MapBridge.tileUrl(tile.tz - 2, tile.tx >> 2, tile.ty >> 2, false) : "" }
                    sourceClipRect: Qt.rect((tile.tx & 3) * 64, (tile.ty & 3) * 64, 64, 64)
                }
                Image {                                   // z-1 placeholder
                    visible: tile.tz >= 1
                    width: 256; height: 256
                    asynchronous: true; fillMode: Image.Stretch
                    source: { mapPanel.ghostGen; return tile.tz >= 1 ? MapBridge.tileUrl(tile.tz - 1, tile.tx >> 1, tile.ty >> 1, false) : "" }
                    sourceClipRect: Qt.rect((tile.tx & 1) * 128, (tile.ty & 1) * 128, 128, 128)
                }
                Repeater {                                // z+1 placeholders (after zooming OUT)
                    model: mapPanel.ghostMode === "children" ? 4 : 0
                    delegate: Image {
                        required property int index
                        x: (index & 1) * 128; y: (index >> 1) * 128
                        width: 128; height: 128
                        asynchronous: true; fillMode: Image.Stretch
                        source: { mapPanel.ghostGen; return MapBridge.tileUrl(tile.tz + 1, tile.tx * 2 + (index & 1), tile.ty * 2 + (index >> 1), false) }
                    }
                }
                Image {                                   // the sharp tile
                    width: 256; height: 256
                    asynchronous: true
                    // file:// URL from Qt's own loader thread (no Python there: see mapbridge.py)
                    source: { tile.ver; mapPanel.retryGen; return MapBridge.tileUrl(tile.tz, tile.tx, tile.ty, true) }
                }
                Component.onCompleted: {
                    mapPanel._tiles[tz + "/" + tx + "/" + ty] = tile
                    // closes the tiny race where the download finished between the
                    // provider's miss and this registration
                    if (MapBridge.hasTile(tz, tx, ty)) tile.ver++
                }
                Component.onDestruction: {
                    var k = tz + "/" + tx + "/" + ty
                    if (mapPanel._tiles[k] === tile) delete mapPanel._tiles[k]
                }
            }
        }
    }

    Canvas {
        id: grid
        anchors.fill: parent
        z: -1
        visible: mapPanel.hasMapDisplay && MapBridge.fallbackGrid
        onPaint: {
            var ctx = getContext("2d")
            ctx.reset()
            ctx.strokeStyle = Qt.rgba(0.55, 0.65, 0.8, Token.opacity_grid)
            ctx.lineWidth = 1
            var step = 44
            for (var x = 0; x <= width; x += step) {
                ctx.beginPath(); ctx.moveTo(x + 0.5, 0); ctx.lineTo(x + 0.5, height); ctx.stroke()
            }
            for (var y = 0; y <= height; y += step) {
                ctx.beginPath(); ctx.moveTo(0, y + 0.5); ctx.lineTo(width, y + 0.5); ctx.stroke()
            }
        }
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
    }

    // ---- custom image overlay (shared across MapScreen & MissionPlanner) -----
    Image {
        id: customOverlay
        objectName: "mapCustomOverlay"
        readonly property var cfg: MapBridge.overlay
        visible: mapPanel.hasMapDisplay && MapBridge.overlayActive && cfg.url !== undefined
        source: visible ? cfg.url : ""
        fillMode: Image.Stretch
        x: visible ? mapPanel.toScreen(cfg.neLat, cfg.swLon).x : 0
        y: visible ? mapPanel.toScreen(cfg.neLat, cfg.swLon).y : 0
        width: visible ? Math.abs(mapPanel.toScreen(cfg.neLat, cfg.neLon).x - mapPanel.toScreen(cfg.neLat, cfg.swLon).x) : 0
        height: visible ? Math.abs(mapPanel.toScreen(cfg.swLat, cfg.swLon).y - mapPanel.toScreen(cfg.neLat, cfg.swLon).y) : 0
        z: 0.5
    }

    // ---- track + planned path + fence --------------------------------------
    Canvas {
        id: linesCanvas
        anchors.fill: parent
        visible: mapPanel.hasMapDisplay
        z: 1

        function repaintAll() { requestPaint() }
        onPaint: {
            var ctx = getContext("2d")
            ctx.reset()

            // flown track (solid salmon, reference map view)
            if (mapPanel.track.length >= 2) {
                ctx.strokeStyle = Token.color_mission_flown.toString()
                ctx.lineWidth = 3
                ctx.globalAlpha = 0.9
                ctx.beginPath()
                for (var i = 0; i < mapPanel.track.length; i++) {
                    var px = toScreen(mapPanel.track[i][0], mapPanel.track[i][1])
                    if (px.x < -60 || px.x > width + 60 || px.y < -60 || px.y > height + 60)
                        continue
                    if (i === 0) ctx.moveTo(px.x, px.y); else ctx.lineTo(px.x, px.y)
                }
                ctx.stroke()
                ctx.globalAlpha = 1.0
            }

            // planned path (dashed blue, reference mission view)
            var wps = Mission.waypoints
            if (wps.length >= 2) {
                ctx.strokeStyle = Token.color_mission_planned.toString()
                ctx.lineWidth = 2.5
                ctx.setLineDash([6, 6])
                ctx.beginPath()
                var startedPath = false
                for (var w = 0; w < wps.length; w++) {
                    if (wps[w].command === "RTL") continue
                    var p = toScreen(wps[w].lat, wps[w].lon)
                    if (!startedPath) { ctx.moveTo(p.x, p.y); startedPath = true } else ctx.lineTo(p.x, p.y)
                }
                ctx.stroke()
                ctx.setLineDash([])
            }

            // active live orbit ring [lat, lon, radius_m]
            var ot = Mission.orbitTarget
            if (ot.length === 3) {
                var oc = toScreen(ot[0], ot[1])
                var mpp = 156543.03392 * Math.cos(ot[0] * Math.PI / 180) / Math.pow(2, mapPanel.zoom)
                ctx.strokeStyle = Token.color_mission_orbit.toString()
                ctx.lineWidth = 2
                ctx.setLineDash([])
                ctx.beginPath(); ctx.arc(oc.x, oc.y, Math.max(4, ot[2] / mpp), 0, Math.PI * 2); ctx.stroke()
            }

            // geofence (dashed cyan polygon)
            var fence = Mission.fencePoints
            if (fence.length >= 3) {
                ctx.strokeStyle = Token.color_mission_fence.toString()
                ctx.lineWidth = 2
                ctx.setLineDash([8, 6])
                ctx.beginPath()
                for (var f = 0; f <= fence.length; f++) {
                    var fp = toScreen(fence[f % fence.length][0], fence[f % fence.length][1])
                    if (f === 0) ctx.moveTo(fp.x, fp.y); else ctx.lineTo(fp.x, fp.y)
                }
                ctx.stroke()
                ctx.setLineDash([])
            }

            // active Guided "Fly Here" target tether from vehicle
            if (mapPanel.gotoTarget && mapPanel.hasVehicle) {
                var vp = toScreen(Telemetry.telemetry.lat, Telemetry.telemetry.lon)
                var gp = toScreen(mapPanel.gotoTarget.lat, mapPanel.gotoTarget.lon)
                ctx.strokeStyle = "#F59E0B"
                ctx.lineWidth = 2
                ctx.setLineDash([5, 4])
                ctx.beginPath(); ctx.moveTo(vp.x, vp.y); ctx.lineTo(gp.x, gp.y); ctx.stroke()
                ctx.setLineDash([])
            }

            // EKF vs Raw GPS divergence tether when GPS is rejected or offset >= 5 m
            if (mapPanel.hasRawGpsOffset) {
                var ep = toScreen(Telemetry.telemetry.lat, Telemetry.telemetry.lon)
                var rp = toScreen(Telemetry.telemetry.raw_lat, Telemetry.telemetry.raw_lon)
                ctx.strokeStyle = "#FF9F0A"
                ctx.lineWidth = 2
                ctx.setLineDash([4, 4])
                ctx.beginPath(); ctx.moveTo(ep.x, ep.y); ctx.lineTo(rp.x, rp.y); ctx.stroke()
                ctx.setLineDash([])
            }
        }
        Connections {
            target: Telemetry
            function onPositionTrackChanged() { linesCanvas.repaintAll() }
            function onTelemetryChanged() { if (mapPanel.gotoTarget || mapPanel.hasRawGpsOffset) linesCanvas.repaintAll() }
        }
        Connections {
            target: Mission
            function onWaypointsChanged() { linesCanvas.repaintAll() }
            function onFenceChanged() { linesCanvas.repaintAll() }
            function onHomeChanged() { linesCanvas.repaintAll() }
            function onOrbitTargetChanged() { linesCanvas.repaintAll() }
        }
        Connections {
            target: mapPanel
            function onCenterLatChanged() { linesCanvas.repaintAll() }
            function onCenterLonChanged() { linesCanvas.repaintAll() }
            function onZoomChanged() { linesCanvas.repaintAll() }
        }
    }

    // ---- home marker (H) -------------------------------------------------------
    Rectangle {
        objectName: "homeMarker"
        visible: mapPanel.hasMapDisplay && Mission.hasHome
        z: 2
        width: 24; height: 24; radius: 12
        color: Token.color_mission_home
        border.width: 2
        border.color: "#FFFFFF"
        x: mapPanel.toScreen(Mission.home[0], Mission.home[1]).x - width / 2
        y: mapPanel.toScreen(Mission.home[0], Mission.home[1]).y - height / 2
        Text {
            anchors.centerIn: parent
            text: "H"
            font.pixelSize: Token.typography_size_sm
            font.weight: Token.typography_weight_bold
            color: "#1C1C1E"
        }
    }

    // ---- active Guided "Fly Here" target marker ---------------------------------
    Item {
        id: gotoMarker
        objectName: "gotoMarker"
        readonly property var gt: mapPanel.gotoTarget
        visible: mapPanel.hasMapDisplay && gt !== null
        z: 4
        x: gt ? mapPanel.toScreen(gt.lat, gt.lon).x : 0
        y: gt ? mapPanel.toScreen(gt.lat, gt.lon).y : 0

        Rectangle {
            anchors.centerIn: parent
            width: 22; height: 22; radius: 11
            color: Qt.rgba(245 / 255, 158 / 255, 11 / 255, 0.22)
            border.width: 2; border.color: "#F59E0B"
        }
        Rectangle {
            anchors.centerIn: parent
            width: 7; height: 7; radius: 3.5
            color: "#F59E0B"
        }
        Rectangle {
            x: 14; y: -11
            width: goLbl.implicitWidth + 12; height: 20; radius: 5
            color: Qt.rgba(0, 0, 0, 0.78)
            border.width: 1; border.color: "#F59E0B"
            Text {
                id: goLbl
                anchors.centerIn: parent
                text: gotoMarker.gt ? ("GO @ " + Number(gotoMarker.gt.alt).toFixed(0) + " m") : ""
                font.pixelSize: 10; font.weight: Font.Bold; color: "#FBBF24"
            }
        }
    }

    // ---- mission waypoint markers (planner) --------------------------------------
    Repeater {
        id: wpRepeater
        model: Mission.waypoints

        delegate: Rectangle {
            id: wpMarker
            required property var modelData
            required property int index
            readonly property bool selected: index === Mission.selectedIndex
            visible: modelData.command !== "RTL"
            z: 3                       // Repeater.z does not reach delegates; the canvas (z:1) drew over markers
            width: selected ? 30 : 26; height: width; radius: width / 2
            color: modelData.command === "TAKEOFF" ? Token.color_status_ok
                 : modelData.command === "LAND" ? Token.color_status_danger
                 : Token.color_accent_primary
            border.width: selected ? 3 : 2
            border.color: "#FFFFFF"
            Behavior on width { NumberAnimation { duration: Token.motion_fast } }
            x: mapPanel.toScreen(modelData.lat, modelData.lon).x - width / 2
            y: mapPanel.toScreen(modelData.lat, modelData.lon).y - height / 2

            Text {
                anchors.centerIn: parent
                text: index + 1
                font.pixelSize: Token.typography_size_sm
                font.weight: Token.typography_weight_bold
                color: "#FFFFFF"
            }

            DragHandler {
                target: null
                enabled: mapPanel.plannerMode
                onActiveChanged: mapPanel.markerDragging = active
                onTranslationChanged: function(delta) {
                    if (mapPanel.deleteArmed) return
                    var ll = mapPanel.toLatLon(wpMarker.x + delta.x + wpMarker.width / 2,
                                               wpMarker.y + delta.y + wpMarker.height / 2)
                    Mission.moveWaypoint(wpMarker.index, ll.lat, ll.lon)
                    linesCanvas.repaintAll()
                }
            }
            TapHandler {
                enabled: mapPanel.plannerMode && mapPanel.deleteArmed
                onTapped: Mission.deleteWaypoint(wpMarker.index)
            }
            // selection: non-delete clicks select; when delete armed, marker tap deletes
            TapHandler {
                enabled: mapPanel.plannerMode && !mapPanel.deleteArmed
                gesturePolicy: TapHandler.ReleaseWithinBounds
                onTapped: Mission.selectWaypoint(wpMarker.index)
            }
        }
    }

    // ---- fence point markers (planner) ---------------------------------------------
    Repeater {
        model: Mission.fencePoints

        delegate: Rectangle {
            id: fenceMarker
            required property var modelData
            required property int index
            z: 3
            width: 14; height: 14; radius: 7
            color: "transparent"
            border.width: 2
            border.color: Token.color_mission_fence
            x: mapPanel.toScreen(modelData[0], modelData[1]).x - width / 2
            y: mapPanel.toScreen(modelData[0], modelData[1]).y - height / 2

            DragHandler {
                target: null
                enabled: mapPanel.plannerMode
                onActiveChanged: mapPanel.markerDragging = active
                onTranslationChanged: function(delta) {
                    var ll = mapPanel.toLatLon(fenceMarker.x + delta.x + fenceMarker.width / 2,
                                               fenceMarker.y + delta.y + fenceMarker.height / 2)
                    Mission.moveFencePoint(fenceMarker.index, ll.lat, ll.lon)
                    linesCanvas.repaintAll()
                }
            }
            TapHandler {
                enabled: mapPanel.plannerMode
                onTapped: {
                    if (mapPanel.deleteArmed) Mission.deleteFencePoint(fenceMarker.index)
                    else mapPanel.fencePointClicked(fenceMarker.index)
                }
            }
        }
    }

    // ---- raw GPS marker (shown when EKF2 diverges or rejects GPS) ----------
    Item {
        id: rawGpsMarker
        objectName: "rawGpsMarker"
        z: 3
        visible: mapPanel.hasRawGpsOffset
        x: visible ? mapPanel.toScreen(Telemetry.telemetry.raw_lat, Telemetry.telemetry.raw_lon).x : 0
        y: visible ? mapPanel.toScreen(Telemetry.telemetry.raw_lat, Telemetry.telemetry.raw_lon).y : 0

        Rectangle {
            anchors.centerIn: parent
            width: 20; height: 20; radius: 10
            color: Qt.rgba(1.0, 159 / 255, 10 / 255, 0.20)
            border.width: 2; border.color: "#FF9F0A"
        }
        Rectangle {
            anchors.centerIn: parent
            width: 6; height: 6; radius: 3
            color: "#FF9F0A"
        }
        Rectangle {
            x: 13; y: -11
            width: rawLbl.implicitWidth + 10; height: 18; radius: 4
            color: Qt.rgba(0, 0, 0, 0.78)
            border.width: 1; border.color: "#FF9F0A"
            Text {
                id: rawLbl
                anchors.centerIn: parent
                readonly property var diff: Telemetry.telemetry.ekf_gps_diff_m
                text: typeof diff === "number" ? ("Raw GPS · " + diff.toFixed(0) + "m") : "Raw GPS"
                font.pixelSize: 10; font.weight: Font.DemiBold
                color: "#FFD60A"
            }
        }
    }

    // ---- vehicle marker ----------------------------------------------------
    // World-anchored: positioned at the vehicle's lat/lon via toScreen()
    // (same pattern as home/waypoint markers). anchors.centerIn (previous
    // behavior) glued it to the view center, so panning dragged the marker
    // — and follow-mode re-centering fought the operator.
    Item {
        id: vehicleMarker
        z: 4
        width: 30; height: 30
        rotation: Telemetry.telemetry.heading
        visible: mapPanel.hasVehicle
        x: mapPanel.toScreen(Telemetry.telemetry.lat, Telemetry.telemetry.lon).x - width / 2
        y: mapPanel.toScreen(Telemetry.telemetry.lat, Telemetry.telemetry.lon).y - height / 2

        Canvas {
            anchors.fill: parent
            onPaint: {
                var ctx = getContext("2d")
                ctx.reset()
                ctx.fillStyle = Token.color_status_info.toString()
                ctx.beginPath()
                ctx.moveTo(15, 2)
                ctx.lineTo(26, 27)
                ctx.lineTo(15, 21)
                ctx.lineTo(4, 27)
                ctx.closePath()
                ctx.fill()
            }
        }
    }

    // ---- interaction: wheel + pinch zoom, drag pan ------------------------
    WheelHandler {
        enabled: mapPanel.hasMapDisplay
        acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
        onWheel: function(wheel) {
            mapPanel.zoomAt(mapPanel.zoom + (wheel.angleDelta.y > 0 ? 1 : -1), wheel.x, wheel.y)
        }
    }

    PinchHandler {
        id: mapPinch
        target: null
        enabled: mapPanel.hasMapDisplay
        property real _scaleStepAnchor: 1.0
        onActiveChanged: if (active) _scaleStepAnchor = 1.0
        onActiveScaleChanged: {
            if (!active) return
            var ratio = activeScale / _scaleStepAnchor
            if (ratio >= 1.6) {
                mapPanel.zoomAt(mapPanel.zoom + 1, centroid.position.x, centroid.position.y)
                _scaleStepAnchor *= 1.6
            } else if (ratio <= 0.625) {
                mapPanel.zoomAt(mapPanel.zoom - 1, centroid.position.x, centroid.position.y)
                _scaleStepAnchor *= 0.625
            }
        }
    }

    DragHandler {
        id: panDrag
        target: null
        enabled: mapPanel.hasMapDisplay && !mapPanel.markerDragging
        onTranslationChanged: function(delta) {
            mapPanel.panBy(delta.x, delta.y)
        }
    }

    TapHandler {
        id: mapTap
        enabled: mapPanel.hasMapDisplay
        gesturePolicy: TapHandler.ReleaseWithinBounds
        onTapped: function(eventPoint) {
            if (mapPanel.markerNear(eventPoint.position.x, eventPoint.position.y)) return
            var ll = mapPanel.toLatLon(eventPoint.position.x, eventPoint.position.y)
            if (mapPanel.plannerMode && mapPanel.addWaypointArmed) {
                Mission.addWaypointAt(ll.lat, ll.lon)
            } else if (mapPanel.plannerMode && mapPanel.addFenceArmed) {
                Mission.addFencePointAt(ll.lat, ll.lon)
            } else {
                mapPanel.mapClicked(ll.lat, ll.lon)
            }
        }
        onDoubleTapped: mapPanel.followVehicle = true
    }

    // ---- follow vehicle -----------------------------------------------------
    Connections {
        target: Telemetry
        function onTelemetryChanged() {
            var lat = Telemetry.telemetry.lat
            var lon = Telemetry.telemetry.lon
            if (mapPanel.followVehicle && typeof lat === "number" && typeof lon === "number") {
                mapPanel.centerLat = lat
                mapPanel.centerLon = lon
                mapPanel.updateWorld()
            }
        }
    }

    // ---- tiling engine ------------------------------------------------------
    function panBy(dx, dy) {
        followVehicle = false
        var cx = lngToTileX(centerLon, zoom) * 256 - dx
        var cy = latToTileY(centerLat, zoom) * 256 - dy
        centerLon = tileXToLng(cx / 256, zoom)
        centerLat = tileYToLat(cy / 256, zoom)
        updateWorld()
    }

    function tileRange(z, margin) {
        var cx = lngToTileX(centerLon, z) * 256
        var cy = latToTileY(centerLat, z) * 256
        var n = Math.pow(2, z)
        return {
            x0: Math.max(0, Math.floor((cx - width / 2) / 256) - margin),
            x1: Math.min(n - 1, Math.floor((cx + width / 2) / 256) + margin),
            y0: Math.max(0, Math.floor((cy - height / 2) / 256) - margin),
            y1: Math.min(n - 1, Math.floor((cy + height / 2) / 256) + margin)
        }
    }

    // Keep the model in step with the viewport by ADDING/REMOVING only the tiles that
    // changed (the old code reassigned the whole array, destroying and reloading every
    // delegate whenever the visible range moved).
    function syncTiles(r) {
        var want = {}
        for (var tx = r.x0; tx <= r.x1; tx++)
            for (var ty = r.y0; ty <= r.y1; ty++) want[tx + "_" + ty] = true
        for (var i = tileModel.count - 1; i >= 0; i--) {
            var t = tileModel.get(i)
            if (t.tz !== zoom || !want[t.tx + "_" + t.ty]) tileModel.remove(i)
        }
        var have = {}
        for (var j = 0; j < tileModel.count; j++) {
            var u = tileModel.get(j); have[u.tx + "_" + u.ty] = true
        }
        for (var x = r.x0; x <= r.x1; x++)
            for (var y = r.y0; y <= r.y1; y++)
                if (!have[x + "_" + y]) tileModel.append({ tx: x, ty: y, tz: zoom })
    }

    function updateWorld() {
        if (!hasMapDisplay) {
            _tileRangeKey = ""
            _lastZoom = -1
            tileModel.clear()
            oldModel.clear()
            oldWorld.visible = false
            linesCanvas.repaintAll()
            return
        }
        worldItem.x = width / 2 - lngToTileX(centerLon, zoom) * 256
        worldItem.y = height / 2 - latToTileY(centerLat, zoom) * 256
        var r = tileRange(zoom, 0)
        var key = zoom + ":" + r.x0 + ".." + r.x1 + ":" + r.y0 + ".." + r.y1
        if (key !== _tileRangeKey) {
            _tileRangeKey = key
            if (zoom !== _lastZoom) {
                if (_lastZoom >= 0 && tileModel.count > 0) {
                    oldModel.clear()
                    for (var k = 0; k < tileModel.count; k++) {
                        var ot = tileModel.get(k)
                        var live = _tiles[ot.tz + "/" + ot.tx + "/" + ot.ty]
                        oldModel.append({ tx: ot.tx, ty: ot.ty, tz: ot.tz, ver: live ? live.ver : 0 })
                    }
                    oldWorld.scale = Math.pow(2, zoom - _lastZoom)
                    oldWorld.visible = true
                    oldTimer.restart()
                }
                ghostMode = (_lastZoom > zoom) ? "children" : "parent"
                ghostGen++
                _lastZoom = zoom
            }
            // 1) start downloading the WHOLE viewport (+1 ring) in parallel, 2) warm the
            //    zoom levels the user is likely to scroll to next, so the next wheel step
            //    is instant, 3) only then build/refresh delegates.
            var ring = tileRange(zoom, 1)
            MapBridge.prefetch(zoom, ring.x0, ring.x1, ring.y0, ring.y1)
            // neighbour zooms only use idle download slots (never delay on-screen tiles)
            var fresh = true
            if (zoom < MapBridge.maxZoom()) { var up = tileRange(zoom + 1, 0); MapBridge.prefetchLow(zoom + 1, up.x0, up.x1, up.y0, up.y1, fresh); fresh = false }
            if (zoom > MapBridge.minZoom()) { var dn = tileRange(zoom - 1, 0); MapBridge.prefetchLow(zoom - 1, dn.x0, dn.x1, dn.y0, dn.y1, fresh) }
            syncTiles(r)
        }
        linesCanvas.repaintAll()
    }

    onWidthChanged: updateWorld()
    onHeightChanged: updateWorld()

    Component.onCompleted: {
        if (hasVehicle) {
            centerLat = Telemetry.telemetry.lat
            centerLon = Telemetry.telemetry.lon
        } else if (Mission.hasHome) {
            centerLat = Mission.home[0]
            centerLon = Mission.home[1]
        } else if (MapBridge.overlayActive) {
            centerOnOverlay()
        } else if (MapBridge.offlineActive) {
            centerOnOfflineSource()
        }
        zoom = clampZoom(zoom)  // land inside the offline source's zoom range
        updateWorld()
    }

    // ---- compass (bottom centre, full map mode only) ------------------------------------
    Compass {
        id: mapCompass
        objectName: "mapCompass"
        visible: mapPanel.hasMapDisplay && mapPanel.showCompass
        width: 92; height: 92
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 28
        z: 5
        heading: Telemetry.telemetry.heading
    }

    // ---- touch-friendly zoom controls (+/-) ---------------------------------------------
    Column {
        visible: mapPanel.hasMapDisplay
        anchors.right: parent.right; anchors.rightMargin: 12
        anchors.bottom: parent.bottom; anchors.bottomMargin: 64
        spacing: 6
        z: 6
        Repeater {
            model: [
                { obj: "mapZoomInBtn", glyph: "+", delta: 1 },
                { obj: "mapZoomOutBtn", glyph: "−", delta: -1 }
            ]
            delegate: Rectangle {
                required property var modelData
                objectName: modelData.obj
                width: 40; height: 40; radius: 10
                color: zHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass
                border.width: 1; border.color: Token.color_ui_line
                Text {
                    anchors.centerIn: parent
                    text: modelData.glyph
                    font.pixelSize: 20; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
                HoverHandler { id: zHover; cursorShape: Qt.PointingHandCursor }
                TapHandler {
                    gesturePolicy: TapHandler.ReleaseWithinBounds
                    onTapped: mapPanel.zoomAt(mapPanel.zoom + modelData.delta, mapPanel.width / 2, mapPanel.height / 2)
                }
            }
        }
    }

    // ---- non-blocking offline badge when no GPS fix --------------------------------------
    Rectangle {
        objectName: "noGpsOfflineBadge"
        visible: mapPanel.hasMapDisplay && !mapPanel.hasVehicle && !mapPanel.compactMode
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 8
        width: badgeRow.implicitWidth + 20
        height: 24
        radius: 12
        color: Token.color_ui_glassStrong
        border.width: 1
        border.color: Token.color_ui_line
        z: 6
        Row {
            id: badgeRow
            anchors.centerIn: parent
            spacing: 6
            Icon { anchors.verticalCenter: parent.verticalCenter; name: "location"; size: 12; color: Token.color_status_warn }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "No GPS fix · Offline map active"
                font.pixelSize: 11
                font.weight: Font.Medium
                color: Token.color_text_muted
            }
        }
    }

    // ---- no GPS fix & no offline map prompt ----------------------------------------------
    Rectangle {
        id: noGpsPrompt
        objectName: "noGpsPrompt"
        visible: !mapPanel.hasMapDisplay
        anchors.centerIn: parent
        anchors.verticalCenterOffset: mapPanel.compactMode ? -2 : 0
        width: mapPanel.compactMode ? (parent.width - 28) : Math.min(parent.width - 48, 420)
        height: noGpsCol.implicitHeight + (mapPanel.compactMode ? 16 : 40)
        radius: Token.dimension_radius_lg
        color: mapPanel.compactMode ? "transparent" : Token.color_ui_glassStrong
        border.width: mapPanel.compactMode ? 0 : 1
        border.color: Token.color_ui_line
        z: 10
        SoftShadow { visible: !mapPanel.compactMode }

        Column {
            id: noGpsCol
            anchors.fill: parent
            anchors.margins: mapPanel.compactMode ? 8 : 20
            spacing: mapPanel.compactMode ? 6 : 12

            Row {
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: mapPanel.compactMode ? 6 : 8
                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    name: "location"
                    size: mapPanel.compactMode ? 15 : 22
                    color: Token.color_status_warn
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: mapPanel.compactMode ? "No Map" : "No GPS Fix"
                    font.pixelSize: mapPanel.compactMode ? Token.typography_size_sm : Token.typography_size_lg
                    font.weight: Token.typography_weight_bold
                    color: Token.color_ui_text
                }
            }

            Text {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                text: mapPanel.compactMode
                      ? "Offline map upload required"
                      : "GPS location is unavailable. Please upload an offline map archive (.pmtiles / .mbtiles) or a georeferenced satellite image to view the map."
                font.pixelSize: mapPanel.compactMode ? 11 : Token.typography_size_sm
                color: Token.color_text_muted
                lineHeight: 1.3
            }

            Row {
                visible: !mapPanel.compactMode
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: 10
                TextButton {
                    objectName: "noGpsUploadOverlayBtn"
                    label: "Upload Satellite Image…"
                    tone: "primary"
                    onClicked: mapPanel.uploadOverlayRequested()
                }
                TextButton {
                    objectName: "noGpsLoadTilesBtn"
                    label: "Load Offline Map…"
                    onClicked: mapPanel.loadTileArchiveRequested()
                }
            }
        }
    }

    // ---- re-centre on vehicle (shown once the operator has panned away) -----------------
    Rectangle {
        visible: !mapPanel.followVehicle && mapPanel.hasVehicle
        anchors.left: parent.left; anchors.leftMargin: 16
        anchors.bottom: parent.bottom; anchors.bottomMargin: 64
        z: 5
        width: recRow.implicitWidth + 28; height: 34; radius: 17
        color: Token.color_ui_glassStrong
        border.width: 1
        border.color: Token.color_ui_line
        Row {
            id: recRow
            anchors.centerIn: parent
            spacing: 7
            Icon { anchors.verticalCenter: parent.verticalCenter; name: "location"; size: 16; color: Token.color_accent_primary }
            Text { anchors.verticalCenter: parent.verticalCenter; text: "Follow Vehicle"
                   font.pixelSize: 13; font.weight: Font.Medium
                   color: Token.color_accent_primary }
        }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds
                     onTapped: { mapPanel.followVehicle = true; mapPanel.updateWorld() } }
    }
}
