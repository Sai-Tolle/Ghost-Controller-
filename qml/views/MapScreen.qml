import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"

// Expanded map: full-bleed map with FLIGHT DATA (top-left), MAP HUD pill
// (top-centre), OFFLINE + collapse (top-right) and the heading compass
// (bottom-centre, drawn by MapView — there used to be a SECOND, broken compass
// here stacked on top of it).
Item {
    id: root
    signal closeRequested()
    signal exitPlannerRequested()

    readonly property var tm: Telemetry.telemetry
    readonly property real topInset: Token.dimension_hud_topBarHeight
    property bool plannerMode: false
    property bool gotoArmed: false
    property bool _sawGuidedGoto: false
    readonly property bool canLocalRadar: root.tm.connected
                                          && root.tm.local_x !== null && root.tm.local_x !== undefined
                                          && root.tm.local_y !== null && root.tm.local_y !== undefined
    property bool preferLocalRadar: false
    property bool preferGlobalMap: false
    readonly property bool gpsLock3d: (root.tm.gps_fix || 0) >= 3
    onGpsLock3dChanged: {
        if (!gpsLock3d) {
            preferGlobalMap = false
        } else {
            preferLocalRadar = false
        }
    }
    property bool prefer3DMap: typeof Vision !== "undefined" && Vision !== null && Vision.visionMode === "depth"
    readonly property bool threeDActive: !root.plannerMode && prefer3DMap
    readonly property bool localPlotActive: !root.plannerMode && !root.threeDActive && canLocalRadar
                                          && (!map.hasMapDisplay || (!gpsLock3d && !preferGlobalMap) || preferLocalRadar)

    onPlannerModeChanged: {
        if (plannerMode) {
            gotoArmed = false
            uploadPanel.visible = false
            map.clearGotoTarget()
        }
    }

    MapView {
        id: map
        anchors.fill: parent
        visible: !root.localPlotActive && !root.threeDActive
        plannerMode: root.plannerMode
        addWaypointArmed: root.plannerMode && plannerChrome.tool === "waypoint"
        addFenceArmed: root.plannerMode && plannerChrome.tool === "fence"
        deleteArmed: root.plannerMode && (plannerChrome.tool === "deleteWp" || plannerChrome.tool === "deleteFence")
        onUploadOverlayRequested: uploadPanel.openOverlayPicker()
        onLoadTileArchiveRequested: uploadPanel.openTileArchivePicker()
        onMapClicked: function(lat, lon) {
            if (root.plannerMode) {
                plannerChrome.handleMapClick(lat, lon)
                return
            }
            if (!root.gotoArmed) return
            root.gotoArmed = false
            var curM = String(root.tm.mode || "")
            root._sawGuidedGoto = (curM === "GUIDED" || curM === "GUIDED_NOGPS")
            var alt = (root.tm.altitude !== undefined && root.tm.altitude > 1.5)
                      ? root.tm.altitude : Vehicle.takeoffAltitude
            map.setGotoTarget(lat, lon, alt)
            Vehicle.gotoGlobal(lat, lon, alt)
        }
        onFencePointClicked: function(index) {
            if (root.plannerMode) plannerChrome.handleFenceClick(index)
        }
    }

    PlannerOverlay {
        id: plannerChrome
        objectName: "plannerOverlay"
        anchors.fill: parent
        visible: root.plannerMode
        enabled: root.plannerMode
        mapView: map
        z: 18
        onDoneRequested: {
            root.plannerMode = false
            root.exitPlannerRequested()
        }
    }

    LocalPositionCanvas {
        id: localRadar
        objectName: "localPositionPlot"
        anchors.fill: parent
        visible: root.localPlotActive
        gotoArmed: root.gotoArmed
        onLocalClicked: function(northM, eastM) {
            if (!root.gotoArmed) return
            root.gotoArmed = false
            var curM = String(root.tm.mode || "")
            root._sawGuidedGoto = (curM === "GUIDED" || curM === "GUIDED_NOGPS")
            var alt = (root.tm.altitude !== undefined && root.tm.altitude > 1.5)
                      ? root.tm.altitude : Vehicle.takeoffAltitude
            localRadar.setTarget(northM, eastM, alt)
            Vehicle.gotoLocal(northM, eastM, alt)
        }
    }

    PointCloudCanvas {
        id: depthCloud3d
        objectName: "depthCloud3dView"
        anchors.fill: parent
        visible: root.threeDActive
        compactMode: false
        z: 3
    }

    Connections {
        target: Telemetry
        function onTelemetryChanged() {
            var m = String(root.tm.mode || "")
            if (m === "GUIDED" || m === "GUIDED_NOGPS") {
                root._sawGuidedGoto = true
            } else if (root._sawGuidedGoto && m !== "") {
                root._sawGuidedGoto = false
                map.clearGotoTarget()
                localRadar.clearTarget()
            }
            if (!root.tm.armed) {
                root._sawGuidedGoto = false
                map.clearGotoTarget()
                localRadar.clearTarget()
            }
        }
    }

    // ---- Left Action Rail (persistent across Flight View & Full Map) -----------------------
    LeftActionRail {
        id: mapRail
        visible: !root.plannerMode
        anchors.left: parent.left; anchors.leftMargin: 8
        anchors.top: parent.top; anchors.topMargin: root.topInset + 8
        anchors.bottom: parent.bottom; anchors.bottomMargin: 8
        z: 14
        linked: Boolean(root.tm.connected)
        armed: Boolean(root.tm.armed)
        mode: String(root.tm.mode || "STANDBY")
        guidedActive: false
        takeoffOpen: mapTakeoffPopover.opened
        onToggleTakeoff: mapTakeoffPopover.opened ? mapTakeoffPopover.close() : mapTakeoffPopover.open()
    }
    TakeoffPopover {
        id: mapTakeoffPopover
        x: 82
        y: root.topInset + 72
        onTakeoffRequested: function(altMetres) { Vehicle.takeoff(altMetres) }
    }
    RcMonitorPanel {
        visible: !root.plannerMode && typeof RcMonitor !== "undefined" && RcMonitor !== null && RcMonitor.panelOpen
        anchors.left: parent.left; anchors.leftMargin: 82
        anchors.bottom: parent.bottom; anchors.bottomMargin: 16
        z: 15
    }

    // ---- FLIGHT DATA 2-column grid (top left, clears Left Rail) ----------------------------
    Rectangle {
        visible: !root.plannerMode
        anchors.top: parent.top; anchors.topMargin: root.topInset + 12
        anchors.left: parent.left; anchors.leftMargin: 86
        width: 224
        height: fdCol.implicitHeight + 24
        radius: Token.dimension_radius_lg
        color: Token.color_ui_glass
        border.width: 1
        border.color: Token.color_ui_line
        z: 5
        SoftShadow {}
        Column {
            id: fdCol
            anchors.fill: parent
            anchors.margins: 14
            anchors.topMargin: 12
            spacing: 8
            Text {
                text: "FLIGHT DATA"
                font.pixelSize: 10; font.weight: Font.Bold
                color: Token.color_text_muted
            }
            GridLayout {
                width: parent.width; columns: 2; columnSpacing: 14; rowSpacing: 8
                Repeater {
                    model: [
                        { label: "ALTITUDE",  value: root.tm.altitude.toFixed(1), unit: " M" },
                        { label: "SPEED",     value: root.tm.speed.toFixed(1),    unit: " M/S" },
                        { label: "CLIMB",     value: (root.tm.climb >= 0 ? "+" : "") + root.tm.climb.toFixed(1), unit: " M/S" },
                        { label: "YAW · HDG", value: Math.round((root.tm.heading % 360 + 360) % 360) + "°", unit: "" },
                        { label: "ROLL",      value: root.tm.roll.toFixed(1) + "°",  unit: "" },
                        { label: "PITCH",     value: root.tm.pitch.toFixed(1) + "°", unit: "" },
                    ]
                    delegate: Column {
                        required property var modelData
                        spacing: 1
                        Text { text: modelData.label; font.pixelSize: 9; font.weight: Font.DemiBold; color: Token.color_text_muted }
                        Row {
                            spacing: 2
                            Text {
                                text: root.tm.connected ? modelData.value : "—"
                                font.features: { "tnum": 1 }; font.pixelSize: 15; font.weight: Font.Bold; color: Token.color_ui_text
                            }
                            Text { visible: root.tm.connected && modelData.unit !== ""; text: modelData.unit; font.pixelSize: 10; color: Token.color_ui_textDim; y: 3 }
                        }
                    }
                }
            }
            Item {
                visible: root.tm.connected && root.tm.rangefinder_m !== null && root.tm.rangefinder_m !== undefined
                width: fdCol.width; height: 22
                Rectangle { anchors.top: parent.top; width: parent.width; height: 1; color: Token.color_ui_line }
                Text { anchors.verticalCenter: parent.verticalCenter; text: "LIDAR"; font.pixelSize: 10; font.weight: Font.DemiBold; color: Token.color_text_muted }
                Text {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    text: root.tm.rangefinder_m !== null && root.tm.rangefinder_m !== undefined
                          ? (root.tm.rangefinder_ok ? Number(root.tm.rangefinder_m).toFixed(2) + " m" : "OUT OF RANGE") : "—"
                    font.features: { "tnum": 1 }; font.pixelSize: 10; font.weight: Font.Bold
                    color: root.tm.rangefinder_ok ? Token.color_ui_text : Token.color_status_warn
                }
            }
            Item {
                visible: root.tm.connected && root.tm.local_x !== null && root.tm.local_x !== undefined
                width: fdCol.width; height: 22
                Rectangle { anchors.top: parent.top; width: parent.width; height: 1; color: Token.color_ui_line }
                Text { anchors.verticalCenter: parent.verticalCenter; text: "LOCAL N / E"; font.pixelSize: 10; font.weight: Font.DemiBold; color: Token.color_text_muted }
                Text {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    text: root.tm.local_x !== null && root.tm.local_x !== undefined
                          ? (Number(root.tm.local_x).toFixed(1) + ", " + Number(root.tm.local_y).toFixed(1) + " m") : "—"
                    font.features: { "tnum": 1 }; font.pixelSize: 10; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
            }
        }
    }

    // ---- bottom-centre unified Speed / Compass / Altitude pod ------------------------------
    BottomFlightPod {
        visible: !root.plannerMode
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.horizontalCenterOffset: root.width < 1260 ? 24 : 34
        anchors.bottom: parent.bottom; anchors.bottomMargin: 16
        z: 12
        tm: root.tm
        linked: Boolean(root.tm.connected)
        heading: Number(root.tm.heading || 0)
        compact: root.width < 1260
    }

    // ---- OFFLINE + PLANNER + collapse (top right) ---------------------------------------------
    Row {
        visible: !root.plannerMode
        anchors.top: parent.top; anchors.topMargin: root.topInset + 12
        anchors.right: parent.right; anchors.rightMargin: 12
        spacing: 8
        z: 5
        Rectangle {
            objectName: "depth3dToggle"
            visible: typeof Vision !== "undefined" && Vision !== null
            width: depth3dRow.implicitWidth + 24; height: 36; radius: 18
            color: root.prefer3DMap ? Token.color_accent_primary
                 : depth3dHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass
            border.width: 1
            border.color: root.prefer3DMap ? Token.color_accent_primary : Token.color_ui_line
            Row {
                id: depth3dRow
                anchors.centerIn: parent
                spacing: 6
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.prefer3DMap ? "Exit 3D Map" : "3D Depth Map"
                    font.pixelSize: 13; font.weight: Font.Medium
                    color: root.prefer3DMap ? "#FFFFFF" : Token.color_ui_text
                }
            }
            HoverHandler { id: depth3dHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.prefer3DMap = !root.prefer3DMap }
        }
        Rectangle {
            objectName: "localModeToggle"
            visible: root.canLocalRadar && map.hasMapDisplay
            width: localToggleRow.implicitWidth + 24; height: 36; radius: 18
            color: root.localPlotActive ? Token.color_accent_primary
                 : localToggleHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass
            border.width: 1
            border.color: root.localPlotActive ? Token.color_accent_primary : Token.color_ui_line
            Row {
                id: localToggleRow
                anchors.centerIn: parent
                spacing: 6
                Icon { anchors.verticalCenter: parent.verticalCenter; name: "orbit"; size: 15
                       color: root.localPlotActive ? "#FFFFFF" : Token.color_accent_primary }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.localPlotActive ? "Global Map" : "Local Radar"
                    font.pixelSize: 13; font.weight: Font.Medium
                    color: root.localPlotActive ? "#FFFFFF" : Token.color_ui_text
                }
            }
            HoverHandler { id: localToggleHover; cursorShape: Qt.PointingHandCursor }
            TapHandler {
                gesturePolicy: TapHandler.ReleaseWithinBounds
                onTapped: {
                    if (root.localPlotActive) {
                        root.preferLocalRadar = false
                        root.preferGlobalMap = true
                    } else {
                        root.preferGlobalMap = false
                        root.preferLocalRadar = true
                    }
                }
            }
        }
        Rectangle {
            objectName: "mapGotoBtn"
            visible: root.tm.connected && root.tm.armed && ((root.gpsLock3d && typeof root.tm.lat === "number") || root.localPlotActive)
            width: gotoRow.implicitWidth + 24; height: 36; radius: 18
            color: root.gotoArmed ? Token.color_accent_primary
                 : gotoHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass
            border.width: 1
            border.color: root.gotoArmed ? Token.color_accent_primary : Token.color_ui_line
            Row {
                id: gotoRow
                anchors.centerIn: parent
                spacing: 6
                Icon { anchors.verticalCenter: parent.verticalCenter; name: "location"; size: 15
                       color: root.gotoArmed ? "#FFFFFF" : Token.color_accent_primary }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.gotoArmed ? (root.localPlotActive ? "Tap Radar to Go…" : "Tap Map to Go…") : "Fly Here"
                    font.pixelSize: 13; font.weight: Font.Medium
                    color: root.gotoArmed ? "#FFFFFF" : Token.color_ui_text
                }
            }
            HoverHandler { id: gotoHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.gotoArmed = !root.gotoArmed }
        }
        Rectangle {
            width: offRow.implicitWidth + 28; height: 36; radius: 18
            color: offHover.hovered || uploadPanel.visible ? Token.color_ui_glassStrong : Token.color_ui_glass
            border.width: 1
            border.color: Token.color_ui_line
            Row {
                id: offRow
                anchors.centerIn: parent
                spacing: 6
                Icon { anchors.verticalCenter: parent.verticalCenter; name: "layers"; size: 16
                       color: MapBridge.overlayActive ? Token.color_accent_primary : Token.color_ui_text }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: MapBridge.overlayActive ? "Custom Map" : "Offline Map"
                    font.pixelSize: 13; font.weight: Font.Medium
                    color: MapBridge.overlayActive ? Token.color_accent_primary : Token.color_ui_textDim
                }
            }
            HoverHandler { id: offHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: uploadPanel.visible = !uploadPanel.visible }
        }
        Rectangle {
            objectName: "mapPlannerBtn"
            width: plannerBtnRow.implicitWidth + 24; height: 36; radius: 18
            color: plannerBtnHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass
            border.width: 1
            border.color: Token.color_ui_line
            Row {
                id: plannerBtnRow
                anchors.centerIn: parent
                spacing: 6
                Icon { anchors.verticalCenter: parent.verticalCenter; name: "grid"; size: 15
                       color: Token.color_accent_primary }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.width < 960 ? "Planner" : "Mission Planner"
                    font.pixelSize: 13; font.weight: Font.Medium
                    color: Token.color_ui_text
                }
            }
            HoverHandler { id: plannerBtnHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.plannerMode = true }
        }
        Rectangle {
            objectName: "mapCollapse"
            width: 36; height: 36; radius: 18
            color: collapseHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass
            border.width: 1
            border.color: Token.color_ui_line
            Icon { anchors.centerIn: parent; name: "collapse"; size: 17; color: Token.color_ui_text }
            HoverHandler { id: collapseHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.closeRequested() }
        }
    }

    // ---- offline map config -----------------------------------------------------------------------
    OfflineMapPanel {
        id: uploadPanel
        anchors.top: parent.top; anchors.topMargin: root.topInset + 56
        anchors.right: parent.right; anchors.rightMargin: 12
        mapView: map
        z: 25
    }

    // ---- tile status -----------------------------------------------------------------------------------
    Text {
        visible: map.hasMapDisplay && !root.localPlotActive && !root.plannerMode
        anchors.bottom: parent.bottom; anchors.bottomMargin: 4
        anchors.right: parent.right; anchors.rightMargin: 12
        z: 5
        text: (MapBridge.fallbackGrid ? "No Basemap" : MapBridge.statusText) + " · z" + map.zoom
        font.pixelSize: 11
        color: Token.color_text_muted
    }
}
