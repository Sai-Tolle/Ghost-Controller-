#!/usr/bin/env python3
"""Regression tests for:
1. Alert lifecycle & history status (no premature auto-expiry of unresolved backend
   alerts; clearing via retireAlert marks CLEARED instead of FIXED; disconnect marks
   LINK LOST instead of FIXED; only actual resolution marks FIXED).
2. Rebooting the vehicle from the Parameters view (CommandHandler.reboot,
   command_worker REBOOT, ParamController.rebootRecommended, ParamsView.qml UI).

Runnable directly:
    .venv-desktop/bin/python tests/test_alerts_and_param_reboot.py
"""
from __future__ import annotations

import os

os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

FAILURES: list[str] = []


def _check(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def test_alert_clear_and_resolution_lifecycle() -> None:
    from PySide6.QtGui import QGuiApplication

    from app.bridge.telemetry import TelemetryController

    app = QGuiApplication.instance() or QGuiApplication([])
    tm = TelemetryController()

    healthy = {
        "connected": True, "armed": False, "mode": "ALTCTL", "state": "STANDBY",
        "gps_fix": 3, "sats": 10, "nav_source": "GPS", "battery_pct": 80.0,
        "ekf_gps_fused": True, "ekf_gps_diff_m": 0.5, "ready": True,
    }
    tm.ingest_frame(healthy)
    _check(tm.activeAlertCount == 0, "Starts with 0 active alerts on healthy frame")

    # 1. Backend alert without explicit TTL must NOT auto-expire after >10s when unresolved
    aid = tm.pushBackendAlert("warning", "GPS reports critical jamming state")
    app.processEvents()
    _check(tm.activeAlertCount == 1, "Backend alert appears in active alerts")
    # Simulate clock > 15s later by backdating nothing (no expires_at) and ticking frame
    tm.ingest_frame(dict(healthy))
    _check(tm.activeAlertCount == 1, "Backend alert remains active when unresolved (no 10s TTL drop)")

    # 2. Clicking Clear (retireAlert) removes from active alerts and marks CLEARED (NOT FIXED)
    tm.retireAlert(aid)
    app.processEvents()
    _check(tm.activeAlertCount == 0, "retireAlert removes dismissed alert from active list")
    h0 = tm.messageHistory[0]
    _check(
        h0["resolved"] is False and h0.get("dismissed") is True and h0.get("statusText") == "CLEARED",
        f"Dismissed backend alert marked CLEARED (not FIXED): {h0}",
    )

    # 3. Dismissing a derived alert (e.g. gps-nofix) marks CLEARED (not FIXED)
    no_gps = dict(healthy, gps_fix=0, sats=0, nav_source="NONE")
    tm.ingest_frame(no_gps)
    _check(any(a["id"] == "gps-nofix" for a in tm.alerts), "gps-nofix derived alert raised")
    tm.retireAlert("gps-nofix")
    _check(not any(a["id"] == "gps-nofix" for a in tm.alerts), "gps-nofix dismissed from active alerts")
    h_gps = next(h for h in tm.messageHistory if h.get("alertKey") == "gps-nofix")
    _check(
        h_gps["resolved"] is False and h_gps.get("dismissed") is True and h_gps.get("statusText") == "CLEARED",
        f"Dismissed derived alert marked CLEARED (not FIXED): {h_gps}",
    )

    # 4. Disconnect while an alert is active marks LINK LOST (not FIXED)
    low_batt = dict(healthy, battery_pct=20.0)
    tm.ingest_frame(low_batt)
    _check(any(a["id"] == "batt-low" for a in tm.alerts), "batt-low active while connected")
    tm.ingest_frame({"connected": False})
    _check(tm.activeAlertCount == 0, "Active alerts clear on disconnect")
    h_batt = next(h for h in tm.messageHistory if h.get("alertKey") == "batt-low")
    _check(
        h_batt["resolved"] is False and h_batt.get("statusText") == "LINK LOST",
        f"Disconnected active alert marked LINK LOST (not FIXED): {h_batt}",
    )

    # 5. Actual fault resolution while connected marks FIXED
    tm.ingest_frame(dict(healthy, ekf_gps_fused=False))
    _check(any(a["id"] == "ekf-gps-rej" for a in tm.alerts), "ekf-gps-rej active")
    tm.ingest_frame(dict(healthy, ekf_gps_fused=True))
    _check(not any(a["id"] == "ekf-gps-rej" for a in tm.alerts), "ekf-gps-rej cleared on resolution")
    h_ekf = next(h for h in tm.messageHistory if h.get("alertKey") == "ekf-gps-rej")
    _check(
        h_ekf["resolved"] is True and h_ekf.get("statusText") == "FIXED",
        f"Actually resolved alert marked FIXED: {h_ekf}",
    )

    # 6. Plugging in battery clears LOW BATTERY + STATUSTEXT battery/failsafe/preflight alerts
    tm.ingest_frame(dict(healthy, battery_pct=0.0, battery_v=4.8, failsafe_active=True, system_status="CRITICAL", prearm_ok=False))
    tm.pushBackendAlert("danger", "LOW BATTERY (0%)")
    tm.pushBackendAlert("warning", "Failsafe enabled: no battery")
    tm.pushBackendAlert("warning", "Preflight Fail: Battery 1 unhealthy")
    _check(tm.activeAlertCount >= 3, f"Battery/failsafe/preflight alerts active before battery plugged: {tm.alerts}")
    tm.ingest_frame(dict(healthy, battery_pct=88.0, battery_v=16.4, failsafe_active=False, system_status="STANDBY", prearm_ok=True))
    _check(tm.activeAlertCount == 0, f"All battery/failsafe/preflight alerts clear when battery plugged: {tm.alerts}")

    # 7. Connecting distance sensor clears distance-sensor/rangefinder STATUSTEXT alerts even while disarmed
    tm.ingest_frame(dict(healthy, rangefinder_m=None, rangefinder_ok=False, rangefinder_health_ok=False))
    tm.pushBackendAlert("warning", "Distance sensor 0 missing")
    tm.pushBackendAlert("warning", "Preflight Fail: Distance sensor 0 unhealthy")
    _check(tm.activeAlertCount == 2, f"Distance sensor alerts active while disconnected: {tm.alerts}")
    tm.ingest_frame(dict(healthy, rangefinder_m=1.25, rangefinder_ok=True, rangefinder_health_ok=True))
    _check(tm.activeAlertCount == 0, f"Distance sensor alerts clear when sensor connected: {tm.alerts}")


def test_messages_indicator_qml_labels() -> None:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent

    from app.bridge.telemetry import TelemetryController

    app = QGuiApplication.instance() or QGuiApplication([])
    tm = TelemetryController()

    engine = QQmlApplicationEngine()
    tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml")))))
    tok = tok_comp.create()
    ctx = engine.rootContext()
    ctx.setContextProperty("Telemetry", tm)
    ctx.setContextProperty("Token", tok)

    comp = QQmlComponent(engine, QUrl.fromLocalFile(str(ROOT / "qml" / "views" / "MessagesIndicator.qml")))
    _check(not comp.isError(), f"MessagesIndicator.qml compiles cleanly: {comp.errorString()}")
    root = comp.create()
    _check(root is not None, "MessagesIndicator instantiated")

    tm.ingest_frame({"connected": True, "gps_fix": 0, "nav_source": "NONE", "battery_pct": 80.0})
    app.processEvents()

    # Verify Current Errors rows have no manual clear ("×") button so unresolved faults stay visible
    from PySide6.QtCore import QObject

    cur_list = root.findChild(QObject, "currentErrorsList")
    _check(cur_list is not None, "currentErrorsList found in MessagesIndicator.qml")
    clear_btns = [
        c for c in root.findChildren(QObject)
        if c.property("label") == "×"
    ]
    _check(len(clear_btns) == 0, f"Current Errors has no manual clear (×) buttons: {clear_btns}")

    tm.retireAlert("gps-nofix")
    app.processEvents()

    hist = tm.messageHistory
    _check(len(hist) == 1 and hist[0].get("statusText") == "CLEARED" and not hist[0]["resolved"],
           f"QML history entry reflects CLEARED: {hist}")
    del root, engine
    app.processEvents()


def test_command_handler_reboot_and_worker() -> None:
    from mavlink.command_worker import command_worker
    from mavlink.commands import CommandHandler
    from pymavlink import mavutil

    class _FakeMaster:
        target_system = 1
        target_component = 1

    class _FakeConn:
        def __init__(self) -> None:
            self.sent: list[tuple] = []
            self.handler = None
            self.ack_result = mavutil.mavlink.MAV_RESULT_ACCEPTED

        def get_master(self):
            return _FakeMaster()

        def get_autopilot(self) -> str:
            return "PX4"

        def send_mavlink(self, method: str, *args) -> bool:
            self.sent.append((method, args))
            if method == "command_long_send" and self.handler is not None and self.ack_result is not None:
                cmd_id = args[2]
                ack = SimpleNamespace(
                    get_type=lambda: "COMMAND_ACK",
                    command=cmd_id,
                    result=self.ack_result,
                )
                self.handler.handle_message(ack)
            return True

    conn = _FakeConn()
    ch = CommandHandler(conn)
    conn.handler = ch

    # Armed check blocks reboot
    ch.heartbeat_queue.append(SimpleNamespace(base_mode=128))
    res_armed = ch.reboot()
    _check("error" in res_armed and "disarm" in res_armed["error"].lower(),
           f"Armed reboot blocked: {res_armed}")
    _check(len(conn.sent) == 0, "No reboot MAVLink command sent while armed")

    # Disarmed reboot sends MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN(1, 0, ...)
    ch.heartbeat_queue.clear()
    ch.heartbeat_queue.append(SimpleNamespace(base_mode=0))
    res_ok = ch.reboot()
    _check("status" in res_ok and "reboot" in res_ok["status"].lower(), f"Disarmed reboot accepted: {res_ok}")
    _check(
        len(conn.sent) == 1
        and conn.sent[0][0] == "command_long_send"
        and conn.sent[0][1][2] == mavutil.mavlink.MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN
        and conn.sent[0][1][4] == 1,
        f"Sent MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN param1=1: {conn.sent}",
    )

    # command_worker routes REBOOT
    cmd_q: queue.Queue = queue.Queue()
    events: list[dict] = []

    class _Bus:
        def publish_sync(self, ev: dict) -> None:
            events.append(ev)

    t = threading.Thread(
        target=command_worker,
        args=(cmd_q, ch, _Bus(), None, None, None, None, None),
        daemon=True,
    )
    t.start()
    reply_q: queue.Queue = queue.Queue()
    cmd_q.put({"type": "REBOOT", "reply": reply_q})
    wres = reply_q.get(timeout=3.0)
    _check(wres.get("success") is True and "status" in wres, f"command_worker REBOOT succeeds: {wres}")
    _check(any(e.get("type") == "command_result" and e.get("command") == "REBOOT" for e in events),
           f"command_worker publishes REBOOT command_result: {events}")


def test_params_view_reboot_integration() -> None:
    from mavlink.params import M, ParamManager, encode_value
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent

    from app.bridge.params import ParamController
    from app.bridge.telemetry import TelemetryController
    from app.bridge.vehicle import VehicleController

    app = QGuiApplication.instance() or QGuiApplication([])

    class _FakeConn:
        target_system = 1
        target_component = 1

        def get_autopilot(self):
            return "PX4"

        def get_master(self):
            return self

        def send_mavlink(self, method, *args, **kwargs):
            if method == "param_set_send":
                pname = args[2].decode("ascii", "ignore").rstrip("\x00")
                mgr.handle_message(SimpleNamespace(
                    get_type=lambda: "PARAM_VALUE",
                    get_srcComponent=lambda: 1,
                    param_id=pname.encode("ascii"),
                    param_value=float(args[3]),
                    param_type=int(args[4]),
                    param_index=0,
                    param_count=1,
                ))
            return True

    conn = _FakeConn()
    mgr = ParamManager(conn)
    mgr.handle_message(SimpleNamespace(
        get_type=lambda: "PARAM_VALUE",
        get_srcComponent=lambda: 1,
        param_id=b"SYS_AUTOSTART",
        param_value=float(encode_value(4001, M.MAV_PARAM_TYPE_INT32, True)),
        param_type=int(M.MAV_PARAM_TYPE_INT32),
        param_index=0,
        param_count=1,
    ))

    reboot_calls: list[str] = []

    class _FakeRuntime:
        params = mgr

        def subscribe(self, _cb):
            pass

        def reboot(self):
            reboot_calls.append("REBOOT")

    rt = _FakeRuntime()
    par = ParamController(rt)
    par._poll()
    tm = TelemetryController()
    tm.ingest_frame({"connected": True, "armed": False, "gps_fix": 3, "battery_pct": 80.0})
    veh = VehicleController(rt)

    # Write a reboot-required param and verify rebootRecommended flips True
    st = par.stage("SYS_AUTOSTART", "4002")
    _check(st["ok"] is True, f"Stage SYS_AUTOSTART succeeds: {st}")
    par.writeAll()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and (par.writing or not par.rebootRecommended):
        app.processEvents()
        time.sleep(0.02)
    _check(par.rebootRecommended is True, "rebootRecommended=True after writing SYS_AUTOSTART")

    engine = QQmlApplicationEngine()
    tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml")))))
    tok = tok_comp.create()
    ctx = engine.rootContext()
    ctx.setContextProperty("Token", tok)
    ctx.setContextProperty("Telemetry", tm)
    ctx.setContextProperty("Vehicle", veh)
    ctx.setContextProperty("Params", par)
    ctx.setContextProperty("Touch", SimpleNamespace(touchMode=False, singleWindow=False))

    comp = QQmlComponent(engine, QUrl.fromLocalFile(str(ROOT / "qml" / "views" / "ParamsView.qml")))
    _check(not comp.isError(), f"ParamsView.qml compiles cleanly: {comp.errorString()}")
    view = comp.create()
    _check(view is not None, "ParamsView instantiated")
    app.processEvents()

    reboot_btn = view.findChild(QObject, "paramsRebootBtn")
    _check(reboot_btn is not None and reboot_btn.property("enabled") is True,
           "paramsRebootBtn present and enabled when connected & disarmed")

    # Armed disables reboot button
    tm.ingest_frame({"connected": True, "armed": True, "gps_fix": 3, "battery_pct": 80.0})
    app.processEvents()
    _check(reboot_btn.property("enabled") is False, "paramsRebootBtn disabled while vehicle is armed")

    # Disarm and verify Vehicle.reboot() reaches runtime
    tm.ingest_frame({"connected": True, "armed": False, "gps_fix": 3, "battery_pct": 80.0})
    app.processEvents()
    veh.reboot()
    _check(reboot_calls == ["REBOOT"], f"Vehicle.reboot() dispatches REBOOT to runtime: {reboot_calls}")
    del view, engine
    app.processEvents()


if __name__ == "__main__":
    test_alert_clear_and_resolution_lifecycle()
    test_messages_indicator_qml_labels()
    test_command_handler_reboot_and_worker()
    test_params_view_reboot_integration()
    print(f"\n{'ALL ALERT & PARAM REBOOT TESTS PASSED' if not FAILURES else f'{len(FAILURES)} FAILURES'}")
    sys.exit(1 if FAILURES else 0)
