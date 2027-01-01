import math
import threading
import time
from queue import Empty
from typing import Any

from mavlink.battery_policy import battery_policy
from mavlink.mode_manager import decode_mode

# MODE REQUIREMENTS
_RC_MODES_PX4 = {"MANUAL", "STABILIZED", "ACRO", "RATTITUDE", "ALTCTL"}
_GPS_MODES_PX4 = {
    "LOITER", "MISSION", "RTL", "RTGS", "FOLLOW_ME", "PRECLAND", "AUTO_READY", "GUIDED",
}
_LOCAL_POS_MODES_PX4 = {"POSCTL", "POS_SLOW", "GUIDED_NOGPS", "TRACEBACK", "TAKEOFF", "LAND"}
_RC_MODES_ARDUCOPTER = {"STABILIZE", "ACRO", "ALT_HOLD", "DRIFT", "SPORT"}
_GPS_MODES_ARDUCOPTER = {"LOITER", "AUTO", "RTL", "CIRCLE", "LAND", "POSHOLD", "GUIDED"}
_LOCAL_POS_MODES_ARDUCOPTER = {"GUIDED_NOGPS"}

UINT16_MAX = 65535
VELOCITY_STALE_S = 2.0      # EKF/VFR velocity older than this is dropped
SENSOR_STALE_S = 2.5        # flow / rangefinder / local_position staleness
GPS_RAW_STALE_S = 5.0       # raw GPS coordinate fallback window
GPS_OK_TIMEOUT_S = 2.0      # drop gps_ok if no fix_type >= 3 arrives for this long
GPS_LOSS_FALLBACK_S = 1.5   # seconds of gps_ok=False while armed in GPS mode before auto-Hold
KILL_MIN_ALT_M = 1.0        # armed->disarmed above this AGL is a mid-air cut
KILL_GROUND_CLEAR_S = 5.0   # disarmed + on the ground this long => kill state clears
EKF_GPS_DIVERGENCE_WARN_M = 15.0
EKF_GPS_DIVERGENCE_CLEAR_M = 8.0
STATUSTEXT_ALERT_DEDUP_S = 15.0
_STATUSTEXT_NAV_WARN_KEYS = (
    "JAMMING",
    "MAGNETIC",
    "YAW ESTIMATE",
    "HORIZONTAL POS",
    "SPEED ACCURACY",
    "SWITCHING TO RETURN",
    "DISTANCE SENSOR",
    "ATTITUDE FAILURE",
    "PREFLIGHT FAIL",
    "NO VALID DATA",
)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _valid_lat_lon(lat_e7, lon_e7) -> bool:
    if lat_e7 is None or lon_e7 is None:
        return False
    return (
        not (lat_e7 == 0 and lon_e7 == 0)
        and -900_000_000 <= lat_e7 <= 900_000_000
        and -1_800_000_000 <= lon_e7 <= 1_800_000_000
    )


def requires_manual_input(mode: str, autopilot: str = "PX4") -> bool:
    if autopilot == "PX4":
        return mode in _RC_MODES_PX4
    elif autopilot == "ArduPilot":
        return mode in _RC_MODES_ARDUCOPTER
    return False


def requires_gps(mode: str, autopilot: str = "PX4") -> bool:
    if autopilot == "PX4":
        return mode in _GPS_MODES_PX4
    elif autopilot == "ArduPilot":
        return mode in _GPS_MODES_ARDUCOPTER
    return False


def requires_local_pos(mode: str, autopilot: str = "PX4") -> bool:
    if autopilot == "PX4":
        return mode in _LOCAL_POS_MODES_PX4
    elif autopilot == "ArduPilot":
        return mode in _LOCAL_POS_MODES_ARDUCOPTER
    return False


def pack_voltage_v(msg) -> float | None:
    """Pack voltage from BATTERY_STATUS.

    `voltages[]` holds PER-CELL millivolts (UINT16_MAX = unused). The old code
    took the first cell (~4 V) as the pack voltage, so the HUD flickered
    between ~16 V (SYS_STATUS) and ~4 V (BATTERY_STATUS)."""
    cells = list(getattr(msg, "voltages", []) or [])
    cells += list(getattr(msg, "voltages_ext", []) or [])
    valid = [v for v in cells if 0 < v < UINT16_MAX]
    return round(sum(valid) / 1000.0, 2) if valid else None


# TELEMETRY WORKER
def telemetry_worker(
    msg_queue,
    event_bus,
    state_queue,
    health_queue,
    shared_state,
    command_handler,
    mission_downloader,
    mission_uploader,
    fence_uploader,
    fence_downloader,
    status_logger,
    mav_conn=None,
    out_queue=None,
    mode_registry=None,
):
    print("Telemetry Worker started (V3)")

    last_heartbeat_time = None
    connection_alive = False

    last_publish_time = 0
    publish_interval = 0.1  # 10Hz

    state: dict[str, dict[str, Any] | None] = {
        "attitude": None, "position": None, "raw_position": None,
        "battery": None, "heartbeat": None,
        "gps_raw": None, "signal": None, "velocity": None, "vfr_hud": None,
        "optical_flow": None, "rangefinder": None, "local_position": None,
        "estimator": None, "nav": None, "sys_health": None,
    }
    stamps: dict[str, float] = {}   # monotonic time of last update per key
    ekf_velocity_ts = 0.0
    optical_flow_ts = 0.0
    rangefinder_ts = 0.0
    local_pos_ts = 0.0
    estimator_ts = 0.0
    global_pos_ts = 0.0
    global_pos_valid_ts = 0.0
    ekf_global_pos: tuple[float, float] | None = None
    raw_gps_pos: tuple[float, float, float | None, float | None] | None = None
    raw_gps_pos_ts = 0.0
    has_downward_rangefinder = False
    last_radio_status_ts = 0.0
    statustext_alert_times: dict[str, float] = {}

    health_state = {"ready": False, "reason": "INIT", "message": "Initializing..."}

    gps_ok = False
    rc_ok = False
    current_mode = "UNKNOWN"
    last_rc_ok_time = 0.0
    RC_LOST_TIMEOUT = 2.0
    last_gps_ok_time = 0.0

    last_not_ready_time = 0.0
    last_ready_time = 0.0
    READY_HYSTERESIS = 2.5
    NOT_READY_HOLD = 1.5

    kill_switch_active = False
    kill_since = 0.0
    was_armed = False
    gps_lost_since = 0.0
    gps_fallback_latched = False
    ekf_gps_rejected_latched = False
    ekf_gps_diverged_latched = False
    rf_was_valid = False
    rf_oob_latched = False

    def trigger_nongps_hold(lost_mode: str) -> None:
        if not hasattr(command_handler, "hold"):
            return
        event_bus.publish_sync({
            "type": "alert",
            "timestamp": time.time(),
            "level": "warning",
            "message": f"GPS lost in {lost_mode} — switching to non-GPS Hold",
        })

        def _run() -> None:
            try:
                res = command_handler.hold(allow_gps=False)
            except TypeError:
                res = command_handler.hold()
            except Exception as exc:  # noqa: BLE001 — never crash fallback thread
                res = {"error": str(exc)}
            event_bus.publish_sync({
                "type": "command_result",
                "command": "HOLD",
                "result": res,
            })
            if isinstance(res, dict) and "error" in res:
                event_bus.publish_sync({
                    "type": "alert",
                    "timestamp": time.time(),
                    "level": "critical",
                    "message": f"Auto Hold fallback failed: {res['error']}",
                })

        threading.Thread(target=_run, daemon=True, name="gps-hold-fallback").start()

    def autopilot_name() -> str:
        return (mav_conn.get_autopilot() if mav_conn else None) or "PX4"

    def link_alive() -> bool:
        # ONE liveness definition shared with the reader and state worker
        # (was 2 s here vs 5 s in connection.py, so the HUD flapped).
        if mav_conn is not None:
            return mav_conn.is_vehicle_alive()
        return bool(last_heartbeat_time and time.monotonic() - last_heartbeat_time <= 5.0)

    def snapshot() -> dict[str, Any]:
        # sub-dicts are replaced (never mutated) so a shallow copy is a safe
        # point-in-time view for the consumer threads.
        return dict(state)

    def emit_telemetry(now: float, alive: bool) -> None:
        event = {
            "type": "telemetry",
            "timestamp": now,
            "connected": alive,
            "data": snapshot() if alive else None,
        }
        event_bus.publish_sync(event)
        # Desktop mirror. This MUST also carry link-loss events: previously the
        # "connected: False" event only went to the web bus, so the desktop HUD
        # froze on the last frame and kept claiming a live vehicle.
        if out_queue is not None:
            out_queue.put(event)

    def rel_alt() -> float:
        pos = state.get("position")
        if pos and pos.get("alt") is not None:
            return float(pos["alt"])
        lpos = state.get("local_position")
        if lpos and lpos.get("alt") is not None:
            return float(lpos["alt"])
        rf = state.get("rangefinder")
        if rf and rf.get("valid") and rf.get("distance_m") is not None:
            return float(rf["distance_m"])
        return 0.0

    while True:
        try:
            msg = msg_queue.get(timeout=0.5)
        except Empty:
            if connection_alive and not link_alive():
                now = time.time()
                connection_alive = False
                shared_state.update(connected=False, gps={}, nav={})
                for key in state:
                    state[key] = None       # never show stale data after a drop
                ekf_global_pos = None
                global_pos_valid_ts = 0.0
                raw_gps_pos = None
                raw_gps_pos_ts = 0.0
                ekf_gps_rejected_latched = False
                ekf_gps_diverged_latched = False
                rf_was_valid = False
                rf_oob_latched = False
                health_state.update(ready=False, reason="LINK", message="Vehicle not connected")
                event_bus.publish_sync({
                    "type": "health",
                    "data": {"ready": False, "reason": "LINK",
                             "last_message": "Vehicle not connected", "ts": now},
                })
                emit_telemetry(now, False)
            continue

        # Ignore other systems/components (second GCS, gimbal, companion...).
        if mav_conn is not None and not mav_conn.is_vehicle_message(msg):
            continue

        state_queue.put(msg)
        health_queue.put(msg)

        command_handler.handle_message(msg)
        mission_downloader.handle_message(msg)
        mission_uploader.handle_message(msg)
        fence_uploader.handle_message(msg)
        fence_downloader.handle_message(msg)
        status_logger.handle_message(msg)

        msg_type = msg.get_type()
        mono = time.monotonic()

        if msg_type == "ATTITUDE":
            yaw_deg = (msg.yaw * 180.0 / 3.141592653589793) % 360.0
            state["attitude"] = {
                "roll": msg.roll,
                "pitch": msg.pitch,
                "yaw": msg.yaw,
                "yawspeed": float(getattr(msg, "yawspeed", 0.0) or 0.0),
            }
            shared_state.update(yaw=yaw_deg)

        elif msg_type == "GLOBAL_POSITION_INT":
            # lat/lon (0,0) is "no fix yet", not Null Island: publishing it
            # teleported the map marker and latched planner HOME at (0,0).
            # Accept valid non-zero EKF coordinates even while acquiring a 3D lock
            # or dead-reckoning; when absent, fall back to raw GPS if available.
            has_pos = _valid_lat_lon(msg.lat, msg.lon)
            has_raw = (
                not has_pos
                and raw_gps_pos is not None
                and (mono - raw_gps_pos_ts <= GPS_RAW_STALE_S)
            )
            prev = state.get("position") or {}
            lpos_cur = state.get("local_position")
            rf_cur = state.get("rangefinder")
            if has_pos:
                alt_rel = msg.relative_alt / 1000.0
                global_pos_valid_ts = mono
                lat_v = msg.lat / 1e7
                lon_v = msg.lon / 1e7
                alt_msl_v = msg.alt / 1000.0
                ekf_global_pos = (lat_v, lon_v)
            else:
                if lpos_cur and (mono - local_pos_ts <= SENSOR_STALE_S):
                    alt_rel = float(lpos_cur["alt"])
                elif rf_cur and rf_cur.get("valid") and (mono - rangefinder_ts <= SENSOR_STALE_S):
                    alt_rel = float(rf_cur["distance_m"])
                else:
                    alt_rel = msg.relative_alt / 1000.0
                if has_raw and raw_gps_pos is not None:
                    lat_v, lon_v, alt_msl_v, _ = raw_gps_pos
                else:
                    lat_v, lon_v, alt_msl_v = None, None, None
            state["position"] = {
                "lat": lat_v,
                "lon": lon_v,
                "alt": alt_rel,
                "alt_msl": alt_msl_v,
                "hdg": (msg.hdg / 100.0) if msg.hdg != UINT16_MAX else prev.get("hdg"),
            }
            global_pos_ts = mono

        elif msg_type == "SYS_STATUS":
            previous = state["battery"] or {}
            voltage = (msg.voltage_battery / 1000.0
                       if 0 < msg.voltage_battery < UINT16_MAX else previous.get("voltage", 0))
            raw_rem = getattr(msg, "battery_remaining", -1)
            remaining = raw_rem if 0 <= raw_rem <= 100 else (None if raw_rem < 0 else previous.get("remaining_vehicle"))
            state["battery"] = {
                "voltage": voltage,
                "remaining": battery_policy.remaining(remaining, voltage),
                "remaining_vehicle": remaining,
            }
            s_present = int(getattr(msg, "onboard_control_sensors_present", 0) or 0)
            s_enabled = int(getattr(msg, "onboard_control_sensors_enabled", 0) or 0)
            s_health = int(getattr(msg, "onboard_control_sensors_health", 0) or 0)
            s_active = (s_present & s_enabled) if (s_present and s_enabled) else (s_enabled or s_present)
            state["sys_health"] = {
                "prearm_ok": bool(s_health & 268435456) if (s_active & 268435456) else None,
                "rangefinder_health_ok": bool(s_health & 256) if (s_active & 256) else None,
                "battery_health_ok": bool(s_health & 33554432) if (s_active & 33554432) else None,
                "gyro_ok": bool(s_health & 1) if (s_active & 1) else None,
                "accel_ok": bool(s_health & 2) if (s_active & 2) else None,
                "mag_ok": bool(s_health & 4) if (s_active & 4) else None,
                "gps_health_ok": bool(s_health & 32) if (s_active & 32) else None,
                "flow_health_ok": bool(s_health & 64) if (s_active & 64) else None,
                "rc_health_ok": bool(s_health & 65536) if (s_active & 65536) else None,
                "ahrs_ok": bool(s_health & 2097152) if (s_active & 2097152) else None,
            }

        elif msg_type == "BATTERY_STATUS":
            if int(getattr(msg, "id", 0) or 0) in (0, 255):
                previous = state["battery"] or {}
                voltage = pack_voltage_v(msg)
                raw_rem = getattr(msg, "battery_remaining", -1)
                remaining = raw_rem if 0 <= raw_rem <= 100 else previous.get("remaining_vehicle")
                pack_v = voltage if voltage is not None else previous.get("voltage", 0)
                state["battery"] = {
                    "voltage": pack_v,
                    "remaining": battery_policy.remaining(remaining, pack_v),
                    "remaining_vehicle": remaining,
                }

        elif msg_type == "HEARTBEAT":
            last_heartbeat_time = mono
            shared_state.update(connected=True)
            if not connection_alive:
                print(" Vehicle connected (V3 worker)")
            connection_alive = True

            if mode_registry is not None:
                current_mode = mode_registry.decode_mode(msg.custom_mode, autopilot_name())
            else:
                current_mode = decode_mode(msg.custom_mode, autopilot_name())
            is_armed = bool(msg.base_mode & 128)
            state["heartbeat"] = {"armed": is_armed, "mode": current_mode}

            if was_armed and not is_armed and rel_alt() > KILL_MIN_ALT_M:
                kill_switch_active = True
                kill_since = time.time()
                print(f"KILL SWITCH DETECTED — alt={rel_alt():.1f}m AGL")
                event_bus.publish_sync({
                    "type": "health",
                    "data": {"ready": False, "reason": "KILL",
                             "last_message": "⚠ KILL SWITCH — motors cut", "ts": time.time()},
                })
            elif is_armed and kill_switch_active:
                kill_switch_active = False
                print("Kill switch cleared — re-armed")
            was_armed = is_armed

            if msg.base_mode & 64:
                rc_ok = True
                last_rc_ok_time = time.time()
            elif time.time() - last_rc_ok_time > RC_LOST_TIMEOUT:
                rc_ok = False

        elif msg_type == "STATUSTEXT":
            severity = msg.severity   # 0 Emergency … 4 Warning, 6 Info
            text = msg.text.rstrip("\x00").strip()
            upper = text.upper()
            # Only an explicit KILL SWITCH message latches the KILL state. A PX4
            # "Failsafe mode enabled" (very common in SITL / without RC), a
            # crash-detected or motor warning is an ALERT, not a kill: latching
            # it left the HUD on "NOT READY · KILL" while disarmed on the ground.
            if "KILL SWITCH" in upper:
                kill_switch_active = True
                kill_since = time.time()
                print(f"STATUSTEXT [{severity}]: {text}")
                event_bus.publish_sync({
                    "type": "health",
                    "data": {"ready": False, "reason": "KILL",
                             "last_message": f"⚠ {text}", "ts": time.time()},
                })
            elif "FAILSAFE" in upper and any(w in upper for w in ("DISABLED", "CLEARED", "OFF", "RECOVERED", "NORMAL")):
                statustext_alert_times.clear()
                event_bus.publish_sync({"type": "alert_clear", "scope": "failsafe", "timestamp": time.time()})
            elif any(p in upper for p in ("READY FOR TAKEOFF", "PREFLIGHT CHECKS PASSED", "PREARM CHECKS PASSED")):
                statustext_alert_times.clear()
                event_bus.publish_sync({"type": "alert_clear", "scope": "preflight", "timestamp": time.time()})
            elif "JAMMING" in upper and any(w in upper for w in ("CLEARED", "ENDED", "STOPPED", "NORMAL", "NO LONGER", "RECOVERED")):
                statustext_alert_times.clear()
                event_bus.publish_sync({"type": "alert_clear", "scope": "gps", "timestamp": time.time()})
            elif severity <= 2 or (
                severity <= 4
                and (
                    ("CRASH" in upper)
                    or ("FAILSAFE" in upper and not any(w in upper for w in ("DISABLED", "CLEARED", "OFF", "RECOVERED", "NORMAL")))
                )
            ) or (severity <= 3 and "MOTOR" in upper):
                print(f"STATUSTEXT [{severity}]: {text}")
                event_bus.publish_sync({
                    "type": "alert", "timestamp": time.time(),
                    "level": "critical" if severity <= 2 else "warning",
                    "message": text[:80],
                })
            elif severity <= 4 and any(k in upper for k in _STATUSTEXT_NAV_WARN_KEYS):
                last_seen = statustext_alert_times.get(upper, 0.0)
                if mono - last_seen >= STATUSTEXT_ALERT_DEDUP_S:
                    statustext_alert_times[upper] = mono
                    print(f"STATUSTEXT [{severity}]: {text}")
                    event_bus.publish_sync({
                        "type": "alert", "timestamp": time.time(),
                        "level": "critical" if ("JAMMING" in upper or "YAW ESTIMATE" in upper) else "warning",
                        "message": text[:80],
                    })

        elif msg_type == "GPS_RAW_INT":
            fix_type = msg.fix_type
            if fix_type >= 3:
                gps_ok = True
                last_gps_ok_time = mono
            elif mono - last_gps_ok_time > 1.0:
                gps_ok = False
            state["gps_raw"] = {
                "fix_type": fix_type,
                "satellites": msg.satellites_visible,
                "hdop": msg.eph / 100.0 if msg.eph != UINT16_MAX else None,
                "vdop": msg.epv / 100.0 if msg.epv != UINT16_MAX else None,
                "cog": msg.cog / 100.0 if msg.cog != UINT16_MAX else None,
                "vel": msg.vel / 100.0 if msg.vel != UINT16_MAX else None,
            }
            shared_state.update(gps=state["gps_raw"])
            # Update map coordinates as soon as GPS has >= 2D fix (acquiring or 3D)
            # when EKF GLOBAL_POSITION_INT is not yet publishing a valid position.
            if fix_type >= 2 and _valid_lat_lon(getattr(msg, "lat", None), getattr(msg, "lon", None)):
                raw_alt_mm = getattr(msg, "alt", None)
                raw_alt_msl = (raw_alt_mm / 1000.0) if raw_alt_mm is not None else None
                raw_cog = (msg.cog / 100.0) if msg.cog != UINT16_MAX else None
                raw_gps_pos = (msg.lat / 1e7, msg.lon / 1e7, raw_alt_msl, raw_cog)
                raw_gps_pos_ts = mono
                state["raw_position"] = {
                    "lat": raw_gps_pos[0],
                    "lon": raw_gps_pos[1],
                    "alt_msl": raw_gps_pos[2],
                    "fix_type": fix_type,
                    "satellites": msg.satellites_visible,
                    "eph": state["gps_raw"]["hdop"],
                }
                prev_pos = state.get("position") or {}
                if prev_pos.get("lat") is None or (mono - global_pos_valid_ts > SENSOR_STALE_S):
                    state["position"] = {
                        "lat": raw_gps_pos[0],
                        "lon": raw_gps_pos[1],
                        "alt": prev_pos.get("alt") if prev_pos.get("alt") is not None else rel_alt(),
                        "alt_msl": raw_gps_pos[2] if raw_gps_pos[2] is not None else prev_pos.get("alt_msl"),
                        "hdg": prev_pos.get("hdg") if prev_pos.get("hdg") is not None else raw_cog,
                    }
            elif fix_type < 2:
                raw_gps_pos = None
                raw_gps_pos_ts = 0.0
                state["raw_position"] = None

        elif msg_type == "LOCAL_POSITION_NED":
            vx, vy, vz = msg.vx, msg.vy, msg.vz
            state["velocity"] = {
                "vx": vx, "vy": vy, "vz": vz,
                "speed": round((vx ** 2 + vy ** 2) ** 0.5, 2),
                "vertical": round(-vz, 2),
                "source": "EKF",
            }
            state["local_position"] = {
                "x": round(float(msg.x), 3),
                "y": round(float(msg.y), 3),
                "z": round(float(msg.z), 3),
                "alt": round(float(-msg.z), 2),
            }
            if not gps_ok and state.get("position") is not None and state["position"].get("lat") is None:
                state["position"] = {**state["position"], "alt": round(float(-msg.z), 2)}
            ekf_velocity_ts = mono
            local_pos_ts = mono
            stamps["velocity"] = mono

        elif msg_type == "OPTICAL_FLOW_RAD":
            quality = int(getattr(msg, "quality", 0) or 0)
            dt_s = (getattr(msg, "integration_time_us", 0) or 0) / 1e6
            ix = float(getattr(msg, "integrated_x", 0.0) or 0.0)
            iy = float(getattr(msg, "integrated_y", 0.0) or 0.0)
            dist = float(getattr(msg, "distance", -1.0) or -1.0)
            state["optical_flow"] = {
                "quality": quality,
                "flow_x": round(ix / dt_s, 3) if dt_s > 0 else 0.0,
                "flow_y": round(iy / dt_s, 3) if dt_s > 0 else 0.0,
                "distance_m": round(dist, 2) if dist > 0 else None,
                "source": "OPTICAL_FLOW_RAD",
            }
            optical_flow_ts = mono
            if dist > 0 and (mono - rangefinder_ts > SENSOR_STALE_S or state.get("rangefinder") is None):
                state["rangefinder"] = {
                    "distance_m": round(dist, 2),
                    "min_m": 0.0,
                    "max_m": 0.0,
                    "quality": quality,
                    "valid": True,
                    "orientation": 25,
                    "source": "OPTICAL_FLOW_RAD",
                }
                rangefinder_ts = mono

        elif msg_type == "OPTICAL_FLOW":
            quality = int(getattr(msg, "quality", 0) or 0)
            dist = float(getattr(msg, "ground_distance", -1.0) or -1.0)
            state["optical_flow"] = {
                "quality": quality,
                "flow_x": round(float(getattr(msg, "flow_comp_m_x", 0.0) or 0.0), 3),
                "flow_y": round(float(getattr(msg, "flow_comp_m_y", 0.0) or 0.0), 3),
                "distance_m": round(dist, 2) if dist > 0 else None,
                "source": "OPTICAL_FLOW",
            }
            optical_flow_ts = mono
            if dist > 0 and (mono - rangefinder_ts > SENSOR_STALE_S or state.get("rangefinder") is None):
                state["rangefinder"] = {
                    "distance_m": round(dist, 2),
                    "min_m": 0.0,
                    "max_m": 0.0,
                    "quality": quality,
                    "valid": True,
                    "orientation": 25,
                    "source": "OPTICAL_FLOW",
                }
                rangefinder_ts = mono

        elif msg_type == "DISTANCE_SENSOR":
            orientation = int(getattr(msg, "orientation", 0) or 0)
            if orientation == 25:
                has_downward_rangefinder = True
            if not has_downward_rangefinder or orientation == 25:
                cur = int(getattr(msg, "current_distance", 0) or 0)
                min_d = int(getattr(msg, "min_distance", 0) or 0)
                max_d = int(getattr(msg, "max_distance", 0) or 0)
                valid = (cur > 0) and (min_d <= cur <= max_d if max_d > min_d > 0 else True)
                sq = int(getattr(msg, "signal_quality", -1) if getattr(msg, "signal_quality", None) is not None else -1)
                state["rangefinder"] = {
                    "distance_m": round(cur / 100.0, 2),
                    "min_m": round(min_d / 100.0, 2),
                    "max_m": round(max_d / 100.0, 2),
                    "quality": sq,
                    "valid": valid,
                    "orientation": orientation,
                    "source": "DISTANCE_SENSOR",
                }
                rangefinder_ts = mono

        elif msg_type == "ESTIMATOR_STATUS":
            flags = int(getattr(msg, "flags", 0) or 0)
            state["estimator"] = {
                "flags": flags,
                "attitude": bool(flags & 1),
                "vel_horiz": bool(flags & 2),
                "vel_vert": bool(flags & 4),
                "pos_horiz_rel": bool(flags & 8),
                "pos_horiz_abs": bool(flags & 16),
                "pos_vert_abs": bool(flags & 32),
                "pos_vert_agl": bool(flags & 64),
                "pos_horiz_acc": round(float(getattr(msg, "pos_horiz_accuracy", 0.0) or 0.0), 2),
                "pos_vert_acc": round(float(getattr(msg, "pos_vert_accuracy", 0.0) or 0.0), 2),
            }
            estimator_ts = mono

        elif msg_type == "VFR_HUD":
            thr = getattr(msg, "throttle", None)
            if thr is not None:
                state["vfr_hud"] = {
                    "throttle": max(0, min(100, int(thr))),
                    "airspeed": round(float(getattr(msg, "airspeed", 0.0) or 0.0), 2),
                }
            # Fallback only while the EKF stream is absent *or has gone stale*
            # (the old one-way latch never resumed VFR_HUD after an EKF drop).
            if mono - ekf_velocity_ts > VELOCITY_STALE_S:
                state["velocity"] = {
                    "vx": None, "vy": None, "vz": None,
                    "speed": round(msg.groundspeed, 2),
                    "vertical": round(msg.climb, 2),
                    "source": "VFR_HUD",
                }
                stamps["velocity"] = mono

        elif msg_type in ("RC_CHANNELS", "RADIO_STATUS"):
            if msg_type == "RC_CHANNELS":
                chancount = int(getattr(msg, "chancount", 0) or 0)
                chans = [
                    int(getattr(msg, f"chan{i}_raw", 65535) or 65535)
                    for i in range(1, 9)
                ]
                valid_chans = [c if 800 <= c <= 2200 else 0 for c in chans]
                rx_ok = chancount > 0 and sum(1 for c in valid_chans[:4] if c > 0) >= 4
                state["rc_channels"] = {
                    "chancount": chancount,
                    "chans": valid_chans,
                    "rssi": int(getattr(msg, "rssi", 255) or 255),
                    "rx_ok": rx_ok,
                    "ts": mono,
                }
            rssi = msg.rssi
            if msg_type == "RADIO_STATUS":
                last_radio_status_ts = mono
            elif rssi == 255 and (mono - last_radio_status_ts <= 5.0) and state.get("signal") is not None:
                continue
            sig = {"rssi": rssi,
                   "percent": round((rssi / 254) * 100) if rssi != 255 else None,
                   "source": msg_type}
            if msg_type == "RADIO_STATUS":
                sig.update(noise=msg.noise, remrssi=msg.remrssi)
            state["signal"] = sig

        # THROTTLED PUBLISH
        now = time.time()
        if now - last_publish_time >= publish_interval:
            if connection_alive and not link_alive():
                connection_alive = False
                shared_state.update(connected=False, gps={}, nav={})
                ekf_global_pos = None
                global_pos_valid_ts = 0.0
                raw_gps_pos = None
                raw_gps_pos_ts = 0.0
                state["raw_position"] = None
                state["rc_channels"] = None
                ekf_gps_rejected_latched = False
                ekf_gps_diverged_latched = False
                rf_was_valid = False
                rf_oob_latched = False

            vel = state.get("velocity")
            if vel and mono - stamps.get("velocity", mono) > VELOCITY_STALE_S:
                state["velocity"] = None
            if state.get("optical_flow") and mono - optical_flow_ts > SENSOR_STALE_S:
                state["optical_flow"] = None
            if state.get("rangefinder") and mono - rangefinder_ts > SENSOR_STALE_S:
                state["rangefinder"] = None
            if state.get("local_position") and mono - local_pos_ts > SENSOR_STALE_S:
                state["local_position"] = None
            if state.get("estimator") and mono - estimator_ts > SENSOR_STALE_S:
                state["estimator"] = None
            if state.get("raw_position") and (raw_gps_pos is None or mono - raw_gps_pos_ts > GPS_RAW_STALE_S):
                state["raw_position"] = None

            flow_s = state.get("optical_flow")
            rf_s = state.get("rangefinder")
            lpos_s = state.get("local_position")
            est_s = state.get("estimator")

            # Fallback relative altitude when GLOBAL_POSITION_INT is not streamed (e.g. GPS-denied SITL)
            if (state.get("position") is None or mono - global_pos_ts > SENSOR_STALE_S) and (lpos_s or rf_s):
                prev_pos = state.get("position") or {}
                if raw_gps_pos is not None and (mono - raw_gps_pos_ts <= GPS_RAW_STALE_S):
                    fb_lat, fb_lon, fb_alt_msl, fb_cog = raw_gps_pos
                else:
                    fb_lat, fb_lon, fb_alt_msl, fb_cog = None, None, None, None
                state["position"] = {
                    "lat": fb_lat,
                    "lon": fb_lon,
                    "alt": rel_alt(),
                    "alt_msl": fb_alt_msl,
                    "hdg": prev_pos.get("hdg") if prev_pos.get("hdg") is not None else fb_cog,
                }
            else:
                cur_pos = state.get("position")
                if (
                    cur_pos is not None
                    and cur_pos.get("lat") is not None
                    and (mono - global_pos_valid_ts > GPS_RAW_STALE_S)
                    and (raw_gps_pos is None or mono - raw_gps_pos_ts > GPS_RAW_STALE_S)
                ):
                    state["position"] = {**cur_pos, "lat": None, "lon": None, "alt_msl": None}

            flow_ok = bool(flow_s and flow_s.get("quality", 0) > 0)
            rf_ok = bool(rf_s and rf_s.get("valid", False))
            est_rel_ok = bool(est_s and (est_s.get("pos_horiz_rel") or est_s.get("vel_horiz")))
            est_abs_ok = bool(est_s and est_s.get("pos_horiz_abs"))
            local_pos_ok = bool(lpos_s) and (est_s is None or est_rel_ok or est_abs_ok)

            if gps_ok and mono - last_gps_ok_time > GPS_OK_TIMEOUT_S:
                gps_ok = False

            ekf_gps_fused: bool | None = est_abs_ok if est_s is not None else None
            ekf_gps_diff_m: float | None = None
            if (
                ekf_global_pos is not None
                and global_pos_valid_ts > 0
                and (mono - global_pos_valid_ts <= SENSOR_STALE_S)
                and raw_gps_pos is not None
                and (mono - raw_gps_pos_ts <= GPS_RAW_STALE_S)
            ):
                ekf_gps_diff_m = round(
                    _haversine_m(ekf_global_pos[0], ekf_global_pos[1], raw_gps_pos[0], raw_gps_pos[1]),
                    1,
                )

            has_global_est = (
                global_pos_valid_ts > 0
                and (mono - global_pos_valid_ts <= GPS_RAW_STALE_S)
                and (est_abs_ok or state.get("gps_raw") is None)
            )
            global_pos_ok = gps_ok or has_global_est

            if gps_ok:
                if est_s is not None and not est_abs_ok:
                    nav_source = "DR+FLOW" if (flow_ok or est_rel_ok) else "DR (NO-GPS)"
                else:
                    nav_source = "GPS+FLOW" if (flow_ok and rf_ok) else "GPS"
            elif has_global_est:
                nav_source = "GLOBAL"
            elif (flow_ok or est_rel_ok) and local_pos_ok:
                nav_source = "FLOW+RNG" if rf_ok else "FLOW"
            elif local_pos_ok:
                nav_source = "LOCAL"
            else:
                nav_source = "NONE"

            state["nav"] = {
                "source": nav_source,
                "gps_ok": gps_ok,
                "global_pos_ok": global_pos_ok,
                "flow_ok": flow_ok,
                "rangefinder_ok": rf_ok,
                "local_pos_ok": local_pos_ok,
                "ekf_gps_fused": ekf_gps_fused,
                "ekf_gps_diff_m": ekf_gps_diff_m,
                "ekf_pos_horiz_acc": est_s.get("pos_horiz_acc") if est_s else None,
            }
            if connection_alive:
                shared_state.update(gps=state.get("gps_raw") or {}, nav=state["nav"])

            # A kill that has landed (disarmed, on the ground) clears itself; it
            # must not strand the HUD in NOT READY until the next arm.
            hb_state = state.get("heartbeat") or {}
            if kill_switch_active and not hb_state.get("armed", False) \
                    and rel_alt() <= 0.5 and now - kill_since > KILL_GROUND_CLEAR_S:
                kill_switch_active = False
                print("Kill state cleared — vehicle is on the ground")

            autopilot = autopilot_name()
            is_armed_now = bool(hb_state.get("armed", False))

            if connection_alive and gps_ok and est_s is not None and not est_abs_ok:
                if not ekf_gps_rejected_latched:
                    ekf_gps_rejected_latched = True
                    event_bus.publish_sync({
                        "type": "alert",
                        "timestamp": now,
                        "level": "critical",
                        "message": "EKF2 rejected GPS — dead-reckoning active",
                    })
            else:
                ekf_gps_rejected_latched = False

            if connection_alive and ekf_gps_diff_m is not None and ekf_gps_diff_m >= EKF_GPS_DIVERGENCE_WARN_M:
                if not ekf_gps_diverged_latched:
                    ekf_gps_diverged_latched = True
                    event_bus.publish_sync({
                        "type": "alert",
                        "timestamp": now,
                        "level": "critical",
                        "message": f"EKF vs Raw GPS diverged ({ekf_gps_diff_m:.0f} m)",
                    })
            elif ekf_gps_diff_m is None or ekf_gps_diff_m < EKF_GPS_DIVERGENCE_CLEAR_M:
                ekf_gps_diverged_latched = False

            if connection_alive and is_armed_now and rf_s is not None:
                if rf_s.get("valid", False):
                    rf_was_valid = True
                    rf_oob_latched = False
                elif rf_was_valid and not rf_oob_latched:
                    rf_oob_latched = True
                    event_bus.publish_sync({
                        "type": "alert",
                        "timestamp": now,
                        "level": "warning",
                        "message": "LiDAR out of range — no AGL fallback",
                    })
            elif not is_armed_now or not connection_alive:
                rf_was_valid = False
                rf_oob_latched = False
            if not connection_alive or not is_armed_now or gps_ok:
                gps_lost_since = 0.0
                gps_fallback_latched = False
            elif requires_gps(current_mode, autopilot):
                if not gps_lost_since:
                    gps_lost_since = mono
                if not gps_fallback_latched and (mono - gps_lost_since >= GPS_LOSS_FALLBACK_S):
                    gps_fallback_latched = True
                    trigger_nongps_hold(current_mode)
            else:
                gps_lost_since = 0.0

            not_ready_reason = None
            not_ready_msg = None
            if not connection_alive:
                not_ready_reason, not_ready_msg = "LINK", "Vehicle not connected"
            elif kill_switch_active:
                # KILL used to be published once and then overwritten by the
                # next 10 Hz readiness tick (gone in <3 s). It now holds until
                # the operator re-arms.
                not_ready_reason, not_ready_msg = "KILL", "Motors cut / failsafe"
            elif requires_manual_input(current_mode, autopilot) and not rc_ok:
                not_ready_reason, not_ready_msg = "RC", "No manual control input"
            elif requires_gps(current_mode, autopilot) and not gps_ok:
                not_ready_reason, not_ready_msg = "GPS", "No GPS lock"
            elif requires_local_pos(current_mode, autopilot) and not (gps_ok or local_pos_ok):
                not_ready_reason, not_ready_msg = "NAV", "No GPS or FlowRange lock"

            if not_ready_reason:
                if now - last_ready_time > NOT_READY_HOLD or not_ready_reason == "KILL":
                    last_not_ready_time = now
                    health_state.update(ready=False, reason=not_ready_reason, message=not_ready_msg)
            elif now - last_not_ready_time > READY_HYSTERESIS:
                health_state.update(ready=True, reason="OK", message="System ready")
                last_ready_time = now

            event_bus.publish_sync({
                "type": "health",
                "data": {"ready": health_state["ready"], "reason": health_state["reason"],
                         "last_message": health_state["message"], "ts": now},
            })
            emit_telemetry(now, connection_alive)
            last_publish_time = now
