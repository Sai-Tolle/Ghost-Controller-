import QtQuick
import QtQuick.Controls
import "../components"

// Bottom-right video source drawer: detected-stream card, then either the
// off-the-shelf radio system list or the manual AUTO / RTP / MPEG-TS / RTSP /
// MJPEG / capture cards with custom-URL fields, feedback strip.
Rectangle {
    id: root
    property bool open: false
    property real maxHeight: 640
    signal closeRequested()

    width: 324
    height: Math.min(col.implicitHeight + 28, maxHeight)
    radius: Token.dimension_radius_xl
    color: Token.color_ui_glassStrong
    border.width: 1
    border.color: Token.color_ui_line
    opacity: open ? 1.0 : 0.0
    visible: opacity > 0.01
    enabled: open
    Behavior on opacity { NumberAnimation { duration: Token.motion_fast } }

    property string feedbackMsg: ""
    property bool feedbackOk: true
    property string tab: typeof Radios !== "undefined" && Radios !== null && Radios.current !== "" ? "radio" : "manual"
    Timer { id: fbTimer; interval: 3500; onTriggered: root.feedbackMsg = "" }
    function showFeedback(msg, ok) { feedbackMsg = msg; feedbackOk = ok; fbTimer.restart() }

    // Surface video errors (e.g. a rejected URL) in the feedback strip.
    Connections {
        target: Video
        function onStatusChanged() {
            if (root.open && Video.state === "error") root.showFeedback(Video.label, false)
        }
    }

    Flickable {
        anchors.fill: parent
        anchors.margins: 14
        contentHeight: col.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true

        Column {
        id: col
        width: parent.width
        spacing: 10

        Item {                                              // header
            width: parent.width; height: 28
            Row {
                anchors.verticalCenter: parent.verticalCenter
                spacing: 9
                Rectangle {
                    width: 26; height: 26; radius: 8
                    color: Token.color_ui_accentSoft
                    Icon { anchors.centerIn: parent; name: "video"; size: 16; color: Token.color_accent_primary }
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "Video Source"
                    font.pixelSize: 15; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
            }
            Rectangle {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: 22; height: 22; radius: 11
                color: closeHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill
                Icon { anchors.centerIn: parent; name: "xmark"; size: 12; weight: 1.8
                       color: closeHover.hovered ? Token.color_ui_text : Token.color_ui_textDim }
                HoverHandler { id: closeHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: root.closeRequested() }
            }
        }

        Rectangle {                                        // detected stream
            id: det
            width: parent.width; height: 52; radius: 9
            readonly property bool live: Video.state === "live"
            color: live ? Token.color_ui_okSoft : Token.color_ui_fill
            border.width: 1
            border.color: live ? Token.color_ui_okLine : Token.color_ui_line
            Column {
                anchors.verticalCenter: parent.verticalCenter
                anchors.left: parent.left
                anchors.leftMargin: 12
                spacing: 4
                Row {
                    spacing: 6
                    Rectangle { width: 6; height: 6; radius: 3; anchors.verticalCenter: parent.verticalCenter
                                color: det.live ? Token.color_status_ok : Token.color_text_muted }
                    Text {
                        text: det.live ? "Detected" : "No source detected"
                        font.pixelSize: 11; font.weight: Font.DemiBold
                        color: det.live ? Token.color_status_ok : Token.color_ui_textDim
                    }
                }
                Text {
                    text: Video.state === "live"
                          ? Video.sourceLabel + (Video.resolution !== "" ? "  ·  " + Video.resolution : "") + "  ·  " + Video.fps.toFixed(0) + " fps"
                          : Video.label
                    elide: Text.ElideRight
                    width: det.width - 24
                    font.pixelSize: 12; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
            }
        }

        // MAVLink-discovered camera streams (hidden when vehicle has none)
        Column {
            objectName: "discoveredStreamsSection"
            visible: typeof Camera !== "undefined" && Camera !== null && Camera.streams.length > 0
            width: parent.width
            spacing: 6
            Text { text: "Vehicle Camera Streams"; font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_textDim }
            Repeater {
                model: (typeof Camera !== "undefined" && Camera !== null) ? Camera.streams : []
                delegate: Rectangle {
                    required property var modelData
                    width: col.width; height: 42; radius: 8
                    color: Token.color_ui_fill
                    border.width: 1; border.color: modelData.thermal ? Token.color_accent_primary : Token.color_ui_line
                    Row {
                        anchors.fill: parent; anchors.margins: 8; spacing: 6
                        Column {
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - streamBtns.width - 8
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: modelData.name + (modelData.thermal ? " · Thermal" : "")
                                font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_text
                            }
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: (modelData.type || "STREAM") + (modelData.width > 0 ? " · " + modelData.width + "x" + modelData.height : "")
                                font.pixelSize: 10; color: Token.color_text_muted
                            }
                        }
                        Row {
                            id: streamBtns
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 4
                            TextButton {
                                label: "Main"; height: 24; width: 46; tone: "primary"
                                onClicked: {
                                    var st = Camera.selectStream(modelData.comp, modelData.stream_id)
                                    if (st.uri) Video.applyStreamUri(st.uri)
                                    root.showFeedback("Main → " + modelData.name, true)
                                }
                            }
                            TextButton {
                                visible: modelData.uri !== ""
                                label: "PiP"; height: 24; width: 38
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

        // Vision: Thermal palette, Isotherm, & IR / Night Vision enhancement
        Rectangle {
            objectName: "visionSection"
            width: parent.width
            height: visCol.implicitHeight + 16
            radius: 9
            color: Token.color_ui_fill
            border.width: 1; border.color: Token.color_ui_line
            Column {
                id: visCol
                anchors.left: parent.left; anchors.right: parent.right
                anchors.top: parent.top; anchors.margins: 8
                spacing: 7
                Text { text: "Thermal & IR Vision"; font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_textDim }
                Flow {
                    width: parent.width
                    spacing: 5
                    Repeater {
                        model: Video.thermalPalettes
                        delegate: Rectangle {
                            required property var modelData
                            readonly property bool active: Video.thermalPalette === modelData.id
                            height: 24
                            width: palLbl.implicitWidth + (modelData.gradient.length > 0 ? 22 : 14)
                            radius: 6
                            color: active ? Token.color_ui_accentSoft : Token.color_ui_glass
                            border.width: 1
                            border.color: active ? Token.color_accent_primary : Token.color_ui_line
                            Row {
                                anchors.centerIn: parent; spacing: 4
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
                                       font.pixelSize: 10; font.weight: active ? Font.DemiBold : Font.Normal; color: Token.color_ui_text }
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
                        height: 22; width: 64
                        label: Video.isotherm >= 0 ? ("Iso " + Video.isotherm) : "Iso Off"
                        tone: Video.isotherm >= 0 ? "primary" : "neutral"
                        onClicked: Video.setIsotherm(Video.isotherm >= 0 ? -1 : 210)
                    }
                    Slider {
                        id: isoSlider
                        width: parent.width - 70; height: 22
                        from: 0; to: 255; stepSize: 1
                        value: Video.isotherm >= 0 ? Video.isotherm : 210
                        onMoved: Video.setIsotherm(Math.round(value))
                    }
                }
                Row {
                    width: parent.width; spacing: 6
                    Text { anchors.verticalCenter: parent.verticalCenter; text: "IR Mode"; font.pixelSize: 11; color: Token.color_ui_textDim }
                    SegControl {
                        width: parent.width - 54
                        options: Video.irModes
                        current: Video.irMode
                        onPicked: function(id) { Video.setIrMode(id) }
                    }
                }
            }
        }

        // Dual-stream Picture-in-Picture (e.g. EO + Thermal secondary stream)
        Rectangle {
            objectName: "pipSection"
            width: parent.width
            height: pipCol.implicitHeight + 16
            radius: 9
            color: Token.color_ui_fill
            border.width: 1; border.color: Video.pipEnabled ? Token.color_accent_primary : Token.color_ui_line
            Column {
                id: pipCol
                anchors.left: parent.left; anchors.right: parent.right
                anchors.top: parent.top; anchors.margins: 8
                spacing: 6
                Row {
                    width: parent.width; spacing: 6
                    Text { anchors.verticalCenter: parent.verticalCenter; text: "Dual Stream (PiP)"; font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_textDim }
                    Item { width: parent.width - 170; height: 1 }
                    TextButton {
                        objectName: "pipSwapBtn"
                        visible: Video.pipEnabled
                        height: 22; width: 54; label: "Swap"
                        onClicked: { Video.swapStreams(); root.showFeedback("Swapped primary & PiP streams", true) }
                    }
                }
                Flow {
                    width: parent.width; spacing: 4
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
                            height: 22; width: pipChipTxt.implicitWidth + 14; radius: 6
                            color: on ? Token.color_accent_primary : Token.color_ui_glass
                            border.width: 1; border.color: on ? Token.color_accent_primary : Token.color_ui_line
                            Text { id: pipChipTxt; anchors.centerIn: parent; text: modelData.label; font.pixelSize: 10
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
                    width: parent.width; spacing: 6
                    TextField {
                        id: pipUrlField
                        width: parent.width - 62; height: 28
                        color: Token.color_ui_text
                        placeholderTextColor: Token.color_text_disabled
                        font.pixelSize: 11
                        leftPadding: 8
                        placeholderText: Video.pipMode === "udp_rtp" ? "5601" : (Video.pipMode === "webcam" ? "0 or /dev/video0" : "rtsp://... or http://...")
                        text: Video.pipUrl
                        onAccepted: Video.setPipSource(Video.pipMode, text)
                        background: Rectangle {
                            radius: 6; color: Token.color_ui_glass
                            border.width: pipUrlField.activeFocus ? 1.5 : 1
                            border.color: pipUrlField.activeFocus ? Token.color_accent_primary : Token.color_ui_line
                        }
                    }
                    TextButton {
                        height: 26; width: 56; label: "Apply"; tone: "primary"
                        onClicked: Video.setPipSource(Video.pipMode, pipUrlField.text)
                    }
                }
            }
        }

        SegControl {
            width: parent.width
            options: [{ id: "radio", label: "Radio System" }, { id: "manual", label: "Manual" }]
            current: root.tab
            onPicked: function(id) { root.tab = id }
        }

        Repeater {                                         // off-the-shelf radio systems
            model: root.tab === "radio" ? Radios.systems : []
            delegate: Rectangle {
                id: sys
                required property var modelData
                readonly property bool selected: Radios.current === modelData.id
                width: col.width
                height: sysCol.implicitHeight + 16
                radius: 9
                color: selected ? Token.color_ui_accentSoft : (sysHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill)
                border.width: 1
                border.color: selected ? Token.color_ui_accentLine : Token.color_ui_line
                Column {
                    id: sysCol
                    anchors.left: parent.left; anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 10
                    anchors.topMargin: 8
                    spacing: 3
                    Text {
                        width: parent.width
                        elide: Text.ElideRight
                        text: sys.modelData.group + "  ·  " + sys.modelData.label
                        font.pixelSize: 12; font.weight: Font.DemiBold
                        color: Token.color_ui_text
                    }
                    Text {
                        visible: sys.selected
                        width: parent.width
                        wrapMode: Text.WordWrap
                        text: sys.modelData.note
                        font.pixelSize: 11
                        color: Token.color_ui_textDim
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

        Repeater {
            model: root.tab === "manual" ? Video.modeHints : []
            delegate: Rectangle {
                id: card
                required property var modelData
                readonly property string mode: modelData.mode
                readonly property bool isUdp: mode.indexOf("udp_") === 0
                readonly property bool urlEditable: isUdp || mode === "rtsp" || mode === "mjpeg" || mode === "url"
                readonly property string customUrl: urlEditable ? (Video.customUrls[mode] || "") : ""
                readonly property bool selected: mode === "auto" ? Video.sourceLabel === "auto"
                                                                 : Video.sourceLabel.indexOf(mode) === 0
                width: col.width
                height: cardCol.implicitHeight + 16
                radius: 9
                color: selected ? Token.color_ui_accentSoft : (cardHover.hovered ? Token.color_ui_fillHover : Token.color_ui_fill)
                border.width: 1
                border.color: selected ? Token.color_ui_accentLine : Token.color_ui_line

                Column {
                    id: cardCol
                    anchors.left: parent.left; anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 10
                    anchors.topMargin: 8
                    spacing: 7
                    Item {                                   // title row (explicit ids — no parent.parent chains)
                        width: parent.width; height: 18
                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 8
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                text: card.modelData.label
                                font.pixelSize: 12; font.weight: Font.DemiBold
                                color: Token.color_ui_text
                            }
                            Rectangle {
                                visible: card.customUrl !== ""
                                anchors.verticalCenter: parent.verticalCenter
                                width: urlTag.implicitWidth + 10; height: 14; radius: 3
                                color: "transparent"; border.width: 1; border.color: Token.color_ui_okLine
                                Text { id: urlTag; anchors.centerIn: parent; text: card.isUdp ? "Port " + card.customUrl : "Custom URL"
                                       font.pixelSize: 10; color: Token.color_status_ok }
                            }
                        }
                        Rectangle {
                            visible: card.selected
                            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            width: activeTag.implicitWidth + 12; height: 16; radius: 4
                            color: Token.color_accent_primary
                            Text { id: activeTag; anchors.centerIn: parent; text: "Active"
                                   font.pixelSize: 10
                                   font.weight: Font.DemiBold; color: Token.color_ui_text }
                        }
                    }
                    Row {
                        visible: card.urlEditable
                        width: parent.width
                        spacing: 6
                        TextField {
                            id: urlInput
                            width: parent.width - setBtn.width - (clearBtn.visible ? clearBtn.width + 6 : 0) - 6
                            height: 28
                            selectByMouse: true
                            color: Token.color_ui_text
                            font.pixelSize: 11
                            placeholderText: card.customUrl !== "" ? card.customUrl
                                           : card.isUdp ? "UDP port " + Video.defaultUrl(card.mode)
                                           : card.mode === "url" ? "srt://host:port, rtmp://…, udp://@:5600"
                                           : (card.mode === "rtsp" ? "rtsp://user:pass@host:554/stream" : "http://host:8080/video")
                            placeholderTextColor: Token.color_text_muted
                            leftPadding: 8
                            background: Rectangle {
                                radius: 7; color: Token.color_ui_fill
                                border.width: urlInput.activeFocus ? 2 : 0
                                border.color: Qt.alpha(Token.color_accent_primary, 0.8)
                            }
                            function commit() {
                                var v = text.trim()
                                if (v === "") return
                                if (!Video.setCustomUrl(card.mode, v)) return
                                root.showFeedback(card.modelData.label + " set · saved", true)
                                text = ""
                            }
                            Keys.onReturnPressed: commit()
                        }
                        TextButton { id: setBtn; label: "Set"; tone: "primary"; height: 28; onClicked: urlInput.commit() }
                        TextButton {
                            id: clearBtn; visible: card.customUrl !== ""; label: "Clear"; tone: "danger"; height: 28
                            onClicked: { Video.setCustomUrl(card.mode, ""); root.showFeedback(card.modelData.label + " cleared", true) }
                        }
                    }
                    Column {                                 // USB capture devices
                        visible: card.mode === "webcam" && card.selected
                        width: parent.width
                        spacing: 4
                        Repeater {
                            model: Video.captureDevices
                            delegate: Rectangle {
                                required property var modelData
                                readonly property bool on: Video.captureDevice === modelData.id
                                width: parent.width; height: 28; radius: 6
                                color: on ? Token.color_ui_accentSoft : (devHover.hovered ? Token.color_ui_fill : "transparent")
                                border.width: 1; border.color: on ? Token.color_ui_accentLine : Token.color_ui_line
                                Text {
                                    anchors.left: parent.left; anchors.leftMargin: 10
                                    anchors.right: parent.right; anchors.rightMargin: 10
                                    anchors.verticalCenter: parent.verticalCenter
                                    elide: Text.ElideRight
                                    text: modelData.label
                                    font.pixelSize: 11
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
                            TextButton { label: "Rescan"; height: 22; enabled: !Video.scanningDevices
                                         onClicked: Video.scanCaptureDevices() }
                        }
                    }
                }
                HoverHandler { id: cardHover }
                TapHandler {
                    gesturePolicy: TapHandler.ReleaseWithinBounds
                    onTapped: {
                        Video.setMode(card.mode)
                        root.showFeedback("source → " + card.modelData.label + " · saved for startup", true)
                    }
                }
            }
        }

        Rectangle {                                          // feedback strip
            visible: root.feedbackMsg !== ""
            width: parent.width; height: 26; radius: 7
            color: root.feedbackOk ? Token.color_ui_okSoft : Token.color_ui_dangerSoft
            border.width: 1
            border.color: root.feedbackOk ? Token.color_ui_okLine : Token.color_ui_dangerLine
            Text {
                anchors.centerIn: parent
                width: parent.width - 16
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideRight
                text: root.feedbackMsg
                font.pixelSize: 11
                color: root.feedbackOk ? Token.color_status_ok : "#FF6961"
            }
        }
        }
    }
}
