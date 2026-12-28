import QtQuick
import QtQuick.Controls
import "../components"

// QGC / Mission Planner-style top-bar Messages & Status dropdown.
// Shows active errors/warnings (auto-clearing when fixed) plus chronological
// history of previous errors, resolved conditions, and commands.
Item {
    id: root
    objectName: "messagesChip"
    readonly property var alerts: Telemetry.alerts || []
    readonly property var history: Telemetry.messageHistory || []
    readonly property int activeCount: Telemetry.activeAlertCount || 0
    readonly property int dangerCount: Telemetry.dangerCount || 0
    readonly property int warnCount: Telemetry.warnCount || 0
    readonly property string tone: dangerCount > 0 ? "bad" : warnCount > 0 ? "warn" : "ok"
    readonly property color accent: tone === "bad" ? Token.color_status_danger
                                  : tone === "warn" ? Token.color_status_warn
                                  : Token.color_status_ok
    property string historyFilter: "all"  // "all" | "errors" | "commands"
    readonly property var filteredHistory: {
        var out = []
        var f = historyFilter
        for (var i = 0; i < history.length; i++) {
            var item = history[i]
            if (f === "errors" && item.kind === "command") continue
            if (f === "commands" && item.kind !== "command") continue
            out.push(item)
        }
        return out
    }
    readonly property bool open: popup.opened

    implicitWidth: chip.width
    implicitHeight: 34

    Rectangle {
        id: chip
        height: 34
        width: row.implicitWidth + 22
        radius: Token.dimension_radius_md
        color: popup.opened ? Token.color_ui_fillPressed
             : root.activeCount > 0 ? Qt.alpha(root.accent, hover.hovered ? 0.24 : 0.16)
             : hover.hovered ? Token.color_ui_fill : "transparent"
        border.width: root.activeCount > 0 ? 1 : 0
        border.color: root.activeCount > 0 ? Qt.alpha(root.accent, 0.55) : "transparent"
        Behavior on color { ColorAnimation { duration: Token.motion_fast } }

        Row {
            id: row
            anchors.centerIn: parent
            spacing: 7
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                name: root.activeCount > 0 ? "warning" : "info"
                size: 14; weight: 1.7
                color: root.activeCount > 0 ? root.accent : Token.color_ui_textDim
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: root.dangerCount > 0 ? (root.dangerCount + (root.dangerCount === 1 ? " Error" : " Errors"))
                    : root.warnCount > 0 ? (root.warnCount + " Warn")
                    : "Messages"
                font.pixelSize: 12
                font.weight: Font.DemiBold
                color: root.activeCount > 0 ? root.accent : Token.color_ui_textDim
            }
            Rectangle {
                visible: root.activeCount > 0
                anchors.verticalCenter: parent.verticalCenter
                width: Math.max(18, cntTxt.implicitWidth + 10); height: 18; radius: 9
                color: root.accent
                Text {
                    id: cntTxt
                    anchors.centerIn: parent
                    text: String(root.activeCount)
                    font.features: { "tnum": 1 }
                    font.pixelSize: 10; font.weight: Font.Bold
                    color: root.tone === "bad" ? "#FFFFFF" : "#1C1C1E"
                }
            }
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                name: "chevron.down"; size: 11; weight: 1.6
                color: root.activeCount > 0 ? root.accent : Token.color_ui_textDim
                rotation: popup.opened ? 180 : 0
                Behavior on rotation { NumberAnimation { duration: Token.motion_fast; easing.type: Easing.OutCubic } }
            }
        }
    }
    HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
    TapHandler { gesturePolicy: TapHandler.ReleaseWithinBounds; onTapped: popup.opened ? popup.close() : popup.open() }

    Popup {
        id: popup
        objectName: "messagesPopup"
        x: root.width - width
        y: root.height + 8
        width: 430
        padding: 14
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        transformOrigin: Popup.TopRight
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Token.motion_fast; easing.type: Easing.OutCubic }
            NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: Token.motion_normal; easing.type: Easing.OutBack; easing.overshoot: 1.1 }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; from: 1; to: 0; duration: Token.motion_fast; easing.type: Easing.InCubic }
            NumberAnimation { property: "scale"; from: 1; to: 0.98; duration: Token.motion_fast }
        }
        background: Rectangle {
            radius: Token.dimension_radius_lg
            color: Token.color_ui_glassStrong
            border.width: 1
            border.color: Token.color_ui_line
            SoftShadow { visible: true }
        }

        contentItem: Column {
            spacing: 10

            // ---- Current Errors (clears automatically when fixed) ----
            Item {
                width: parent.width; height: 24
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "Current Errors"
                    font.pixelSize: 14; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
                Rectangle {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    width: curBadge.implicitWidth + 14; height: 20; radius: 10
                    color: Qt.alpha(root.accent, 0.18)
                    Text {
                        id: curBadge
                        anchors.centerIn: parent
                        text: root.activeCount === 0 ? "All Clear" : (root.activeCount + " Active")
                        font.pixelSize: 11; font.weight: Font.DemiBold
                        color: root.accent
                    }
                }
            }

            Rectangle {
                objectName: "currentErrorsClear"
                visible: root.activeCount === 0
                width: parent.width; height: 32; radius: Token.dimension_radius_md
                color: Qt.alpha(Token.color_status_ok, 0.10)
                border.width: 1; border.color: Qt.alpha(Token.color_status_ok, 0.25)
                Row {
                    anchors.left: parent.left; anchors.leftMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 8
                    Icon { anchors.verticalCenter: parent.verticalCenter; name: "checkmark"; size: 13; color: Token.color_status_ok }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        text: "No active errors — clears automatically when fixed"
                        font.pixelSize: 12
                        color: Token.color_status_ok
                    }
                }
            }

            ListView {
                id: activeList
                objectName: "currentErrorsList"
                visible: root.activeCount > 0
                width: parent.width
                height: Math.min(156, contentHeight)
                clip: true
                spacing: 6
                model: root.alerts
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool isDanger: modelData.level === "danger"
                    readonly property color rowAccent: isDanger ? Token.color_status_danger : Token.color_status_warn
                    width: activeList.width
                    height: activeTxt.implicitHeight + 14
                    radius: Token.dimension_radius_md
                    color: Qt.alpha(rowAccent, 0.14)
                    border.width: 1; border.color: Qt.alpha(rowAccent, 0.40)

                    Row {
                        anchors.fill: parent
                        anchors.leftMargin: 10; anchors.rightMargin: 8
                        spacing: 8
                        Rectangle {
                            width: 8; height: 8; radius: 4
                            anchors.verticalCenter: parent.verticalCenter
                            color: rowAccent
                        }
                        Text {
                            id: activeTxt
                            width: parent.width - 42
                            anchors.verticalCenter: parent.verticalCenter
                            wrapMode: Text.WordWrap
                            text: modelData.text || ""
                            font.pixelSize: 12; font.weight: Font.Medium
                            color: Token.color_ui_text
                        }
                        TextButton {
                            anchors.verticalCenter: parent.verticalCenter
                            width: 20; height: 20; label: "×"
                            onClicked: if (modelData.id !== undefined) Telemetry.retireAlert(modelData.id)
                        }
                    }
                }
            }

            Rectangle { width: parent.width; height: 1; color: Token.color_ui_line }

            // ---- History (Previous Errors + Commands) ----
            Item {
                width: parent.width; height: 28
                Text {
                    anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                    text: "History"
                    font.pixelSize: 14; font.weight: Font.DemiBold
                    color: Token.color_ui_text
                }
                Row {
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    spacing: 6
                    SegControl {
                        width: 210
                        options: [
                            { id: "all", label: "All" },
                            { id: "errors", label: "Errors" },
                            { id: "commands", label: "Cmds" }
                        ]
                        current: root.historyFilter
                        onPicked: function(id) { root.historyFilter = id }
                    }
                    TextButton {
                        objectName: "clearHistoryBtn"
                        height: 26; width: 52; label: "Clear"
                        onClicked: Telemetry.clearHistory()
                    }
                }
            }

            Item {
                width: parent.width
                height: 230
                Text {
                    visible: root.filteredHistory.length === 0
                    anchors.centerIn: parent
                    text: "No recorded errors or commands yet"
                    font.pixelSize: 12
                    color: Token.color_text_muted
                }
                ListView {
                    id: histList
                    objectName: "historyList"
                    visible: root.filteredHistory.length > 0
                    anchors.fill: parent
                    clip: true
                    spacing: 5
                    model: root.filteredHistory
                    delegate: Rectangle {
                        required property var modelData
                        readonly property bool isCmd: modelData.kind === "command"
                        readonly property bool isActive: Boolean(modelData.active)
                        readonly property bool isResolved: Boolean(modelData.resolved)
                        readonly property bool isDismissed: Boolean(modelData.dismissed)
                        readonly property string statusText: modelData.statusText || ""
                        readonly property color dotColor: isResolved ? Token.color_status_ok
                                                        : (!isActive && !isCmd) ? Token.color_text_muted
                                                        : modelData.level === "danger" ? Token.color_status_danger
                                                        : modelData.level === "warn" ? Token.color_status_warn
                                                        : Token.color_status_ok
                        width: histList.width
                        height: histCol.implicitHeight + 12
                        radius: Token.dimension_radius_sm
                        color: Token.color_ui_fill
                        border.width: 1; border.color: Token.color_ui_line

                        Row {
                            anchors.fill: parent
                            anchors.leftMargin: 10; anchors.rightMargin: 10
                            spacing: 8
                            Rectangle {
                                width: 7; height: 7; radius: 3.5
                                anchors.top: parent.top; anchors.topMargin: 11
                                color: dotColor
                            }
                            Column {
                                id: histCol
                                width: parent.width - 16
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 2
                                Text {
                                    width: parent.width
                                    wrapMode: Text.WordWrap
                                    text: modelData.text || ""
                                    font.pixelSize: 12
                                    font.weight: isActive ? Font.DemiBold : Font.Normal
                                    color: Token.color_ui_text
                                }
                                Row {
                                    spacing: 8
                                    Text {
                                        text: modelData.time || ""
                                        font.features: { "tnum": 1 }
                                        font.pixelSize: 10
                                        color: Token.color_text_muted
                                    }
                                    Text {
                                        text: isCmd ? "COMMAND"
                                            : isActive ? "ACTIVE"
                                            : isResolved ? ("FIXED " + (modelData.resolvedTime || ""))
                                            : statusText !== "" ? (statusText + (modelData.resolvedTime ? (" " + modelData.resolvedTime) : ""))
                                            : "LOG"
                                        font.pixelSize: 10; font.weight: Font.DemiBold
                                        color: isActive ? dotColor
                                             : isResolved ? Token.color_status_ok
                                             : Token.color_text_muted
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
