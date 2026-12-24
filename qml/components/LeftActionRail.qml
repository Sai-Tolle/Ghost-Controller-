import QtQuick
import QtQuick.Controls

// Slim vertical Left Action Rail shared across FlightView and MapScreen.
// Preserves all existing command objectNames (armBtn, takeoffBtn, holdBtn,
// tracebackBtn, nudgeToggleBtn) and replaces virtual stick TX with read-only RC.
Rectangle {
    id: rail
    objectName: "leftActionRail"

    required property bool linked
    required property bool armed
    property string mode: "STANDBY"
    property bool guidedActive: false
    property bool nudgeOpen: false
    property bool takeoffOpen: false

    signal toggleTakeoff()
    signal toggleNudge()

    readonly property bool light: Token.theme === "light"
    readonly property color limeAccent: "#C8FF00"
    readonly property color okGreen: Token.color_status_ok
    readonly property color warnAmber: Token.color_status_warn
    readonly property color dangerRed: Token.color_status_danger

    readonly property bool hasMission: typeof Mission !== "undefined" && Mission !== null
                                    && Mission.commandable && Mission.waypoints.length > 0
    readonly property bool hasTb: typeof Vehicle !== "undefined" && Vehicle !== null && Vehicle.tracebackAvailable
    readonly property bool hasRc: typeof RcMonitor !== "undefined" && RcMonitor !== null
    readonly property bool rcOpen: hasRc && RcMonitor.panelOpen
    readonly property bool rcWarn: hasRc && RcMonitor.rcWarning

    width: 64
    radius: 14
    color: Token.color_hud_topbarBg
    border.width: 1
    border.color: Token.color_ui_line
    SoftShadow { visible: true }

    // Armed / Safe status header
    Column {
        id: hdr
        anchors.top: parent.top; anchors.topMargin: 10
        anchors.horizontalCenter: parent.horizontalCenter
        spacing: 3
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 6; height: 6; radius: 3
            color: !rail.linked ? Token.color_text_muted : rail.armed ? rail.warnAmber : rail.okGreen
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: !rail.linked ? "OFF" : rail.armed ? "ARMED" : "SAFE"
            font.pixelSize: 9; font.weight: Font.Bold
            color: !rail.linked ? Token.color_text_muted : rail.armed ? rail.warnAmber : rail.okGreen
        }
    }

    component RailBtn: Rectangle {
        id: rb
        property string label: ""
        property string iconName: ""
        property bool active: false
        property bool highlightWarn: false
        property bool highlightOk: false
        property bool actionEnabled: true
        signal clicked()

        width: 54; height: 46; radius: 10
        opacity: actionEnabled ? 1.0 : 0.36
        color: active ? (highlightOk ? rail.okGreen : highlightWarn ? rail.warnAmber : rail.limeAccent)
             : highlightWarn ? Qt.alpha(rail.warnAmber, 0.14)
             : hoverH.hovered && actionEnabled ? Token.color_ui_fillHover
             : "transparent"
        border.width: highlightWarn && !active ? 1 : 0
        border.color: highlightWarn && !active ? Qt.alpha(rail.warnAmber, 0.55) : "transparent"

        readonly property color fgCol: active ? "#161618"
                                     : highlightWarn ? rail.warnAmber
                                     : highlightOk ? rail.okGreen
                                     : Token.color_ui_text

        Column {
            anchors.centerIn: parent; spacing: 3
            Icon {
                anchors.horizontalCenter: parent.horizontalCenter
                name: rb.iconName; size: 17; weight: 1.7
                color: rb.fgCol
            }
            Text {
                anchors.horizontalCenter: parent.horizontalCenter
                text: rb.label
                font.pixelSize: 8; font.weight: Font.Bold
                color: rb.fgCol
            }
        }
        HoverHandler { id: hoverH; cursorShape: rb.actionEnabled ? Qt.PointingHandCursor : Qt.ArrowCursor }
        TapHandler {
            enabled: rb.actionEnabled
            gesturePolicy: TapHandler.ReleaseWithinBounds
            onTapped: rb.clicked()
        }
    }

    Flickable {
        anchors.top: hdr.bottom; anchors.topMargin: 8
        anchors.bottom: killBtn.top; anchors.bottomMargin: 8
        anchors.horizontalCenter: parent.horizontalCenter
        width: 54
        contentHeight: btnCol.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true

        Column {
            id: btnCol
            width: 54
            spacing: 4

            RailBtn {
                objectName: "armBtn"
                label: rail.armed ? "DISARM" : "ARM"
                iconName: "shield"
                highlightWarn: rail.armed
                actionEnabled: rail.linked
                onClicked: rail.armed ? Vehicle.disarm() : Vehicle.arm()
            }
            RailBtn {
                objectName: "takeoffBtn"
                label: "TAKEOFF"
                iconName: "takeoff"
                active: rail.takeoffOpen || rail.mode === "TAKEOFF"
                actionEnabled: rail.linked && !rail.armed
                onClicked: rail.toggleTakeoff()
            }
            RailBtn {
                objectName: "holdBtn"
                label: "HOLD"
                iconName: "hold"
                active: rail.mode === "LOITER" || rail.mode === "POSHOLD"
                actionEnabled: rail.linked
                onClicked: Vehicle.hold()
            }
            RailBtn {
                objectName: "landBtn"
                label: "LAND"
                iconName: "land"
                active: rail.mode === "LAND"
                actionEnabled: rail.linked
                onClicked: Vehicle.land()
            }
            RailBtn {
                objectName: "rtlBtn"
                label: "RTL"
                iconName: "rtl"
                active: rail.mode === "RTL" || rail.mode === "SMART_RTL"
                actionEnabled: rail.linked
                onClicked: Vehicle.rtl()
            }
            RailBtn {
                objectName: "tracebackBtn"
                visible: rail.hasTb
                label: "TRACE"
                iconName: "orbit"
                active: rail.mode === "TRACEBACK"
                actionEnabled: rail.linked
                onClicked: Vehicle.traceback()
            }
            RailBtn {
                label: "MISSION"
                iconName: "mission"
                active: rail.mode === "MISSION" || rail.mode === "AUTO"
                actionEnabled: rail.linked && rail.hasMission
                onClicked: Mission.startMission()
            }
            RailBtn {
                objectName: "nudgeToggleBtn"
                visible: rail.guidedActive
                label: "NUDGE"
                iconName: "location"
                active: rail.nudgeOpen
                actionEnabled: rail.linked
                onClicked: rail.toggleNudge()
            }
            RailBtn {
                objectName: "rcMonitorToggleBtn"
                visible: rail.hasRc
                label: "RC"
                iconName: "radio"
                active: rail.rcOpen
                highlightOk: rail.rcOpen && !rail.rcWarn
                highlightWarn: rail.rcWarn
                actionEnabled: true
                onClicked: if (rail.hasRc) RcMonitor.setPanelOpen(!RcMonitor.panelOpen)
            }
        }
    }

    // Bottom Emergency Kill Button (double-click to trigger)
    Rectangle {
        id: killBtn
        objectName: "killSwitchBtn"
        anchors.bottom: parent.bottom; anchors.bottomMargin: 10
        anchors.horizontalCenter: parent.horizontalCenter
        width: 44; height: 44; radius: 22
        enabled: rail.linked
        opacity: rail.linked ? 1.0 : 0.35
        color: killHover.hovered ? Qt.alpha(rail.dangerRed, 0.28) : Qt.alpha(rail.dangerRed, 0.14)
        border.width: 2; border.color: Qt.alpha(rail.dangerRed, 0.78)
        Icon { anchors.centerIn: parent; name: "power"; size: 18; weight: 2.0; color: rail.dangerRed }
        HoverHandler { id: killHover; cursorShape: rail.linked ? Qt.PointingHandCursor : Qt.ArrowCursor }
        TapHandler {
            enabled: rail.linked
            onDoubleTapped: Vehicle.kill()
        }
        ToolTip.visible: killHover.hovered && rail.linked
        ToolTip.text: "Double-click to emergency Kill"
    }
}
