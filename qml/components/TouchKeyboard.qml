import QtQuick
import QtQuick.Controls

// Pure-QML On-Screen Touch Keyboard & Numeric Keypad for edge devices (Pi 5,
// tablets, EGLFS kiosks) without physical keyboard/mouse.
// Auto-opens on TextField focus when Touch.touchMode is enabled, and remains
// 1-tap reachable via a floating ⌨ toggle pill whenever any field is focused.
Item {
    id: kb
    objectName: "touchKeyboard"
    anchors.fill: parent
    z: 95

    readonly property bool edgeTouchOn: (typeof Touch !== "undefined") && Touch !== null && Touch.touchMode
    readonly property Item _focusItem: Window.window ? Window.window.activeFocusItem : null
    property Item targetField: null
    property bool manualShow: false
    property bool manualHide: false
    property bool numericLayout: false
    property bool shifted: false
    property bool symbols: false

    readonly property bool panelVisible: targetField !== null
                                       && targetField.visible
                                       && (edgeTouchOn ? !manualHide : manualShow)

    function _isEditable(it) {
        return it !== null
               && it.visible === true
               && it.readOnly === false
               && typeof it.insert === "function"
    }

    function _prefersNumeric(it) {
        if (!it) return false
        var hints = it.inputMethodHints || 0
        if ((hints & (Qt.ImhFormattedNumbersOnly | Qt.ImhDigitsOnly)) !== 0) return true
        if (it.validator !== null && it.validator !== undefined) return true
        return it.objectName === "paramEditor"
    }

    on_FocusItemChanged: {
        if (_isEditable(_focusItem)) {
            if (targetField !== _focusItem) {
                targetField = _focusItem
                manualHide = false
                manualShow = false
                numericLayout = _prefersNumeric(_focusItem)
                shifted = false
                symbols = false
            }
        } else {
            targetField = null
            manualHide = false
            manualShow = false
        }
    }

    function pressChar(ch) {
        if (!targetField) return
        targetField.forceActiveFocus()
        if (typeof Touch !== "undefined") {
            Touch.sendKey(targetField, 0, ch)
        } else {
            if (targetField.selectionStart !== targetField.selectionEnd)
                targetField.remove(targetField.selectionStart, targetField.selectionEnd)
            targetField.insert(targetField.cursorPosition, ch)
        }
        if (shifted) shifted = false
    }

    function pressSpecial(qtKey) {
        if (!targetField) return
        targetField.forceActiveFocus()
        if (typeof Touch !== "undefined") {
            Touch.sendKey(targetField, qtKey, "")
        } else if (qtKey === Qt.Key_Backspace) {
            if (targetField.selectionStart !== targetField.selectionEnd)
                targetField.remove(targetField.selectionStart, targetField.selectionEnd)
            else if (targetField.cursorPosition > 0)
                targetField.remove(targetField.cursorPosition - 1, targetField.cursorPosition)
        }
    }

    function acceptInput() {
        pressSpecial(Qt.Key_Return)
        manualHide = true
        manualShow = false
    }

    function cancelInput() {
        pressSpecial(Qt.Key_Escape)
        manualHide = true
        manualShow = false
    }

    function clearField() {
        if (!targetField) return
        targetField.forceActiveFocus()
        targetField.text = ""
    }

    component KeyBtn: Rectangle {
        id: btn
        property string label: ""
        property string tone: "normal"   // normal | dim | primary | danger
        property int keyHeight: 38
        signal activated()
        height: keyHeight
        radius: 7
        color: pressArea.pressed ? Qt.alpha(Token.color_accent_primary, 0.35)
             : tone === "primary" ? Token.color_accent_primary
             : tone === "danger" ? Qt.alpha(Token.color_status_danger, 0.25)
             : tone === "dim" ? Token.color_ui_glassStrong
             : Token.color_ui_fill
        border.width: 1
        border.color: tone === "primary" ? Token.color_accent_primary
                    : tone === "danger" ? Token.color_status_danger
                    : Token.color_ui_line
        Text {
            anchors.centerIn: parent
            text: btn.label
            font.pixelSize: 13
            font.weight: btn.tone === "primary" ? Font.DemiBold : Font.Medium
            color: btn.tone === "primary" ? "#FFFFFF" : Token.color_ui_text
        }
        MouseArea {
            id: pressArea
            anchors.fill: parent
            onClicked: btn.activated()
        }
    }

    // ---- Floating toggle pill when field focused & keyboard collapsed --------
    Rectangle {
        id: kbdTogglePill
        objectName: "touchKeyboardToggle"
        visible: kb.targetField !== null && kb.targetField.visible && !kb.panelVisible
        anchors.right: parent.right; anchors.rightMargin: 16
        anchors.bottom: parent.bottom; anchors.bottomMargin: 16
        width: pillRow.implicitWidth + 24; height: 38; radius: 19
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_accent_primary
        SoftShadow {}
        Row {
            id: pillRow
            anchors.centerIn: parent
            spacing: 6
            Text { text: "⌨"; font.pixelSize: 15; color: Token.color_accent_primary; anchors.verticalCenter: parent.verticalCenter }
            Text { text: "Keypad"; font.pixelSize: 12; font.weight: Font.DemiBold; color: Token.color_ui_text; anchors.verticalCenter: parent.verticalCenter }
        }
        MouseArea {
            anchors.fill: parent
            onClicked: { kb.manualHide = false; kb.manualShow = true }
        }
    }

    // ---- Docked Touch Keyboard / Numeric Keypad ----------------------------
    Rectangle {
        id: deck
        objectName: "touchKeyboardDeck"
        visible: kb.panelVisible
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom; anchors.bottomMargin: 10
        width: kb.numericLayout
               ? Math.min(parent.width - 20, 340)
               : Math.min(parent.width - 16, 740)
        height: deckCol.implicitHeight + 20
        radius: Token.dimension_radius_lg
        color: Token.color_ui_glassStrong
        border.width: 1; border.color: Token.color_ui_line
        SoftShadow {}

        // Swallow taps on background panel cleanly without dropping focus
        MouseArea { anchors.fill: parent }

        Column {
            id: deckCol
            objectName: "touchKeyboardCol"
            anchors.fill: parent
            anchors.margins: 10
            spacing: 6

            // Header bar: live preview + Clear + Layout toggle + Cancel + Hide
            Row {
                objectName: "touchKeyboardHeader"
                width: parent.width
                spacing: 6
                Rectangle {
                    width: Math.max(40, parent.width - (kb.numericLayout ? 198 : 218))
                    height: 30; radius: 6
                    color: Token.color_ui_fill
                    border.width: 1; border.color: Token.color_ui_line
                    Text {
                        anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8
                        verticalAlignment: Text.AlignVCenter
                        elide: Text.ElideLeft
                        text: kb.targetField ? (kb.targetField.text !== "" ? kb.targetField.text : (kb.targetField.placeholderText || "")) : ""
                        font.pixelSize: 12
                        color: kb.targetField && kb.targetField.text !== "" ? Token.color_ui_text : Token.color_text_muted
                    }
                }
                KeyBtn {
                    width: 44; keyHeight: 30; label: "Clr"; tone: "dim"
                    onActivated: kb.clearField()
                }
                KeyBtn {
                    width: 48; keyHeight: 30
                    label: kb.numericLayout ? "ABC" : "123"
                    tone: "dim"
                    onActivated: kb.numericLayout = !kb.numericLayout
                }
                KeyBtn {
                    width: 48; keyHeight: 30; label: "Esc"; tone: "danger"
                    onActivated: kb.cancelInput()
                }
                KeyBtn {
                    width: kb.numericLayout ? 34 : 54; keyHeight: 30
                    label: kb.numericLayout ? "⌄" : "Hide"
                    tone: "dim"
                    onActivated: { kb.manualHide = true; kb.manualShow = false }
                }
            }

            // ---- Compact Numeric Keypad ------------------------------------
            Column {
                visible: kb.numericLayout
                width: parent.width
                spacing: 6
                Repeater {
                    model: [
                        ["7", "8", "9", "⌫"],
                        ["4", "5", "6", "-"],
                        ["1", "2", "3", "."],
                        ["0", "00", "✓ Done"]
                    ]
                    delegate: Row {
                        required property var modelData
                        width: parent.width
                        spacing: 6
                        readonly property int cols: modelData.length
                        Repeater {
                            model: modelData
                            delegate: KeyBtn {
                                required property var modelData
                                required property int index
                                readonly property bool isDone: modelData === "✓ Done"
                                readonly property real unitW: (parent.width - 18) / 4
                                width: isDone ? (unitW * 2 + 6) : unitW
                                label: modelData
                                tone: isDone ? "primary" : (modelData === "⌫" ? "dim" : "normal")
                                onActivated: {
                                    if (modelData === "⌫") kb.pressSpecial(Qt.Key_Backspace)
                                    else if (isDone) kb.acceptInput()
                                    else kb.pressChar(modelData)
                                }
                            }
                        }
                    }
                }
            }

            // ---- Full QWERTY / URL Keyboard --------------------------------
            Column {
                visible: !kb.numericLayout
                width: parent.width
                spacing: 5
                readonly property var rowsNormal: [
                    ["1","2","3","4","5","6","7","8","9","0"],
                    ["q","w","e","r","t","y","u","i","o","p"],
                    ["a","s","d","f","g","h","j","k","l"],
                    ["⇧","z","x","c","v","b","n","m","⌫"],
                    ["SYM",".", "/", ":", "Space", "-", "_", "Done"]
                ]
                readonly property var rowsSym: [
                    ["1","2","3","4","5","6","7","8","9","0"],
                    ["!","@","#","$","%","^","&","*","(",")"],
                    ["-","_","=","+","[","]","{","}","|"],
                    ["ABC",".",",",":",";","/","?","\\","⌫"],
                    ["ABC",".", "/", ":", "Space", "@", "~", "Done"]
                ]
                Repeater {
                    model: kb.symbols ? parent.rowsSym : parent.rowsNormal
                    delegate: Row {
                        required property var modelData
                        anchors.horizontalCenter: parent.horizontalCenter
                        spacing: 4
                        readonly property real baseW: Math.floor((parent.width - 36) / 10)
                        readonly property real rowTargetW: baseW * 10 + 36
                        readonly property real metaW: Math.max(44, Math.round(baseW * 1.2))
                        readonly property real doneW: Math.max(58, Math.round(baseW * 1.4))
                        readonly property real spaceW: Math.max(baseW, rowTargetW - 5 * baseW - metaW - doneW - 28)
                        Repeater {
                            model: modelData
                            delegate: KeyBtn {
                                required property var modelData
                                readonly property bool isSpace: modelData === "Space"
                                readonly property bool isDone: modelData === "Done"
                                readonly property bool isMeta: modelData === "⇧" || modelData === "⌫" || modelData === "SYM" || modelData === "ABC"
                                width: isSpace ? parent.spaceW
                                     : isDone ? parent.doneW
                                     : isMeta ? parent.metaW
                                     : parent.baseW
                                keyHeight: 34
                                label: (!isMeta && !isSpace && !isDone && kb.shifted) ? modelData.toUpperCase() : modelData
                                tone: isDone ? "primary" : (isMeta ? "dim" : "normal")
                                onActivated: {
                                    if (modelData === "⇧") kb.shifted = !kb.shifted
                                    else if (modelData === "SYM") kb.symbols = true
                                    else if (modelData === "ABC") kb.symbols = false
                                    else if (modelData === "⌫") kb.pressSpecial(Qt.Key_Backspace)
                                    else if (isDone) kb.acceptInput()
                                    else if (isSpace) kb.pressChar(" ")
                                    else kb.pressChar(kb.shifted ? modelData.toUpperCase() : modelData)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
