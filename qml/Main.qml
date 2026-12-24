import QtQuick
import QtQuick.Controls
import "components"
import "views"

// Shell: full-window flight HUD with overlays — TopBar, expanded Map, Mission
// Planner, VideoSource drawer and the notice stack. QML is presentation-only;
// state arrives through context properties (Telemetry, Vehicle, Mission, Video,
// MapBridge).
//
// View switching is done with SIGNALS from the views up to this window. The old
// code reached for `Window.window.viewMode` inside TapHandler handlers, where
// the attached property is null (a handler is not an Item), so the map button,
// the planner Close button and the map collapse button did nothing.
ApplicationWindow {
    id: root
    width: 1600
    height: 950
    minimumWidth: 800
    minimumHeight: 480
    visible: true
    title: qsTr("Ghost Controller")
    color: Token.color_hud_videoBg

    // "flight" | "map" | "planner" | "params"
    property string viewMode: "flight"
    property bool videoOpen: false

    function setView(v) { viewMode = v }

    Shortcut {
        sequence: "Escape"
        enabled: root.active && !paramsWindow.active && root.viewMode !== "flight"
                 && (!paramsLoader.item || paramsLoader.item.editing === "")
        onActivated: root.viewMode === "planner" ? root.setView("map") : root.setView("flight")
    }

    // ---- flight HUD (always mounted: it owns the live video) ----------------------
    FlightView {
        anchors.fill: parent
        visible: root.viewMode === "flight"
        onOpenMap: root.setView("map")
        onOpenLink: linkDialog.open()
        onOpenVideo: root.videoOpen = true
    }

    // ---- unified expanded map + inline planner: created on demand, one MapView ----
    onViewModeChanged: {
        if (mapLoader.item) {
            mapLoader.item.plannerMode = (viewMode === "planner")
        }
    }
    Loader {
        id: mapLoader
        anchors.fill: parent
        active: root.viewMode === "map" || root.viewMode === "planner"
        source: "views/MapScreen.qml"
        z: root.viewMode === "planner" ? 25 : 0    // planner bar replaces app TopBar (z:20)
        onLoaded: if (item) item.plannerMode = (root.viewMode === "planner")
    }
    Connections {
        target: mapLoader.item
        function onCloseRequested() { root.setView("flight") }
        function onExitPlannerRequested() { root.setView("map") }
        function onPlannerModeChanged() {
            if (!mapLoader.item) return
            if (mapLoader.item.plannerMode && root.viewMode === "map") root.setView("planner")
            else if (!mapLoader.item.plannerMode && root.viewMode === "planner") root.setView("map")
        }
    }

    Loader {
        id: paramsLoader
        anchors.fill: parent
        active: root.viewMode === "params"
        source: "views/ParamsView.qml"
        z: 25
    }
    Connections {
        target: paramsLoader.item
        function onCloseRequested() { root.setView("flight") }
        function onOpenConnection() { root.setView("flight"); linkDialog.open() }
    }

    // ---- persistent chrome: planner/in-app params use full screen ---------------
    TopBar {
        id: topBar
        anchors { top: parent.top; left: parent.left; right: parent.right }
        height: Token.dimension_hud_topBarHeight
        visible: root.viewMode !== "planner" && root.viewMode !== "params"
        z: 20
        onOpenVideo: root.videoOpen = true
        onOpenParams: {
            var useDocked = ((typeof Touch !== "undefined") && Touch !== null && (Touch.touchMode || Touch.singleWindow))
                            || root.width < 1020
            if (useDocked) {
                root.setView("params")
            } else {
                paramsWindow.show(); paramsWindow.raise(); paramsWindow.requestActivate()
            }
        }
        onOpenLink: linkDialog.open()
    }

    // ---- settings: CONNECTION dialog + PARAMETERS window ------------------------------------
    LinkDialog { id: linkDialog }
    ParamsWindow {
        id: paramsWindow
        visible: false
        onOpenConnection: linkDialog.open()
    }

    Rectangle {
        visible: root.videoOpen && root.viewMode !== "planner" && root.viewMode !== "params"
        anchors.fill: parent
        color: Qt.rgba(0, 0, 0, 0.36)
        z: 29
        TapHandler { onTapped: root.videoOpen = false }
    }
    VideoSourcePanel {
        open: root.videoOpen && root.viewMode !== "planner" && root.viewMode !== "params"
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: 8
        z: 30
        maxHeight: parent.height - 96
        onCloseRequested: root.videoOpen = false
    }

    // ---- built-in on-screen keyboard / numeric keypad (lives on Overlay so it
    // stays above popups like LinkDialog & BatteryIndicator) ----------------
    TouchKeyboard {
        parent: Overlay.overlay
        anchors.fill: parent
        z: 200
    }

    // ---- notices: brief command feedback (errors live in TopBar Messages dropdown) ----
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.topMargin: root.viewMode === "planner" ? 58 : 60
        spacing: 8
        z: 100
        ActionToast { anchors.horizontalCenter: parent.horizontalCenter }
    }
}
