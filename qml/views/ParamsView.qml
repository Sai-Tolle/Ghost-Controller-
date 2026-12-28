import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "../components"

// Rich 3-pane Parameters Studio: displays human-readable parameter meanings,
// units, ranges, bitmask checkboxes, and all selectable enum options/descriptions.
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
    readonly property bool compact: width < 980
    property string selectedKey: ""
    property var selectedMeta: ({ found: false })
    property string editing: ""
    property string editError: ""
    property string toast: ""
    property bool toastOk: true
    property bool rebootPendingFeedback: false

    function ensureLoaded() { if (linked) Params.ensureLoaded() }
    function say(text, ok) { toast = text; toastOk = ok !== false; toastTimer.restart() }
    Timer { id: toastTimer; interval: 5000; onTriggered: root.toast = "" }

    function refreshSelectedMeta() {
        if (root.selectedKey !== "" && Params.count > 0) {
            root.selectedMeta = Params.describeParam(root.selectedKey)
            if (!root.selectedMeta.found) {
                root.selectedKey = ""
            }
        } else {
            root.selectedMeta = ({ found: false })
        }
    }

    function selectParam(key) {
        root.selectedKey = key
        root.editing = ""
        root.editError = ""
        refreshSelectedMeta()
    }

    function stageNumeric(key, numVal) {
        var res = Params.stage(key, String(numVal))
        if (res.ok) {
            root.editError = ""
            refreshSelectedMeta()
        } else {
            root.editError = res.error
        }
        return res
    }

    Component.onCompleted: ensureLoaded()
    onActiveHostChanged: if (activeHost) ensureLoaded()
    onLinkedChanged: if (activeHost) ensureLoaded()

    function beginEdit(name) { selectParam(name); editing = name; editError = "" }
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
            refreshSelectedMeta()
            Qt.callLater(function() { root.forceActiveFocus() })
        } else {
            editError = res.error
        }
    }
    function focusSearch() { search.forceActiveFocus() }

    Connections {
        target: Params
        function onViewChanged() { root.refreshSelectedMeta() }
        function onPendingChanged() { root.refreshSelectedMeta() }
        function onWriteChanged() {
            root.refreshSelectedMeta()
            if (!Params.writing && Params.writeTotal > 0)
                root.say(Params.writeOk + " of " + Params.writeTotal + " written and confirmed by the vehicle"
                         + (Params.rebootRecommended ? " — reboot recommended" : ""),
                         Params.writeOk === Params.writeTotal)
        }
    }

    Connections {
        target: Vehicle
        function onLastActionResultChanged() {
            if (!root.rebootPendingFeedback) return
            var act = Vehicle.lastActionResult
            if (!act || act.command !== "REBOOT") return
            root.rebootPendingFeedback = false
            var res = act.result || ({})
            if (res.error) root.say("⚠ " + res.error, false)
            else root.say(res.status || "Vehicle rebooting — waiting for reconnect", true)
        }
    }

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
                font.pixelSize: 15
                font.weight: Font.Bold; color: Token.color_ui_text
            }
            Rectangle { width: 1; height: 22; color: Token.color_ui_line; anchors.verticalCenter: parent.verticalCenter }
            Column {
                anchors.verticalCenter: parent.verticalCenter
                spacing: 2
                Text {
                    text: !root.linked ? "No Vehicle"
                          : (Vehicle.firmware !== "" ? Vehicle.firmware : "Vehicle") + (root.armed ? " · Armed" : " · Disarmed")
                    font.pixelSize: 11; font.weight: Font.DemiBold
                    color: !root.linked ? Token.color_text_muted : root.armed ? Token.color_status_warn : Token.color_status_ok
                }
                Text {
                    objectName: "paramsStatus"
                    text: Params.state === "loading" ? (Params.total > 0 ? "Loading " + Params.received + " / " + Params.total : "Requesting parameter list…")
                        : Params.count > 0 ? (Params.state === "partial" && Params.total > 0
                                              ? Params.received + " / " + Params.total + " parameters · incomplete"
                                              : Params.count + " parameters loaded" + (Params.state === "partial" ? " · incomplete" : ""))
                        : Params.state === "error" ? Params.message : "Not loaded"
                    font.pixelSize: 12; font.weight: Font.DemiBold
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
            TextButton { label: root.compact ? "Load" : "Import…"; enabled: Params.count > 0 && !Params.writing; onClicked: importDialog.open() }
            TextButton { label: root.compact ? "Save" : "Export…"; enabled: Params.count > 0; onClicked: exportDialog.open() }
        }
        Rectangle {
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
            font.pixelSize: 18; font.weight: Font.DemiBold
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

    // ---- PANE 1: groups sidebar ---------------------------------------------------------------------
    Rectangle {
        id: sidebar
        visible: Params.count > 0
        anchors { left: parent.left; top: header.bottom; bottom: footer.top }
        width: root.compact ? 168 : 226
        color: Qt.alpha(Token.color_ui_text, 0.03)
        Rectangle { anchors { right: parent.right; top: parent.top; bottom: parent.bottom } width: 1; color: Token.color_ui_line }

        Column {
            id: compBlock
            visible: Params.components.length > 1
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 8; rightMargin: 9 }
            spacing: 2
            Text {
                leftPadding: 10; topPadding: 2; bottomPadding: 2
                text: "COMPONENTS"
                font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted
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
            clip: true; spacing: 2
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
            header: Item {
                width: groupList.width; height: 36
                Rectangle {
                    anchors.fill: parent; anchors.bottomMargin: 2; radius: 7
                    color: Params.group === "" ? Token.color_ui_accentSoft : (allHover.hovered ? Token.color_ui_fill : "transparent")
                    Text { anchors.left: parent.left; anchors.leftMargin: 10; anchors.verticalCenter: parent.verticalCenter
                           text: "All Parameters"; font.pixelSize: 12; font.weight: Font.DemiBold; color: Token.color_ui_text }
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
                width: groupList.width; height: 32; radius: 7
                color: on ? Token.color_ui_accentSoft : (gHover.hovered ? Token.color_ui_fill : "transparent")
                Text {
                    anchors.left: parent.left; anchors.leftMargin: 10; anchors.right: gCnt.left; anchors.rightMargin: 6
                    anchors.verticalCenter: parent.verticalCenter; elide: Text.ElideRight
                    text: modelData.label || modelData.name
                    font.pixelSize: 12; font.weight: on ? Font.DemiBold : Font.Normal
                    color: Token.color_ui_text
                }
                Text { id: gCnt; anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                       text: modelData.count; font.pixelSize: 11; color: Token.color_ui_textDim }
                HoverHandler { id: gHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: Params.setGroup(modelData.name) }
            }
        }
    }

    // ---- PANE 2: Rich Decoded Parameter List -------------------------------------------------------
    Item {
        id: main
        visible: Params.count > 0
        anchors {
            left: sidebar.right
            right: inspectorPane.visible ? inspectorPane.left : parent.right
            top: header.bottom
            bottom: footer.top
        }

        Row {
            id: toolbar
            anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: 14; rightMargin: 14; topMargin: 10 }
            spacing: 10
            TextField {
                id: search
                objectName: "paramSearch"
                width: Math.min(340, Math.max(150, main.width - 260)); height: 34
                placeholderText: "Search by name or meaning (e.g. GPS, EKF2, RC)…"
                placeholderTextColor: Token.color_text_disabled
                color: Token.color_ui_text
                font.pixelSize: 12; leftPadding: 10; selectByMouse: true
                Keys.onEscapePressed: function(ev) { ev.accepted = true; if (search.text !== "") search.text = ""; else root.closeRequested() }
                onTextChanged: searchDebounce.restart()
                background: Rectangle {
                    radius: 8; color: Token.color_ui_fill
                    border.width: search.activeFocus ? 1.5 : 1
                    border.color: search.activeFocus ? Token.color_accent_primary : Token.color_ui_line
                }
                Timer { id: searchDebounce; interval: 120; onTriggered: Params.setFilter(search.text) }
            }
            TextButton {
                anchors.verticalCenter: parent.verticalCenter
                label: (root.compact ? "Staged" : "Staged Only") + (Params.pendingCount > 0 ? " (" + Params.pendingCount + ")" : "")
                tone: Params.modifiedOnly ? "primary" : "neutral"
                onClicked: Params.setModifiedOnly(!Params.modifiedOnly)
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: Params.shown + " shown"
                font.pixelSize: 11; color: Token.color_ui_textDim
            }
        }

        Rectangle {
            id: divLine
            anchors { left: parent.left; right: parent.right; top: toolbar.bottom; topMargin: 10 }
            height: 1; color: Token.color_ui_line
        }

        ListView {
            id: table
            objectName: "paramTable"
            anchors { left: parent.left; right: parent.right; top: divLine.bottom; bottom: parent.bottom; margins: 10; topMargin: 6 }
            clip: true
            spacing: 6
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
                required property string summary
                required property string controlBadge
                required property string decodedValue
                required property string decodedPending
                required property bool rebootReq

                readonly property bool selected: root.selectedKey === key
                readonly property bool isEditing: root.editing === key

                width: table.width
                height: isEditing ? 84 : 62
                radius: 10
                color: selected ? Token.color_ui_accentSoft
                     : error !== "" ? Qt.alpha(Token.color_status_danger, 0.09)
                     : modified ? Qt.alpha(Token.color_status_warn, 0.09)
                     : rowHover.hovered ? Token.color_ui_fillHover
                     : Token.color_ui_fill
                border.width: selected ? 1.5 : 1
                border.color: selected ? Token.color_accent_primary
                            : error !== "" ? Token.color_status_danger
                            : modified ? Qt.alpha(Token.color_status_warn, 0.55)
                            : Token.color_ui_line

                HoverHandler { id: rowHover; cursorShape: Qt.PointingHandCursor }
                TapHandler {
                    gesturePolicy: TapHandler.ReleaseWithinBounds
                    onTapped: root.selectParam(rowItem.key)
                    onDoubleTapped: root.beginEdit(rowItem.key)
                }

                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 14; spacing: 12

                    // Left: Name + option/range badge + reboot tag + plain-English summary
                    Column {
                        Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 3
                        Row {
                            spacing: 7
                            Text {
                                text: rowItem.name
                                font.family: "JetBrains Mono"; font.pixelSize: 13; font.weight: Font.Bold
                                color: Token.color_ui_text
                            }
                            Rectangle {
                                height: 18; width: bdLbl.implicitWidth + 12; radius: 5
                                color: Token.color_ui_accentSoft
                                Text { id: bdLbl; anchors.centerIn: parent; text: rowItem.controlBadge; font.pixelSize: 9; font.weight: Font.Bold; color: Token.color_accent_primary }
                            }
                            Rectangle {
                                visible: rowItem.rebootReq
                                height: 18; width: 48; radius: 5
                                color: Token.color_ui_warnSoft
                                Text { anchors.centerIn: parent; text: "Reboot"; font.pixelSize: 9; font.weight: Font.Bold; color: Token.color_status_warn }
                            }
                            Rectangle {
                                visible: Params.components.length > 1
                                height: 16; width: cTxt.implicitWidth + 8; radius: 4; color: Token.color_ui_glass
                                Text { id: cTxt; anchors.centerIn: parent; text: "#" + rowItem.comp; font.pixelSize: 9; color: Token.color_ui_textDim }
                            }
                        }
                        Text {
                            width: parent.width; elide: Text.ElideRight
                            text: rowItem.summary
                            font.pixelSize: 11; color: Token.color_ui_textDim
                        }
                        // Inline fallback text editor (preserved for double-click / test harness)
                        Row {
                            visible: rowItem.isEditing
                            spacing: 6
                            TextField {
                                id: editor
                                objectName: "paramEditor"
                                width: 140; height: 28
                                color: Token.color_ui_text; font.pixelSize: 12; leftPadding: 8; selectByMouse: true
                                inputMethodHints: Qt.ImhFormattedNumbersOnly
                                Connections {
                                    target: rowItem
                                    function onIsEditingChanged() {
                                        if (rowItem.isEditing) {
                                            editor.text = rowItem.modified ? rowItem.pending : rowItem.value
                                            Qt.callLater(function() { if (rowItem.isEditing) { editor.forceActiveFocus(); editor.selectAll() } })
                                        }
                                    }
                                }
                                onTextChanged: if (rowItem.isEditing) root.editError = ""
                                Keys.onReturnPressed: root.commitEdit(rowItem.key, text)
                                Keys.onEnterPressed: root.commitEdit(rowItem.key, text)
                                Keys.onEscapePressed: function(ev) { ev.accepted = true; root.cancelEdit() }
                                background: Rectangle {
                                    radius: 6; color: Token.color_base_surface
                                    border.width: 1.5; border.color: root.editError !== "" ? Token.color_status_danger : Token.color_accent_primary
                                }
                            }
                            TextButton { label: "Stage"; tone: "primary"; height: 28; width: 54; onClicked: root.commitEdit(rowItem.key, editor.text) }
                            TextButton { label: "Cancel"; height: 28; width: 56; onClicked: root.cancelEdit() }
                        }
                    }

                    // Right: Decoded value meaning + Staged diff (tap opens inspector + quick edit)
                    Item {
                        Layout.preferredWidth: 230
                        Layout.fillHeight: true
                        Column {
                            width: parent.width
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            Text {
                                anchors.right: parent.right
                                width: parent.width; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight
                                text: rowItem.decodedValue !== "" ? rowItem.decodedValue : rowItem.value
                                font.pixelSize: 12; font.weight: Font.DemiBold
                                color: rowItem.modified ? Token.color_text_muted : Token.color_ui_text
                                font.strikeout: rowItem.modified
                            }
                            Text {
                                visible: rowItem.modified
                                anchors.right: parent.right
                                width: parent.width; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight
                                text: "Staged: " + (rowItem.decodedPending !== "" ? rowItem.decodedPending : rowItem.pending)
                                font.pixelSize: 11; font.weight: Font.Bold; color: Token.color_status_warn
                            }
                            Text {
                                visible: rowItem.error !== ""
                                anchors.right: parent.right
                                width: parent.width; horizontalAlignment: Text.AlignRight; elide: Text.ElideRight
                                text: "⚠ " + rowItem.error
                                font.pixelSize: 10; color: Token.color_status_danger
                            }
                        }
                        HoverHandler { cursorShape: Qt.IBeamCursor }
                        TapHandler {
                            gesturePolicy: TapHandler.ReleaseWithinBounds
                            onTapped: root.beginEdit(rowItem.key)
                        }
                    }

                    TextButton {
                        visible: rowItem.modified && !Params.writing
                        Layout.preferredWidth: 28; Layout.preferredHeight: 28
                        label: "↺"; width: 28; height: 28
                        onClicked: { Params.unstage(rowItem.key); root.refreshSelectedMeta() }
                    }
                }
            }
        }
    }

    // ---- PANE 3: Rich Parameter Options & Meaning Inspector ----------------------------------------
    Rectangle {
        id: inspectorPane
        objectName: "paramInspector"
        visible: Params.count > 0 && !root.compact
        anchors { right: parent.right; top: header.bottom; bottom: footer.top }
        width: 392
        color: Qt.alpha(Token.color_ui_text, 0.025)
        Rectangle { anchors { left: parent.left; top: parent.top; bottom: parent.bottom } width: 1; color: Token.color_ui_line }

        Text {
            visible: !root.selectedMeta.found
            anchors.centerIn: parent; width: parent.width - 48
            horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap
            text: "Select any parameter row to inspect its meaning, valid options, bitmask flags, unit & range."
            font.pixelSize: 12; color: Token.color_text_muted
        }

        Flickable {
            visible: root.selectedMeta.found === true
            anchors.fill: parent; anchors.margins: 16
            contentHeight: inspCol.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            clip: true

            Column {
                id: inspCol
                width: parent.width
                spacing: 12

                // Title + MAVLink type + Revert
                Item {
                    width: parent.width; height: 28
                    Row {
                        anchors.verticalCenter: parent.verticalCenter; spacing: 8
                        Text {
                            text: root.selectedMeta.name || ""
                            font.family: "JetBrains Mono"; font.pixelSize: 15; font.weight: Font.Bold; color: Token.color_ui_text
                        }
                        Rectangle {
                            height: 20; width: tpLbl.implicitWidth + 12; radius: 6; color: Token.color_ui_accentSoft
                            Text { id: tpLbl; anchors.centerIn: parent; text: root.selectedMeta.ptype || ""; font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_accent_primary }
                        }
                    }
                    TextButton {
                        visible: Boolean(root.selectedMeta.modified) && !Params.writing
                        anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                        height: 26; width: 64; label: "Discard"; tone: "danger"
                        onClicked: { Params.unstage(root.selectedMeta.key); root.refreshSelectedMeta() }
                    }
                }

                // Explanation Card
                Rectangle {
                    width: parent.width; height: descCol.implicitHeight + 20; radius: 10
                    color: Token.color_ui_fill; border.width: 1; border.color: Token.color_ui_line
                    Column {
                        id: descCol
                        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 10; spacing: 4
                        Text { text: "WHAT THIS PARAMETER DOES"; font.pixelSize: 9; font.weight: Font.Bold; color: Token.color_text_muted }
                        Text {
                            width: parent.width; wrapMode: Text.WordWrap
                            text: root.selectedMeta.description || root.selectedMeta.summary || ""
                            font.pixelSize: 11; color: Token.color_ui_text
                        }
                        Text {
                            readonly property var defV: root.selectedMeta["default"]
                            text: (defV !== null && defV !== undefined ? ("Default: " + defV + "   ") : "")
                                + (root.selectedMeta.reboot ? "·  ⚠ Requires reboot after write" : "·  Safe to review before arming")
                            font.pixelSize: 10; font.weight: Font.DemiBold
                            color: root.selectedMeta.reboot ? Token.color_status_warn : Token.color_status_ok
                        }
                    }
                }

                // BITMASK OPTIONS (every bit labeled with checkbox!)
                Column {
                    visible: root.selectedMeta.control === "bitmask"
                    width: parent.width; spacing: 6
                    Text {
                        text: "CHANGEABLE FLAGS (BITMASK · VALUE = " + Math.round(Number(root.selectedMeta.activeNum || 0)) + ")"
                        font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted
                    }
                    Repeater {
                        model: root.selectedMeta.bits || []
                        delegate: Rectangle {
                            required property var modelData
                            readonly property int maskVal: Number(modelData.mask || 0)
                            readonly property int curInt: Math.round(Number(root.selectedMeta.activeNum || 0))
                            readonly property bool checked: (curInt & maskVal) === maskVal
                            width: parent.width; height: 50; radius: 9
                            color: checked ? Token.color_ui_okSoft : (bitHov.hovered ? Token.color_ui_fillHover : Token.color_ui_fill)
                            border.width: 1; border.color: checked ? Token.color_ui_okLine : Token.color_ui_line
                            RowLayout {
                                anchors.fill: parent; anchors.margins: 10; spacing: 10
                                Rectangle {
                                    Layout.preferredWidth: 18; Layout.preferredHeight: 18; radius: 5
                                    color: checked ? Token.color_status_ok : "transparent"
                                    border.width: 1.5; border.color: checked ? Token.color_status_ok : Token.color_text_muted
                                    Text { visible: checked; anchors.centerIn: parent; text: "✓"; font.pixelSize: 11; font.weight: Font.Bold; color: "#161618" }
                                }
                                Column {
                                    Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 1
                                    Text { width: parent.width; elide: Text.ElideRight; text: modelData.label; font.pixelSize: 11; font.weight: Font.DemiBold; color: Token.color_ui_text }
                                    Text { width: parent.width; elide: Text.ElideRight; text: modelData.desc; font.pixelSize: 9; color: Token.color_text_muted }
                                }
                                Text { text: "Bit " + modelData.bit + " (+" + maskVal + ")"; font.family: "JetBrains Mono"; font.pixelSize: 9; color: Token.color_ui_textDim }
                            }
                            HoverHandler { id: bitHov; cursorShape: Qt.PointingHandCursor }
                            TapHandler {
                                onTapped: {
                                    var nextVal = checked ? (curInt & ~maskVal) : (curInt | maskVal)
                                    root.stageNumeric(root.selectedMeta.key, nextVal)
                                }
                            }
                        }
                    }
                }

                // ENUM / BOOLEAN OPTIONS (shows ALL selectable values and what each means!)
                Column {
                    visible: root.selectedMeta.control === "enum" || root.selectedMeta.control === "bool"
                    width: parent.width; spacing: 6
                    Text {
                        text: "CHANGEABLE OPTIONS (CLICK ANY OPTION TO STAGE)"
                        font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted
                    }
                    Repeater {
                        model: root.selectedMeta.options || []
                        delegate: Rectangle {
                            required property var modelData
                            readonly property int optVal: Number(modelData.value)
                            readonly property bool isVehicleVal: Math.round(Number(root.selectedMeta.rawValue || 0)) === optVal
                            readonly property bool isTargetVal: Math.round(Number(root.selectedMeta.activeNum || 0)) === optVal
                            width: parent.width; height: optCol.implicitHeight + 16; radius: 9
                            color: isTargetVal ? (root.selectedMeta.modified ? Token.color_ui_warnSoft : Token.color_ui_okSoft)
                                 : (optHov.hovered ? Token.color_ui_fillHover : Token.color_ui_fill)
                            border.width: isTargetVal ? 1.5 : 1
                            border.color: isTargetVal ? (root.selectedMeta.modified ? Token.color_status_warn : Token.color_ui_okLine)
                                        : Token.color_ui_line
                            Column {
                                id: optCol
                                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 10; spacing: 2
                                Item {
                                    width: parent.width; height: 18
                                    Text {
                                        text: optVal + " — " + modelData.label
                                        width: parent.width - 76; elide: Text.ElideRight
                                        font.pixelSize: 11; font.weight: Font.Bold
                                        color: isTargetVal ? (root.selectedMeta.modified ? Token.color_status_warn : Token.color_status_ok) : Token.color_ui_text
                                    }
                                    Text {
                                        anchors.right: parent.right
                                        text: (isTargetVal && root.selectedMeta.modified) ? "STAGED"
                                            : isVehicleVal ? "CURRENT" : ""
                                        font.pixelSize: 9; font.weight: Font.Bold
                                        color: (isTargetVal && root.selectedMeta.modified) ? Token.color_status_warn : Token.color_status_ok
                                    }
                                }
                                Text {
                                    width: parent.width; wrapMode: Text.WordWrap
                                    text: modelData.desc || ""
                                    font.pixelSize: 10; color: Token.color_ui_textDim
                                }
                            }
                            HoverHandler { id: optHov; cursorShape: Qt.PointingHandCursor }
                            TapHandler { onTapped: root.stageNumeric(root.selectedMeta.key, optVal) }
                        }
                    }
                }

                // RANGE SLIDER + NUMERIC STEPPER
                Column {
                    visible: root.selectedMeta.control === "range" || root.selectedMeta.control === "number"
                    width: parent.width; spacing: 8
                    Text {
                        text: (root.selectedMeta.min !== null && root.selectedMeta.min !== undefined)
                              ? ("RANGE (" + root.selectedMeta.min + " to " + root.selectedMeta.max + " " + (root.selectedMeta.unit || "") + ")")
                              : ("VALUE (" + (root.selectedMeta.unit || root.selectedMeta.ptype || "") + ")")
                        font.pixelSize: 10; font.weight: Font.Bold; color: Token.color_text_muted
                    }
                    Slider {
                        visible: root.selectedMeta.min !== null && root.selectedMeta.min !== undefined
                              && root.selectedMeta.max !== null && root.selectedMeta.max !== undefined
                        width: parent.width
                        from: Number(root.selectedMeta.min || 0)
                        to: Number(root.selectedMeta.max || 100)
                        stepSize: Number(root.selectedMeta.step || 0.1)
                        value: Number(root.selectedMeta.activeNum || 0)
                        onMoved: {
                            var rounded = root.selectedMeta.integer ? Math.round(value) : Math.round(value * 1000) / 1000
                            root.stageNumeric(root.selectedMeta.key, rounded)
                        }
                    }
                    Row {
                        width: parent.width; spacing: 8
                        TextButton {
                            width: 36; height: 34; label: "−"
                            onClicked: {
                                var st = Number(root.selectedMeta.step || (root.selectedMeta.integer ? 1 : 0.1))
                                var nv = Number(root.selectedMeta.activeNum || 0) - st
                                var rounded = root.selectedMeta.integer ? Math.round(nv) : Math.round(nv * 1000) / 1000
                                root.stageNumeric(root.selectedMeta.key, rounded)
                            }
                        }
                        TextField {
                            id: inspInput
                            width: parent.width - 148; height: 34
                            text: root.selectedMeta.modified ? (root.selectedMeta.pending || "") : (root.selectedMeta.value || "")
                            color: Token.color_ui_text; font.pixelSize: 13; leftPadding: 10; selectByMouse: true
                            onAccepted: root.stageNumeric(root.selectedMeta.key, text.trim())
                            background: Rectangle { radius: 8; color: Token.color_ui_fill; border.width: 1; border.color: inspInput.activeFocus ? Token.color_accent_primary : Token.color_ui_line }
                        }
                        TextButton {
                            width: 60; height: 34; label: "Stage"; tone: "primary"
                            onClicked: root.stageNumeric(root.selectedMeta.key, inspInput.text.trim())
                        }
                        TextButton {
                            width: 36; height: 34; label: "+"
                            onClicked: {
                                var st = Number(root.selectedMeta.step || (root.selectedMeta.integer ? 1 : 0.1))
                                var nv = Number(root.selectedMeta.activeNum || 0) + st
                                var rounded = root.selectedMeta.integer ? Math.round(nv) : Math.round(nv * 1000) / 1000
                                root.stageNumeric(root.selectedMeta.key, rounded)
                            }
                        }
                    }
                }

                // Direct manual value override input (works for ALL types including Bitmask/Enum)
                Row {
                    visible: root.selectedMeta.control === "bitmask" || root.selectedMeta.control === "enum" || root.selectedMeta.control === "bool"
                    width: parent.width; spacing: 8
                    Text { anchors.verticalCenter: parent.verticalCenter; text: "Raw Value:"; font.pixelSize: 11; color: Token.color_ui_textDim }
                    TextField {
                        id: rawOverrideField
                        width: 110; height: 30
                        text: root.selectedMeta.modified ? (root.selectedMeta.pending || "") : (root.selectedMeta.value || "")
                        color: Token.color_ui_text; font.pixelSize: 12; leftPadding: 8; selectByMouse: true
                        onAccepted: root.stageNumeric(root.selectedMeta.key, text.trim())
                        background: Rectangle { radius: 7; color: Token.color_ui_fill; border.width: 1; border.color: Token.color_ui_line }
                    }
                    TextButton { height: 30; width: 58; label: "Stage"; onClicked: root.stageNumeric(root.selectedMeta.key, rawOverrideField.text.trim()) }
                }

                Text {
                    visible: root.editError !== ""
                    width: parent.width; wrapMode: Text.WordWrap
                    text: "⚠ " + root.editError
                    font.pixelSize: 11; color: Token.color_status_danger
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
            anchors.right: footerActions.left; anchors.rightMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2
            Text {
                width: parent.width; elide: Text.ElideRight
                text: Params.writing ? "Writing " + Params.writeDone + " / " + Params.writeTotal
                    : Params.pendingCount > 0 ? Params.pendingCount + " staged edit" + (Params.pendingCount > 1 ? "s" : "")
                    : Params.rebootRecommended ? "Reboot recommended to apply written parameters"
                    : "No pending changes"
                font.pixelSize: 12; font.weight: Font.DemiBold
                color: Params.pendingCount > 0 || Params.writing || Params.rebootRecommended ? Token.color_status_warn : Token.color_ui_textDim
            }
            Text {
                width: parent.width; elide: Text.ElideRight
                text: root.toast !== "" ? root.toast
                    : root.armed && Params.pendingCount > 0 ? "Vehicle is armed — writing is blocked until it is disarmed"
                    : Params.errorCount > 0 ? Params.errorCount + " edit(s) were not accepted — see row status"
                    : ""
                visible: text !== ""
                font.pixelSize: 11
                color: root.toast !== "" ? (root.toastOk ? Token.color_status_ok : Token.color_status_danger)
                     : root.armed && Params.pendingCount > 0 || Params.errorCount > 0 ? Token.color_status_danger
                     : Token.color_ui_textDim
            }
        }
        Row {
            id: footerActions
            anchors.right: parent.right; anchors.rightMargin: root.compact ? 12 : 18
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            TextButton { label: root.compact ? "Discard" : "Discard All"; enabled: Params.pendingCount > 0 && !Params.writing; onClicked: { Params.discardAll(); root.refreshSelectedMeta() } }
            TextButton {
                objectName: "paramsWriteBtn"
                label: Params.writing ? "Writing…" : (root.compact ? "Write " : "Write " + (Params.pendingCount > 0 ? Params.pendingCount + " " : "") + "To Vehicle")
                tone: "lime"
                width: root.compact ? 110 : 190
                enabled: Params.pendingCount > 0 && !Params.writing && root.linked && !root.armed
                onClicked: Params.writeAll()
            }
            TextButton {
                objectName: "paramsRebootBtn"
                icon: "power"
                label: root.compact ? "Reboot" : "Reboot Vehicle"
                tone: "danger"
                enabled: root.linked && !root.armed && !Params.writing && Vehicle.commandable
                onClicked: rebootConfirm.open()
            }
            TextButton { objectName: "paramsCloseBtn"; label: "Close"; onClicked: root.closeRequested() }
        }
    }

    // ---- reboot confirmation ----------------------------------------------------------------------------------------
    Popup {
        id: rebootConfirm
        objectName: "paramsRebootConfirmPopup"
        anchors.centerIn: Overlay.overlay
        modal: true
        padding: 18
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        Overlay.modal: Rectangle { color: Qt.rgba(0, 0, 0, 0.45) }
        background: Rectangle {
            radius: Token.dimension_radius_xl
            color: Token.color_ui_glassStrong
            border.width: 1; border.color: Token.color_ui_line
            SoftShadow { visible: true }
        }
        contentItem: Column {
            width: 340
            spacing: 14
            Row {
                spacing: 8
                Icon { name: "power"; size: 16; color: Token.color_status_danger; anchors.verticalCenter: parent.verticalCenter }
                Text { text: "Reboot Vehicle Autopilot?"; color: Token.color_ui_text; font.pixelSize: 14; font.weight: Font.Bold; anchors.verticalCenter: parent.verticalCenter }
            }
            Text {
                width: parent.width
                wrapMode: Text.WordWrap
                text: Params.pendingCount > 0
                    ? ("You have " + Params.pendingCount + " staged parameter edit(s) not yet written to the vehicle.\n\nRebooting now will leave unwritten staged changes unapplied and briefly drop the telemetry link.")
                    : "The flight controller will restart and parameters will reload automatically once the telemetry link reconnects."
                color: Params.pendingCount > 0 ? Token.color_status_warn : Token.color_ui_textDim
                font.pixelSize: 12
            }
            Row {
                spacing: 8
                anchors.right: parent.right
                TextButton { objectName: "paramsRebootCancelBtn"; label: "Cancel"; onClicked: rebootConfirm.close() }
                TextButton {
                    objectName: "paramsRebootConfirmBtn"
                    label: "Reboot Vehicle"
                    tone: "danger"
                    enabled: root.linked && !root.armed && !Params.writing && Vehicle.commandable
                    onClicked: {
                        rebootConfirm.close()
                        root.rebootPendingFeedback = true
                        Vehicle.reboot()
                        root.say("Sending reboot command…", true)
                    }
                }
            }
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
