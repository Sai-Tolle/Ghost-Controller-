"""Regression tests for GCS fixes identified during 22_12_26 flight testing & log analysis:

1. Local `.tlog` + `last_known_location.json` recording (including EKF vs raw GPS).
2. Opt-in MAVLink `MANUAL_CONTROL` sender & `JoystickController` (RC-safe default OFF).
3. EKF2 GPS rejection + EKF/Raw GPS divergence detection, alerts, STATUSTEXT forwarding,
   airborne LiDAR out-of-range alert, RADIO_STATUS RSSI preservation, and RTL handling.
4. QML integration: `GpsIndicator` EKF-rejected state, `MapView.rawGpsMarker`,
   and `VirtualStickOverlay` + `TopBar` TX pill.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("MAVLINK20", "1")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from pymavlink import mavutil

mavutil.set_dialect("all")


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


def _msg(msg_type: str, **fields):
    ns = SimpleNamespace(**fields)
    ns.get_type = lambda: msg_type
    return ns


def test_tlog_recorder_and_recovery_snapshot() -> None:
    from mavlink.tlog_recorder import TelemetryRecorder

    with tempfile.TemporaryDirectory() as td:
        log_dir = Path(td) / "tlogs"
        rec = TelemetryRecorder(log_dir=log_dir)
        _check(rec.current_log_path is None, "no empty tlog created before first packet")

        mav = mavutil.mavlink.MAVLink(None)
        mav.srcSystem = 1
        mav.srcComponent = 1

        def _parse(raw_bytes: bytes):
            m = mav.parse_char(raw_bytes)
            assert m is not None
            return m

        # 16:31:00 coordinates from 22_12_26 incident: EKF drifted ~56 m NE of raw GPS
        hb = _parse(mav.heartbeat_encode(2, 12, 128, 0, 4).pack(mav))
        gpos = _parse(mav.global_position_int_encode(
            1000, int(12.6587138 * 1e7), int(77.4517955 * 1e7), 743500, 46500, 0, 0, 0, 15300,
        ).pack(mav))
        gps_raw = _parse(mav.gps_raw_int_encode(
            1000, 3, int(12.6583656 * 1e7), int(77.4514197 * 1e7), 755300, 102, 150, 168, 27280, 8,
        ).pack(mav))
        est = _parse(mav.estimator_status_encode(
            1000, 0x012F, 0.1, 0.1, 0.1, 23.8, 1.5, 0.0, 0.0, 0.0,
        ).pack(mav))

        for m in (hb, gpos, gps_raw, est):
            rec.record_message(m, timestamp=1798000000.25)

        tlog_path = rec.current_log_path
        _check(tlog_path is not None and Path(tlog_path).exists(), f"tlog created: {tlog_path}")
        rec.close()
        _check(rec.current_log_path is None, "tlog handle closed cleanly on close()")

        # Replay via pymavlink
        reader = mavutil.mavlink_connection(tlog_path)
        seen_types = []
        while True:
            rm = reader.recv_match(blocking=False)
            if rm is None:
                break
            seen_types.append(rm.get_type())
        reader.close()
        _check(seen_types == ["HEARTBEAT", "GLOBAL_POSITION_INT", "GPS_RAW_INT", "ESTIMATOR_STATUS"],
               f"tlog replayed cleanly via pymavlink: {seen_types}")

        snap_file = log_dir / "last_known_location.json"
        _check(snap_file.exists(), "last_known_location.json persisted")
        snap = json.loads(snap_file.read_text(encoding="utf-8"))
        _check(abs(snap["raw_lat"] - 12.6583656) < 1e-6 and abs(snap["raw_lon"] - 77.4514197) < 1e-6,
               f"snapshot captured raw GPS: {snap['raw_lat']}, {snap['raw_lon']}")
        _check(abs(snap["ekf_lat"] - 12.6587138) < 1e-6 and snap["ekf_gps_fused"] is False,
               f"snapshot captured EKF state & rejection: fused={snap['ekf_gps_fused']}")
        _check(45.0 <= snap["ekf_gps_diff_m"] <= 65.0,
               f"snapshot computed ~56m EKF-vs-GPS offset: {snap['ekf_gps_diff_m']} m")


def test_manual_control_safety_and_joystick() -> None:
    from mavlink.manual_control import ManualControlSender, map_sticks_to_mavlink

    sent: list[tuple] = []

    class _FakeMaster:
        target_system = 1
        target_component = 1
        mav = mavutil.mavlink.MAVLink(None)

    class _FakeConn:
        def get_master(self):
            return _FakeMaster()

        def send_mavlink(self, method, *args):
            sent.append((method, args))
            return True

    sender = ManualControlSender(_FakeConn())
    _check(sender.tx_enabled is False, "ManualControlSender permanently defaults to Zero-TX OFF")
    sender.set_axes(200, -300, 750, 100)
    sender.set_tx_enabled(True)
    _check(sender.tx_enabled is False and sender.send_once() is False and len(sent) == 0,
           "Zero-TX enforced: ZERO MANUAL_CONTROL packets ever sent even if set_tx_enabled(True) called")

    # Mode 2 vs Mode 1 stick math helper sanity
    x2, y2, z2, r2 = map_sticks_to_mavlink(0.5, 1.0, -0.5, 0.25, stick_mode="mode2", deadzone=0.0)
    _check((x2, y2, z2, r2) == (250, -500, 1000, 500), f"Mode 2 stick mapping OK: {(x2, y2, z2, r2)}")
    x1, y1, z1, r1 = map_sticks_to_mavlink(0.5, 1.0, -0.5, 0.25, stick_mode="mode1", deadzone=0.0)
    _check((x1, y1, z1, r1) == (1000, -500, 625, 500), f"Mode 1 stick mapping OK: {(x1, y1, z1, r1)}")

    # Legacy JoystickController shim + RcMonitorController read-only safety
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtGui import QGuiApplication
    from app.bridge.joystick import JoystickController
    from app.bridge.rc_monitor import RcMonitorController
    from app.bridge.telemetry import TelemetryController
    from app.bridge.params import ParamController

    _app = QGuiApplication.instance() or QGuiApplication([])
    jc = JoystickController(None)
    jc.setTxEnabled(True)
    jc.takeManualControl("ALTCTL")
    _check(jc.txEnabled is False and jc.available is False, "JoystickController shim strictly blocks TX")

    tm = TelemetryController()
    par = ParamController(None)
    par._params = {"1:COM_RC_IN_MODE": {"comp": 1, "name": "COM_RC_IN_MODE", "value": 3, "type": 6}}
    rcm = RcMonitorController(telemetry=tm, params=par)
    tm.ingest_frame({
        "connected": True, "armed": False, "rssi": 94,
        "rc_channels": {"chancount": 8, "chans": [1612, 1412, 1680, 1428, 1900, 1500, 1000, 1000], "rx_ok": True},
    })
    _check(rcm.txEnabled is False and rcm.rcConnected is True, "RcMonitor tracks live RC_CHANNELS with txEnabled=False")
    _check((rcm.rollUs, rcm.pitchUs, rcm.throttleUs, rcm.yawUs) == (1612, 1412, 1680, 1428),
           f"RcMonitor reads raw RC PWM µs: {(rcm.rollUs, rcm.pitchUs, rcm.throttleUs, rcm.yawUs)}")
    _check(rcm.rcInMode == 3 and rcm.rcProtected is False, f"RcMonitor detects COM_RC_IN_MODE={rcm.rcInMode}")

    meta_enum = par.describeParam("COM_RC_IN_MODE")
    _check(meta_enum.get("found") and meta_enum.get("control") == "enum" and len(meta_enum.get("options", [])) >= 4,
           "ParamController.describeParam exposes all COM_RC_IN_MODE options & descriptions")
    jc.shutdown()
    rcm.shutdown()


def test_ekf_rejection_divergence_alerts_and_rtl() -> None:
    from mavlink.commands import CommandHandler
    from mavlink.telemetry_worker import telemetry_worker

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
        def handle_message(self, _m) -> None:
            pass

    class _FakeConn:
        def __init__(self) -> None:
            self.sent: list[tuple] = []

        def get_master(self):
            return SimpleNamespace(target_system=1, target_component=1)

        def get_autopilot(self) -> str:
            return "PX4"

        def is_vehicle_alive(self) -> bool:
            return True

        def is_vehicle_message(self, _m) -> bool:
            return True

        def send_mavlink(self, method, *args):
            self.sent.append((method, args))
            return True

    # 1) Telemetry worker detects EKF GPS rejection + 56m divergence + STATUSTEXT jamming + LiDAR OOB + RADIO_STATUS
    msg_q: queue.Queue = queue.Queue()
    state_q: queue.Queue = queue.Queue()
    health_q: queue.Queue = queue.Queue()
    out_q: queue.Queue = queue.Queue()
    bus = _FakeBus()
    ss = _FakeSharedState()

    threading.Thread(
        target=telemetry_worker,
        args=(msg_q, bus, state_q, health_q, ss, _Noop(), _Noop(), _Noop(), _Noop(), _Noop(), _Noop()),
        kwargs={"mav_conn": _FakeConn(), "out_queue": out_q},
        daemon=True,
    ).start()

    # Healthy flight first
    msg_q.put(_msg("HEARTBEAT", custom_mode=(4 << 16) | (4 << 24), base_mode=128))
    msg_q.put(_msg("ATTITUDE", roll=0.25, pitch=-0.12, yaw=1.1, yawspeed=0.45))
    msg_q.put(_msg("VFR_HUD", groundspeed=8.4, climb=1.6, throttle=72, airspeed=8.5))
    msg_q.put(_msg("RADIO_STATUS", rssi=190, noise=40, remrssi=185))
    msg_q.put(_msg("RC_CHANNELS", rssi=255))  # must NOT clobber RADIO_STATUS
    msg_q.put(_msg("DISTANCE_SENSOR", current_distance=1500, min_distance=20, max_distance=2500, signal_quality=90, orientation=25))
    msg_q.put(_msg("GPS_RAW_INT", fix_type=3, satellites_visible=8, eph=102, epv=150, cog=27280, vel=168,
                   lat=int(12.6583656 * 1e7), lon=int(77.4514197 * 1e7), alt=755300))
    msg_q.put(_msg("GLOBAL_POSITION_INT", lat=int(12.6583656 * 1e7), lon=int(77.4514197 * 1e7), relative_alt=46500, alt=743500, hdg=15300))
    msg_q.put(_msg("ESTIMATOR_STATUS", flags=0x037F, pos_horiz_accuracy=1.2, pos_vert_accuracy=0.8))
    time.sleep(0.15)
    msg_q.put(_msg("HEARTBEAT", custom_mode=(4 << 16) | (4 << 24), base_mode=128))
    time.sleep(0.15)

    healthy_tm = [e["data"] for e in list(bus.events) if e.get("type") == "telemetry" and e.get("data")][-1]
    _check(healthy_tm["signal"]["percent"] == 75 and healthy_tm["signal"]["source"] == "RADIO_STATUS",
           f"RADIO_STATUS not overwritten by RC_CHANNELS(rssi=255): {healthy_tm['signal']}")
    _check((healthy_tm.get("vfr_hud") or {}).get("throttle") == 72,
           f"VFR_HUD.throttle captured cleanly: {healthy_tm.get('vfr_hud')}")
    _check(abs((healthy_tm.get("attitude") or {}).get("yawspeed", 0.0) - 0.45) < 1e-4,
           f"ATTITUDE.yawspeed captured cleanly: {healthy_tm.get('attitude')}")
    _check(healthy_tm["nav"]["ekf_gps_fused"] is True and healthy_tm["nav"]["source"] == "GPS",
           f"healthy GPS fused: {healthy_tm['nav']}")

    # Now EKF2 rejects GPS (0x012F), drifts 56m NE, LiDAR goes out of range, and STATUSTEXT warns of jamming
    msg_q.put(_msg("STATUSTEXT", severity=4, text="GPS reports critical jamming state"))
    msg_q.put(_msg("DISTANCE_SENSOR", current_distance=0, min_distance=20, max_distance=2500, signal_quality=0, orientation=25))
    msg_q.put(_msg("GLOBAL_POSITION_INT", lat=int(12.6587138 * 1e7), lon=int(77.4517955 * 1e7), relative_alt=46500, alt=743500, hdg=15300))
    msg_q.put(_msg("ESTIMATOR_STATUS", flags=0x012F, pos_horiz_accuracy=23.8, pos_vert_accuracy=2.0))
    time.sleep(0.15)
    msg_q.put(_msg("HEARTBEAT", custom_mode=(4 << 16) | (4 << 24), base_mode=128))
    time.sleep(0.15)

    rej_tm = [e["data"] for e in list(bus.events) if e.get("type") == "telemetry" and e.get("data")][-1]
    alerts = [e["message"] for e in list(bus.events) if e.get("type") == "alert"]
    _check(rej_tm["nav"]["ekf_gps_fused"] is False, f"ekf_gps_fused=False detected: {rej_tm['nav']}")
    _check(rej_tm["nav"]["source"].startswith("DR"), f"nav_source switches to DR on EKF rejection: {rej_tm['nav']['source']}")
    _check(45.0 <= (rej_tm["nav"]["ekf_gps_diff_m"] or 0) <= 65.0,
           f"ekf_gps_diff_m computed ~56 m: {rej_tm['nav']['ekf_gps_diff_m']}")
    _check(abs(rej_tm["raw_position"]["lat"] - 12.6583656) < 1e-6,
           f"raw_position keeps true GPS lat/lon: {rej_tm['raw_position']}")
    _check(any("EKF2 rejected GPS" in a for a in alerts), f"EKF2 rejected GPS alert emitted: {alerts}")
    _check(any("diverged" in a for a in alerts), f"EKF vs Raw GPS divergence alert emitted: {alerts}")
    _check(any("jamming" in a.lower() for a in alerts), f"STATUSTEXT jamming alert forwarded: {alerts}")
    _check(any("LiDAR out of range" in a for a in alerts), f"Airborne LiDAR OOB alert emitted: {alerts}")

    # 2) CommandHandler.rtl() handles EKF GPS rejection cleanly
    class _RegNoTb:
        _by_name = {"RTL": {"custom_mode": (4 << 16) | (5 << 24)}}

        def resolve(self, mode: str):
            return self._by_name.get(mode)

    conn = _FakeConn()
    ch = CommandHandler(conn, mode_registry=_RegNoTb())
    ch.handle_message(_msg("GPS_RAW_INT", fix_type=3, satellites_visible=8, lat=int(12.6583 * 1e7), lon=int(77.4514 * 1e7)))
    ch.handle_message(_msg("ESTIMATOR_STATUS", flags=0x012F, pos_horiz_accuracy=20.0))

    def _reject_rtl():
        time.sleep(0.05)
        ch.handle_message(_msg("COMMAND_ACK", command=mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH, result=1))

    threading.Thread(target=_reject_rtl, daemon=True).start()
    res = ch.rtl()
    _check("EKF2 rejected GPS" in res.get("error", ""), f"CommandHandler.rtl() gives actionable guidance: {res}")

    class _RegWithTb:
        _by_name = {"TRACEBACK": {"custom_mode": (14 << 16)}}

        def resolve(self, mode: str):
            return self._by_name.get(mode)

    ch_tb = CommandHandler(conn, mode_registry=_RegWithTb())
    ch_tb.handle_message(_msg("GPS_RAW_INT", fix_type=3, satellites_visible=8, lat=int(12.6583 * 1e7), lon=int(77.4514 * 1e7)))
    ch_tb.handle_message(_msg("ESTIMATOR_STATUS", flags=0x012F, pos_horiz_accuracy=20.0))

    def _accept_tb():
        time.sleep(0.05)
        ch_tb.handle_message(_msg("COMMAND_ACK", command=mavutil.mavlink.MAV_CMD_DO_SET_MODE, result=0))

    threading.Thread(target=_accept_tb, daemon=True).start()
    res_tb = ch_tb.rtl()
    _check("Traceback" in res_tb.get("status", ""), f"CommandHandler.rtl() falls back to TRACEBACK when available: {res_tb}")


def test_qml_divergence_and_virtual_stick() -> None:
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
    from app.bridge.rc_monitor import RcMonitorController
    from app.bridge.telemetry import TelemetryController, derive_alerts
    from app.bridge.theme import ThemeController
    from app.bridge.touch import TouchController
    from app.bridge.vehicle import VehicleController
    from app.video.controller import VideoController

    alerts = derive_alerts({
        "connected": True, "armed": True, "battery_pct": 64.0, "battery_warn": 30.0,
        "battery_crit": 15.0, "gps_fix": 3, "rssi": 0, "nav_source": "DR+FLOW",
        "ekf_gps_fused": False, "ekf_gps_diff_m": 55.9,
    })
    _check(any(a["id"] == "ekf-gps-rej" for a in alerts) and any(a["id"] == "ekf-gps-div" for a in alerts),
           f"derive_alerts raises ekf-gps-rej and ekf-gps-div: {alerts}")

    app = QGuiApplication.instance() or QGuiApplication([])
    lake = DataLakeController()
    tm = TelemetryController(data_lake=lake)
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "POSCTL", "state": "ACTIVE",
        "speed": 1.7, "altitude": 46.5, "climb": -0.7, "heading": 153.0, "roll": 0.4, "pitch": -0.1,
        "lat": 12.6587138, "lon": 77.4517955,
        "raw_lat": 12.6583656, "raw_lon": 77.4514197,
        "ekf_gps_fused": False, "ekf_gps_diff_m": 55.9, "ekf_pos_horiz_acc": 23.8,
        "gps_fix": 3, "sats": 8, "nav_source": "DR+FLOW",
        "ready": True, "health_reason": "OK", "health_message": "System ready",
    })

    engine = QQmlApplicationEngine()
    tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml")))))
    tok = tok_comp.create()
    ctx = engine.rootContext()
    vid = VideoController(data_lake=lake)
    lnk = LinkController(None)
    veh = VehicleController(None)
    par = ParamController(None)
    rcm = RcMonitorController(telemetry=tm, params=par, vehicle=veh)
    refs = {
        "veh": veh, "bat": BatteryController(), "mp": MapController(),
        "mis": MissionController(), "rad": RadioSystems(vid, lnk), "par": par,
        "cam": CameraController(None), "thm": ThemeController(tok, app), "tch": TouchController(app),
        "rcm": rcm,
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
    ctx.setContextProperty("RcMonitor", rcm)
    ctx.setContextProperty("Token", tok)
    ctx.setContextProperty("Theme", refs["thm"])
    ctx.setContextProperty("Touch", refs["tch"])
    engine.addImageProvider("video", vid.provider())

    engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "Main.qml")))
    root = engine.rootObjects()[0]
    app.processEvents()

    gps_chip = root.findChild(QObject, "gpsChip")
    _check(gps_chip is not None and gps_chip.property("ekfRejected") is True and gps_chip.property("tone") == "bad",
           "GpsIndicator flags EKF rejection with bad tone")

    msg_chip = root.findChild(QObject, "messagesChip")
    _check(msg_chip is not None and msg_chip.property("dangerCount") == 2 and msg_chip.property("tone") == "bad",
           f"MessagesIndicator shows active errors badge (dangerCount={msg_chip.property('dangerCount') if msg_chip else None})")

    tm.recordCommand("RTL", {"error": "RTL rejected (TEMPORARILY_REJECTED)"})
    tm.recordCommand("MODE", {"status": "Mode set to ALTCTL"})
    app.processEvents()
    _check(any(h.get("kind") == "command" and "ALTCTL" in h.get("text", "") for h in tm.messageHistory),
           "Command history records commands and outcomes")

    # Fix the EKF GPS rejection + divergence -> active errors clear automatically, history marks them FIXED
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "ALTCTL", "state": "ACTIVE",
        "speed": 0.5, "altitude": 45.0, "climb": 0.0, "heading": 153.0, "roll": 0.0, "pitch": 0.0,
        "lat": 12.6583700, "lon": 77.4514200, "raw_lat": 12.6583656, "raw_lon": 77.4514197,
        "ekf_gps_fused": True, "ekf_gps_diff_m": 0.6, "ekf_pos_horiz_acc": 1.1,
        "gps_fix": 3, "sats": 10, "nav_source": "GPS", "battery_pct": 64.0,
        "ready": True, "health_reason": "OK", "health_message": "System ready",
    })
    app.processEvents()
    _check(tm.activeAlertCount == 0 and msg_chip.property("tone") == "ok",
           f"Current errors clear automatically when fixed (active={tm.activeAlertCount})")
    _check(any(h.get("kind") == "error" and h.get("resolved") is True and h.get("active") is False for h in tm.messageHistory),
           "Resolved errors remain in history marked fixed")

    tm.clearHistory()
    _check(len(tm.messageHistory) == 0, "clearHistory removes resolved/command entries when all clear")

    # Restore diverged frame so MapView rawGpsMarker check passes
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "POSCTL", "state": "ACTIVE",
        "speed": 1.7, "altitude": 46.5, "climb": -0.7, "heading": 153.0, "roll": 0.4, "pitch": -0.1,
        "lat": 12.6587138, "lon": 77.4517955,
        "raw_lat": 12.6583656, "raw_lon": 77.4514197,
        "ekf_gps_fused": False, "ekf_gps_diff_m": 55.9, "ekf_pos_horiz_acc": 23.8,
        "gps_fix": 3, "sats": 8, "nav_source": "DR+FLOW",
        "ready": True, "health_reason": "OK", "health_message": "System ready",
    })
    app.processEvents()
    tm.clearHistory()
    _check(tm.activeAlertCount == 2 and len(tm.messageHistory) == 2,
           "clearHistory preserves still-active errors")

    rc_btn = root.findChild(QObject, "rcMonitorToggleBtn")
    _check(rc_btn is not None, "FlightView LeftActionRail renders read-only RC Monitor toggle button")
    rcm.setPanelOpen(True)
    app.processEvents()
    rc_panel = root.findChild(QObject, "rcMonitorPanel")
    _check(rc_panel is not None and rc_panel.property("visible") is True,
           "RcMonitorPanel opens cleanly when toggled (no VirtualStick TX)")

    root.setProperty("viewMode", "map")
    app.processEvents()
    raw_marker = root.findChild(QObject, "rawGpsMarker")
    _check(raw_marker is not None and raw_marker.property("visible") is True,
           "MapView displays rawGpsMarker when EKF diverges from Raw GPS")

    # Full map hides main BottomFlightPod so MapView's mapCompass is unobstructed
    map_screen = root.findChild(QObject, "mapCompass")
    _check(map_screen is not None and map_screen.property("visible") is True,
           "Full MapView displays mapCompass cleanly")
    full_map_pods = [p for p in root.findChildren(QObject, "bottomFlightPod") if p.property("visible") is True and p.parent() is not None and "MapScreen" in p.parent().metaObject().className()]
    _check(len(full_map_pods) == 0, "Main BottomFlightPod hidden in full map mode")

    # Switch back and verify HUD roll/pitch/yaw reactivity (without throttle gauge),
    # mapBtn fixed position across hudTapes toggles, and hidden compass inside miniMapCard
    root.setProperty("viewMode", "flight")
    tm.ingest_frame({
        "connected": True, "armed": True, "mode": "ALTCTL", "state": "ACTIVE",
        "speed": 9.4, "altitude": 48.0, "climb": 2.4, "heading": 142.0,
        "roll": -18.0, "pitch": 9.0, "yawspeed": 26.0, "throttle": 78,
        "lat": 47.397742, "lon": 8.545594,
        "ready": True, "health_reason": "OK", "health_message": "System ready",
    })
    app.processEvents()
    map_btn = root.findChild(QObject, "mapBtn")
    _check(map_btn is not None, "FlightView has mapBtn")
    x_before = float(map_btn.property("x"))
    refs["thm"].setHudTapes(not refs["thm"].hudTapes)
    app.processEvents()
    x_after = float(map_btn.property("x"))
    refs["thm"].setHudTapes(not refs["thm"].hudTapes)
    app.processEvents()
    _check(abs(x_before - x_after) < 0.5, f"mapBtn stays fixed in corner when tapes toggle ({x_before} vs {x_after})")
    flight_view = map_btn.parent()
    flight_view.setProperty("miniMapOpen", True)
    app.processEvents()
    mini_card = root.findChild(QObject, "miniMapCard")
    mini_compass = mini_card.findChild(QObject, "mapCompass") if mini_card is not None else None
    _check(mini_compass is not None and mini_compass.property("visible") is False,
           "Mini-map hides compass inside compact preview")
    _check(root.findChild(QObject, "throttleHudGauge") is None,
           "ThrottleHudGauge removed cleanly from HUD")
    _check(root.findChild(QObject, "boresightCanvas") is not None,
           "Center aircraft boresight & FPV canvas rendered cleanly")
    yaw_ribbon = root.findChild(QObject, "yawTrendRibbon")
    _check(yaw_ribbon is not None and yaw_ribbon.property("visible") is True,
           "Yaw trend ribbon reacts visibly during active yaw rate")
    # Without GPS or offline map, mini-map shows compact prompt without overflowing upload buttons,
    # while full map view preserves the usual upload buttons.
    tm.ingest_frame({
        "connected": True, "armed": False, "mode": "HOLD", "state": "STANDBY",
        "lat": None, "lon": None, "gps_fix": 0, "sats": 0,
        "ready": False, "health_reason": "GPS", "health_message": "No GPS lock",
    })
    app.processEvents()
    mini_upload_btn = mini_card.findChild(QObject, "noGpsUploadOverlayBtn") if mini_card is not None else None
    _check(mini_upload_btn is not None and mini_upload_btn.property("visible") is False,
           "Mini-map hides overflowing upload buttons when GPS & map unavailable")
    flight_view.setProperty("miniMapOpen", False)
    app.processEvents()
    root.setProperty("viewMode", "map")
    app.processEvents()
    full_btns = [b for b in root.findChildren(QObject, "noGpsUploadOverlayBtn") if b is not mini_upload_btn]
    _check(len(full_btns) > 0 and full_btns[-1].property("visible") is True,
           "Full MapView keeps upload buttons visible when GPS & map unavailable")

    refs["mp"]._osm._pool.shutdown(wait=True, cancel_futures=True)
    rcm.shutdown()
    if hasattr(vid, "stop"):
        vid.stop()
    del engine
    refs.clear()


def test_baud_dropdown_and_fast_search() -> None:
    from PySide6.QtGui import QGuiApplication
    from app.bridge.link import LinkController, validate

    _app = QGuiApplication.instance() or QGuiApplication([])
    lc = LinkController(None)
    _check(len(lc.baudRates) >= 12 and 230400 in lc.baudRates and 3000000 in lc.baudRates,
           f"Expanded standard baud rates exposed to QML ({len(lc.baudRates)} entries)")

    cfg, err = validate({"mode": "serial", "serial_port": "/dev/ttyACM0", "baud": "250000"})
    _check(cfg is not None and cfg["baud"] == 250000 and not err,
           f"Custom typed baud rate (250000) validates cleanly (err={err!r})")

    cfg_bad, err_bad = validate({"mode": "serial", "serial_port": "/dev/ttyACM0", "baud": "abc"})
    _check(cfg_bad is None and "number" in err_bad.lower(),
           f"Non-numeric baud rejected cleanly: {err_bad!r}")


if __name__ == "__main__":
    test_tlog_recorder_and_recovery_snapshot()
    test_manual_control_safety_and_joystick()
    test_ekf_rejection_divergence_alerts_and_rtl()
    test_qml_divergence_and_virtual_stick()
    test_baud_dropdown_and_fast_search()
    print("\nALL 22_12_26 GCS FIX TESTS PASSED")
