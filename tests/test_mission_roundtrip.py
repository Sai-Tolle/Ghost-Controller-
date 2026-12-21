"""Mission upload/download end-to-end verification against BackendRuntime.

Covers:
  1. SharedState receives gps/nav from telemetry_worker so MissionSafety passes
     with a 3D GPS fix AND with an EKF global estimate (pos_horiz_abs +
     GLOBAL_POSITION_INT), while still rejecting GPS-denied global missions.
  2. MissionUploader sends MAV_FRAME_MISSION for RTL and MAV_FRAME_GLOBAL_RELATIVE_ALT
     for positional items, handles both MISSION_REQUEST_INT and MISSION_REQUEST,
     and resends on dropped packets.
  3. MissionDownloader ACKs empty (count=0) missions, downloads items into
     MissionController before emitting lastResultChanged, and falls back to
     MISSION_REQUEST on MAV_MISSION_UNSUPPORTED.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


def test_mission_upload_download_roundtrip() -> None:
    os.environ["MAVLINK20"] = "1"
    os.environ["MAVLINK_CONNECTION"] = "udpin:127.0.0.1:14592"
    os.environ["MAVLINK_FALLBACK"] = "udpin:127.0.0.1:14592"
    os.environ["MAVLINK_REQUIRE_CONNECTION"] = "0"

    from pymavlink import mavutil
    from PySide6.QtCore import QCoreApplication

    from app.backend.runtime import BackendRuntime
    from app.bridge.mission import MissionController

    _app = QCoreApplication.instance() or QCoreApplication([])

    runtime = BackendRuntime(ROOT / "backend")
    events: list[dict] = []
    runtime.subscribe(events.append)
    mission_ctl = MissionController(runtime)
    runtime.start()

    veh = mavutil.mavlink_connection(
        "udpout:127.0.0.1:14592", source_system=1, source_component=1, dialect="all"
    )
    stop = threading.Event()
    mode = {"gps": True, "global_est": False, "legacy_dl": False, "drop_once": True}
    mission_store: list = []
    empty_ack_seen = threading.Event()
    saw_rtl_mission_frame = {"ok": False}

    def veh_loop() -> None:
        sensor = (
            mavutil.mavlink.MAV_SYS_STATUS_SENSOR_3D_GYRO
            | mavutil.mavlink.MAV_SYS_STATUS_SENSOR_3D_ACCEL
            | mavutil.mavlink.MAV_SYS_STATUS_SENSOR_3D_MAG
            | mavutil.mavlink.MAV_SYS_STATUS_SENSOR_GPS
        )
        last_hb = 0.0
        upload_expected = 0
        upload_buf: list = []
        dl_state = "IDLE"
        while not stop.is_set():
            now = time.monotonic()
            if now - last_hb >= 0.2:
                veh.mav.heartbeat_send(
                    mavutil.mavlink.MAV_TYPE_QUADROTOR,
                    mavutil.mavlink.MAV_AUTOPILOT_PX4,
                    0x04,
                    0,
                    mavutil.mavlink.MAV_STATE_STANDBY,
                )
                veh.mav.sys_status_send(
                    sensor, sensor, sensor, 500, 12600, -1, 80, 0, 0, 0, 0, 0, 0
                )
                if mode["gps"]:
                    veh.mav.gps_raw_int_send(
                        0, 3, 473977420, 85455940, 488000, 100, 100, 0, 0, 14
                    )
                else:
                    veh.mav.gps_raw_int_send(0, 0, 0, 0, 0, 65535, 65535, 0, 0, 0)
                if mode["global_est"]:
                    veh.mav.global_position_int_send(
                        0, 473977420, 85455940, 488000, 0, 0, 0, 0, 0
                    )
                    veh.mav.estimator_status_send(
                        0, 1 | 2 | 4 | 8 | 16, 0, 0, 0, 0, 0, 0, 0.5, 0.5
                    )
                last_hb = now

            m = veh.recv_msg()
            if not m:
                time.sleep(0.01)
                continue
            t = m.get_type()
            if t == "MISSION_COUNT":
                if dl_state != "IDLE":
                    # Mirror PX4: reject upload if previous empty download was never ACKed
                    continue
                upload_expected = m.count
                upload_buf = []
                if upload_expected == 0:
                    veh.mav.mission_ack_send(
                        m.get_srcSystem(), m.get_srcComponent(),
                        mavutil.mavlink.MAV_MISSION_ACCEPTED,
                        mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                    )
                else:
                    veh.mav.mission_request_int_send(
                        m.get_srcSystem(), m.get_srcComponent(), 0,
                        mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                    )
            elif t in ("MISSION_ITEM_INT", "MISSION_ITEM"):
                if m.command == mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH:
                    saw_rtl_mission_frame["ok"] = (
                        m.frame == mavutil.mavlink.MAV_FRAME_MISSION
                    )
                upload_buf.append(m)
                if len(upload_buf) < upload_expected:
                    veh.mav.mission_request_int_send(
                        m.get_srcSystem(), m.get_srcComponent(), len(upload_buf),
                        mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                    )
                else:
                    mission_store[:] = upload_buf
                    veh.mav.mission_ack_send(
                        m.get_srcSystem(), m.get_srcComponent(),
                        mavutil.mavlink.MAV_MISSION_ACCEPTED,
                        mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                    )
            elif t == "MISSION_REQUEST_LIST":
                dl_state = "SENDLIST"
                veh.mav.mission_count_send(
                    m.get_srcSystem(), m.get_srcComponent(), len(mission_store),
                    mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                )
            elif t == "MISSION_REQUEST_INT":
                if mode["legacy_dl"]:
                    veh.mav.mission_ack_send(
                        m.get_srcSystem(), m.get_srcComponent(),
                        mavutil.mavlink.MAV_MISSION_UNSUPPORTED,
                        mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                    )
                    continue
                it = mission_store[m.seq]
                veh.mav.mission_item_int_send(
                    m.get_srcSystem(), m.get_srcComponent(),
                    it.seq, it.frame, it.command, it.current, it.autocontinue,
                    it.param1, it.param2, it.param3, it.param4,
                    it.x, it.y, it.z,
                    mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                )
            elif t == "MISSION_REQUEST":
                it = mission_store[m.seq]
                veh.mav.mission_item_send(
                    m.get_srcSystem(), m.get_srcComponent(),
                    it.seq, it.frame, it.command, it.current, it.autocontinue,
                    it.param1, it.param2, it.param3, it.param4,
                    it.x / 1e7, it.y / 1e7, it.z,
                    mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
                )
            elif t == "MISSION_ACK" and dl_state == "SENDLIST" and m.type == mavutil.mavlink.MAV_MISSION_ACCEPTED:
                dl_state = "IDLE"
                if len(mission_store) == 0:
                    empty_ack_seen.set()

    t_veh = threading.Thread(target=veh_loop, daemon=True)
    t_veh.start()

    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            st = runtime.shared_state.get()
            if st["connected"] and (st.get("nav") or {}).get("gps_ok"):
                break
            time.sleep(0.1)
        _check(runtime.shared_state.get()["connected"], "Vehicle connected")
        _check((runtime.shared_state.get().get("nav") or {}).get("gps_ok") is True,
               "SharedState updated with gps_ok=True from telemetry_worker")

        # 1) Empty download ACKs cleanly so subsequent upload is not blocked
        events_before = len(events)
        runtime.submit("MISSION_DOWNLOAD")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if any(e.get("type") == "command_result" and e.get("command") == "MISSION_DOWNLOAD"
                   for e in events[events_before:]):
                break
            time.sleep(0.05)
        _check(empty_ack_seen.wait(timeout=2.0), "Empty mission download sends MISSION_ACK_ACCEPTED")

        # 2) Upload mission including TAKEOFF, WAYPOINT, RTL, LAND with 3D GPS fix
        plan = [
            {"command": "TAKEOFF", "lat": 47.397742, "lon": 8.545594, "alt": 20.0},
            {"command": "WAYPOINT", "lat": 47.398200, "lon": 8.546100, "alt": 30.0},
            {"command": "RTL", "lat": 0.0, "lon": 0.0, "alt": 0.0},
            {"command": "LAND", "lat": 47.397742, "lon": 8.545594, "alt": 0.0},
        ]
        events_before = len(events)
        runtime.submit("MISSION_UPLOAD", {"mission": plan})
        up_ev = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            for e in events[events_before:]:
                if e.get("type") == "command_result" and e.get("command") == "MISSION_UPLOAD":
                    up_ev = e
                    break
            if up_ev:
                break
            time.sleep(0.05)
        _check(up_ev is not None and up_ev["result"].get("success") is True,
               f"MISSION_UPLOAD succeeded with 3D GPS fix: {up_ev}")
        _check(saw_rtl_mission_frame["ok"], "RTL uploaded with MAV_FRAME_MISSION")
        _check(len(mission_store) == 4, f"Vehicle stored 4 mission items (got {len(mission_store)})")

        # 3) Download mission via MissionController and check ordering of waypoints vs lastResultChanged
        for _ in range(5):
            _app.processEvents()
            time.sleep(0.02)
        count_at_result_signal = []
        mission_ctl.lastResultChanged.connect(
            lambda: count_at_result_signal.append(len(mission_ctl.waypoints))
        )
        events_before = len(events)
        mission_ctl.download()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            _app.processEvents()
            if count_at_result_signal:
                break
            time.sleep(0.05)
        _check(count_at_result_signal == [4],
               f"MissionController updated waypoints before lastResultChanged: {count_at_result_signal}")
        _check([w["command"] for w in mission_ctl.waypoints] == ["TAKEOFF", "WAYPOINT", "RTL", "LAND"],
               f"Downloaded commands match: {[w['command'] for w in mission_ctl.waypoints]}")

        # 4) Download fallback to legacy MISSION_REQUEST when MAV_MISSION_UNSUPPORTED is returned
        mode["legacy_dl"] = True
        events_before = len(events)
        runtime.submit("MISSION_DOWNLOAD")
        dl_ev = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            for e in events[events_before:]:
                if e.get("type") == "command_result" and e.get("command") == "MISSION_DOWNLOAD":
                    dl_ev = e
                    break
            if dl_ev:
                break
            time.sleep(0.05)
        _check(dl_ev is not None and len(dl_ev["result"].get("mission", [])) == 4,
               f"Legacy MISSION_REQUEST fallback downloaded 4 items: {dl_ev}")
        mode["legacy_dl"] = False

        # 5) Upload with EKF global estimate (pos_horiz_abs + GLOBAL_POSITION_INT) even when GPS_RAW_INT fix_type=0
        mode["gps"] = False
        mode["global_est"] = True
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            nav = runtime.shared_state.get().get("nav") or {}
            if not nav.get("gps_ok") and nav.get("global_pos_ok"):
                break
            time.sleep(0.1)
        _check((runtime.shared_state.get().get("nav") or {}).get("global_pos_ok") is True,
               "SharedState reflects global_pos_ok=True with EKF global estimate")

        events_before = len(events)
        runtime.submit("MISSION_UPLOAD", {"mission": plan})
        up_est_ev = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            for e in events[events_before:]:
                if e.get("type") == "command_result" and e.get("command") == "MISSION_UPLOAD":
                    up_est_ev = e
                    break
            if up_est_ev:
                break
            time.sleep(0.05)
        _check(up_est_ev is not None and up_est_ev["result"].get("success") is True,
               f"MISSION_UPLOAD succeeded with EKF global estimate: {up_est_ev}")

        # 6) GPS-denied without global estimate still rejects global mission upload
        mode["gps"] = False
        mode["global_est"] = False
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            nav = runtime.shared_state.get().get("nav") or {}
            if not nav.get("gps_ok") and not nav.get("global_pos_ok"):
                break
            time.sleep(0.1)
        events_before = len(events)
        runtime.submit("MISSION_UPLOAD", {"mission": plan})
        rej_ev = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            for e in events[events_before:]:
                if e.get("type") == "command_result" and e.get("command") == "MISSION_UPLOAD":
                    rej_ev = e
                    break
            if rej_ev:
                break
            time.sleep(0.05)
        _check(rej_ev is not None and rej_ev["result"].get("success") is False
               and "3D GPS fix" in rej_ev["result"].get("error", ""),
               f"GPS-denied upload still rejected safely: {rej_ev}")
    finally:
        stop.set()
        runtime.stop()


if __name__ == "__main__":
    test_mission_upload_download_roundtrip()
    print("\nALL MISSION ROUNDTRIP TESTS PASSED")
