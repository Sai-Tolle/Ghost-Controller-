import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs

// Shared Offline Map configuration drawer: supports both georeferenced
// satellite image overlays and runtime offline tile packs (.pmtiles/.mbtiles/XYZ).
Rectangle {
    id: panel
    objectName: "offlineMapPanel"
    visible: false
    width: 300
    height: upCol.implicitHeight + 32
    radius: Token.dimension_radius_lg
    color: Token.color_ui_glassStrong
    border.width: 1
    border.color: Token.color_ui_line
    z: 20
    SoftShadow {}

    property var mapView: null
    property url pendingImage: ""
    property string uploadError: ""

    function openOverlayPicker() {
        visible = true
        imageFileDialog.open()
    }
    function openTileArchivePicker() {
        visible = true
        tileFileDialog.open()
    }

    Column {
        id: upCol
        anchors.fill: parent
        anchors.margins: 16
        spacing: 10

        PanelTitle { text: "Offline Map"; onClosed: panel.visible = false }

        // ---- Offline Tile Archive / XYZ Folder -------------------------------
        SectionLabel { text: "OFFLINE TILE PACK (.PMTILES / .MBTILES / XYZ)" }
        Text {
            width: parent.width
            elide: Text.ElideMiddle
            font.pixelSize: 11
            color: MapBridge.offlineActive ? Token.color_accent_primary : Token.color_text_muted
            text: MapBridge.offlineActive
                  ? ("Active: " + (MapBridge.offlineInfo.name || "offline"))
                  : "No offline tile pack loaded"
        }
        Row {
            width: parent.width
            spacing: 6
            TextButton {
                label: "Archive…"
                height: 28
                onClicked: tileFileDialog.open()
            }
            TextButton {
                label: "XYZ Folder…"
                height: 28
                onClicked: tileFolderDialog.open()
            }
            TextButton {
                visible: MapBridge.offlineActive
                label: "Clear"
                tone: "danger"
                height: 28
                onClicked: {
                    MapBridge.setTileSource("")
                    panel.uploadError = ""
                }
            }
        }
        TextButton {
            visible: MapBridge.offlineActive && MapBridge.offlineInfo.centerLat !== undefined
            width: parent.width
            height: 28
            label: "Jump to Tile Pack"
            onClicked: {
                if (panel.mapView) panel.mapView.centerOnOfflineSource()
            }
        }

        Rectangle { width: parent.width; height: 1; color: Token.color_ui_line }

        // ---- Satellite Image Overlay -----------------------------------------
        SectionLabel { text: "SATELLITE IMAGE OVERLAY" }
        TextButton {
            width: parent.width; height: 30
            label: panel.pendingImage.toString() !== ""
                   ? "Image selected ✓"
                   : (MapBridge.overlayActive ? (MapBridge.overlay.label || "Image loaded ✓") : "Choose Image…")
            onClicked: imageFileDialog.open()
        }
        GridLayout {
            width: parent.width
            columns: 2; columnSpacing: 8; rowSpacing: 8
            LabeledNumber { id: swLat; title: "SW lat"; Layout.fillWidth: true; value: MapBridge.overlayActive ? MapBridge.overlay.swLat : "" }
            LabeledNumber { id: swLon; title: "SW lon"; Layout.fillWidth: true; value: MapBridge.overlayActive ? MapBridge.overlay.swLon : "" }
            LabeledNumber { id: neLat; title: "NE lat"; Layout.fillWidth: true; value: MapBridge.overlayActive ? MapBridge.overlay.neLat : "" }
            LabeledNumber { id: neLon; title: "NE lon"; Layout.fillWidth: true; value: MapBridge.overlayActive ? MapBridge.overlay.neLon : "" }
        }
        Text {
            visible: panel.uploadError !== ""
            width: parent.width
            text: panel.uploadError
            wrapMode: Text.WordWrap
            font.pixelSize: 11
            color: Token.color_status_danger
        }
        Row {
            spacing: 8
            TextButton {
                label: "Save"; tone: "primary"; width: 88
                onClicked: {
                    var img = panel.pendingImage.toString() !== "" ? panel.pendingImage.toString()
                             : (MapBridge.overlayActive ? MapBridge.overlay.url : "")
                    if (img === "") { panel.uploadError = "Choose a map image first."; return }
                    var ok = MapBridge.setOverlayImage(img, swLat.value, swLon.value, neLat.value, neLon.value,
                                                       MapBridge.overlayActive ? MapBridge.overlay.label : "Custom Map")
                    if (!ok) {
                        panel.uploadError = "All 4 coordinates must be valid numbers and the image must exist."
                    } else {
                        panel.uploadError = ""
                        panel.pendingImage = ""
                        if (panel.mapView) panel.mapView.centerOnOverlay()
                        panel.visible = false
                    }
                }
            }
            TextButton {
                visible: MapBridge.overlayActive
                label: "Jump"
                onClicked: { if (panel.mapView) panel.mapView.centerOnOverlay() }
            }
            TextButton {
                visible: MapBridge.overlayActive
                label: "Clear"; tone: "danger"
                onClicked: {
                    MapBridge.setOverlayImage("", "", "", "", "", "")
                    panel.pendingImage = ""
                    panel.uploadError = ""
                    panel.visible = false
                }
            }
        }
    }

    FileDialog {
        id: imageFileDialog
        title: "Choose a satellite map image"
        nameFilters: ["Images (*.png *.jpg *.jpeg)"]
        onAccepted: {
            panel.pendingImage = selectedFile
            panel.uploadError = ""
        }
    }

    FileDialog {
        id: tileFileDialog
        title: "Choose an offline map archive"
        nameFilters: ["Offline maps (*.pmtiles *.mbtiles *.sqlite)"]
        onAccepted: {
            var ok = MapBridge.setTileSource(selectedFile.toString())
            if (!ok) {
                panel.uploadError = MapBridge.sourceError || "Could not load that offline map archive."
            } else {
                panel.uploadError = ""
                if (panel.mapView) panel.mapView.centerOnOfflineSource()
                panel.visible = false
            }
        }
    }

    FolderDialog {
        id: tileFolderDialog
        title: "Choose an XYZ tiles folder"
        onAccepted: {
            var ok = MapBridge.setTileSource(selectedFolder.toString())
            if (!ok) {
                panel.uploadError = MapBridge.sourceError || "Could not load that XYZ tile folder."
            } else {
                panel.uploadError = ""
                if (panel.mapView) panel.mapView.centerOnOfflineSource()
                panel.visible = false
            }
        }
    }
}
