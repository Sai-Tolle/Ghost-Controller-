import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"

// Redesigned Vehicle Connection & Telemetry Links dialog.
// Preserves all existing objectNames (linkDialog, linkStatusText, linkToggleBtn,
// udpHost, udpPort, autoConnectSwitch, linkApplyBtn) for tests & workflows.
Popup {
    id: root
    objectName: "linkDialog"
    modal: true
    focus: true
    width: Math.min(580, (Overlay.overlay ? Overlay.overlay.width : 800) - 24)
    height: Math.min(linkCol.implicitHeight + 40, (Overlay.overlay ? Overlay.overlay.height : 640) - 24)
    padding: 20
    anchors.centerIn: Overlay.overlay
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    enter: Transition {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Token.motion_fast; easing.type: Easing.OutCubic }
        NumberAnimation { property: "scale"; from: 0.94; to: 1; duration: Token.motion_normal; easing.type: Easing.OutBack; easing.overshoot: 1.1 }
    }
    exit: Transition {
        NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Token.motion_fast; easing.type: Easing.InCubic }
        NumberAnimation { property: "scale"; from: 1; to: 0.98; duration: Token.motion_fast }
    }

    property string fMode: "auto"
    property string fRole: "udpin"
    property bool fAuto: true
    property string errorText: ""
    property string savedText: ""

    function load() {
        var c = Link.config
        fMode = c.mode; fRole = c.udp_role; fAuto = c.auto_connect
        udpHost.text = c.udp_host; udpPort.text = String(c.udp_port)
        tcpHost.text = c.tcp_host; tcpPort.text = String(c.tcp_port)
        serialPort.text = c.serial_port; baud.text = String(c.baud)
        errorText = ""; savedText = ""
        Link.refreshPorts()
    }
    function form() {
        return { mode: fMode, udp_role: fRole, udp_host: udpHost.text, udp_port: udpPort.text,
                 tcp_host: tcpHost.text, tcp_port: tcpPort.text, serial_port: serialPort.text,
                 baud: baud.text, auto_connect: fAuto }
    }
    function commit(connectNow) {
        var res = Link.apply(form(), connectNow)
        if (!res.ok) { errorText = res.error; savedText = ""; return }
        errorText = ""
        savedText = connectNow ? "Saved — connecting on the new link" : "Saved"
    }
    onAboutToShow: load()

    readonly property string _linkStatus: typeof Link !== "undefined" && Link !== null ? Link.status : "disconnected"
    readonly property color statusTone: _linkStatus === "connected" ? Token.color_status_ok
                                      : _linkStatus === "disconnected" || _linkStatus === "unavailable" ? Token.color_text_muted
                                      : _linkStatus === "retrying" ? Token.color_status_danger : Token.color_status_warn
    readonly property string statusText: _linkStatus === "connected" ? "Connected"
                                       : _linkStatus === "waiting" ? "Waiting for heartbeat"
                                       : _linkStatus === "retrying" ? "Retrying"
                                       : _linkStatus === "disconnected" ? "Disconnected"
                                       : _linkStatus === "unavailable" ? "Unavailable" : "Connecting"
    readonly property bool hasVision: typeof Vision !== "undefined" && Vision !== null

    background: Rectangle {
        radius: Token.dimension_radius_xl; color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_lineStrong
        SoftShadow { visible: true }
    }
    Overlay.modal: Rectangle { color: Qt.rgba(0, 0, 0, 0.45) }

    contentItem: Flickable {
        id: linkFlick
        clip: true
        contentWidth: width
        contentHeight: linkCol.implicitHeight
        boundsBehavior: Flickable.StopAtBounds

        Column {
            id: linkCol
            width: linkFlick.width
            spacing: 14

            PanelTitle { width: parent.width; text: "Vehicle Connection & Telemetry Links"; onClosed: root.close() }

            // ---- Live Link Health Hero Banner ------------------------------------
            Rectangle {
                width: parent.width
                height: Math.max(70, statusCol.implicitHeight + 24)
                radius: 12
                color: root._linkStatus === "connected" ? Token.color_ui_okSoft : Token.color_ui_fill
                border.width: 1
                border.color: root._linkStatus === "connected" ? Token.color_ui_okLine : Token.color_ui_line

                Column {
                    id: statusCol
                    anchors.left: parent.left; anchors.leftMargin: 14
                    anchors.right: linkBtn.left; anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 4
                    Row {
                        spacing: 8
                        Rectangle { width: 8; height: 8; radius: 4; color: root.statusTone; anchors.verticalCenter: parent.verticalCenter }
                        Text {
                            objectName: "linkStatusText"
                            text: root.statusText
                            font.pixelSize: 13; font.weight: Font.Bold; color: Token.color_ui_text
                        }
                        Rectangle {
                            visible: root._linkStatus === "connected"
                            height: 18; width: 66; radius: 9
                            color: Token.color_ui_accentSoft
                            Text { anchors.centerIn: parent; text: "MAVLink 2"; font.pixelSize: 9; font.weight: Font.Bold; color: Token.color_accent_primary }
                        }
                    }
                    Text {
                        width: parent.width; elide: Text.ElideMiddle
                        text: Link.target !== "" ? Link.target : "No active endpoint configured"
                        font.family: "JetBrains Mono"; font.pixelSize: 11; color: Token.color_ui_textDim
                    }
                    Text {
                        visible: Link.error !== "" && Link.status !== "connected"
                        width: parent.width; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight
                        text: Link.error
                        font.pixelSize: 11; color: Token.color_status_danger
                    }
                    Text {
                        visible: root._linkStatus === "connected"
                        width: parent.width; elide: Text.ElideRight
                        text: (Telemetry.telemetry.rssi > 0 ? ("RSSI " + Telemetry.telemetry.rssi + "% · ") : "")
                              + (Telemetry.tlogPath !== "" ? "TLOG recording active" : "Link alive")
                        font.pixelSize: 10; color: Token.color_text_muted
                    }
                }
                TextButton {
                    id: linkBtn
                    objectName: "linkToggleBtn"
                    anchors.right: parent.right; anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    width: 112; height: 34
                    enabled: Link.available
                    label: Link.enabled ? "Disconnect" : "Connect"
                    tone: Link.enabled ? "danger" : "ok"
                    onClicked: Link.enabled ? Link.disconnectLink() : Link.connectLink()
                }
            }

            // ---- Primary Telemetry Transport Selector ----------------------------
            Column {
                width: parent.width; spacing: 6
                SectionLabel { text: "Primary Telemetry Transport" }
                SegControl {
                    width: parent.width
                    options: [{ id: "auto", label: "Auto Detect" }, { id: "udp", label: "UDP Network" },
                              { id: "tcp", label: "TCP Client" }, { id: "serial", label: "Serial / Radio" }]
                    current: root.fMode
                    onPicked: function(id) { root.fMode = id }
                }
            }

            // ---- AUTO DETECT INFO CARD -------------------------------------------
            Rectangle {
                visible: root.fMode === "auto"
                width: parent.width; height: autoInfo.implicitHeight + 20; radius: 10
                color: Token.color_ui_fill; border.width: 1; border.color: Token.color_ui_line
                Text {
                    id: autoInfo
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 12
                    wrapMode: Text.WordWrap; font.pixelSize: 11; color: Token.color_ui_textDim
                    text: "Automatically scans connected USB/PX4/SiK serial telemetry ports first, then falls back cleanly to UDP 0.0.0.0:14550 (Herelink, WFB-ng, SITL)."
                }
            }

            // ---- UDP SETTINGS ----------------------------------------------------
            Column {
                visible: root.fMode === "udp"
                width: parent.width; spacing: 10
                SegControl {
                    width: parent.width
                    options: [{ id: "udpin", label: "Listen (udpin)" }, { id: "udpout", label: "Send To (udpout)" }]
                    current: root.fRole
                    onPicked: function(id) {
                        if (id === "udpin" && udpHost.text === "127.0.0.1") udpHost.text = "0.0.0.0"
                        root.fRole = id
                    }
                }
                RowLayout {
                    width: parent.width; spacing: 10
                    FormField { id: udpHost; objectName: "udpHost"; Layout.fillWidth: true; title: root.fRole === "udpin" ? "Listen Address" : "Vehicle Host / IP"; fieldWidth: 320 }
                    FormField { id: udpPort; objectName: "udpPort"; title: "Port"; fieldWidth: 110 }
                }
            }

            // ---- TCP SETTINGS ----------------------------------------------------
            Column {
                visible: root.fMode === "tcp"
                width: parent.width; spacing: 10
                RowLayout {
                    width: parent.width; spacing: 10
                    FormField { id: tcpHost; Layout.fillWidth: true; title: "Host / IP"; fieldWidth: 320 }
                    FormField { id: tcpPort; title: "Port"; fieldWidth: 110 }
                }
            }

            // ---- SERIAL & RADIO PORTS --------------------------------------------
            Column {
                visible: root.fMode === "serial"
                width: parent.width; spacing: 10
                RowLayout {
                    width: parent.width; spacing: 10
                    FormField { id: serialPort; Layout.preferredWidth: 230; title: "Serial Device"; fieldWidth: 230; placeholder: "/dev/ttyACM0" }
                    Column {
                        Layout.fillWidth: true; spacing: 4
                        Text { text: "Baud Rate"; font.pixelSize: 11; color: Token.color_ui_textDim }
                        Row {
                            width: parent.width; spacing: 5
                            Repeater {
                                model: [57600, 115200, 460800, 921600]
                                delegate: TextButton {
                                    required property var modelData
                                    width: 68; height: 32
                                    label: String(modelData)
                                    tone: baud.text === String(modelData) ? "primary" : "neutral"
                                    onClicked: baud.text = String(modelData)
                                }
                            }
                        }
                    }
                    FormField { id: baud; visible: false; title: "Baud"; fieldWidth: 80 }
                }

                Item {
                    width: parent.width; height: 24
                    SectionLabel { text: "Detected Serial & Radio Ports"; anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter }
                    TextButton { anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; label: "Rescan"; height: 24; width: 68; onClicked: Link.refreshPorts() }
                }

                Column {
                    width: parent.width; spacing: 5
                    Repeater {
                        model: Link.serialPorts
                        delegate: Rectangle {
                            required property var modelData
                            readonly property bool on: serialPort.text === modelData.device
                            width: parent.width; height: 34; radius: 8
                            color: on ? Token.color_ui_accentSoft : (pHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill)
                            border.width: 1; border.color: on ? Token.color_accent_primary : Token.color_ui_line
                            RowLayout {
                                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10; spacing: 10
                                Text {
                                    Layout.preferredWidth: 112
                                    text: modelData.device
                                    font.family: "JetBrains Mono"; font.pixelSize: 11; font.weight: Font.Bold
                                    color: on ? Token.color_accent_primary : Token.color_ui_text
                                }
                                Text {
                                    Layout.fillWidth: true; elide: Text.ElideRight
                                    text: modelData.description ? modelData.description : "USB / Serial Device"
                                    font.pixelSize: 11; color: Token.color_ui_textDim
                                }
                                Rectangle {
                                    visible: on
                                    Layout.preferredWidth: 62; Layout.preferredHeight: 18; radius: 9
                                    color: Token.color_status_ok
                                    Text { anchors.centerIn: parent; text: "SELECTED"; font.pixelSize: 8; font.weight: Font.Bold; color: "#161618" }
                                }
                            }
                            HoverHandler { id: pHover; cursorShape: Qt.PointingHandCursor }
                            TapHandler { onTapped: serialPort.text = modelData.device }
                        }
                    }
                    Text {
                        visible: Link.serialPorts.length === 0
                        text: "No serial telemetry devices detected. Click Rescan after plugging in USB or radio."
                        font.pixelSize: 11; color: Token.color_text_muted
                    }
                }
            }

            // ---- ROS2 Companion Micro-XRCE-DDS Bridge Info Strip -----------------
            Rectangle {
                visible: root.hasVision
                width: parent.width; height: 34; radius: 8
                color: Token.color_ui_fill; border.width: 1; border.color: Token.color_ui_line
                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; spacing: 8
                    Rectangle {
                        width: 7; height: 7; radius: 3.5
                        color: root.hasVision && Vision.connected ? Token.color_status_ok : Token.color_text_muted
                    }
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight
                        text: "ROS2 Micro-XRCE-DDS Bridge: " + (root.hasVision && Vision.connected ? "Connected (/fmu/out/* active)" : "Standby (auto-pairs on dedicated UART)")
                        font.pixelSize: 11; color: Token.color_ui_textDim
                    }
                }
            }

            Rectangle { width: parent.width; height: 1; color: Token.color_ui_line }

            // ---- Result + Auto-connect + Actions ---------------------------------
            Text {
                visible: root.errorText !== "" || root.savedText !== ""
                width: parent.width; wrapMode: Text.WordWrap
                text: root.errorText !== "" ? root.errorText : root.savedText
                font.pixelSize: 11
                color: root.errorText !== "" ? Token.color_status_danger : Token.color_status_ok
            }

            Item {
                width: parent.width; height: 36
                Row {
                    anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter; spacing: 10
                    Rectangle {
                        id: sw
                        objectName: "autoConnectSwitch"
                        width: 42; height: 24; radius: 12
                        color: root.fAuto ? Token.color_status_ok : Token.color_ui_fillPressed
                        Behavior on color { ColorAnimation { duration: Token.motion_fast } }
                        Rectangle {
                            width: 20; height: 20; radius: 10; anchors.verticalCenter: parent.verticalCenter
                            x: root.fAuto ? parent.width - width - 2 : 2; color: "#FFFFFF"
                            Behavior on x { NumberAnimation { duration: Token.motion_normal; easing.type: Easing.OutCubic } }
                        }
                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                        TapHandler { onTapped: root.fAuto = !root.fAuto }
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Connect automatically on startup"
                        font.pixelSize: 12; color: Token.color_ui_text
                    }
                }
                Row {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; spacing: 8
                    TextButton { label: "Save"; width: 72; onClicked: root.commit(false) }
                    TextButton { objectName: "linkApplyBtn"; label: "Apply & Connect"; tone: "primary"; width: 138; enabled: Link.available; onClicked: root.commit(true) }
                    TextButton { label: "Close"; width: 72; onClicked: root.close() }
                }
            }
        }
    }
}
