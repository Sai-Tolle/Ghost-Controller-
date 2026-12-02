"""Step 5 verification: Native Guided, Guided No-GPS takeoff, single-shot Go-To
(global & local NED), body-frame Nudge, Hold, Traceback (Smart RTL), and UI."""
from __future__ import annotations

import math
import os
import sys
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


class _FakeMaster:
    target_system = 1
    target_component = 1


class _FakeConn:
    def __init__(self, autopilot: str = "PX4") -> None:
        self._ap = autopilot
        self.connected = True
        self.sent: list[tuple[str, tuple]] = []
        self._master = _FakeMaster()
        self.cmd_handler = None

    def get_autopilot(self) -> str:
        return self._ap

    def get_master(self):
        return self._master

    def send_mavlink(self, method: str, *args) -> bool:
        self.sent.append((method, args))
        # Auto-ACK command_long in unit tests cleanly
        if method == "command_long_send" and self.cmd_handler is not None:
            cmd_id = int(args[2])
            ack = SimpleNamespace(command=cmd_id, result=0)
            ack.get_type = lambda: "COMMAND_ACK"
            self.cmd_handler.handle_message(ack)
            # Update simulated mode / arm state on heartbeat when DO_SET_MODE / ARM
            if cmd_id == 176:  # MAV_CMD_DO_SET_MODE
                main_m = int(args[5])
                sub_m = int(args[6])
                cm = (main_m << 16) | (sub_m << 24) if self._ap == "PX4" else main_m
                hb = SimpleNamespace(custom_mode=cm, base_mode=(128 if self.cmd_handler._is_armed() else 0))
                hb.get_type = lambda: "HEARTBEAT"
                self.cmd_handler.handle_message(hb)
            elif cmd_id == 400:  # MAV_CMD_COMPONENT_ARM_DISARM
                arm_flag = 128 if int(args[4]) == 1 else 0
                cur_cm = self.cmd_handler.heartbeat_queue[-1].custom_mode if self.cmd_handler.heartbeat_queue else 0
                hb = SimpleNamespace(custom_mode=cur_cm, base_mode=arm_flag)
                hb.get_type = lambda: "HEARTBEAT"
                self.cmd_handler.handle_message(hb)
        return True


def _hb(custom_mode: int, armed: bool):
    m = SimpleNamespace(custom_mode=custom_mode, base_mode=(128 if armed else 0))
    m.get_type = lambda: "HEARTBEAT"
    return m


def _lpos(x: float, y: float, z: float):
    m = SimpleNamespace(x=x, y=y, z=z, vx=0.0, vy=0.0, vz=0.0)
    m.get_type = lambda: "LOCAL_POSITION_NED"
    return m


def _gpos(lat: float, lon: float, rel_alt_m: float):
    m = SimpleNamespace(lat=int(lat * 1e7), lon=int(lon * 1e7), relative_alt=int(rel_alt_m * 1000), alt=int((500 + rel_alt_m) * 1000))
    m.get_type = lambda: "GLOBAL_POSITION_INT"
    return m


def _gps(fix: int):
    m = SimpleNamespace(fix_type=fix)
    m.get_type = lambda: "GPS_RAW_INT"
    return m


def _att(yaw: float):
    m = SimpleNamespace(roll=0.0, pitch=0.0, yaw=yaw)
    m.get_type = lambda: "ATTITUDE"
    return m


def test_gps_denied_takeoff_and_nudge() -> None:
    from mavlink.commands import CommandHandler
    from mavlink.mode_manager import ModeRegistry

    conn = _FakeConn("PX4")
    reg = ModeRegistry(conn)
    ch = CommandHandler(conn, mode_registry=reg)
    conn.cmd_handler = ch

    # Booted disarmed in HOLD without GPS, FlowRange providing LOCAL_POSITION_NED
    ch.handle_message(_hb(3 << 24 | 4 << 16, armed=False))  # AUTO_LOITER / HOLD (4, 3)
    ch.handle_message(_gps(0))
    ch.handle_message(_lpos(1.0, 2.0, -0.05))
    ch.handle_message(_att(math.pi / 2))  # Facing East (+90 deg)

    res = ch.takeoff(3.0)
    _check("status" in res and "No-GPS takeoff" in res["status"], f"GPS-denied takeoff status: {res}")
    modes_sent = [a[5] for m, a in conn.sent if m == "command_long_send" and a[2] == 176]
    _check(modes_sent == [13], f"switched to GUIDED_NOGPS (13) before arm ({modes_sent})")
    armed_cmds = [a[4] for m, a in conn.sent if m == "command_long_send" and a[2] == 400]
    _check(armed_cmds == [1], "armed vehicle after GUIDED_NOGPS switch")
    local_sp = [a for m, a in conn.sent if m == "set_position_target_local_ned_send"]
    _check(len(local_sp) == 1, "sent single-shot SET_POSITION_TARGET_LOCAL_NED")
    _check(abs(local_sp[0][5] - 1.0) < 1e-5 and abs(local_sp[0][6] - 2.0) < 1e-5 and abs(local_sp[0][7] - (-3.05)) < 1e-4,
           f"single-shot takeoff target preserves X/Y & targets z0-3m: {local_sp[0][5:8]}")

    # Now airborne, facing East (yaw=pi/2) -> nudge forward 4m, right 1m, up 1m
    conn.sent.clear()
    ch.handle_message(_lpos(1.0, 2.0, -3.0))
    res_n = ch.nudge(forward_m=4.0, right_m=1.0, up_m=1.0)
    _check("status" in res_n, f"nudge succeeded: {res_n}")
    local_sp = [a for m, a in conn.sent if m == "set_position_target_local_ned_send"]
    # Facing East (pi/2): forward=+4 => dE=+4, dN=0; right=+1 => dN=-1, dE=0 -> N=0.0, E=6.0, D=-4.0
    _check(len(local_sp) == 1, "nudge sent 1 local NED target")
    nx, ny, nz = local_sp[0][5], local_sp[0][6], local_sp[0][7]
    _check(abs(nx - 0.0) < 1e-3 and abs(ny - 6.0) < 1e-3 and abs(nz - (-4.0)) < 1e-3,
           f"body->NED nudge transformed correctly for yaw=90deg: ({nx:.2f}, {ny:.2f}, {nz:.2f})")

    # Hold and RTL in GPS-denied PX4 should pick GUIDED_NOGPS and TRACEBACK
    conn.sent.clear()
    ch.handle_message(_hb(12 << 16, armed=True))
    res_h = ch.hold()
    _check("status" in res_h and ch._current_mode() == "GUIDED_NOGPS", f"Hold without GPS chose GUIDED_NOGPS: {res_h}")
    res_r = ch.rtl()
    _check("status" in res_r and ch._current_mode() == "TRACEBACK", f"RTL without GPS triggered TRACEBACK: {res_r}")


def test_global_guided_goto() -> None:
    from mavlink.commands import CommandHandler
    from mavlink.mode_manager import ModeRegistry

    conn = _FakeConn("PX4")
    ch = CommandHandler(conn, mode_registry=ModeRegistry(conn))
    conn.cmd_handler = ch

    # Reject without GPS
    ch.handle_message(_hb(13 << 16, armed=True))
    ch.handle_message(_gps(0))
    res_nogps = ch.goto_global(47.398, 8.546, 15.0)
    _check("error" in res_nogps, f"goto_global blocked without GPS: {res_nogps}")

    # Succeed with GPS: switches to GUIDED (12) and sends SET_POSITION_TARGET_GLOBAL_INT
    conn.sent.clear()
    ch.handle_message(_gps(3))
    ch.handle_message(_gpos(47.3977, 8.5455, 10.0))
    res_ok = ch.goto_global(47.3985, 8.5465, 20.0)
    _check("status" in res_ok, f"goto_global succeeded with GPS: {res_ok}")
    _check(ch._current_mode() == "GUIDED", "switched to PX4 GUIDED (12)")
    gsp = [a for m, a in conn.sent if m == "set_position_target_global_int_send"]
    _check(len(gsp) == 1 and gsp[0][3] == 6 and gsp[0][4] == 0x0DF8,
           f"sent SET_POSITION_TARGET_GLOBAL_INT frame=6 mask=0x0DF8 ({gsp[0]})")


def test_qml_step5_controls() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QObject, QUrl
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
    tm = TelemetryController(data_lake=lake)
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "GUIDED", "state": "FLYING",
        "lat": 47.3977, "lon": 8.5455, "altitude": 10.0, "gps_fix": 3, "sats": 10,
        "nav_source": "GPS", "local_pos_ok": True, "local_x": 0.0, "local_y": 0.0, "local_z": -10.0,
    })

    engine = QQmlApplicationEngine()
    tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml")))))
    tok = tok_comp.create()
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
    ctx = engine.rootContext()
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
    tb_btn = root.findChild(QObject, "tracebackBtn")
    _check(tb_btn is not None, "FlightView has tracebackBtn")
    _check(tb_btn.property("visible") is False,
           "tracebackBtn hidden when firmware has not advertised TRACEBACK/SMART_RTL")
    refs["veh"]._on_event({
        "type": "modes",
        "modes": [
            {"id": "LOITER", "label": "Loiter", "group": "AUTO", "color": "lime"},
            {"id": "TRACEBACK", "label": "Traceback", "group": "AUTO", "color": "warn"},
        ],
    })
    refs["veh"]._drain_events()
    app.processEvents()
    _check(refs["veh"].tracebackAvailable is True and tb_btn.property("visible") is True,
           "tracebackBtn visible when firmware advertises TRACEBACK")
    refs["veh"]._on_event({
        "type": "modes",
        "modes": [{"id": "LOITER", "label": "Loiter", "group": "AUTO", "color": "lime"}],
    })
    refs["veh"]._drain_events()
    app.processEvents()
    _check(refs["veh"].tracebackAvailable is False and tb_btn.property("visible") is False,
           "tracebackBtn hides again when TRACEBACK absent")
    refs["veh"]._on_event({
        "type": "modes",
        "modes": [{"id": "SMART_RTL", "label": "Smart RTL", "group": "AUTO", "color": "warn"}],
    })
    refs["veh"]._drain_events()
    app.processEvents()
    _check(refs["veh"].tracebackAvailable is True and tb_btn.property("visible") is True,
           "tracebackBtn visible when ArduPilot advertises SMART_RTL")
    _check(root.findChild(QObject, "holdBtn") is not None, "FlightView has holdBtn")
    nudge_btn = root.findChild(QObject, "nudgeToggleBtn")
    _check(nudge_btn is not None and nudge_btn.property("visible") is True,
           "nudgeToggleBtn visible when armed in GUIDED mode")
    _check(root.findChild(QObject, "nudgePad") is not None, "FlightView has nudgePad")
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "LOITER", "state": "FLYING",
        "lat": 47.3977, "lon": 8.5455, "altitude": 10.0, "gps_fix": 3, "sats": 10,
        "nav_source": "GPS", "local_pos_ok": True, "local_x": 0.0, "local_y": 0.0, "local_z": -10.0,
    })
    app.processEvents()
    _check(nudge_btn.property("visible") is False,
           "nudgeToggleBtn hidden when leaving GUIDED mode (LOITER)")
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "GUIDED_NOGPS", "state": "FLYING",
        "altitude": 3.0, "gps_fix": 0, "sats": 0,
        "nav_source": "FLOWRANGE", "local_pos_ok": True, "local_x": 0.0, "local_y": 0.0, "local_z": -3.0,
    })
    app.processEvents()
    _check(nudge_btn.property("visible") is True,
           "nudgeToggleBtn visible when armed in GUIDED_NOGPS mode")

    root.setView("map")
    app.processEvents()
    goto_btn = root.findChild(QObject, "mapGotoBtn")
    _check(goto_btn is not None and goto_btn.property("visible") is True,
           "MapScreen shows Fly Here button when armed with GPS")

    refs["mp"]._osm._pool.shutdown(wait=True, cancel_futures=True)
    if hasattr(vid, "stop"):
        vid.stop()
    del engine
    refs.clear()


if __name__ == "__main__":
    test_gps_denied_takeoff_and_nudge()
    test_global_guided_goto()
    test_qml_step5_controls()
    print("\nALL STEP 5 GUIDED & TRACEBACK TESTS PASSED")
