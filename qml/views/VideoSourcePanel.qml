import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"

// Redesigned centered two-column Video Source & Dual Streams modal.
// Opens clear of the bottom-right Vision Offboard card (never overlaps Vision).
Rectangle {
    id: root
    property bool open: false
    property real maxHeight: 620
    signal closeRequested()

    width: Math.min(740, parent ? parent.width - 40 : 740)
    height: Math.min(Math.max(510, mainCol.implicitHeight + 36), maxHeight)
    radius: Token.dimension_radius_xl
    color: Token.color_ui_glassStrong
    border.width: 1
    border.color: Token.color_ui_lineStrong
    opacity: open ? 1.0 : 0.0
    visible: opacity > 0.01
    enabled: open
    Behavior on opacity { NumberAnimation { duration: Token.motion_fast } }
    SoftShadow { visible: true }

    property string feedbackMsg: ""
    property bool feedbackOk: true
    property string tab: typeof Radios !== "undefined" && Radios !== null && Radios.current !== "" ? "radio" : "manual"
    property string selectedMode: Video.modeHints.length > 0 ? Video.modeHints[0].mode : "auto"
    Timer { id: fbTimer; interval: 3500; onTriggered: root.feedbackMsg = "" }
    function showFeedback(msg, ok) { feedbackMsg = msg; feedbackOk = ok; fbTimer.restart() }

    function syncSelectedMode() {
        var hints = Video.modeHints || []
        for (var i = 0; i < hints.length; ++i) {
            var m = hints[i].mode
            if ((m === "auto" && Video.sourceLabel === "auto") || (m !== "auto" && Video.sourceLabel.indexOf(m) === 0)) {
                selectedMode = m
                return
            }
        }
    }

    onOpenChanged: if (open) syncSelectedMode()

    Connections {
        target: Video
        function onStatusChanged() {
            if (root.open && Video.state === "error") root.showFeedback(Video.label, false)
        }
    }

    readonly property var activeHint: {
        var hints = Video.modeHints || []
        for (var i = 0; i < hints.length; ++i) {
            if (hints[i].mode === root.selectedMode) return hints[i]
        }
        return hints.length > 0 ? hints[0] : ({ mode: "auto", label: "Automatic" })
    }
    readonly property bool isUdpMode: root.selectedMode.indexOf("udp_") === 0
    readonly property bool isUrlEditable: root.isUdpMode || root.selectedMode === "rtsp" || root.selectedMode === "mjpeg" || root.selectedMode === "url"
    readonly property string activeCustomUrl: root.isUrlEditable ? (Video.customUrls[root.selectedMode] || "") : ""
    readonly property bool camThermal: (typeof Camera !== "undefined" && Camera !== null) && (Camera.thermalStream || Camera.radiometric)

    Flickable {
        anchors.fill: parent
        anchors.margins: 18
        contentHeight: mainCol.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true

        Column {
            id: mainCol
            width: parent.width
            spacing: 12

            // ---- Header: Title + Live Status Badge + Close -----------------------
            Item {
                width: parent.width; height: 34
                Row {
                    anchors.verticalCenter: parent.verticalCenter; spacing: 10
                    Rectangle {
                        width: 30; height: 30; radius: 9; color: Token.color_ui_accentSoft
                        Icon { anchors.centerIn: parent; name: "video"; size: 16; color: Token.color_accent_primary }
                    }
                    Column {
                        spacing: 1
                        Text {
                            text: "Video Source & Dual Streams"
                            font.pixelSize: 15; font.weight: Font.Bold; color: Token.color_ui_text
                        }
                        Text {
                            text: "Primary FPV stream, off-the-shelf radio presets, MAVLink cameras & PiP"
                            font.pixelSize: 11; color: Token.color_text_muted
                        }
                    }
                }
                Row {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; spacing: 8
                    Rectangle {
                        readonly property bool live: Video.state === "live"
                        height: 24; width: detRow.implicitWidth + 16; radius: 12
                        color: live ? Token.color_ui_okSoft : Token.color_ui_fill
                        border.width: 1; border.color: live ? Token.color_ui_okLine : Token.color_ui_line
                        Row {
                            id: detRow; anchors.centerIn: parent; spacing: 6
                            Rectangle { width: 6; height: 6; radius: 3; anchors.verticalCenter: parent.verticalCenter
                                        color: parent.parent.live ? Token.color_status_ok : Token.color_text_muted }
                            Text {
                                text: parent.parent.live
                                      ? ("LIVE · " + Video.sourceLabel + (Video.resolution !== "" ? " · " + Video.resolution : "") + " · " + Video.fps.toFixed(0) + " fps")
                                      : "No source detected"
                                font.pixelSize: 10; font.weight: Font.DemiBold
                                color: parent.parent.live ? Token.color_status_ok : Token.color_ui_textDim
                            }
                        }
                    }
                    Rectangle {
                        width: 26; height: 26; radius: 13
                        color: closeHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill
                        Icon { anchors.centerIn: parent; name: "xmark"; size: 12; weight: 1.8
                               color: closeHover.hovered ? Token.color_ui_text : Token.color_ui_textDim }
                        HoverHandler { id: closeHover; cursorShape: Qt.PointingHandCursor }
                        TapHandler { onTapped: root.closeRequested() }
                    }
                }
            }

            // ---- Top Segmented Tabs ----------------------------------------------
            SegControl {
                width: parent.width
                options: root.camThermal
                         ? [{ id: "manual", label: "Manual & Capture" }, { id: "radio", label: "Radio Systems" }, { id: "pip", label: "PiP & Thermal" }]
                         : [{ id: "manual", label: "Manual & Capture" }, { id: "radio", label: "Radio Systems" }, { id: "pip", label: "Dual Stream (PiP)" }]
                current: root.tab
                onPicked: function(id) { root.tab = id }
            }

            // ---- TAB 1: MANUAL & CAPTURE SPLIT WORKSPACE -------------------------
            RowLayout {
                visible: root.tab === "manual"
                width: parent.width
                spacing: 14

                // Left: Compact 2-column protocol selector grid + MAVLink discovered cameras
                Column {
                    Layout.preferredWidth: Math.min(350, parent.width * 0.50)
                    Layout.alignment: Qt.AlignTop
                    spacing: 8

                    Text { text: "SELECT STREAM PROTOCOL"; font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted }
                    GridLayout {
                        width: parent.width
                        columns: 2; columnSpacing: 8; rowSpacing: 8
                        Repeater {
                            model: Video.modeHints
                            delegate: Rectangle {
                                required property var modelData
                                readonly property string mode: modelData.mode
                                readonly property bool isUdp: mode.indexOf("udp_") === 0
                                readonly property bool urlEd: isUdp || mode === "rtsp" || mode === "mjpeg" || mode === "url"
                                readonly property string cUrl: urlEd ? (Video.customUrls[mode] || "") : ""
                                readonly property bool isActive: mode === "auto" ? Video.sourceLabel === "auto"
                                                                                 : Video.sourceLabel.indexOf(mode) === 0
                                readonly property bool isPicked: root.selectedMode === mode

                                Layout.fillWidth: true; Layout.preferredHeight: 58; radius: 10
                                color: isPicked ? Token.color_ui_accentSoft
                                     : protoHov.hovered ? Token.color_ui_fillHover : Token.color_ui_fill
                                border.width: isPicked ? 1.5 : 1
                                border.color: isPicked ? Token.color_accent_primary : Token.color_ui_line

                                Column {
                                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                    anchors.margins: 9; spacing: 3
                                    Item {
                                        width: parent.width; height: 18
                                        Text {
                                            text: modelData.label
                                            width: parent.width - (statusBadge.visible ? statusBadge.width + 6 : 0)
                                            elide: Text.ElideRight
                                            font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_text
                                        }
                                        Rectangle {
                                            id: statusBadge
                                            visible: isActive || cUrl !== ""
                                            anchors.right: parent.right
                                            height: 16; width: sbTxt.implicitWidth + 10; radius: 4
                                            color: isActive ? Token.color_accent_primary : Token.color_ui_okSoft
                                            border.width: isActive ? 0 : 1
                                            border.color: Token.color_ui_okLine
                                            Text {
                                                id: sbTxt; anchors.centerIn: parent
                                                text: isActive ? "ACTIVE" : (isUdp ? cUrl : "Saved")
                                                font.pixelSize: 9; font.weight: Font.Bold
                                                color: isActive ? "#FFFFFF" : Token.color_status_ok
                                            }
                                        }
                                    }
                                    Text {
                                        width: parent.width; elide: Text.ElideRight
                                        text: modelData.hint || (mode === "webcam" ? "USB / HDMI V4L2 capture" : mode.toUpperCase())
                                        font.pixelSize: 10; color: Token.color_text_muted
                                    }
                                }
                                HoverHandler { id: protoHov; cursorShape: Qt.PointingHandCursor }
                                TapHandler {
                                    gesturePolicy: TapHandler.ReleaseWithinBounds
                                    onTapped: {
                                        root.selectedMode = mode
                                        Video.setMode(mode)
                                        root.showFeedback("source → " + modelData.label + " · saved", true)
                                    }
                                }
                            }
                        }
                    }

                    // Discovered MAVLink vehicle cameras strip
                    Column {
                        objectName: "discoveredStreamsSection"
                        visible: typeof Camera !== "undefined" && Camera !== null && Camera.streams.length > 0
                        width: parent.width
                        spacing: 4
                        Text { text: "VEHICLE CAMERA STREAMS"; font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted }
                        Repeater {
                            model: (typeof Camera !== "undefined" && Camera !== null) ? Camera.streams : []
                            delegate: Rectangle {
                                required property var modelData
                                width: parent.width; height: 40; radius: 8
                                color: Token.color_ui_fill; border.width: 1; border.color: Token.color_ui_line
                                RowLayout {
                                    anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8; spacing: 6
                                    Text {
                                        Layout.fillWidth: true; elide: Text.ElideRight
                                        text: modelData.name + (modelData.thermal ? " · Thermal" : "")
                                        font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_text
                                    }
                                    TextButton {
                                        Layout.preferredWidth: 44; Layout.preferredHeight: 24
                                        label: "Main"; height: 24; width: 44; tone: "primary"
                                        onClicked: {
                                            var st = Camera.selectStream(modelData.comp, modelData.stream_id)
                                            if (st.uri) Video.applyStreamUri(st.uri)
                                            root.showFeedback("Main → " + modelData.name, true)
                                        }
                                    }
                                    TextButton {
                                        visible: modelData.uri !== ""
                                        Layout.preferredWidth: 36; Layout.preferredHeight: 24
                                        label: "PiP"; height: 24; width: 36
                                        onClicked: {
                                            var low = (modelData.uri || "").toLowerCase()
                                            var pmode = low.indexOf("rtsp") === 0 ? "rtsp" : (low.indexOf("http") === 0 ? "mjpeg" : "url")
                                            Video.setPipSource(pmode, modelData.uri)
                                            root.showFeedback("PiP → " + modelData.name, true)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                // Right: Focused Configuration Card for Selected Source + Quick PiP Toggle
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: cfgCol.implicitHeight + 28
                    Layout.alignment: Qt.AlignTop
                    radius: 12
                    color: Token.color_ui_fill
                    border.width: 1; border.color: Token.color_ui_line

                    Column {
                        id: cfgCol
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                        anchors.margins: 14
                        spacing: 10

                        Row {
                            spacing: 8
                            Text {
                                text: root.activeHint.label + " Settings"
                                font.pixelSize: 14; font.weight: Font.Bold; color: Token.color_ui_text
                            }
                            Rectangle {
                                visible: root.activeCustomUrl !== ""
                                anchors.verticalCenter: parent.verticalCenter
                                height: 18; width: 54; radius: 9; color: Token.color_ui_okSoft
                                border.width: 1; border.color: Token.color_ui_okLine
                                Text { anchors.centerIn: parent; text: "Saved"; font.pixelSize: 9; font.weight: Font.Bold; color: Token.color_status_ok }
                            }
                        }

                        Text {
                            visible: root.isUrlEditable
                            width: parent.width; wrapMode: Text.WordWrap
                            text: root.isUdpMode ? "UDP port to listen on (saved per protocol for startup):"
                                                 : "Stream URI (RTSP / HTTP MJPEG / SRT / RTMP — saved per protocol):"
                            font.pixelSize: 11; color: Token.color_ui_textDim
                        }

                        Column {
                            visible: root.isUrlEditable
                            width: parent.width; spacing: 8
                            TextField {
                                id: urlInput
                                width: parent.width; height: 34
                                selectByMouse: true
                                color: Token.color_ui_text
                                placeholderTextColor: Token.color_text_disabled
                                placeholderText: root.activeCustomUrl !== "" ? root.activeCustomUrl
                                               : (root.isUdpMode ? "5600" : "rtsp://192.168.144.25:8554/main.264")
                                font.pixelSize: 12; leftPadding: 10
                                background: Rectangle {
                                    radius: 8; color: Token.color_ui_glass
                                    border.width: urlInput.activeFocus ? 1.5 : 1
                                    border.color: urlInput.activeFocus ? Token.color_accent_primary : Token.color_ui_lineStrong
                                }
                                function commit() {
                                    var v = text.trim()
                                    if (v === "") return
                                    if (!Video.setCustomUrl(root.selectedMode, v)) return
                                    root.showFeedback(root.activeHint.label + " set · saved", true)
                                    text = ""
                                }
                                Keys.onReturnPressed: commit()
                            }
                            Row {
                                spacing: 8
                                TextButton {
                                    label: "Apply & Connect"; tone: "primary"; height: 30; width: 132
                                    onClicked: urlInput.commit()
                                }
                                TextButton {
                                    visible: root.activeCustomUrl !== ""
                                    label: "Clear"; tone: "danger"; height: 30; width: 68
                                    onClicked: {
                                        Video.setCustomUrl(root.selectedMode, "")
                                        root.showFeedback(root.activeHint.label + " cleared", true)
                                    }
                                }
                            }
                        }

                        // USB / HDMI Capture Devices
                        Column {
                            visible: root.selectedMode === "webcam"
                            width: parent.width; spacing: 6
                            Repeater {
                                model: Video.captureDevices
                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property bool on: Video.captureDevice === modelData.id
                                    width: parent.width; height: 30; radius: 7
                                    color: on ? Token.color_ui_accentSoft : (devHover.hovered ? Token.color_ui_glassStrong : Token.color_ui_glass)
                                    border.width: 1; border.color: on ? Token.color_accent_primary : Token.color_ui_line
                                    Text {
                                        anchors.left: parent.left; anchors.right: parent.right; anchors.margins: 10
                                        anchors.verticalCenter: parent.verticalCenter; elide: Text.ElideRight
                                        text: modelData.label; font.pixelSize: 11
                                        color: on ? Token.color_accent_primary : Token.color_ui_text
                                    }
                                    HoverHandler { id: devHover; cursorShape: Qt.PointingHandCursor }
                                    TapHandler { onTapped: Video.setCustomUrl("webcam", modelData.id) }
                                }
                            }
                            Row {
                                spacing: 8
                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: Video.scanningDevices ? "Scanning…"
                                        : Video.captureDevices.length === 0 ? "No capture devices found" : ""
                                    visible: text !== ""
                                    font.pixelSize: 11; color: Token.color_text_muted
                                }
                                TextButton { label: "Rescan"; height: 26; enabled: !Video.scanningDevices
                                             onClicked: Video.scanCaptureDevices() }
                            }
                        }

                        Text {
                            visible: !root.isUrlEditable && root.selectedMode !== "webcam"
                            width: parent.width; wrapMode: Text.WordWrap
                            text: "Listens automatically for standard GStreamer UDP 5600 streams (H.264 / H.265 RTP & MPEG-TS)."
                            font.pixelSize: 11; color: Token.color_ui_textDim
                        }

                        Rectangle { width: parent.width; height: 1; color: Token.color_ui_line }

                        // Inline Quick PiP bar
                        Text { text: "DUAL STREAM (PiP) QUICK SWITCH"; font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted }
                        Flow {
                            width: parent.width; spacing: 5
                            Repeater {
                                model: [
                                    { id: "off", label: "Off" },
                                    { id: "rtsp", label: "RTSP" },
                                    { id: "mjpeg", label: "MJPEG" },
                                    { id: "udp_rtp", label: "UDP RTP" },
                                    { id: "webcam", label: "Webcam" },
                                ]
                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property bool on: Video.pipMode === modelData.id
                                    height: 24; width: qpTxt.implicitWidth + 14; radius: 6
                                    color: on ? Token.color_accent_primary : Token.color_ui_glass
                                    border.width: 1; border.color: on ? Token.color_accent_primary : Token.color_ui_line
                                    Text { id: qpTxt; anchors.centerIn: parent; text: modelData.label; font.pixelSize: 10
                                           color: on ? "#FFFFFF" : Token.color_ui_text }
                                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                                    TapHandler {
                                        gesturePolicy: TapHandler.ReleaseWithinBounds
                                        onTapped: {
                                            if (modelData.id === "off") Video.setPipSource("off", "")
                                            else Video.setPipSource(modelData.id, pipQuickField.text)
                                        }
                                    }
                                }
                            }
                        }
                        Row {
                            visible: Video.pipMode !== "off"
                            width: parent.width; spacing: 6
                            TextField {
                                id: pipQuickField
                                width: parent.width - 62; height: 28
                                color: Token.color_ui_text; placeholderTextColor: Token.color_text_disabled
                                font.pixelSize: 11; leftPadding: 8
                                placeholderText: Video.pipMode === "udp_rtp" ? "5601" : (Video.pipMode === "webcam" ? "0 or /dev/video0" : "rtsp://... or http://...")
                                text: Video.pipUrl
                                onAccepted: Video.setPipSource(Video.pipMode, text)
                                background: Rectangle {
                                    radius: 6; color: Token.color_ui_glass
                                    border.width: pipQuickField.activeFocus ? 1.5 : 1
                                    border.color: pipQuickField.activeFocus ? Token.color_accent_primary : Token.color_ui_line
                                }
                            }
                            TextButton { height: 28; width: 56; label: "Apply"; tone: "primary"
                                         onClicked: Video.setPipSource(Video.pipMode, pipQuickField.text) }
                        }
                    }
                }
            }

            // ---- TAB 2: OFF-THE-SHELF RADIO SYSTEMS ------------------------------
            GridLayout {
                visible: root.tab === "radio"
                width: parent.width
                columns: 2; columnSpacing: 8; rowSpacing: 8
                Repeater {
                    model: root.tab === "radio" ? Radios.systems : []
                    delegate: Rectangle {
                        id: sys
                        required property var modelData
                        readonly property bool selected: Radios.current === modelData.id
                        Layout.fillWidth: true; Layout.preferredHeight: sysCol.implicitHeight + 16
                        radius: 10
                        color: selected ? Token.color_ui_accentSoft : (sysHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill)
                        border.width: 1; border.color: selected ? Token.color_accent_primary : Token.color_ui_line
                        Column {
                            id: sysCol
                            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                            anchors.margins: 10; spacing: 3
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: sys.modelData.group + " · " + sys.modelData.label
                                font.pixelSize: 12; font.weight: Font.DemiBold; color: Token.color_ui_text
                            }
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: sys.modelData.note || ""
                                font.pixelSize: 10; color: Token.color_text_muted
                            }
                        }
                        HoverHandler { id: sysHover; cursorShape: Qt.PointingHandCursor }
                        TapHandler {
                            gesturePolicy: TapHandler.ReleaseWithinBounds
                            onTapped: {
                                var res = Radios.apply(sys.modelData.id)
                                root.showFeedback(res.message, res.ok)
                            }
                        }
                    }
                }
            }

            // ---- TAB 3: DUAL STREAM (PiP) & THERMAL / IR -------------------------
            Column {
                visible: root.tab === "pip"
                width: parent.width
                spacing: 10

                Rectangle {
                    objectName: "pipSection"
                    width: parent.width
                    height: pipCol.implicitHeight + 18
                    radius: 10
                    color: Token.color_ui_fill
                    border.width: 1; border.color: Video.pipEnabled ? Token.color_accent_primary : Token.color_ui_line
                    Column {
                        id: pipCol
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 10
                        spacing: 8
                        Text { text: "Dual Stream (PiP)"; font.pixelSize: 12; font.weight: Font.DemiBold; color: Token.color_ui_text }
                        Flow {
                            width: parent.width; spacing: 6
                            Repeater {
                                model: [
                                    { id: "off", label: "Off" },
                                    { id: "rtsp", label: "RTSP" },
                                    { id: "mjpeg", label: "MJPEG" },
                                    { id: "udp_rtp", label: "UDP RTP" },
                                    { id: "webcam", label: "Webcam" },
                                ]
                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property bool on: Video.pipMode === modelData.id
                                    height: 26; width: pipChipTxt.implicitWidth + 16; radius: 7
                                    color: on ? Token.color_accent_primary : Token.color_ui_glass
                                    border.width: 1; border.color: on ? Token.color_accent_primary : Token.color_ui_line
                                    Text { id: pipChipTxt; anchors.centerIn: parent; text: modelData.label; font.pixelSize: 11
                                           color: on ? "#FFFFFF" : Token.color_ui_text }
                                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                                    TapHandler {
                                        gesturePolicy: TapHandler.ReleaseWithinBounds
                                        onTapped: {
                                            if (modelData.id === "off") Video.setPipSource("off", "")
                                            else Video.setPipSource(modelData.id, pipUrlField.text)
                                        }
                                    }
                                }
                            }
                        }
                        Row {
                            visible: Video.pipMode !== "off"
                            width: parent.width; spacing: 8
                            TextField {
                                id: pipUrlField
                                width: parent.width - 70; height: 32
                                color: Token.color_ui_text; placeholderTextColor: Token.color_text_disabled
                                font.pixelSize: 12; leftPadding: 10
                                placeholderText: Video.pipMode === "udp_rtp" ? "5601" : (Video.pipMode === "webcam" ? "0 or /dev/video0" : "rtsp://... or http://...")
                                text: Video.pipUrl
                                onAccepted: Video.setPipSource(Video.pipMode, text)
                                background: Rectangle {
                                    radius: 7; color: Token.color_ui_glass
                                    border.width: pipUrlField.activeFocus ? 1.5 : 1
                                    border.color: pipUrlField.activeFocus ? Token.color_accent_primary : Token.color_ui_line
                                }
                            }
                            TextButton { height: 32; width: 62; label: "Apply"; tone: "primary"
                                         onClicked: Video.setPipSource(Video.pipMode, pipUrlField.text) }
                        }
                    }
                }
            }

            // Thermal & IR section (always visible whenever vehicle advertises thermal/radiometric camera)
            Rectangle {
                objectName: "visionSection"
                visible: root.camThermal && (root.tab === "pip" || root.tab === "manual")
                width: parent.width
                height: visCol.implicitHeight + 18
                radius: 10
                color: Token.color_ui_fill
                border.width: 1; border.color: Token.color_ui_line
                Column {
                    id: visCol
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 10
                    spacing: 8
                    Text { text: "Thermal & IR Vision"; font.pixelSize: 12; font.weight: Font.DemiBold; color: Token.color_ui_text }
                    Flow {
                        width: parent.width; spacing: 6
                        Repeater {
                            model: Video.thermalPalettes
                            delegate: Rectangle {
                                required property var modelData
                                readonly property bool active: Video.thermalPalette === modelData.id
                                height: 26; width: palLbl.implicitWidth + (modelData.gradient.length > 0 ? 24 : 16); radius: 6
                                color: active ? Token.color_ui_accentSoft : Token.color_ui_glass
                                border.width: 1; border.color: active ? Token.color_accent_primary : Token.color_ui_line
                                Row {
                                    anchors.centerIn: parent; spacing: 5
                                    Rectangle {
                                        visible: modelData.gradient.length > 0
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 10; height: 10; radius: 2
                                        gradient: Gradient {
                                            orientation: Gradient.Horizontal
                                            GradientStop { position: 0.0; color: modelData.gradient.length > 0 ? modelData.gradient[0] : "#000000" }
                                            GradientStop { position: 0.5; color: modelData.gradient.length > 7 ? modelData.gradient[7] : "#888888" }
                                            GradientStop { position: 1.0; color: modelData.gradient.length > 0 ? modelData.gradient[modelData.gradient.length - 1] : "#FFFFFF" }
                                        }
                                    }
                                    Text { id: palLbl; anchors.verticalCenter: parent.verticalCenter; text: modelData.label
                                           font.pixelSize: 11; font.weight: active ? Font.DemiBold : Font.Normal; color: Token.color_ui_text }
                                }
                                HoverHandler { cursorShape: Qt.PointingHandCursor }
                                TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: Video.setThermalPalette(modelData.id) }
                            }
                        }
                    }
                    Row {
                        visible: Video.thermal
                        width: parent.width; spacing: 6
                        TextButton {
                            objectName: "isothermToggleBtn"
                            height: 24; width: 68
                            label: Video.isotherm >= 0 ? ("Iso " + Video.isotherm) : "Iso Off"
                            tone: Video.isotherm >= 0 ? "primary" : "neutral"
                            onClicked: Video.setIsotherm(Video.isotherm >= 0 ? -1 : 210)
                        }
                        Slider {
                            id: isoSlider
                            width: parent.width - 74; height: 24
                            from: 0; to: 255; stepSize: 1
                            value: Video.isotherm >= 0 ? Video.isotherm : 210
                            onMoved: Video.setIsotherm(Math.round(value))
                        }
                    }
                    Row {
                        width: parent.width; spacing: 8
                        Text { anchors.verticalCenter: parent.verticalCenter; text: "IR Mode"; font.pixelSize: 11; color: Token.color_ui_textDim }
                        SegControl {
                            width: parent.width - 58
                            options: Video.irModes
                            current: Video.irMode
                            onPicked: function(id) { Video.setIrMode(id) }
                        }
                    }
                }
            }

            // ---- Bottom Feedback Strip + Footer ----------------------------------
            Rectangle {
                visible: root.feedbackMsg !== ""
                width: parent.width; height: 28; radius: 7
                color: root.feedbackOk ? Token.color_ui_okSoft : Token.color_ui_dangerSoft
                border.width: 1; border.color: root.feedbackOk ? Token.color_ui_okLine : Token.color_ui_dangerLine
                Text {
                    anchors.centerIn: parent; width: parent.width - 16
                    horizontalAlignment: Text.AlignHCenter; elide: Text.ElideRight
                    text: root.feedbackMsg; font.pixelSize: 11
                    color: root.feedbackOk ? Token.color_status_ok : "#FF6961"
                }
            }

            Item {
                width: parent.width; height: 32
                Text {
                    anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                    text: "PiP docks above Vision Offboard without overlap"
                    font.pixelSize: 10; color: Token.color_text_muted
                }
                TextButton {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    label: "Done"; tone: "primary"; width: 88; height: 30
                    onClicked: root.closeRequested()
                }
            }
        }
    }
}
