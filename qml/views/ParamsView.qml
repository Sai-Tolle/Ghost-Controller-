import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import "../components"

// Reusable Parameters view: renders either full-bleed inside Main.qml (edge /
// touchscreen / single-window mode) or inside desktop ParamsWindow.qml.
FocusScope {
    id: root
    objectName: "paramsView"
    focus: true

    signal closeRequested()
    signal openConnection()

    property bool activeHost: true
    readonly property var tm: Telemetry.telemetry
    readonly property bool linked: tm.connected
    readonly property bool armed: linked && tm.armed
    readonly property bool compact: width < 920
    property string editing: ""
    property string editError: ""
    property string toast: ""
    property bool toastOk: true

    function ensureLoaded() { if (linked) Params.ensureLoaded() }
    function say(text, ok) { toast = text; toastOk = ok !== false; toastTimer.restart() }
    Timer { id: toastTimer; interval: 5000; onTriggered: root.toast = "" }

    Component.onCompleted: ensureLoaded()
    onActiveHostChanged: if (activeHost) ensureLoaded()
    onLinkedChanged: if (activeHost) ensureLoaded()

    function beginEdit(name) { editing = name; editError = "" }
    function cancelEdit() {
        editing = ""
        editError = ""
        Qt.callLater(function() { root.forceActiveFocus() })
    }
    function commitEdit(name, text) {
        if (editing !== name) return
        var res = Params.stage(name, text)
        if (res.ok) {
            editing = ""
            editError = ""
            Qt.callLater(function() { root.forceActiveFocus() })
        } else {
            editError = res.error
        }
    }
    function focusSearch() { search.forceActiveFocus() }

    Keys.onEscapePressed: function(ev) {
        ev.accepted = true
        if (root.editing !== "") root.cancelEdit()
        else root.closeRequested()
    }

    Rectangle {
        anchors.fill: parent
        color: Token.color_base_surface
    }

    // ---- header -----------------------------------------------------------------------------------
    Rectangle {
        id: header
        anchors { left: parent.left; right: parent.right; top: parent.top }
        height: 56
        color: Token.color_hud_topbarBg
        Rectangle { anchors { left: parent.left; right: parent.right; bottom: parent.bottom } height: 1; color: Token.color_ui_line }

        Row {
            anchors.left: parent.left; anchors.leftMargin: root.compact ? 12 : 18
            anchors.verticalCenter: parent.verticalCenter
            spacing: root.compact ? 10 : 16
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Parameters"
                font.pixelSize: 13
                font.weight: Font.DemiBold; color: Token.color_ui_text
            }
            Rectangle { width: 1; height: 22; color: Token.color_ui_line; anchors.verticalCenter: parent.verticalCenter }
            Column {
                anchors.verticalCenter: parent.verticalCenter
                spacing: 2
                Text {
                    text: !root.linked ? "No Vehicle"
                          : (Vehicle.firmware !== "" ? Vehicle.firmware : "Vehicle") + (root.armed ? " · Armed" : " · Disarmed")
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                    color: !root.linked ? Token.color_text_muted : root.armed ? Token.color_status_warn : Token.color_status_ok
                }
                Text {
                    objectName: "paramsStatus"
                    text: Params.state === "loading" ? (Params.total > 0 ? "Loading " + Params.received + " / " + Params.total : "Requesting parameter list…")
                        : Params.count > 0 ? (Params.state === "partial" && Params.total > 0
                                              ? Params.received + " / " + Params.total + " parameters · incomplete"
                                              : Params.count + " parameters" + (Params.state === "partial" ? " · incomplete" : ""))
                        : Params.state === "error" ? Params.message : "Not loaded"
                    font.pixelSize: 13; font.weight: Font.DemiBold
                    color: Params.state === "error" || Params.state === "partial" ? Token.color_status_warn : Token.color_ui_text
                }
            }
        }
        Row {
            anchors.right: parent.right; anchors.rightMargin: root.compact ? 12 : 18
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            TextButton {
                objectName: "paramsRetryBtn"
                visible: Params.state === "partial"
                label: "Retry Missing"
                tone: "primary"
                enabled: root.linked && Params.available && Params.state !== "loading" && !Params.writing
                onClicked: Params.retryMissing()
            }
            TextButton {
                objectName: "paramsRefreshBtn"
                label: Params.state === "loading" ? "Loading…" : "Refresh"
                enabled: root.linked && Params.available && Params.state !== "loading" && !Params.writing
                onClicked: {
                    if (Params.pendingCount > 0) root.say("Refreshing keeps your " + Params.pendingCount + " staged edit(s)", true)
                    Params.refresh()
                }
            }
            TextButton { label: root.compact ? "Load" : "Load File…"; enabled: Params.count > 0 && !Params.writing; onClicked: importDialog.open() }
            TextButton { label: root.compact ? "Save" : "Save File…"; enabled: Params.count > 0; onClicked: exportDialog.open() }
        }
        Rectangle {                                       // load progress
            anchors { left: parent.left; bottom: parent.bottom }
            height: 2
            visible: Params.state === "loading" && Params.total > 0
            width: parent.width * (Params.total > 0 ? Params.received / Params.total : 0)
            color: Token.color_accent_primary
            Behavior on width { NumberAnimation { duration: 150 } }
        }
    }

    // ---- empty states -------------------------------------------------------------------------------
    Column {
        anchors.centerIn: parent
        spacing: 12
        visible: Params.count === 0
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: !Params.available ? "No MAVLink backend"
                : !root.linked ? "No vehicle link"
                : Params.state === "loading" ? "Loading parameters" : "No parameters loaded"
            font.pixelSize: 18
            font.weight: Font.DemiBold
            color: !root.linked ? Token.color_status_danger : Token.color_ui_text
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: !Params.available ? "Running in simulation — parameters need a real backend link."
                : !root.linked ? "Connect a vehicle to read and write its parameters."
                : Params.state === "loading" ? "This takes a few seconds over USB / UDP, longer over a telemetry radio."
                : Params.state === "error" ? Params.message : "Press REFRESH to read them from the vehicle."
            font.pixelSize: 12; color: Token.color_ui_textDim
        }
        TextButton {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: !root.linked && Params.available
            label: "Connection…"
            onClicked: root.openConnection()
        }
    }

    // ---- groups sidebar --------------------------------------------------------------------------------
    Rectangle {
        id: sidebar
        visible: Params.count > 0
        anchors { left: parent.left; top: header.bottom; bottom: footer.top }
        width: root.compact ? 148 : 196
        color: Qt.alpha(Token.color_ui_text, 0.03)
        Rectangle { anchors { right: parent.right; top: parent.top; bottom: parent.bottom } width: 1; color: Token.color_ui_line }
        Column {
            id: compBlock
            visible: Params.components.length > 1
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 8; rightMargin: 9 }
            spacing: 2
            Text {
                leftPadding: 10; topPadding: 2; bottomPadding: 2
                text: "Components"
                font.pixelSize: 10; font.weight: Font.DemiBold
                color: Token.color_text_muted
            }
            Rectangle {
                width: parent.width; height: 28; radius: 6
                color: Params.component === -1 ? Token.color_ui_accentSoft : (allCompHover.hovered ? Token.color_ui_fill : "transparent")
                Text { anchors.left: parent.left; anchors.leftMargin: 10; anchors.verticalCenter: parent.verticalCenter
                       text: "All Components"; font.pixelSize: 12; font.weight: Params.component === -1 ? Font.DemiBold : Font.Normal
                       color: Token.color_ui_text }
                Text { anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                       text: Params.count; font.pixelSize: 11; color: Token.color_ui_textDim }
                HoverHandler { id: allCompHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: if (Params.component !== -1) Params.setComponent(-1) }
            }
            Repeater {
                model: Params.components
                delegate: Rectangle {
                    required property var modelData
                    readonly property bool on: Params.component === modelData.id
                    width: compBlock.width; height: 26; radius: 6
                    color: on ? Token.color_ui_accentSoft : (cHover.hovered ? Token.color_ui_fill : "transparent")
                    Text { anchors.left: parent.left; anchors.leftMargin: 10; anchors.right: cCnt.left; anchors.rightMargin: 6
                           anchors.verticalCenter: parent.verticalCenter; elide: Text.ElideRight
                           text: modelData.label; font.pixelSize: 11; font.weight: on ? Font.DemiBold : Font.Normal
                           color: Token.color_ui_text }
                    Text { id: cCnt; anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                           text: modelData.count; font.pixelSize: 11; color: Token.color_ui_textDim }
                    HoverHandler { id: cHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: Params.setComponent(modelData.id) }
                }
            }
            Rectangle { width: parent.width; height: 1; color: Token.color_ui_line }
        }
        ListView {
            id: groupList
            anchors { left: parent.left; right: parent.right; bottom: parent.bottom; top: compBlock.visible ? compBlock.bottom : parent.top; margins: 8; rightMargin: 9 }
            clip: true
            spacing: 2
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
            header: Item {
                width: groupList.width; height: 34
                Rectangle {
                    anchors.fill: parent; anchors.bottomMargin: 2; radius: 6
                    color: Params.group === "" ? Token.color_ui_accentSoft : (allHover.hovered ? Token.color_ui_fill : "transparent")
                    Text { anchors.left: parent.left; anchors.leftMargin: 10; anchors.verticalCenter: parent.verticalCenter
                           text: "All"; font.pixelSize: 12; font.weight: Font.DemiBold
                           color: Token.color_ui_text }
                    Text { anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                           text: Params.count; font.pixelSize: 11; color: Token.color_ui_textDim }
                    HoverHandler { id: allHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: if (Params.group !== "") Params.setGroup(Params.group) }
                }
            }
            model: Params.groups
            delegate: Rectangle {
                required property var modelData
                readonly property bool on: Params.group === modelData.name
                width: groupList.width; height: 30; radius: 6
                color: on ? Token.color_ui_accentSoft : (gHover.hovered ? Token.color_ui_fill : "transparent")
                Text { anchors.left: parent.left; anchors.leftMargin: 10; anchors.verticalCenter: parent.verticalCenter
                       text: modelData.name; font.pixelSize: 12
                       color: Token.color_ui_text; font.weight: on ? Font.DemiBold : Font.Normal }
                Text { anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                       text: modelData.count; font.pixelSize: 11; color: Token.color_ui_textDim }
                HoverHandler { id: gHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: Params.setGroup(modelData.name) }
            }
        }
    }

    // ---- table --------------------------------------------------------------------------------------
    Item {
        id: main
        visible: Params.count > 0
        anchors { left: sidebar.right; right: parent.right; top: header.bottom; bottom: footer.top }

        Row {
            id: toolbar
            anchors { left: parent.left; top: parent.top; leftMargin: 14; topMargin: 10 }
            spacing: 10
            TextField {
                id: search
                objectName: "paramSearch"
                width: Math.min(300, Math.max(150, main.width - 260)); height: 34
                placeholderText: "Search parameters   (Ctrl+F)"
                placeholderTextColor: Token.color_text_disabled
                color: Token.color_ui_text
                font.pixelSize: 13
                leftPadding: 10
                selectByMouse: true
                Keys.onEscapePressed: function(ev) { ev.accepted = true; if (search.text !== "") search.text = ""; else root.closeRequested() }
                onTextChanged: searchDebounce.restart()
                background: Rectangle { radius: 8; color: Token.color_ui_fill; border.width: search.activeFocus ? 2 : 0
                                        border.color: Qt.alpha(Token.color_accent_primary, 0.8) }
                Timer { id: searchDebounce; interval: 120; onTriggered: Params.setFilter(search.text) }
            }
            TextButton {
                anchors.verticalCenter: parent.verticalCenter
                label: (root.compact ? "Modified" : "Modified Only") + (Params.pendingCount > 0 ? " · " + Params.pendingCount : "")
                tone: Params.modifiedOnly ? "primary" : "neutral"
                onClicked: Params.setModifiedOnly(!Params.modifiedOnly)
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: Params.shown + " shown"
                font.pixelSize: 11; color: Token.color_ui_textDim
            }
        }

        // column header
        Row {
            id: colHead
            anchors { left: parent.left; right: parent.right; top: toolbar.bottom; leftMargin: 14; rightMargin: 14; topMargin: 10 }
            height: 22
            readonly property real wName: root.compact ? 160 : 230
            readonly property real wValue: root.compact ? 100 : 150
            readonly property real wNew: root.compact ? 172 : 200
            readonly property real wType: root.compact ? 58 : 80
            Repeater {
                model: [{ t: "Name", w: colHead.wName }, { t: "Value", w: colHead.wValue },
                        { t: "New Value", w: colHead.wNew }, { t: "Type", w: colHead.wType }, { t: "Status", w: 160 }]
                delegate: Text {
                    required property var modelData
                    width: modelData.w; text: modelData.t
                    font.pixelSize: 11
                    font.weight: Font.DemiBold; color: Token.color_ui_textDim
                }
            }
        }
        Rectangle { anchors { left: parent.left; right: parent.right; top: colHead.bottom } height: 1; color: Token.color_ui_line }

        ListView {
            id: table
            objectName: "paramTable"
            anchors { left: parent.left; right: parent.right; top: colHead.bottom; bottom: parent.bottom; topMargin: 1 }
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            model: Params.model
            reuseItems: true
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
            delegate: Rectangle {
                id: rowItem
                required property int index
                required property string key
                required property int comp
                required property string name
                required property string value
                required property string ptype
                required property string pending
                required property bool modified
                required property string error
                readonly property bool isEditing: root.editing === key
                width: table.width; height: 38
                color: error !== "" ? Qt.alpha(Token.color_status_danger, 0.07)
                     : modified ? Qt.alpha(Token.color_status_warn, 0.07)
                     : rowHover.hovered ? Qt.alpha(Token.color_ui_text, 0.04)
                     : index % 2 ? Qt.alpha(Token.color_ui_text, 0.015) : "transparent"
                HoverHandler { id: rowHover }
                Rectangle { anchors { left: parent.left; top: parent.top; bottom: parent.bottom } width: 2
                            visible: rowItem.modified; color: rowItem.error !== "" ? Token.color_status_danger : Token.color_status_warn }
                Row {
                    anchors.left: parent.left; anchors.leftMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    Item {
                        width: colHead.wName; height: 28
                        anchors.verticalCenter: parent.verticalCenter
                        Row {
                            anchors.fill: parent
                            spacing: 6
                            Text {
                                width: Math.min(implicitWidth, colHead.wName - (compTag.visible ? compTag.width + 10 : 6))
                                elide: Text.ElideRight
                                anchors.verticalCenter: parent.verticalCenter
                                text: rowItem.name
                                font.pixelSize: 13; font.weight: Font.DemiBold
                                color: Token.color_ui_text
                            }
                            Rectangle {
                                id: compTag
                                visible: Params.components.length > 1
                                anchors.verticalCenter: parent.verticalCenter
                                width: compTagTxt.implicitWidth + 8; height: 16; radius: 4
                                color: Token.color_ui_fill
                                Text { id: compTagTxt; anchors.centerIn: parent; text: "#" + rowItem.comp
                                       font.pixelSize: 10; color: Token.color_ui_textDim }
                            }
                        }
                    }
                    Item {                                      // current value — click/tap to edit
                        width: colHead.wValue; height: 32
                        anchors.verticalCenter: parent.verticalCenter
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: rowItem.value
                            font.pixelSize: 13
                            color: rowItem.modified ? Token.color_ui_textDim : Token.color_ui_text
                            font.strikeout: rowItem.modified
                        }
                        HoverHandler { cursorShape: Qt.IBeamCursor }
                        TapHandler { onTapped: root.beginEdit(rowItem.key) }
                    }
                    Item {                                      // staged value / editor
                        width: colHead.wNew; height: 32
                        anchors.verticalCenter: parent.verticalCenter
                        Text {
                            visible: !rowItem.isEditing
                            anchors.verticalCenter: parent.verticalCenter
                            text: rowItem.modified ? rowItem.pending : "—"
                            font.pixelSize: 13
                            font.weight: rowItem.modified ? Font.Bold : Font.Normal
                            color: rowItem.modified ? Token.color_status_warn : Token.color_text_disabled
                        }
                        HoverHandler { enabled: !rowItem.isEditing; cursorShape: Qt.IBeamCursor }
                        TapHandler { enabled: !rowItem.isEditing; onTapped: root.beginEdit(rowItem.key) }
                        Row {
                            visible: rowItem.isEditing
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 4
                            TextField {
                                id: editor
                                objectName: "paramEditor"
                                anchors.verticalCenter: parent.verticalCenter
                                width: colHead.wNew - 64; height: 30
                                color: Token.color_ui_text
                                font.pixelSize: 13
                                leftPadding: 8
                                selectByMouse: true
                                inputMethodHints: Qt.ImhFormattedNumbersOnly
                                Connections {
                                    target: rowItem
                                    function onIsEditingChanged() {
                                        if (rowItem.isEditing) {
                                            editor.text = rowItem.modified ? rowItem.pending : rowItem.value
                                            Qt.callLater(function() {
                                                if (rowItem.isEditing) {
                                                    editor.forceActiveFocus()
                                                    editor.selectAll()
                                                }
                                            })
                                        }
                                    }
                                }
                                onAccepted: root.commitEdit(rowItem.key, text)
                                Keys.onReturnPressed: function(ev) { ev.accepted = true; root.commitEdit(rowItem.key, text) }
                                Keys.onEnterPressed: function(ev) { ev.accepted = true; root.commitEdit(rowItem.key, text) }
                                Keys.onEscapePressed: function(ev) { ev.accepted = true; root.cancelEdit() }
                                Keys.onTabPressed: function(ev) { ev.accepted = true; root.commitEdit(rowItem.key, text) }
                                background: Rectangle { radius: 5; color: Token.color_ui_fill; border.width: 1
                                                        border.color: root.editError !== "" ? Token.color_status_danger : Token.color_accent_primary }
                            }
                            Rectangle {
                                objectName: "paramStageBtn"
                                width: 28; height: 28; radius: 5
                                anchors.verticalCenter: parent.verticalCenter
                                color: stageHover.hovered ? Token.color_status_ok : Qt.alpha(Token.color_status_ok, 0.22)
                                border.width: 1; border.color: Token.color_status_ok
                                Text { anchors.centerIn: parent; text: "✓"; font.pixelSize: 13; font.weight: Font.Bold
                                       color: stageHover.hovered ? "#111111" : Token.color_status_ok }
                                HoverHandler { id: stageHover; cursorShape: Qt.PointingHandCursor }
                                TapHandler { onTapped: root.commitEdit(rowItem.key, editor.text) }
                            }
                            Rectangle {
                                objectName: "paramCancelBtn"
                                width: 28; height: 28; radius: 5
                                anchors.verticalCenter: parent.verticalCenter
                                color: cancelHover.hovered ? Token.color_ui_fill : Qt.alpha(Token.color_ui_text, 0.08)
                                border.width: 1; border.color: Token.color_ui_line
                                Text { anchors.centerIn: parent; text: "✕"; font.pixelSize: 12; color: Token.color_ui_text }
                                HoverHandler { id: cancelHover; cursorShape: Qt.PointingHandCursor }
                                TapHandler { onTapped: root.cancelEdit() }
                            }
                        }
                    }
                    Text {
                        width: colHead.wType
                        anchors.verticalCenter: parent.verticalCenter
                        text: rowItem.ptype
                        font.pixelSize: 11; color: Token.color_ui_textDim
                    }
                    Text {
                        width: Math.max(60, table.width - colHead.wName - colHead.wValue - colHead.wNew - colHead.wType - 60)
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        text: rowItem.isEditing && root.editError !== "" ? "⚠ " + root.editError
                            : rowItem.isEditing ? "Enter/✓ stage · Esc/✕"
                            : rowItem.error !== "" ? "⚠ " + rowItem.error
                            : rowItem.modified ? "staged" : ""
                        font.pixelSize: 11
                        color: (rowItem.isEditing && root.editError !== "") || rowItem.error !== "" ? Token.color_status_danger
                             : rowItem.isEditing ? Token.color_ui_textDim : Token.color_status_warn
                    }
                }
                Text {                                          // revert ×
                    visible: rowItem.modified && !Params.writing
                    anchors.right: parent.right; anchors.rightMargin: 16
                    anchors.verticalCenter: parent.verticalCenter
                    text: "↺"
                    font.pixelSize: 15; color: undoHover.hovered ? Token.color_ui_text : Token.color_ui_textDim
                    HoverHandler { id: undoHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: Params.unstage(rowItem.key) }
                    ToolTip.visible: undoHover.hovered
                    ToolTip.text: "Discard this edit"
                }
            }
        }
    }

    // ---- footer: staged edits + write ----------------------------------------------------------------------------
    Rectangle {
        id: footer
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 54
        color: Token.color_hud_topbarBg
        Rectangle { anchors { left: parent.left; right: parent.right; top: parent.top } height: 1; color: Token.color_ui_line }

        Column {
            anchors.left: parent.left; anchors.leftMargin: root.compact ? 12 : 18
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2
            Text {
                text: Params.writing ? "Writing " + Params.writeDone + " / " + Params.writeTotal
                    : Params.pendingCount > 0 ? Params.pendingCount + " staged edit" + (Params.pendingCount > 1 ? "s" : "")
                    : "No pending changes"
                font.pixelSize: 12; font.weight: Font.DemiBold
                color: Params.pendingCount > 0 || Params.writing ? Token.color_status_warn : Token.color_ui_textDim
            }
            Text {
                text: root.toast !== "" ? root.toast
                    : root.armed && Params.pendingCount > 0 ? "Vehicle is armed — writing is blocked until it is disarmed"
                    : Params.errorCount > 0 ? Params.errorCount + " edit(s) were not accepted — see Status"
                    : ""
                visible: text !== ""
                font.pixelSize: 11
                color: root.toast !== "" ? (root.toastOk ? Token.color_status_ok : Token.color_status_danger)
                     : root.armed && Params.pendingCount > 0 || Params.errorCount > 0 ? Token.color_status_danger
                     : Token.color_ui_textDim
            }
        }
        Row {
            anchors.right: parent.right; anchors.rightMargin: root.compact ? 12 : 18
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            TextButton { label: root.compact ? "Discard" : "Discard All"; enabled: Params.pendingCount > 0 && !Params.writing; onClicked: Params.discardAll() }
            TextButton {
                objectName: "paramsWriteBtn"
                label: Params.writing ? "Writing…" : (root.compact ? "Write " : "Write " + (Params.pendingCount > 0 ? Params.pendingCount + " " : "") + "To Vehicle")
                tone: "primary"
                width: root.compact ? 110 : 190
                enabled: Params.pendingCount > 0 && !Params.writing && root.linked && !root.armed
                onClicked: Params.writeAll()
            }
            TextButton { objectName: "paramsCloseBtn"; label: "Close"; onClicked: root.closeRequested() }
        }
    }

    Connections {
        target: Params
        function onWriteChanged() {
            if (!Params.writing && Params.writeTotal > 0)
                root.say(Params.writeOk + " of " + Params.writeTotal + " written and confirmed by the vehicle",
                         Params.writeOk === Params.writeTotal)
        }
    }

    // ---- files ------------------------------------------------------------------------------------------------------
    FileDialog {
        id: exportDialog
        fileMode: FileDialog.SaveFile
        defaultSuffix: "params"
        nameFilters: ["Parameter file (*.params *.param *.txt)"]
        onAccepted: {
            var r = Params.exportTo(selectedFile.toString())
            root.say(r.ok ? "Saved " + r.count + " parameters" : "⚠ " + r.error, r.ok)
        }
    }
    FileDialog {
        id: importDialog
        nameFilters: ["Parameter files (*.params *.param *.parm *.txt)", "All files (*)"]
        onAccepted: {
            var r = Params.importFrom(selectedFile.toString())
            if (!r.ok) { root.say("⚠ " + r.error, false); return }
            root.say(r.staged + " staged · " + r.unchanged + " already equal"
                     + (r.unknown ? " · " + r.unknown + " not on this vehicle" : "")
                     + (r.invalid ? " · " + r.invalid + " invalid" : "") + " — review, then Write", r.staged > 0)
            if (r.staged > 0) Params.setModifiedOnly(true)
        }
    }
}
