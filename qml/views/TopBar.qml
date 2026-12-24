import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import "../components"

// Top bar: [logo · GCS ▾] | MODE ▾ | GPS ▾ | BATT ............ FIRMWARE | ARM pill.
// Navigation goes UP through signals (openPlanner / openVideo): the old code
// reached for Window.window from handlers, which does not resolve there.
Rectangle {
    id: root

    readonly property var tm: Telemetry.telemetry
    readonly property bool linked: tm.connected
    readonly property bool sim: Telemetry.source === "simulated"
    readonly property bool compactTop: width < 1260
    readonly property bool hasRc: typeof RcMonitor !== "undefined" && RcMonitor !== null
    signal openVideo()
    signal openParams()
    signal openLink()

    color: Token.color_hud_topbarBg
    implicitHeight: Token.dimension_hud_topBarHeight

    Rectangle {                                       // bottom hairline
        anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
        height: 1
        color: Token.color_ui_line
    }

    // ---- left cluster ----------------------------------------------------------
    Row {
        anchors.left: parent.left
        anchors.leftMargin: root.compactTop ? 12 : 18
        anchors.verticalCenter: parent.verticalCenter
        spacing: root.compactTop ? 10 : 18

        Item {                                        // logo + GCS menu
            id: logoBtn
            objectName: "logoBtn"
            anchors.verticalCenter: parent.verticalCenter
            width: logoRow.implicitWidth + 16
            height: 36
            Rectangle {
                anchors.fill: parent
                radius: Token.dimension_radius_md
                color: menu.opened ? Token.color_ui_fillPressed : logoHover.hovered ? Token.color_ui_fill : "transparent"
                Behavior on color { ColorAnimation { duration: Token.motion_fast } }
            }
            Row {
                id: logoRow
                anchors.centerIn: parent
                spacing: 9
                Item {                                // theme-matched mark (both PNGs are derived from Logo.jpg)
                    width: 26; height: 26
                    anchors.verticalCenter: parent.verticalCenter
                    Image {
                        id: logo
                        anchors.fill: parent
                        source: Qt.resolvedUrl(Token.theme === "light" ? "../../assets/Logo-mark-dark.png" : "../../assets/Logo-mark.png")
                        fillMode: Image.PreserveAspectCrop
                        mipmap: true
                        smooth: true
                        visible: status === Image.Ready
                    }
                    Rectangle {                       // fallback mark when the asset is missing
                        anchors.fill: parent
                        visible: logo.status !== Image.Ready
                        radius: 13
                        color: "transparent"
                        border.width: 1.5
                        border.color: Token.color_accent_primary
                        Text {
                            anchors.centerIn: parent
                            text: "G"
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                            color: Token.color_ui_text
                        }
                    }
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.compactTop ? "Ghost" : "Ghost Controller"
                    font.pixelSize: 14
                    font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
                Rectangle {                           // unmistakable: this is NOT a real vehicle
                    visible: root.sim
                    anchors.verticalCenter: parent.verticalCenter
                    width: simTag.implicitWidth + 14; height: 20; radius: 10
                    color: Token.color_ui_warnSoft
                    Text { id: simTag; anchors.centerIn: parent; text: "Simulation"
                           font.pixelSize: 11
                           font.weight: Font.DemiBold; color: Token.color_status_warn }
                }
                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    name: "chevron.down"; size: 11; weight: 1.6
                    color: Token.color_ui_textDim
                    rotation: menu.opened ? 180 : 0
                    Behavior on rotation { NumberAnimation { duration: Token.motion_fast; easing.type: Easing.OutCubic } }
                }
            }
            HoverHandler { id: logoHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: menu.opened ? menu.close() : menu.open() }

            Popup {
                id: menu
                y: logoBtn.height + 8
                width: 248
                padding: 5
                closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
                transformOrigin: Popup.Top
                enter: Transition {
                    NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Token.motion_fast; easing.type: Easing.OutCubic }
                    NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: Token.motion_normal; easing.type: Easing.OutBack; easing.overshoot: 1.1 }
                }
                exit: Transition {
                    NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Token.motion_fast; easing.type: Easing.InCubic }
                    NumberAnimation { property: "scale"; from: 1; to: 0.98; duration: Token.motion_fast }
                }
                background: Rectangle {
                    radius: Token.dimension_radius_md
                    color: Token.color_ui_glassStrong
                    border.width: 1
                    border.color: Token.color_ui_line
                }
                contentItem: Column {
                    Repeater {
                        model: [{ text: "Parameters", act: "params", icon: "gear" },
                                { text: "Connection", act: "link", icon: "link" },
                                { text: "Video Source", act: "video", icon: "video" }]
                        delegate: Item {
                            id: mi
                            required property var modelData
                            objectName: "menu_" + modelData.act
                            width: menu.availableWidth; height: 28
                            Rectangle {
                                anchors.fill: parent
                                radius: 5
                                color: miHover.hovered ? Token.color_accent_primary : "transparent"
                            }
                            Icon {
                                anchors.left: parent.left
                                anchors.leftMargin: 9
                                anchors.verticalCenter: parent.verticalCenter
                                name: mi.modelData.icon; size: 15; weight: 1.5
                                color: miHover.hovered ? "#FFFFFF" : Token.color_ui_textDim
                            }
                            Text {
                                anchors.left: parent.left
                                anchors.leftMargin: 32
                                anchors.verticalCenter: parent.verticalCenter
                                text: mi.modelData.text
                                font.pixelSize: 13
                                color: Token.color_ui_text
                            }
                            HoverHandler { id: miHover; cursorShape: Qt.PointingHandCursor }
                            TapHandler {
                                gesturePolicy: TapHandler.ReleaseWithinBounds
                                onTapped: {
                                    menu.close()
                                    var a = mi.modelData.act
                                    if (a === "params") root.openParams()
                                    else if (a === "link") root.openLink()
                                    else root.openVideo()
                                }
                            }
                        }
                    }
                    Item { width: menu.availableWidth; height: 11
                           Rectangle { anchors.centerIn: parent; width: parent.width - 16; height: 1; color: Token.color_ui_line } }
                    Column {                          // appearance: dark / light / follow the OS
                        objectName: "appearance"
                        width: menu.availableWidth
                        leftPadding: 10; rightPadding: 10; topPadding: 2; bottomPadding: 6
                        spacing: 6
                        Text {
                            text: "Appearance"
                            font.pixelSize: 11; font.weight: Font.DemiBold
                            color: Token.color_text_muted
                        }
                        SegControl {
                            width: parent.width - 20
                            options: [{ id: "dark", label: "Dark" }, { id: "light", label: "Light" },
                                      { id: "system", label: "Auto" }]
                            current: Theme.preference
                            onPicked: function(id) { Theme.setPreference(id) }
                        }
                        Item {
                            objectName: "touchEdgeToggle"
                            width: parent.width - 20; height: 32
                            Text {
                                anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                                text: "Touch / Edge Mode"
                                font.pixelSize: 12; color: Token.color_ui_text
                            }
                            Rectangle {
                                readonly property bool on: (typeof Touch !== "undefined") && Touch !== null && Touch.touchMode
                                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                width: 40; height: 24; radius: 12
                                color: on ? Token.color_accent_primary : Token.color_ui_fillPressed
                                Rectangle {
                                    width: 18; height: 18; radius: 9
                                    anchors.verticalCenter: parent.verticalCenter
                                    x: parent.on ? parent.width - width - 3 : 3
                                    color: "#FFFFFF"
                                }
                            }
                            HoverHandler { cursorShape: Qt.PointingHandCursor }
                            TapHandler {
                                onTapped: if (typeof Touch !== "undefined" && Touch !== null) Touch.setTouchMode(!Touch.touchMode)
                            }
                        }
                        Item {
                            objectName: "hudTapesToggle"
                            width: parent.width - 20; height: 32
                            Text {
                                anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                                text: "Speed / altitude tapes"
                                font.pixelSize: 12; color: Token.color_ui_text
                            }
                            Rectangle {
                                readonly property bool on: Theme.hudTapes
                                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                width: 40; height: 24; radius: 12
                                color: on ? Token.color_accent_primary : Token.color_ui_fillPressed
                                Rectangle {
                                    width: 18; height: 18; radius: 9
                                    anchors.verticalCenter: parent.verticalCenter
                                    x: parent.on ? parent.width - width - 3 : 3
                                    color: "#FFFFFF"
                                }
                            }
                            HoverHandler { cursorShape: Qt.PointingHandCursor }
                            TapHandler {
                                onTapped: Theme.setHudTapes(!Theme.hudTapes)
                            }
                        }
                        Text {
                            topPadding: 6
                            text: "HUD Color"
                            font.pixelSize: 11; font.weight: Font.DemiBold
                            color: Token.color_text_muted
                        }
                        Row {                         // colour of the marks drawn over video
                            objectName: "hudSwatches"
                            spacing: 6
                            readonly property bool isPreset: {
                                for (var i = 0; i < Theme.hudPresets.length; i++)
                                    if (Theme.hudPresets[i].color === Theme.hudColor) return true
                                return false
                            }
                            Repeater {
                                model: Theme.hudPresets
                                delegate: Swatch {
                                    required property var modelData
                                    objectName: "hud_" + modelData.name
                                    fill: modelData.color
                                    selected: Theme.hudColor === modelData.color
                                    tip: modelData.name
                                    onClicked: Theme.setHudColor(modelData.color)
                                }
                            }
                            Swatch {                  // custom: shows the picked colour, or a + to open the picker
                                objectName: "hud_custom"
                                fill: parent.isPreset ? Token.color_ui_fill : Theme.hudColor
                                selected: !parent.isPreset
                                glyph: parent.isPreset ? "plus" : ""
                                tip: "Custom…"
                                onClicked: { menu.close(); hudColorDialog.selectedColor = Theme.hudColor; hudColorDialog.open() }
                            }
                        }
                    }
                    Item { width: menu.availableWidth; height: 11
                           Rectangle { anchors.centerIn: parent; width: parent.width - 16; height: 1; color: Token.color_ui_line } }
                    Item {                            // telemetry log row
                        visible: Telemetry.tlogPath !== ""
                        width: menu.availableWidth; height: 28
                        Text {
                            anchors.left: parent.left; anchors.leftMargin: 10
                            anchors.right: parent.right; anchors.rightMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            elide: Text.ElideMiddle
                            text: "Log: " + Telemetry.tlogPath
                            font.pixelSize: 10
                            color: Token.color_status_ok
                        }
                    }
                    Item {                            // about row
                        width: menu.availableWidth; height: 30
                        Text {
                            anchors.left: parent.left; anchors.leftMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            text: "Ghost Controller"
                            font.pixelSize: 12
                            color: Token.color_ui_textDim
                        }
                        Text {
                            anchors.right: parent.right; anchors.rightMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            text: "v" + AppInfo.version
                            font.pixelSize: 11
                            color: Token.color_ui_textDim
                        }
                    }
                }
            }
        }

        Rectangle { width: 1; height: 22; color: Token.color_ui_line; anchors.verticalCenter: parent.verticalCenter }
        ModeSelector { anchors.verticalCenter: parent.verticalCenter }

        Rectangle { width: 1; height: 22; color: Token.color_ui_line; anchors.verticalCenter: parent.verticalCenter }
        GpsIndicator { anchors.verticalCenter: parent.verticalCenter }

        Rectangle { width: 1; height: 22; color: Token.color_ui_line; anchors.verticalCenter: parent.verticalCenter }
        BatteryIndicator { anchors.verticalCenter: parent.verticalCenter }

        Rectangle {
            visible: typeof Vision !== "undefined" && Vision !== null
            width: 1; height: 22; color: Token.color_ui_line; anchors.verticalCenter: parent.verticalCenter
        }

        Rectangle {
            objectName: "visionTopPill"
            visible: typeof Vision !== "undefined" && Vision !== null
            anchors.verticalCenter: parent.verticalCenter
            height: 28; width: vTopRow.implicitWidth + 18; radius: 14
            readonly property string vm: (typeof Vision !== "undefined" && Vision !== null) ? Vision.visionMode : "off"
            readonly property bool eng: (typeof Vision !== "undefined" && Vision !== null) && Vision.engaged
            readonly property bool vConn: (typeof Vision !== "undefined" && Vision !== null) && Vision.connected
            color: eng ? Qt.alpha(Token.color_status_ok, 0.20)
                 : vm !== "off" ? Qt.alpha(Token.color_accent_primary, 0.18)
                 : Token.color_ui_fill
            border.width: 1
            border.color: eng ? Token.color_status_ok
                        : vm !== "off" ? Token.color_accent_primary
                        : Token.color_ui_line
            Row {
                id: vTopRow
                anchors.centerIn: parent
                spacing: 6
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    width: 6; height: 6; radius: 3
                    color: parent.parent.eng ? Token.color_status_ok
                         : parent.parent.vConn ? Token.color_status_ok
                         : Token.color_text_muted
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    readonly property string modeWord: parent.parent.vm === "person_track" ? "Track"
                                                     : parent.parent.vm === "depth" ? "Depth" : "Off"
                    readonly property string rosTag: parent.parent.vConn ? "ROS2 Live" : "ROS2"
                    text: root.compactTop ? (rosTag + " · " + modeWord) : (rosTag + " · Vision: " + modeWord)
                    font.pixelSize: 11; font.weight: Font.DemiBold
                    color: parent.parent.eng ? Token.color_status_ok
                         : parent.parent.vm !== "off" ? Token.color_accent_primary
                         : Token.color_ui_text
                }
                Rectangle {
                    visible: parent.parent.eng
                    anchors.verticalCenter: parent.verticalCenter
                    width: 44; height: 16; radius: 8; color: Token.color_status_ok
                    Text { anchors.centerIn: parent; text: "ACTIVE"; font.pixelSize: 8; font.weight: Font.Bold; color: "#161618" }
                }
            }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
            TapHandler {
                gesturePolicy: TapHandler.ReleaseWithinBounds
                onTapped: {
                    if (typeof Vision === "undefined" || Vision === null) return
                    var nxt = Vision.visionMode === "off" ? "person_track"
                            : Vision.visionMode === "person_track" ? "depth" : "off"
                    Vision.setVisionMode(nxt)
                }
            }
        }

        // RC Protection warning chip (only shown if PX4 COM_RC_IN_MODE allows MAVLink override)
        Rectangle {
            objectName: "rcWarnTopPill"
            visible: root.hasRc && RcMonitor.rcWarning
            anchors.verticalCenter: parent.verticalCenter
            height: 26; width: rcWarnRow.implicitWidth + 16; radius: 13
            color: Qt.alpha(Token.color_status_warn, 0.20)
            border.width: 1; border.color: Token.color_status_warn
            Row {
                id: rcWarnRow; anchors.centerIn: parent; spacing: 5
                Icon { name: "warning"; size: 12; color: Token.color_status_warn; anchors.verticalCenter: parent.verticalCenter }
                Text { text: root.compactTop ? "RC Guard" : "RC_IN_MODE≠0"; font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_status_warn; anchors.verticalCenter: parent.verticalCenter }
            }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
            TapHandler {
                gesturePolicy: TapHandler.ReleaseWithinBounds
                onTapped: if (root.hasRc) RcMonitor.setPanelOpen(true)
            }
        }
    }

    // ---- right cluster ----------------------------------------------------------------
    Row {
        anchors.right: parent.right
        anchors.rightMargin: root.compactTop ? 12 : 18
        anchors.verticalCenter: parent.verticalCenter
        spacing: root.compactTop ? 10 : 16

        // FLIGHT Timer
        Row {
            anchors.verticalCenter: parent.verticalCenter
            spacing: 6
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: 14; height: 14; radius: 7; color: "transparent"
                border.width: 1.6
                border.color: (root.linked && root.tm.armed)
                              ? (Token.theme === "light" ? Token.color_status_ok : "#C8FF00")
                              : Token.color_text_muted
            }
            Column {
                spacing: 0
                Text { text: "FLIGHT"; font.pixelSize: 9; font.weight: Font.Bold; color: Token.color_text_muted }
                Text {
                    text: Telemetry.flightTimeText
                    font.features: { "tnum": 1 }; font.pixelSize: 12; font.weight: Font.Bold
                    color: Token.color_ui_text
                }
            }
        }

        MessagesIndicator { anchors.verticalCenter: parent.verticalCenter }

        // Link endpoint quick chip (opens Connection dialog)
        Rectangle {
            objectName: "linkEndpointChip"
            visible: !root.compactTop
            anchors.verticalCenter: parent.verticalCenter
            height: 28; width: Math.min(148, leRow.implicitWidth + 18); radius: 14
            readonly property color dotCol: Link.status === "connected" ? Token.color_status_ok
                                          : Link.status === "retrying" ? Token.color_status_danger
                                          : Token.color_text_muted
            color: leHover.hovered ? Token.color_ui_fillHover : Qt.alpha(dotCol, 0.14)
            border.width: 1; border.color: Qt.alpha(dotCol, 0.42)
            Row {
                id: leRow; anchors.centerIn: parent; spacing: 6
                Rectangle { width: 6; height: 6; radius: 3; color: parent.parent.dotCol; anchors.verticalCenter: parent.verticalCenter }
                Text {
                    width: Math.min(implicitWidth, 114); elide: Text.ElideRight
                    text: Link.target !== "" ? Link.target.replace("/dev/", "") : (Link.config.mode ? Link.config.mode.toUpperCase() : "Auto")
                    font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_text
                }
            }
            HoverHandler { id: leHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.openLink() }
        }

        Column {
            anchors.verticalCenter: parent.verticalCenter
            spacing: 1
            Text {
                text: "Firmware"
                font.pixelSize: 10
                color: Token.color_text_muted
            }
            Text {
                text: root.linked && Vehicle.firmware !== "" ? Vehicle.firmware : "—"
                font.pixelSize: 12
                font.weight: Font.Bold
                color: Vehicle.firmware === "PX4" ? Token.color_accent_primary
                     : Vehicle.firmware === "ArduPilot" ? "#63E6E2" : Token.color_text_muted
            }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.openParams() }
        }

        Rectangle {                                    // ARM state pill (click → CONNECTION)
            id: pill
            objectName: "linkPill"
            anchors.verticalCenter: parent.verticalCenter
            HoverHandler { id: pillHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: root.openLink() }
            readonly property bool armed: root.linked && root.tm.armed
            readonly property bool notReady: root.linked && !armed && !Vehicle.healthReady
            readonly property color tone: !root.linked ? Token.color_text_muted
                                        : armed ? Token.color_status_warn
                                        : notReady ? Token.color_status_danger : Token.color_status_ok
            height: 30
            width: pillRow.implicitWidth + 26
            radius: height / 2
            color: Qt.alpha(tone, pillHover.hovered ? 0.26 : 0.16)
            Behavior on color { ColorAnimation { duration: Token.motion_fast } }
            Row {
                id: pillRow
                anchors.centerIn: parent
                spacing: 7
                Rectangle { width: 8; height: 8; radius: 4; color: pill.tone; anchors.verticalCenter: parent.verticalCenter }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: !root.linked ? (Link.status === "disconnected" ? "Disconnected" : "No Link") : pill.armed ? "Armed"
                          : pill.notReady ? "Not Ready" + (Vehicle.healthReason && Vehicle.healthReason !== "OK" ? " · " + Vehicle.healthReason : "")
                          : "Disarmed"
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                    color: pill.tone
                }
            }
        }
    }

    // Round colour swatch (iOS accent-colour picker style): ring when selected.
    component Swatch: Item {
        id: sw
        property color fill: "white"
        property bool selected: false
        property string glyph: ""
        property string tip: ""
        signal clicked()
        width: 22; height: 22
        Rectangle {                                   // selection ring
            anchors.centerIn: parent
            width: 22; height: 22; radius: 11
            color: "transparent"
            border.width: 2
            border.color: sw.selected ? Token.color_accent_primary : "transparent"
        }
        Rectangle {
            anchors.centerIn: parent
            width: sw.selected ? 14 : 18; height: width; radius: width / 2
            color: sw.fill
            border.width: 1
            border.color: Token.color_ui_lineStrong
            Behavior on width { NumberAnimation { duration: Token.motion_fast } }
            Icon { anchors.centerIn: parent; visible: sw.glyph !== ""; name: sw.glyph; size: 11; weight: 1.8
                   color: Token.color_ui_textDim }
        }
        HoverHandler { id: swHover; cursorShape: Qt.PointingHandCursor }
        TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: sw.clicked() }
    }

    ColorDialog {
        id: hudColorDialog
        title: "HUD Color"
        onAccepted: Theme.setHudColor(selectedColor.toString())
    }
}
