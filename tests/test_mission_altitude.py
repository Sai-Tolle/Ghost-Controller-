"""Verify mission takeoff & waypoint altitude editing and inheritance."""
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


def _find_textfield(obj):
    if "TextField" in obj.metaObject().className():
        return obj
    if hasattr(obj, "childItems"):
        for child in obj.childItems():
            r = _find_textfield(child)
            if r is not None:
                return r
    return None


def test_mission_takeoff_and_waypoint_altitude() -> None:
    with tempfile.TemporaryDirectory() as td:
        os.environ["HOME"] = td
        os.environ["XDG_CONFIG_HOME"] = str(Path(td) / "cfg")
        os.environ["XDG_DATA_HOME"] = str(Path(td) / "data")
        os.environ.pop("GH_MAP_SOURCE", None)
        os.environ.pop("GH_ENABLE_ZURICH_MAP", None)

        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent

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
        tok_comp = QQmlComponent(
            engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml"))))
        )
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
            root.setProperty("viewMode", "planner")
            app.processEvents()

            po = _find_obj(root, "plannerOverlay")
            wp_alt = _find_obj(po, "wpAltInput")
            _check(po is not None and wp_alt is not None, "Found plannerOverlay and wpAltInput")
            wp_tf = _find_textfield(wp_alt)
            _check(wp_tf is not None, "Found wpAlt TextField")

            # 1) Initial TAKEOFF defaults to 30m when vehicle/takeoffAlt is unset
            mission.addWaypointAt(47.398, 8.546)
            app.processEvents()
            _check(mission.waypoints[0]["command"] == "TAKEOFF", "First waypoint is TAKEOFF")
            _check(mission.waypoints[0]["alt"] == 30.0, f"Initial alt is 30.0: {mission.waypoints[0]}")
            _check(wp_tf.property("text") == "30", f"Field shows 30: {wp_tf.property('text')}")

            # 2) Typing 5 WITHOUT pressing Enter commits immediately and subsequent WP inherits 5m
            wp_tf.forceActiveFocus()
            app.processEvents()
            wp_tf.setProperty("text", "5")
            app.processEvents()
            _check(mission.waypoints[0]["alt"] == 5.0,
                   f"TAKEOFF alt updated to 5.0 while focused: {mission.waypoints[0]}")

            mission.addWaypointAt(47.399, 8.547)
            app.processEvents()
            _check(mission.waypoints[0]["alt"] == 5.0, "TAKEOFF remains 5.0 after adding WP2")
            _check(mission.waypoints[1]["alt"] == 5.0,
                   f"WP2 inherits 5.0 instead of defaulting to 30.0: {mission.waypoints[1]}")
            _check(wp_tf.property("text") == "5" and not wp_tf.property("activeFocus"),
                   "Field switches cleanly to WP2 without keeping stale focus")

            # 3) Edit WP2 to 12 WITHOUT pressing Enter, then click away (selectWaypoint(-1))
            wp_tf.forceActiveFocus()
            app.processEvents()
            wp_tf.setProperty("text", "12")
            app.processEvents()
            mission.selectWaypoint(-1)
            app.processEvents()
            _check(mission.waypoints[1]["alt"] == 12.0,
                   f"WP2 keeps 12.0 on deselect: {mission.waypoints[1]}")
            _check(not wp_tf.property("activeFocus"), "Field unfocused on deselect")

            # 4) Select WP1, edit to 7 WITHOUT pressing Enter, then uploadMission()
            mission.selectWaypoint(0)
            app.processEvents()
            _check(wp_tf.property("text") == "5", f"Selecting WP1 displays 5: {wp_tf.property('text')}")
            wp_tf.forceActiveFocus()
            app.processEvents()
            wp_tf.setProperty("text", "7")
            app.processEvents()
            po.uploadMission()
            app.processEvents()
            _check(mission.waypoints[0]["alt"] == 7.0,
                   f"WP1 keeps 7.0 when uploading without Enter: {mission.waypoints[0]}")
            _check(not wp_tf.property("activeFocus"), "Field unfocused on uploadMission()")

            # 5) LAND at 0m followed by another WAYPOINT inherits last positive altitude (12m)
            mission.addWaypointAt(47.400, 8.548)
            mission.setWaypointCommand(2, "LAND")
            mission.setWaypointAlt(2, 0.0)
            mission.addWaypointAt(47.401, 8.549)
            app.processEvents()
            _check(mission.waypoints[3]["alt"] == 12.0,
                   f"WP after LAND inherits last positive alt 12.0: {mission.waypoints[3]}")

            # 6) New mission honors Vehicle.takeoffAltitude when configured
            mission.clearMission()
            veh.setTakeoffAltitude(5.0)
            mission.addWaypointAt(47.398, 8.546)
            app.processEvents()
            _check(mission.waypoints[0]["alt"] == 5.0,
                   f"Fresh mission TAKEOFF uses Vehicle.takeoffAltitude=5.0: {mission.waypoints[0]}")
            _check(wp_tf.property("text") == "5", f"Field displays 5: {wp_tf.property('text')}")
        finally:
            del engine
            vid.shutdown()
            mp._osm._pool.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    test_mission_takeoff_and_waypoint_altitude()
    print("\nALL MISSION ALTITUDE TESTS PASSED")
