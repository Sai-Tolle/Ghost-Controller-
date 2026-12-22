import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs
import "../components"

// Inline Mission Planner overlay rendered over the shared MapView inside MapScreen.
// Shares the active pan/zoom/tile/overlay state of MapScreen instead of owning a second MapView.
Item {
    id: root
    required property var mapView
    signal doneRequested()

    readonly property real barH: Token.dimension_hud_topBarHeight

    // ---- tool state (one active tool; clicking it again turns it off) ----
    property string tool: ""        // "" | orbit | survey | waypoint | fence | deleteWp | deleteFence
    property bool surveyCenterSet: false
    property point surveyCenter: Qt.point(0, 0)      // x = lat, y = lon
    property int selectedFenceIndex: -1
    property string statusText: ""
    property bool statusOk: true
    readonly property bool anyToolActive: tool !== ""

    readonly property string contextKind:
        (tool === "survey" && surveyCenterSet) ? "survey"
        : tool === "orbit" ? "orbit"
        : (Mission.selectedIndex >= 0 && Mission.selectedIndex < Mission.waypoints.length) ? "waypoint"
        : (selectedFenceIndex >= 0 && selectedFenceIndex < Mission.fencePoints.length && tool !== "deleteFence") ? "fence"
        : ""

    function setTool(t) {
        wpAlt.commitAndUnfocus()
        tool = (tool === t) ? "" : t
        if (tool !== "survey") surveyCenterSet = false
        surveyCanvas.requestPaint()
    }
    function setStatus(msg, ok) {
        statusText = msg
        statusOk = (ok === undefined) ? true : ok
        statusTimer.restart()
    }
    function handleMapClick(lat, lon) {
        if (tool === "orbit") {
            if (Mission.orbitAt(lat, lon)) setStatus("Orbit command sent", true)
            else setStatus("⚠ Orbit needs a vehicle link", false)
            setTool("")
        } else if (tool === "survey") {
            surveyCenter = Qt.point(lat, lon)
            surveyCenterSet = true
            surveyCanvas.requestPaint()
        } else if (tool === "") {
            Mission.selectWaypoint(-1)
            selectedFenceIndex = -1
        }
    }
    function handleFenceClick(index) {
        Mission.selectWaypoint(-1)
        selectedFenceIndex = index
    }
    function resetInteraction() {
        wpAlt.commitAndUnfocus()
        tool = ""
        surveyCenterSet = false
        selectedFenceIndex = -1
        surveyCanvas.requestPaint()
    }

    onVisibleChanged: {
        if (!visible) resetInteraction()
    }

    Timer { id: statusTimer; interval: 5000; onTriggered: root.statusText = "" }

    Connections {
        target: Mission
        function onSelectionChanged() { if (Mission.selectedIndex >= 0) root.selectedFenceIndex = -1 }
        function onLastResultChanged() {
            if (!root.visible) return
            var lr = Mission.lastResult
            if (!lr || !lr.command || !lr.result) return
            var r = lr.result
            var ok = r.success === true || (r.success === undefined && !r.error)
            var txt
            if (r.error === "MISSION_INVALID" && r.details && r.details.issues && r.details.issues.length)
                txt = "⚠ Mission rejected: " + (r.details.issues[0].message || r.details.issues[0].reason)
            else if (r.error) txt = "⚠ " + lr.command.replace("_", " ") + ": " + r.error
            else if (lr.command === "MISSION_UPLOAD") txt = "✓ Mission uploaded"
            else if (lr.command === "MISSION_DOWNLOAD") txt = "✓ Mission downloaded (" + Mission.waypoints.length + " items)"
            else if (lr.command === "FENCE_UPLOAD") txt = "✓ Geofence uploaded"
            else if (lr.command === "FENCE_DOWNLOAD") txt = "✓ Geofence downloaded"
            else if (lr.command === "VALIDATE") txt = "⚠ " + (r.error || "Validation failed")
            else txt = "✓ " + lr.command.replace("_", " ") + (r.count !== undefined ? " (" + r.count + ")" : "")
            root.setStatus(txt, ok)
        }
    }

    // ---- survey footprint preview ----
    Canvas {
        id: surveyCanvas
        anchors.fill: parent
        visible: root.visible && root.tool === "survey" && root.surveyCenterSet
        z: 3
        onPaint: {
            var ctx = getContext("2d"); ctx.reset()
            if (!visible || !root.mapView) return
            var w = parseFloat(surveyWidth.value), h = parseFloat(surveyHeight.value)
            var ang = parseFloat(surveyAngle.value)
            if (!(w > 0 && h > 0)) return
            var corners = Mission.previewSurvey(root.surveyCenter.x, root.surveyCenter.y, w, h,
                                                parseFloat(surveySpacing.value) || 1, isNaN(ang) ? 0 : ang, 0)
            ctx.strokeStyle = "#0A84FF"; ctx.lineWidth = 2; ctx.setLineDash([6, 5])
            ctx.fillStyle = "rgba(90,169,255,0.10)"
            ctx.beginPath()
            for (var i = 0; i < corners.length; i++) {
                var p = root.mapView.toScreen(corners[i][0], corners[i][1])
                if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y)
            }
            ctx.closePath(); ctx.fill(); ctx.stroke()
        }
        onVisibleChanged: if (visible) requestPaint()
        Connections {
            target: root.mapView
            function onCenterLatChanged() { surveyCanvas.requestPaint() }
            function onCenterLonChanged() { surveyCanvas.requestPaint() }
            function onZoomChanged() { surveyCanvas.requestPaint() }
        }
    }

    // ---- TOP BAR ----
    Rectangle {
        id: topBar
        anchors { top: parent.top; left: parent.left; right: parent.right }
        height: root.barH
        color: Token.color_hud_topbarBg
        z: 30
        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: Token.color_ui_line }

        Row {
            anchors.left: parent.left; anchors.leftMargin: 20
            anchors.verticalCenter: parent.verticalCenter
            spacing: 10
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Mission Planner"
                font.pixelSize: 14; font.weight: Font.DemiBold
                color: Token.color_ui_text
                rightPadding: 6
            }
            Rectangle { width: 1; height: 20; anchors.verticalCenter: parent.verticalCenter; color: Token.color_ui_line }

            PlannerDropdown {
                objectName: "dropMission"
                label: "Mission"
                anchors.verticalCenter: parent.verticalCenter
                items: [
                    { text: "Import Waypoints…", action: "importMission", icon: "import" },
                    { text: "Export Waypoints…", action: "exportMission", icon: "export" },
                    { sep: true },
                    { text: "Upload to Vehicle", action: "upload", icon: "upload" },
                    { text: "Download from Vehicle", action: "download", icon: "download" },
                    { sep: true },
                    { text: "Clear Mission", action: "clearMission", danger: true, icon: "trash" }
                ]
                onAction: function(name) {
                    if (name === "importMission") missionImportDialog.open()
                    else if (name === "exportMission") root.exportMission()
                    else if (name === "upload") root.uploadMission()
                    else if (name === "download") { Mission.download(); root.setStatus("Requesting mission…") }
                    else if (name === "clearMission") confirm.ask("Clear the planned mission?", function() {
                        Mission.clearMission(); root.setStatus("Mission cleared") })
                }
            }
            PlannerDropdown {
                label: "Fence"
                cyan: true
                anchors.verticalCenter: parent.verticalCenter
                items: [
                    { text: "Import Fence…", action: "importFence", icon: "import" },
                    { text: "Export Fence…", action: "exportFence", icon: "export" },
                    { sep: true },
                    { text: "Upload to Vehicle", action: "uploadFence", icon: "upload" },
                    { text: "Download from Vehicle", action: "downloadFence", icon: "download" },
                    { sep: true },
                    { text: "Clear Fence", action: "clearFence", danger: true, icon: "trash" }
                ]
                onAction: function(name) {
                    if (name === "importFence") fenceImportDialog.open()
                    else if (name === "exportFence") root.exportFence()
                    else if (name === "uploadFence") root.uploadFence()
                    else if (name === "downloadFence") { Mission.downloadFence(); root.setStatus("Requesting fence from vehicle…") }
                    else if (name === "clearFence") confirm.ask("Clear the geofence here AND on the vehicle?", function() {
                        Mission.clearFence(); Mission.clearFenceOnVehicle(); root.setStatus("Clearing fence on vehicle…") })
                }
            }
        }

        TextButton {
            objectName: "plannerClose"
            anchors.right: parent.right; anchors.rightMargin: 14
            anchors.verticalCenter: parent.verticalCenter
            label: "Done"
            tone: "primary"
            height: 30; width: 76
            onClicked: root.doneRequested()
        }
    }

    // ---- LEFT TOOLBAR (scrollable on 800x480 edge displays) ----
    Rectangle {
        anchors.top: topBar.bottom; anchors.topMargin: 14
        anchors.left: parent.left; anchors.leftMargin: 14
        width: 196
        height: Math.min(toolsCol.implicitHeight + 20, Math.max(140, root.height - root.barH - 74))
        radius: Token.dimension_radius_lg
        color: Token.color_ui_glass
        border.width: 1; border.color: Token.color_ui_line
        z: 20
        SoftShadow {}

        Flickable {
            anchors.fill: parent
            anchors.margins: 10
            contentHeight: toolsCol.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            clip: true

            Column {
                id: toolsCol
                width: parent.width
                spacing: 2
                Text {
                    width: parent.width
                    leftPadding: 10; topPadding: 2
                    text: "Tools"
                    font.pixelSize: 12; font.weight: Font.DemiBold
                    color: Token.color_ui_textDim
                    bottomPadding: 4
                }
                PlannerToolButton { width: parent.width; label: "Live Orbit"; icon: "orbit"
                                    active: root.tool === "orbit"; activeColor: Token.color_accent_secondary; onClicked: root.setTool("orbit") }
                PlannerToolButton { width: parent.width; label: "Add Survey"; icon: "grid"
                                    active: root.tool === "survey"; activeColor: Token.color_accent_primary; onClicked: root.setTool("survey") }
                PlannerToolButton { objectName: "toolWaypoint"; width: parent.width; label: "Add Waypoint"; icon: "pin"
                                    active: root.tool === "waypoint"; activeColor: Token.color_accent_primary; onClicked: root.setTool("waypoint") }
                PlannerToolButton { width: parent.width; label: "Draw Fence"; icon: "fence"
                                    active: root.tool === "fence"; activeColor: Token.color_status_info; onClicked: root.setTool("fence") }
                PlannerToolButton { width: parent.width; label: "Delete Waypoint"; icon: "trash"
                                    active: root.tool === "deleteWp"; activeColor: Token.color_status_danger; onClicked: root.setTool("deleteWp") }
                PlannerToolButton { width: parent.width; label: "Delete Fence Point"; icon: "point.minus"
                                    active: root.tool === "deleteFence"; activeColor: Token.color_status_warn; onClicked: root.setTool("deleteFence") }
            }
        }
    }

    // ---- active tool hint ----
    Rectangle {
        visible: root.anyToolActive
        anchors.top: topBar.bottom; anchors.topMargin: 14
        anchors.horizontalCenter: parent.horizontalCenter
        width: hintText.implicitWidth + 36; height: 34; radius: 17
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        z: 20
        Text {
            id: hintText
            anchors.centerIn: parent
            text: root.tool === "orbit" ? "Tap the map to orbit that point"
                : root.tool === "fence" ? "Tap the map to add fence vertices"
                : root.tool === "deleteFence" ? "Tap a fence vertex to remove it"
                : root.tool === "waypoint" ? "Tap the map to add waypoints"
                : root.tool === "deleteWp" ? "Tap a waypoint to delete it"
                : root.tool === "survey" ? "Tap the map to set the survey centre" : ""
            font.pixelSize: 11
            color: Token.color_accent_primary
        }
    }

    // ---- CONTEXT PANEL (top-right) ----
    CtxPanel {
        shown: root.contextKind === "survey"; below: topBar
        height: surveyCol.implicitHeight + 28
        Column {
            id: surveyCol
            anchors.fill: parent; anchors.margins: 14; spacing: 8
            PanelTitle { text: "Survey Grid"; onClosed: root.setTool("survey") }
            LabeledNumber { id: surveyWidth;   title: "Grid width (m)";   value: "100"; onValueChanged: surveyCanvas.requestPaint() }
            LabeledNumber { id: surveyHeight;  title: "Grid height (m)";  value: "100"; onValueChanged: surveyCanvas.requestPaint() }
            LabeledNumber { id: surveySpacing; title: "Line spacing (m)"; value: "20";  onValueChanged: surveyCanvas.requestPaint() }
            LabeledNumber { id: surveyAngle;   title: "Angle (deg)";      value: "0";   onValueChanged: surveyCanvas.requestPaint() }
            LabeledNumber { id: surveyAlt;     title: "Altitude (m)";     value: "20" }
            TextButton {
                width: parent.width; height: 32
                label: "Generate Grid"; tone: "primary"
                onClicked: {
                    var sp = parseFloat(surveySpacing.value)
                    if (!(sp > 0) || !(parseFloat(surveyWidth.value) > 0) || !(parseFloat(surveyHeight.value) > 0)) {
                        root.setStatus("⚠ Width, height and spacing must be above 0", false); return
                    }
                    var n = Mission.generateSurvey(root.surveyCenter.x, root.surveyCenter.y,
                        parseFloat(surveyWidth.value), parseFloat(surveyHeight.value), sp,
                        parseFloat(surveyAngle.value) || 0, parseFloat(surveyAlt.value) || 20)
                    root.setStatus(n > 0 ? "Generated " + n + " survey waypoints" : "⚠ Grid too large or invalid", n > 0)
                    if (n > 0) root.setTool("")
                }
            }
        }
    }

    CtxPanel {
        shown: root.contextKind === "orbit"; below: topBar; edge: "#66BF5AF2"
        height: orbitCol.implicitHeight + 28
        Column {
            id: orbitCol
            anchors.fill: parent; anchors.margins: 14; spacing: 8
            PanelTitle { text: "Orbit Settings"; onClosed: root.setTool("orbit") }
            LabeledNumber { title: "Radius (m)"; value: "15"; onValueChanged: { var v = parseFloat(value); if (v > 0) Mission.setOrbitRadius(v) } }
            LabeledNumber { title: "Speed (m/s)"; value: "2"; onValueChanged: { var v = parseFloat(value); if (!isNaN(v)) Mission.setOrbitVelocity(v) } }
        }
    }

    CtxPanel {
        shown: root.contextKind === "waypoint"; below: topBar
        height: wpCol.implicitHeight + 28
        readonly property var wp: Mission.selectedIndex >= 0 && Mission.selectedIndex < Mission.waypoints.length
                                  ? Mission.waypoints[Mission.selectedIndex] : null
        Column {
            id: wpCol
            anchors.fill: parent; anchors.margins: 14; spacing: 8
            PanelTitle { text: "Waypoint " + (Mission.selectedIndex + 1); onClosed: Mission.selectWaypoint(-1) }
            Text { text: "Command"; font.pixelSize: 11; color: Token.color_ui_textDim }
            Row {
                spacing: 4
                Repeater {
                    model: ["WAYPOINT", "TAKEOFF", "LAND"]
                    delegate: Rectangle {
                        id: seg
                        required property string modelData
                        readonly property bool on: wpCol.parent.wp !== null && wpCol.parent.wp.command === modelData
                        width: (wpCol.width - 8) / 3; height: 28; radius: 7
                        color: on ? Token.color_ui_segThumb : Token.color_ui_fill
                        Text { anchors.centerIn: parent; text: modelData === "WAYPOINT" ? "Waypoint" : modelData === "TAKEOFF" ? "Takeoff" : "Land"
                               font.pixelSize: 12; font.weight: seg.on ? Font.DemiBold : Font.Medium
                               color: seg.on ? Token.color_ui_text : Token.color_ui_textDim }
                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds
                                     onTapped: Mission.setWaypointCommand(Mission.selectedIndex, modelData) }
                    }
                }
            }
            LabeledNumber {
                id: wpAlt
                objectName: "wpAltInput"
                title: "Altitude (m)"
                property int editingSeq: -1
                property bool _syncing: false

                function syncFromSelected() {
                    _syncing = true
                    var wps = Mission.waypoints
                    var idx = Mission.selectedIndex
                    value = (idx >= 0 && idx < wps.length) ? String(wps[idx].alt) : ""
                    editingSeq = idx
                    _syncing = false
                }

                function commitAlt(targetSeq) {
                    if (_syncing) return
                    var seq = (targetSeq !== undefined && targetSeq >= 0) ? targetSeq
                            : (editingSeq >= 0 ? editingSeq : Mission.selectedIndex)
                    if (seq < 0 || seq >= Mission.waypoints.length) return
                    var v = parseFloat(value)
                    if (!isNaN(v) && isFinite(v)) Mission.setWaypointAlt(seq, v)
                }

                function commitAndUnfocus() {
                    if (field.activeFocus) {
                        commitAlt(editingSeq)
                        _syncing = true
                        field.focus = false
                        _syncing = false
                        syncFromSelected()
                    }
                }

                onValueChanged: {
                    if (!_syncing && field.activeFocus) {
                        if (editingSeq < 0) editingSeq = Mission.selectedIndex
                        commitAlt(editingSeq)
                    }
                }
                onCommitted: {
                    if (!_syncing) {
                        commitAlt(editingSeq)
                        _syncing = true
                        field.focus = false
                        _syncing = false
                        syncFromSelected()
                    }
                }
                Connections {
                    target: wpAlt.field
                    function onActiveFocusChanged() {
                        if (wpAlt._syncing) return
                        if (wpAlt.field.activeFocus) {
                            wpAlt.editingSeq = Mission.selectedIndex
                        } else {
                            wpAlt.commitAlt(wpAlt.editingSeq)
                            wpAlt.syncFromSelected()
                        }
                    }
                }
                Connections {
                    target: Mission
                    function onSelectionChanged() {
                        if (wpAlt.field.activeFocus) {
                            wpAlt.commitAlt(wpAlt.editingSeq)
                            wpAlt._syncing = true
                            wpAlt.field.focus = false
                            wpAlt._syncing = false
                        }
                        wpAlt.syncFromSelected()
                    }
                    function onWaypointsChanged() {
                        if (!wpAlt.field.activeFocus) {
                            wpAlt.syncFromSelected()
                        }
                    }
                }
                Component.onCompleted: syncFromSelected()
            }
            TextButton {
                width: parent.width; height: 30
                label: "Delete Waypoint"; icon: "trash"; tone: "danger"
                onClicked: {
                    wpAlt._syncing = true
                    wpAlt.field.focus = false
                    wpAlt._syncing = false
                    Mission.deleteWaypoint(Mission.selectedIndex)
                    Mission.selectWaypoint(-1)
                }
            }
        }
    }

    CtxPanel {
        shown: root.contextKind === "fence"; below: topBar; edge: "#6664D2FF"
        height: fenceCol.implicitHeight + 28
        Column {
            id: fenceCol
            anchors.fill: parent; anchors.margins: 14; spacing: 8
            PanelTitle { text: "Fence Point " + (root.selectedFenceIndex + 1); onClosed: root.selectedFenceIndex = -1 }
            Text { text: "Latitude"; font.pixelSize: 11; color: Token.color_ui_textDim }
            Text { text: root.selectedFenceIndex >= 0 && root.selectedFenceIndex < Mission.fencePoints.length
                         ? Number(Mission.fencePoints[root.selectedFenceIndex][0]).toFixed(6) : "–"
                   font.pixelSize: 12; color: "#64D2FF" }
            Text { text: "Longitude"; font.pixelSize: 11; color: Token.color_ui_textDim }
            Text { text: root.selectedFenceIndex >= 0 && root.selectedFenceIndex < Mission.fencePoints.length
                         ? Number(Mission.fencePoints[root.selectedFenceIndex][1]).toFixed(6) : "–"
                   font.pixelSize: 12; color: "#64D2FF" }
            TextButton {
                width: parent.width; height: 30
                label: "Delete Point"; tone: "danger"
                onClicked: { Mission.deleteFencePoint(root.selectedFenceIndex); root.selectedFenceIndex = -1 }
            }
        }
    }

    // ---- status + fence count ----
    Rectangle {
        visible: root.statusText !== ""
        anchors.bottom: parent.bottom; anchors.bottomMargin: 20
        anchors.left: parent.left; anchors.leftMargin: 20
        width: statusRow.implicitWidth + 32; height: 34; radius: 17
        color: Token.color_ui_glassStrong
        border.width: 1
        border.color: Token.color_ui_line
        z: 20
        Row {
            id: statusRow
            anchors.centerIn: parent
            spacing: 7
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                name: root.statusOk ? "checkmark" : "warning"; size: 15; weight: 1.8
                color: root.statusOk ? Token.color_status_ok : Token.color_status_danger
            }
            Text {
                id: statusLabel
                anchors.verticalCenter: parent.verticalCenter
                text: root.statusText.replace(/^[⚠✓]\s*/, "")
                font.pixelSize: 13; font.weight: Font.Medium
                color: Token.color_ui_text
            }
        }
    }
    Rectangle {
        visible: Mission.fencePoints.length > 0
        anchors.bottom: parent.bottom; anchors.bottomMargin: 20
        anchors.right: parent.right; anchors.rightMargin: 20
        width: fenceCountText.implicitWidth + 32; height: 34; radius: 17
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        z: 20
        Text {
            id: fenceCountText
            anchors.centerIn: parent
            text: "Fence · " + Mission.fencePoints.length + " points" + (Mission.fencePoints.length < 3 ? " (need 3+)" : "")
            font.pixelSize: 13; font.weight: Font.Medium
            color: Token.color_ui_text
        }
    }

    // ---- confirm popup for destructive actions ----
    Popup {
        id: confirm
        property var onYes: null
        property string message: ""
        function ask(msg, cb) { message = msg; onYes = cb; open() }
        anchors.centerIn: Overlay.overlay
        modal: true
        padding: 18
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        Overlay.modal: Rectangle { color: Qt.rgba(0, 0, 0, 0.4) }
        background: Rectangle { radius: Token.dimension_radius_xl; color: Token.color_ui_glassStrong; border.width: 1; border.color: Token.color_ui_line }
        contentItem: Column {
            spacing: 16
            Text { text: confirm.message; color: Token.color_ui_text; font.pixelSize: 13 }
            Row {
                spacing: 8
                layoutDirection: Qt.RightToLeft
                anchors.right: parent.right
                TextButton { label: "Confirm"; tone: "danger"; onClicked: { confirm.close(); if (confirm.onYes) confirm.onYes() } }
                TextButton { label: "Cancel"; onClicked: confirm.close() }
            }
        }
    }

    // ---- file dialogs ----
    FileDialog {
        id: missionImportDialog
        nameFilters: ["Mission files (*.json *.waypoints *.txt)"]
        onAccepted: {
            var u = selectedFile.toString()
            var ok = u.toLowerCase().endsWith(".json") ? Mission.importFromFile(u) : Mission.importQgcWaypoints(u)
            root.setStatus(ok ? "Mission imported" : "⚠ Could not read that file", ok)
        }
    }
    FileDialog {
        id: fenceImportDialog
        nameFilters: ["Fence files (*.json)"]
        onAccepted: {
            var ok = Mission.importFromFile(selectedFile.toString())
            root.setStatus(ok ? "Fence imported" : "⚠ Could not read that file", ok)
        }
    }
    FileDialog {
        id: missionExportDialog
        fileMode: FileDialog.SaveFile
        defaultSuffix: "json"
        nameFilters: ["Mission JSON (*.json)"]
        onAccepted: root.setStatus(Mission.exportMissionTo(selectedFile.toString()) ? "Mission exported" : "⚠ Export failed", true)
    }
    FileDialog {
        id: fenceExportDialog
        fileMode: FileDialog.SaveFile
        defaultSuffix: "json"
        nameFilters: ["Fence JSON (*.json)"]
        onAccepted: root.setStatus(Mission.exportFenceTo(selectedFile.toString()) ? "Fence exported" : "⚠ Export failed", true)
    }

    // ---- logic ----
    function uploadMission() {
        wpAlt.commitAndUnfocus()
        if (!Mission.validateMission()) return
        setStatus("Uploading mission…")
        Mission.upload()
    }
    function uploadFence() {
        if (Mission.fencePoints.length < 3) { setStatus("⚠ Fence needs at least 3 points", false); return }
        if (!Mission.isHomeInsideFence()) { setStatus("⚠ Fence must include the HOME position", false); return }
        setStatus("Uploading geofence…")
        Mission.uploadFence()
    }
    function exportMission() {
        wpAlt.commitAndUnfocus()
        if (Mission.waypoints.length < 1) { setStatus("Nothing to export", false); return }
        missionExportDialog.open()
    }
    function exportFence() {
        if (Mission.fencePoints.length < 3) { setStatus("Nothing to export", false); return }
        fenceExportDialog.open()
    }
}
