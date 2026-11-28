"""Step 8 verification: Inline Mission Planner merged into MapScreen with a single shared
MapView, seamless Map Viewer <-> Planner toggling, Escape/Done navigation, and 800x480 fit."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


def _find_obj(root, name: str):
    if getattr(root, "objectName", lambda: "")() == name:
        return root
    for child in (root.children() if hasattr(root, "children") else []):
        r = _find_obj(child, name)
        if r is not None:
            return r
    if hasattr(root, "childItems"):
        for child in root.childItems():
            r = _find_obj(child, name)
            if r is not None:
                return r
    return None


def test_unified_map_planner_shell() -> None:
    with tempfile.TemporaryDirectory() as td:
        os.environ["HOME"] = td
        os.environ["XDG_CONFIG_HOME"] = str(Path(td) / "cfg")
        os.environ["XDG_DATA_HOME"] = str(Path(td) / "data")
        os.environ.pop("GH_MAP_SOURCE", None)
        os.environ.pop("GH_ENABLE_ZURICH_MAP", None)

        from PySide6.QtCore import QUrl, Qt
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
        from PySide6.QtTest import QTest

        from app.bridge.battery import BatteryController
        from app.bridge.camera import CameraController
        from app.bridge.datalake import DataLakeController
        from app.bridge.link import LinkController
        from app.bridge.mapbridge import MapController
        from app.bridge.mission import MissionController
        from app.bridge.params import ParamController
        from app.bridge.radiosystems import RadioSystems
        from app.bridge.telemetry import TelemetryController
        from app.bridge.theme import ThemeController
        from app.bridge.touch import TouchController
        from app.bridge.vehicle import VehicleController
        from app.video.controller import VideoController

        app = QGuiApplication.instance() or QGuiApplication([])
        lake = DataLakeController()
        tm = TelemetryController()
        tm.ingest_frame({
            "connected": True, "armed": False, "gps_fix": 3,
            "lat": 47.397742, "lon": 8.545594, "altitude": 0.0,
        })
        veh = VehicleController(None)
        mission = MissionController(None)
        mission.set_home(47.397742, 8.545594, source="gps")
        mp = MapController()
        vid = VideoController(data_lake=lake)
        lnk = LinkController(None)
        rad = RadioSystems(vid, lnk)
        par = ParamController(None)
        cam = CameraController(None)
        bat = BatteryController()
        touch = TouchController(app)

        engine = QQmlApplicationEngine()
        engine.addImportPath(str(ROOT / "qml"))
        tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml")))))
        tok = tok_comp.create()
        theme = ThemeController(tok, app)
        ctx = engine.rootContext()
        ctx.setContextProperty("AppInfo", {"version": "test", "build": "test", "headless": True})
        ctx.setContextProperty("Theme", theme)
        ctx.setContextProperty("Token", tok)
        ctx.setContextProperty("Telemetry", tm)
        ctx.setContextProperty("Vehicle", veh)
        ctx.setContextProperty("Battery", bat)
        ctx.setContextProperty("MapBridge", mp)
        ctx.setContextProperty("Mission", mission)
        ctx.setContextProperty("Video", vid)
        ctx.setContextProperty("DataLake", lake)
        ctx.setContextProperty("Link", lnk)
        ctx.setContextProperty("Radios", rad)
        ctx.setContextProperty("Params", par)
        ctx.setContextProperty("Camera", cam)
        ctx.setContextProperty("Touch", touch)
        engine.addImageProvider("video", vid.provider())
        engine.addImageProvider("video_pip", vid.pipProvider())

        try:
            engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "Main.qml")))
            _check(bool(engine.rootObjects()), "Main.qml loads cleanly")
            root = engine.rootObjects()[0]
            app.processEvents()

            # 1) Enter Map Viewer
            root.setProperty("viewMode", "map")
            app.processEvents()
            map_view = _find_obj(root, "mapView")
            planner_overlay = _find_obj(root, "plannerOverlay")
            planner_btn = _find_obj(root, "mapPlannerBtn")
            _check(map_view is not None and planner_overlay is not None and planner_btn is not None,
                   "Found single mapView, plannerOverlay, and mapPlannerBtn inside MapScreen")
            _check(not planner_overlay.property("visible") and planner_btn.property("visible"),
                   "Map Viewer shows mapPlannerBtn and hides plannerOverlay initially")

            # Pan & zoom map in Map Viewer
            map_view.setProperty("followVehicle", False)
            map_view.setProperty("centerLat", 12.9716)
            map_view.setProperty("centerLon", 77.5946)
            map_view.setProperty("zoom", 16)
            app.processEvents()
            map_ptr = id(map_view)

            # 2) Toggle inline Mission Planner directly on MapScreen
            map_screen = planner_overlay.parentItem()
            map_screen.setProperty("plannerMode", True)
            app.processEvents()
            _check(root.property("viewMode") == "planner", "Switching plannerMode syncs viewMode -> 'planner'")
            _check(planner_overlay.property("visible") is True, "plannerOverlay visible in plannerMode")
            _check(not planner_btn.property("visible"), "Map Viewer chrome hides cleanly when plannerMode active")
            _check(map_view.property("plannerMode") is True, "Shared MapView switches to plannerMode == true")
            _check(abs(float(map_view.property("centerLat")) - 12.9716) < 1e-6 and int(map_view.property("zoom")) == 16,
                   "Map pan & zoom preserved across Map Viewer -> Planner toggle")

            # Use Add Waypoint & Survey inside inline planner
            wp_tool = _find_obj(root, "toolWaypoint")
            _check(wp_tool is not None, "Found toolWaypoint inside inline planner")
            planner_overlay.setTool("waypoint")
            app.processEvents()
            _check(map_view.property("addWaypointArmed") is True, "Selecting waypoint tool arms shared MapView")

            planner_overlay.setTool("survey")
            planner_overlay.handleMapClick(12.9716, 77.5946)
            app.processEvents()
            _check(planner_overlay.property("contextKind") == "survey",
                   "Inline Survey tool opens survey CtxPanel cleanly")

            # 3) Click Done -> returns to Map Viewer on the EXACT same MapView!
            planner_overlay.doneRequested.emit()
            app.processEvents()
            _check(root.property("viewMode") == "map", "Done returns cleanly to viewMode == 'map'")
            _check(not planner_overlay.property("visible"), "plannerOverlay hides after Done")
            _check(_find_obj(root, "mapView") is map_view and id(_find_obj(root, "mapView")) == map_ptr,
                   "Exact same MapView instance preserved after Done")
            _check(abs(float(map_view.property("centerLat")) - 12.9716) < 1e-6 and int(map_view.property("zoom")) == 16,
                   "Map pan & zoom preserved returning to Map Viewer")

            # 4) Global Guided "Fly Here" renders gotoMarker cleanly on MapView
            tm.ingest_frame({
                "connected": True, "armed": True, "mode": "GUIDED", "gps_fix": 3,
                "lat": 12.9716, "lon": 77.5946, "altitude": 15.0,
            })
            app.processEvents()
            goto_marker = _find_obj(root, "gotoMarker")
            _check(goto_marker is not None and not goto_marker.property("visible"),
                   "gotoMarker initially hidden before tapping Fly Here")
            map_screen.setProperty("gotoArmed", True)
            app.processEvents()
            map_view.mapClicked.emit(12.9722, 77.5952)
            app.processEvents()
            _check(goto_marker.property("visible") is True and map_view.property("gotoTarget") is not None,
                   "gotoMarker becomes visible on MapView after Fly Here tap")
            _check(not map_screen.property("gotoArmed"), "gotoArmed disarms after Fly Here tap")
            tm.ingest_frame({
                "connected": True, "armed": True, "mode": "LOITER", "gps_fix": 3,
                "lat": 12.9718, "lon": 77.5948, "altitude": 15.0,
            })
            app.processEvents()
            _check(not goto_marker.property("visible"), "gotoMarker clears when leaving GUIDED mode")

            # Verify Mission Planner is removed from TopBar dropdown menu
            _check(_find_obj(root, "menu_planner") is None, "TopBar dropdown no longer contains Mission Planner")
            _check(_find_obj(root, "menu_params") is not None, "TopBar dropdown retains Parameters")

            # 5) Escape steps cleanly planner -> map -> flight
            root.setProperty("viewMode", "planner")
            app.processEvents()
            _check(map_screen.property("plannerMode") is True, "viewMode='planner' enables plannerMode")
            QTest.keyClick(root, Qt.Key_Escape)
            app.processEvents()
            _check(root.property("viewMode") == "map" and not map_screen.property("plannerMode"),
                   "First Escape returns planner -> map viewer")
            QTest.keyClick(root, Qt.Key_Escape)
            app.processEvents()
            _check(root.property("viewMode") == "flight", "Second Escape returns map -> flight")

            # 6) 800x480 Pi-5 edge screen layout fit
            root.setProperty("width", 800)
            root.setProperty("height", 480)
            root.setProperty("viewMode", "planner")
            app.processEvents()
            map_screen2 = _find_obj(root, "plannerOverlay").parentItem()
            _check(float(map_screen2.property("height")) == 480.0, "800x480 edge resolution renders inline planner")
        finally:
            vid.shutdown()
            mp._osm._pool.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    test_unified_map_planner_shell()
    print("\nALL STEP 8 UNIFIED MAP/PLANNER TESTS PASSED")
