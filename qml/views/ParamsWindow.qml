import QtQuick
import "../components"

// PARAMETERS — movable desktop window wrapping ParamsView (drag it to a second
// monitor while flying). Edge / single-window mode embeds ParamsView directly
// inside Main.qml instead.
Window {
    id: win
    objectName: "paramsWindow"
    title: qsTr("Parameters")
    width: 1060
    height: 700
    minimumWidth: 720
    minimumHeight: 440
    color: Token.color_base_surface
    signal openConnection()

    property alias editing: view.editing
    property alias editError: view.editError
    property alias toast: view.toast
    property alias toastOk: view.toastOk

    function say(text, ok) { view.say(text, ok) }
    function beginEdit(name) { view.beginEdit(name) }
    function cancelEdit() { view.cancelEdit() }
    function commitEdit(name, text) { view.commitEdit(name, text) }

    Shortcut {
        sequence: "Escape"
        enabled: win.visible && view.editing === ""
        context: Qt.WindowShortcut
        onActivated: win.close()
    }
    Shortcut {
        sequence: "Ctrl+F"
        enabled: win.visible
        context: Qt.WindowShortcut
        onActivated: view.focusSearch()
    }

    ParamsView {
        id: view
        anchors.fill: parent
        activeHost: win.visible
        onCloseRequested: win.close()
        onOpenConnection: win.openConnection()
    }

    TouchKeyboard {}
}
