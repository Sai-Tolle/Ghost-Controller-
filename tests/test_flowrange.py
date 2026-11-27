"""Step 4 verification: FlowRange (optical flow + downward rangefinder),
LOCAL_POSITION_NED, ESTIMATOR_STATUS, GPS-denied readiness, and QML nav UI."""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


class _FakeBus:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def publish_sync(self, ev: dict) -> None:
        self.events.append(ev)


class _FakeSharedState:
    def __init__(self) -> None:
        self.data: dict = {}

    def update(self, **kw) -> None:
        self.data.update(kw)

    def get(self) -> dict:
        return dict(self.data)


class _Noop:
    def handle_message(self, _msg) -> None:
        pass


class _FakeConn:
    def __init__(self, autopilot: str = "PX4") -> None:
        self._ap = autopilot

    def get_autopilot(self) -> str:
        return self._ap

    def is_vehicle_alive(self) -> bool:
        return True

    def is_vehicle_message(self, _msg) -> bool:
        return True


def _msg(msg_type: str, **fields):
    ns = SimpleNamespace(**fields)
    ns.get_type = lambda: msg_type
    return ns


def test_mode_and_readiness_rules() -> None:
    from mavlink import mode_manager as M
    from mavlink import telemetry_worker as TW

    _check(M.PX4_MODES["GUIDED"] == (12, 0), "PX4_MODES has native GUIDED (12, 0)")
    _check(M.PX4_MODES["GUIDED_NOGPS"] == (13, 0), "PX4_MODES has native GUIDED_NOGPS (13, 0)")
    _check(M.PX4_MODES["TRACEBACK"] == (14, 0), "PX4_MODES has native TRACEBACK (14, 0)")
    _check(M.decode_mode(13 << 16, "PX4") == "GUIDED_NOGPS", "decode_mode decodes 0x000D0000 as GUIDED_NOGPS")
    _check(M.decode_mode(14 << 16, "PX4") == "TRACEBACK", "decode_mode decodes 0x000E0000 as TRACEBACK")

    _check(TW.requires_gps("GUIDED", "PX4") is True, "GUIDED requires GPS")
    _check(TW.requires_gps("GUIDED_NOGPS", "PX4") is False, "GUIDED_NOGPS does not require GPS")
    _check(TW.requires_gps("TRACEBACK", "PX4") is False, "TRACEBACK does not require GPS")
    _check(TW.requires_local_pos("GUIDED_NOGPS", "PX4") is True, "GUIDED_NOGPS requires local position")
    _check(TW.requires_local_pos("TRACEBACK", "PX4") is True, "TRACEBACK requires local position")


def test_telemetry_worker_flowrange() -> None:
    from mavlink.telemetry_worker import telemetry_worker

    msg_q: queue.Queue = queue.Queue()
    state_q: queue.Queue = queue.Queue()
    health_q: queue.Queue = queue.Queue()
    out_q: queue.Queue = queue.Queue()
    bus = _FakeBus()
    ss = _FakeSharedState()

    t = threading.Thread(
        target=telemetry_worker,
        args=(msg_q, bus, state_q, health_q, ss, _Noop(), _Noop(), _Noop(), _Noop(), _Noop(), _Noop()),
        kwargs={"mav_conn": _FakeConn("PX4"), "out_queue": out_q},
        daemon=True,
    )
    t.start()

    # Connect in GUIDED_NOGPS without GPS, with FlowRange (OPTICAL_FLOW_RAD + DISTANCE_SENSOR + LOCAL_POSITION_NED)
    msg_q.put(_msg("HEARTBEAT", custom_mode=(13 << 16), base_mode=64))
    msg_q.put(_msg("GPS_RAW_INT", fix_type=0, satellites_visible=0, eph=65535, epv=65535, cog=65535, vel=65535))
    msg_q.put(_msg("OPTICAL_FLOW_RAD", quality=185, integration_time_us=10000, integrated_x=0.01, integrated_y=-0.02, distance=1.42))
    # Non-downward distance sensor should be ignored once downward (orientation=25) is present
    msg_q.put(_msg("DISTANCE_SENSOR", current_distance=142, min_distance=20, max_distance=1200, signal_quality=90, orientation=25))
    msg_q.put(_msg("DISTANCE_SENSOR", current_distance=500, min_distance=20, max_distance=1200, signal_quality=90, orientation=0))
    msg_q.put(_msg("LOCAL_POSITION_NED", x=2.5, y=-1.1, z=-1.45, vx=0.3, vy=0.4, vz=-0.1))
    msg_q.put(_msg("ESTIMATOR_STATUS", flags=(1 | 2 | 4 | 8 | 64), pos_horiz_accuracy=0.25, pos_vert_accuracy=0.15))
    time.sleep(0.15)
    deadline = time.monotonic() + 4.5
    latest_tm = None
    latest_health = None
    while time.monotonic() < deadline:
        msg_q.put(_msg("OPTICAL_FLOW_RAD", quality=185, integration_time_us=10000, integrated_x=0.01, integrated_y=-0.02, distance=1.42))
        msg_q.put(_msg("DISTANCE_SENSOR", current_distance=142, min_distance=20, max_distance=1200, signal_quality=90, orientation=25))
        msg_q.put(_msg("DISTANCE_SENSOR", current_distance=500, min_distance=20, max_distance=1200, signal_quality=90, orientation=0))
        msg_q.put(_msg("LOCAL_POSITION_NED", x=2.5, y=-1.1, z=-1.45, vx=0.3, vy=0.4, vz=-0.1))
        for ev in list(bus.events):
            if ev.get("type") == "telemetry" and ev.get("data"):
                latest_tm = ev["data"]
            elif ev.get("type") == "health":
                latest_health = ev["data"]
        if latest_tm and latest_tm.get("rangefinder") and latest_health and latest_health.get("ready"):
            break
        time.sleep(0.15)

    _check(latest_tm is not None, "telemetry published")
    _check(latest_tm["heartbeat"]["mode"] == "GUIDED_NOGPS", f"mode decoded: {latest_tm['heartbeat']['mode']}")
    _check(latest_tm["rangefinder"]["distance_m"] == 1.42, f"downward rangefinder prioritized (1.42m, not 5.0m): {latest_tm['rangefinder']}")
    _check(latest_tm["optical_flow"]["quality"] == 185, f"optical flow quality: {latest_tm['optical_flow']['quality']}")
    _check(latest_tm["local_position"] == {"x": 2.5, "y": -1.1, "z": -1.45, "alt": 1.45}, f"local NED stored: {latest_tm['local_position']}")
    _check(latest_tm["position"]["lat"] is None and latest_tm["position"]["alt"] == 1.45, f"GPS-denied alt fallback works: {latest_tm['position']}")
    _check(latest_tm["nav"]["source"] == "FLOW+RNG", f"nav source == FLOW+RNG ({latest_tm['nav']})")
    _check(latest_health is not None and latest_health["ready"] is True and latest_health["reason"] == "OK",
           f"GUIDED_NOGPS ready without GPS ({latest_health})")


def test_bridge_alerts_and_qml() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent

    from app.bridge.backend import BackendRuntimeSource
    from app.bridge.battery import BatteryController
    from app.bridge.camera import CameraController
    from app.bridge.datalake import DataLakeController
    from app.bridge.link import LinkController
    from app.bridge.mapbridge import MapController
    from app.bridge.mission import MissionController
    from app.bridge.params import ParamController
    from app.bridge.radiosystems import RadioSystems
    from app.bridge.telemetry import TelemetryController, derive_alerts
    from app.bridge.theme import ThemeController
    from app.bridge.touch import TouchController
    from app.bridge.vehicle import VehicleController
    from app.video.controller import VideoController

    app = QGuiApplication.instance() or QGuiApplication([])

    # Verify derive_alerts suppresses "gps-nofix" when FLOW+RNG active, but warns on weak flow when armed
    alerts_flow_ok = derive_alerts({
        "connected": True, "armed": True, "battery_pct": 80.0, "battery_warn": 30.0,
        "battery_crit": 15.0, "gps_fix": 0, "rssi": 0, "nav_source": "FLOW+RNG",
        "flow_quality": 180, "local_pos_ok": True,
    })
    _check(not any(a["id"] == "gps-nofix" for a in alerts_flow_ok),
           "derive_alerts suppresses noisy No-GPS banner during healthy FlowRange nav")

    alerts_flow_weak = derive_alerts({
        "connected": True, "armed": True, "battery_pct": 80.0, "battery_warn": 30.0,
        "battery_crit": 15.0, "gps_fix": 0, "rssi": 0, "nav_source": "FLOW+RNG",
        "flow_quality": 12, "local_pos_ok": True,
    })
    _check(any(a["id"] == "flow-weak" for a in alerts_flow_weak),
           "derive_alerts raises weak-optical-flow warning when armed & flow Q < 30")

    lake = DataLakeController()
    tm = TelemetryController(data_lake=lake)
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "GUIDED_NOGPS", "state": "ACTIVE",
        "speed": 0.5, "altitude": 1.45, "climb": 0.1, "heading": 90.0, "roll": 0.0, "pitch": 0.0,
        "gps_fix": 0, "sats": 0, "nav_source": "FLOW+RNG", "flow_quality": 185,
        "rangefinder_m": 1.42, "rangefinder_ok": True,
        "local_x": 2.5, "local_y": -1.1, "local_z": -1.45, "local_pos_ok": True,
        "ready": True, "health_reason": "OK", "health_message": "System ready",
    })
    _check(tm.telemetry["nav_source"] == "FLOW+RNG" and tm.telemetry["rangefinder_m"] == 1.42,
           "TelemetryController preserves FlowRange fields in telemetry frame")

    engine = QQmlApplicationEngine()
    tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml")))))
    tok = tok_comp.create()
    ctx = engine.rootContext()
    vid = VideoController(data_lake=lake)
    lnk = LinkController(None)
    refs = {
        "veh": VehicleController(None),
        "bat": BatteryController(),
        "mp": MapController(),
        "mis": MissionController(),
        "rad": RadioSystems(vid, lnk),
        "par": ParamController(None),
        "cam": CameraController(None),
        "thm": ThemeController(tok, app),
        "tch": TouchController(app),
    }
    ctx.setContextProperty("AppInfo", {"version": "test", "build": "test", "headless": True})
    ctx.setContextProperty("Telemetry", tm)
    ctx.setContextProperty("Vehicle", refs["veh"])
    ctx.setContextProperty("Battery", refs["bat"])
    ctx.setContextProperty("MapBridge", refs["mp"])
    ctx.setContextProperty("Mission", refs["mis"])
    ctx.setContextProperty("Video", vid)
    ctx.setContextProperty("DataLake", lake)
    ctx.setContextProperty("Link", lnk)
    ctx.setContextProperty("Radios", refs["rad"])
    ctx.setContextProperty("Params", refs["par"])
    ctx.setContextProperty("Camera", refs["cam"])
    ctx.setContextProperty("Token", tok)
    ctx.setContextProperty("Theme", refs["thm"])
    ctx.setContextProperty("Touch", refs["tch"])
    engine.addImageProvider("video", vid.provider())

    engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "Main.qml")))
    root = engine.rootObjects()[0]
    app.processEvents()
    gps_chip = root.findChild(QObject, "gpsChip")
    _check(gps_chip is not None, "GpsIndicator instantiated")
    _check(gps_chip.property("flowNavActive") is True and gps_chip.property("navSource") == "FLOW+RNG",
           "GpsIndicator switches to FLOW+RNG mode cleanly")
    _check(root.property("viewMode") == "flight", "Main.qml loaded cleanly")
    refs["mp"]._osm._pool.shutdown(wait=True, cancel_futures=True)
    if hasattr(vid, "stop"):
        vid.stop()
    del engine
    refs.clear()


if __name__ == "__main__":
    test_mode_and_readiness_rules()
    test_telemetry_worker_flowrange()
    test_bridge_alerts_and_qml()
    print("\nALL STEP 4 FLOWRANGE TESTS PASSED")
