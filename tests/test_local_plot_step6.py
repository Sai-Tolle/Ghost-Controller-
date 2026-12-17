"""Step 6 verification: Local-NED trajectory plotter, GPS-denied Local Radar tap-to-Go-To,
TelemetryController.localTrack, and MissionSafety GPS-denied compatibility guard."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


def _find_obj(root, name: str):
    if hasattr(root, "objectName") and root.objectName() == name:
        return root
    for child in root.children() if hasattr(root, "children") else []:
        res = _find_obj(child, name)
        if res is not None:
            return res
    if hasattr(root, "childItems"):
        for child in root.childItems():
            res = _find_obj(child, name)
            if res is not None:
                return res
    return None


def test_local_track_bridge() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtGui import QGuiApplication
    from app.bridge.telemetry import TelemetryController

    _app = QGuiApplication.instance() or QGuiApplication([])
    tm = TelemetryController()
    _check(tm.localTrack == [], "initial localTrack empty")

    # Disconnected frame ignored
    tm.ingest_frame({"connected": False, "local_x": 1.0, "local_y": 2.0, "local_z": -1.0})
    _check(tm.localTrack == [], "disconnected frame not recorded in localTrack")

    # Connected FlowRange points recorded cleanly + jitter < 0.05m filtered
    tm.ingest_frame({"connected": True, "local_x": 0.0, "local_y": 0.0, "local_z": -2.0})
    tm.ingest_frame({"connected": True, "local_x": 0.01, "local_y": 0.02, "local_z": -2.0})
    _check(len(tm.localTrack) == 1, f"jitter <5cm suppressed (len={len(tm.localTrack)})")

    tm.ingest_frame({"connected": True, "local_x": 1.5, "local_y": -0.8, "local_z": -3.2})
    _check(len(tm.localTrack) == 2 and tm.localTrack[-1] == [1.5, -0.8, 3.2],
           f"localTrack stores [N, E, alt]: {tm.localTrack[-1]}")

    for i in range(620):
        tm.ingest_frame({"connected": True, "local_x": 2.0 + i * 0.1, "local_y": 0.0, "local_z": -3.0})
    _check(len(tm.localTrack) == 600, f"localTrack capped at 600 ({len(tm.localTrack)})")

    tm.clearLocalTrack()
    _check(tm.localTrack == [], "clearLocalTrack clears trajectory")


def test_mission_safety_gps_denied() -> None:
    sys.path.insert(0, str(ROOT / "backend"))
    from mavlink.mission_safety import MissionSafety
    from mavlink.command_worker import command_worker
    import queue

    class _State:
        def __init__(self, st):
            self._st = st

        def get(self):
            return dict(self._st)

    class _Preflight:
        def __init__(self, st):
            self.shared_state = _State(st)

        def run_preflight(self):
            return {"can_arm": True, "overall_status": "PASS", "checks": []}

    st_nogps = {"connected": True, "gps": {"fix_type": 0}, "nav": {"gps_ok": False, "local_pos_ok": True}}
    ms_nogps = MissionSafety(_Preflight(st_nogps))
    mission = [{"command": "WAYPOINT", "lat": 47.398, "lon": 8.546, "alt": 10.0}]
    res = ms_nogps.validate(mission)
    _check(not res["valid"], "MissionSafety rejects global mission without GPS")
    _check(any(i.get("reason") == "GPS_REQUIRED_FOR_GLOBAL_MISSION" for i in res["issues"]),
           f"MissionSafety issue explains GPS requirement: {res['issues']}")

    # Check command_worker surfaces helpful message in error string
    events = []

    class _Bus:
        def publish_sync(self, ev):
            events.append(ev)

    class _Uploader:
        def upload_mission(self, m):
            return {"success": True, "count": len(m)}

    q = queue.Queue()
    q.put({"type": "MISSION_UPLOAD", "data": {"mission": mission}})

    import threading
    t = threading.Thread(
        target=command_worker,
        args=(q, object(), _Bus(), _Uploader(), ms_nogps, object(), object(), object()),
        daemon=True,
    )
    t.start()
    import time
    t0 = time.monotonic()
    while not events and time.monotonic() - t0 < 2.0:
        time.sleep(0.02)
    _check(bool(events), "command_worker emitted MISSION_UPLOAD failure")
    err = events[0]["result"]["error"]
    _check("3D GPS fix" in err, f"command_worker error surfaces actionable guidance: {err!r}")

    st_gps = {"connected": True, "gps": {"fix_type": 3}, "nav": {"gps_ok": True}}
    ms_gps = MissionSafety(_Preflight(st_gps))
    res_gps = ms_gps.validate(mission)
    _check(res_gps["valid"] is True, "MissionSafety allows global mission with 3D GPS fix")


def test_qml_local_radar_integration() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        os.environ["HOME"] = td
        os.environ["XDG_CONFIG_HOME"] = str(tmp / "cfg")
        os.environ["XDG_DATA_HOME"] = str(tmp / "data")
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

        class _FakeRuntime:
            def __init__(self):
                self.submitted = []

            def subscribe(self, _fn):
                return None

            def submit(self, cmd_type, data=None):
                self.submitted.append((cmd_type, data or {}))
                return True

            def goto_local(self, north, east, alt):
                self.submitted.append(("GOTO_LOCAL", {"north": north, "east": east, "alt": alt}))
                return True

        app = QGuiApplication.instance() or QGuiApplication([])
        rt = _FakeRuntime()
        lake = DataLakeController()
        tm = TelemetryController()
        veh = VehicleController(rt)
        mission = MissionController(rt)
        map_ctl = MapController()
        touch = TouchController(app)
        video = VideoController(data_lake=lake)
        link = LinkController(None)

        engine = QQmlApplicationEngine()
        engine.addImportPath(str(ROOT / "qml"))
        tok_path = next((ROOT / "qml" / "theme").glob("*.qml"))
        tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(tok_path)))
        tok = tok_comp.create()
        theme = ThemeController(tok, app)
        ctx = engine.rootContext()
        ctx.setContextProperty("AppInfo", {"version": "test", "build": "test", "headless": True})
        ctx.setContextProperty("Theme", theme)
        ctx.setContextProperty("Token", tok)
        ctx.setContextProperty("Telemetry", tm)
        ctx.setContextProperty("Vehicle", veh)
        ctx.setContextProperty("Mission", mission)
        ctx.setContextProperty("MapBridge", map_ctl)
        ctx.setContextProperty("Touch", touch)
        ctx.setContextProperty("DataLake", lake)
        ctx.setContextProperty("Link", link)
        ctx.setContextProperty("Params", ParamController(None))
        ctx.setContextProperty("Video", video)
        ctx.setContextProperty("Camera", CameraController(None))
        ctx.setContextProperty("Battery", BatteryController())
        ctx.setContextProperty("Radios", RadioSystems(video, link))
        engine.addImageProvider("video", video.provider())

        engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "Main.qml")))
        _check(bool(engine.rootObjects()), "Main.qml loaded cleanly")
        root = engine.rootObjects()[0]
        root.setProperty("width", 800)
        root.setProperty("height", 480)
        root.setProperty("viewMode", "map")
        app.processEvents()

        plot = _find_obj(root, "localPositionPlot")
        prompt = _find_obj(root, "noGpsPrompt")
        goto_btn = _find_obj(root, "mapGotoBtn")
        toggle_btn = _find_obj(root, "localModeToggle")
        _check(plot is not None and prompt is not None and goto_btn is not None and toggle_btn is not None,
               "Found localPositionPlot, noGpsPrompt, mapGotoBtn, localModeToggle")

        # 1) Disconnected / no local_x -> No-GPS prompt stays visible, local radar hidden
        _check(not plot.property("visible") and prompt.property("visible"),
               "No-GPS prompt shown and Local Radar hidden when disconnected")

        # 2) Connected GPS-denied FlowRange -> Local Radar auto-activates!
        tm.ingest_frame({
            "connected": True,
            "armed": True,
            "mode": "GUIDED_NOGPS",
            "gps_fix": 0,
            "lat": None,
            "lon": None,
            "local_x": 1.2,
            "local_y": -0.4,
            "local_z": -3.0,
            "altitude": 3.0,
            "heading": 45.0,
            "nav_source": "FLOW+RNG",
            "flow_quality": 180,
            "local_pos_ok": True,
            "rangefinder_m": 2.95,
            "rangefinder_ok": True,
        })
        app.processEvents()
        _check(plot.property("visible") is True, "Local Radar auto-activates for GPS-denied FlowRange")
        _check(goto_btn.property("visible") is True, "Fly Here visible in GPS-denied Local Radar when armed")
        _check(not toggle_btn.property("visible"), "localModeToggle hidden when no global map available")

        # 3) Arm Go-To and click LocalPositionCanvas -> dispatches GOTO_LOCAL
        root_map_screen = plot.parentItem()
        root_map_screen.setProperty("gotoArmed", True)
        app.processEvents()
        plot.localClicked.emit(4.5, -2.0)
        app.processEvents()
        _check(not root_map_screen.property("gotoArmed"), "gotoArmed disarms after tap")
        _check(any(c[0] == "GOTO_LOCAL" for c in rt.submitted), f"GOTO_LOCAL submitted: {rt.submitted}")
        _check(plot.property("activeTarget") is not None, f"activeTarget reticle set: {plot.property('activeTarget')}")

        # 4) Zoom & recenter & clear
        z0 = float(plot.property("zoomRadiusM"))
        plot.zoomIn()
        _check(float(plot.property("zoomRadiusM")) < z0, "zoomIn shrinks zoomRadiusM")
        plot.zoomOut()
        _check(float(plot.property("zoomRadiusM")) > z0 * 0.7, "zoomOut restores zoomRadiusM")

        # 5) GPS available + FlowRange -> toggle button appears & switches between Global Map and Local Radar
        tm.ingest_frame({
            "connected": True,
            "armed": True,
            "mode": "GUIDED",
            "gps_fix": 3,
            "lat": 47.3977,
            "lon": 8.5456,
            "local_x": 2.0,
            "local_y": 1.0,
            "local_z": -3.0,
            "altitude": 3.0,
            "nav_source": "GPS+FLOW",
            "local_pos_ok": True,
        })
        app.processEvents()
        _check(toggle_btn.property("visible") is True, "localModeToggle visible when both GPS and local_x available")
        _check(not plot.property("visible"), "Defaults to Global Map when GPS fix present")
        root_map_screen.setProperty("preferLocalRadar", True)
        app.processEvents()
        _check(plot.property("visible") is True, "Switching preferLocalRadar shows Local Radar even with GPS")

        # 6) GPS signal lost mid-flight while Home is latched -> auto-switches to Local Radar
        root_map_screen.setProperty("preferLocalRadar", False)
        mission.set_home(47.3977, 8.5456, source="gps")
        tm.ingest_frame({
            "connected": True,
            "armed": True,
            "mode": "GUIDED_NOGPS",
            "gps_fix": 1,
            "lat": None,
            "lon": None,
            "local_x": 2.2,
            "local_y": 1.4,
            "local_z": -3.0,
            "altitude": 3.0,
            "nav_source": "FLOW+RNG",
            "local_pos_ok": True,
        })
        app.processEvents()
        _check(plot.property("visible") is True,
               "GPS loss mid-flight auto-switches to Local Radar even when Home is latched")


if __name__ == "__main__":
    test_local_track_bridge()
    test_mission_safety_gps_denied()
    test_qml_local_radar_integration()
    print("\nALL STEP 6 LOCAL PLOT & MISSION SAFETY TESTS PASSED")
