import math
import threading
import time
from collections import deque

from mavlink.command_guard import CommandType
from mavlink.mode_manager import decode_mode, get_mode_map
from pymavlink import mavutil

_POS_MASK_XYZ = 0x0DF8      # ignore vx/vy/vz, afx/afy/afz, yaw, yaw_rate
_POS_MASK_XYZ_YAW = 0x09F8  # ignore vx/vy/vz, afx/afy/afz, yaw_rate (keep yaw)

_RESULT_NAMES = {
    0: "ACCEPTED", 1: "TEMPORARILY_REJECTED", 2: "DENIED", 3: "UNSUPPORTED",
    4: "FAILED", 5: "IN_PROGRESS", 6: "CANCELLED",
}
_IN_PROGRESS = 5
POSITION_MAX_AGE_S = 3.0


def _result_name(code) -> str:
    return _RESULT_NAMES.get(int(code), f"CODE_{code}")


class CommandHandler:
    """MAVLink command layer.

    Thread model: commands run on the command worker thread, but KILL / RTL
    are executed on their own thread so they can never queue behind a slow
    ARM/TAKEOFF. COMMAND_ACKs are therefore stored per command id under a
    Condition — the previous shared list let one waiter pop (discard) the
    ACK another thread was waiting for.
    """

    def __init__(self, mav_conn, mode_registry=None):
        self.mav_conn = mav_conn
        self.mode_registry = mode_registry
        self._cv = threading.Condition()
        self._acks = {}                              # command id -> COMMAND_ACK
        self.mission_ack_queue = deque(maxlen=64)    # bounded (was an unbounded list)
        self.heartbeat_queue = deque(maxlen=8)       # idem — grew ~6 msgs/s forever
        self.position_queue = deque(maxlen=8)
        self.local_position_queue = deque(maxlen=8)
        self.attitude_queue = deque(maxlen=8)
        self.gps_raw_queue = deque(maxlen=8)
        self.estimator_queue = deque(maxlen=4)

    # ------------------------------------------------------------------ plumbing
    def _get_master(self):
        master = self.mav_conn.get_master()
        if not master:
            print("[CMD] No MAVLink connection")
            return None, None, None
        return master, master.target_system, master.target_component

    def _get_autopilot(self):
        return self.mav_conn.get_autopilot() or "UNKNOWN"

    def _get_mode_map(self):
        return get_mode_map(self._get_autopilot())

    def handle_message(self, msg):
        msg_type = msg.get_type()
        if msg_type == "COMMAND_ACK":
            with self._cv:
                self._acks[int(msg.command)] = msg
                self._cv.notify_all()
        elif msg_type == "MISSION_ACK":
            self.mission_ack_queue.append(msg)
        elif msg_type == "HEARTBEAT":
            self.heartbeat_queue.append(msg)
        elif msg_type == "GLOBAL_POSITION_INT":
            self.position_queue.append((time.monotonic(), msg))
        elif msg_type == "LOCAL_POSITION_NED":
            self.local_position_queue.append((time.monotonic(), msg))
        elif msg_type == "ATTITUDE":
            self.attitude_queue.append((time.monotonic(), msg))
        elif msg_type == "GPS_RAW_INT":
            self.gps_raw_queue.append((time.monotonic(), msg))
        elif msg_type == "ESTIMATOR_STATUS":
            self.estimator_queue.append((time.monotonic(), msg))

    def _latest_position(self):
        if not self.position_queue:
            return None
        ts, msg = self.position_queue[-1]
        return msg if time.monotonic() - ts <= POSITION_MAX_AGE_S else None

    def _latest_local_pos(self):
        if not self.local_position_queue:
            return None
        ts, msg = self.local_position_queue[-1]
        return msg if time.monotonic() - ts <= POSITION_MAX_AGE_S else None

    def _latest_yaw(self) -> float:
        if self.attitude_queue:
            ts, msg = self.attitude_queue[-1]
            if time.monotonic() - ts <= POSITION_MAX_AGE_S:
                return float(msg.yaw)
        return 0.0

    def _has_valid_gps(self) -> bool:
        now = time.monotonic()
        if self.gps_raw_queue:
            ts, g = self.gps_raw_queue[-1]
            if now - ts <= POSITION_MAX_AGE_S:
                return int(getattr(g, "fix_type", 0) or 0) >= 3
        pos = self._latest_position()
        if pos is None:
            return False
        lat = getattr(pos, "lat", 0)
        lon = getattr(pos, "lon", 0)
        return bool(
            (lat != 0 or lon != 0)
            and -900_000_000 <= lat <= 900_000_000
            and -1_800_000_000 <= lon <= 1_800_000_000
        )

    def _ekf_has_global_pos(self) -> bool:
        if not self.estimator_queue:
            return True
        ts, est = self.estimator_queue[-1]
        if time.monotonic() - ts > POSITION_MAX_AGE_S:
            return True
        return bool(int(getattr(est, "flags", 0) or 0) & 16)

    def _current_mode(self) -> str:
        if not self.heartbeat_queue:
            return "UNKNOWN"
        hb = self.heartbeat_queue[-1]
        ap = self._get_autopilot()
        if self.mode_registry is not None:
            return self.mode_registry.decode_mode(hb.custom_mode, ap)
        return decode_mode(hb.custom_mode, ap)

    def _mode_exists(self, mode: str) -> bool:
        if self.mode_registry is not None:
            if self.mode_registry.resolve(mode) is not None:
                return True
            if getattr(self.mode_registry, "_by_name", None):
                return False
        return mode in self._get_mode_map()

    def _is_armed(self):
        if not self.heartbeat_queue:
            return None
        return bool(self.heartbeat_queue[-1].base_mode & 128)

    def _send_and_wait(self, command_id, send, timeout=5.0, in_progress_timeout=30.0):
        """Send one command and wait for ITS ack.

        Returns (ack | None). Stale acks for the same command id are cleared
        first, so a late reply to an earlier attempt can't be mistaken for this
        one. IN_PROGRESS keeps waiting (long-running commands) instead of being
        reported as a rejection."""
        with self._cv:
            self._acks.pop(int(command_id), None)
        if not send():
            return None
        deadline = time.monotonic() + timeout
        with self._cv:
            while True:
                ack = self._acks.get(int(command_id))
                if ack is not None:
                    if ack.result != _IN_PROGRESS:
                        self._acks.pop(int(command_id), None)
                        return ack
                    self._acks.pop(int(command_id), None)
                    deadline = max(deadline, time.monotonic() + in_progress_timeout)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(timeout=min(remaining, 0.25))

    def _long(self, command_id, *params, timeout=5.0):
        """command_long with 7 params; returns the ACK or None."""
        master, ts, tc = self._get_master()
        if not master:
            return "NOT_CONNECTED"
        p = list(params) + [0] * (7 - len(params))

        def send():
            return self.mav_conn.send_mavlink(
                "command_long_send", ts, tc, command_id, 0, *p)

        return self._send_and_wait(command_id, send, timeout=timeout)

    @staticmethod
    def _verdict(ack, ok_text, name):
        if ack == "NOT_CONNECTED":
            return {"error": "Not connected"}
        if ack is None:
            return {"error": f"No {name} ACK"}
        if ack.result == mavutil.mavlink.MAV_RESULT_ACCEPTED:
            return {"status": ok_text}
        return {"error": f"{name.capitalize()} rejected ({_result_name(ack.result)})"}

    def execute(self, command: CommandType, **kwargs):
        if command == CommandType.ARM:
            return self.arm()
        elif command == CommandType.DISARM:
            return self.disarm()
        elif command == CommandType.TAKEOFF:
            return self.takeoff(kwargs.get("altitude", 10))
        elif command == CommandType.LAND:
            return self.land()
        elif command == CommandType.SET_MODE:
            mode = kwargs.get("mode")
            if mode is None:
                return {"error": "MODE_NOT_PROVIDED"}
            return self.set_mode(mode)
        return {"error": "UNKNOWN_COMMAND"}

    # ---------------------------------------------------------------------- MODE
    def set_mode(self, mode: str):
        autopilot = self._get_autopilot()
        reg_entry = self.mode_registry.resolve(mode) if self.mode_registry is not None else None
        if reg_entry is not None:
            cm = int(reg_entry["custom_mode"])
            std = int(reg_entry.get("standard_mode", 0) or 0)
            if autopilot == "PX4":
                main_mode = (cm >> 16) & 0xFF
                sub_mode = (cm >> 24) & 0xFF
                params = (mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, main_mode, sub_mode)
                ack = self._long(mavutil.mavlink.MAV_CMD_DO_SET_MODE, *params)
            elif autopilot == "ArduPilot":
                params = (1, cm, 0)
                ack = self._long(mavutil.mavlink.MAV_CMD_DO_SET_MODE, *params)
            elif std:
                ack = self._long(262, std, cm)  # MAV_CMD_DO_SET_STANDARD_MODE
            else:
                return {"error": "Unknown autopilot"}
        else:
            mode_map = self._get_mode_map()
            if mode not in mode_map:
                return {"error": f"Unknown mode: {mode}"}
            value = mode_map[mode]
            if autopilot == "PX4":
                if not isinstance(value, tuple):
                    return {"error": "Invalid PX4 mode encoding"}
                main_mode, sub_mode = value
                params = (mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, main_mode, sub_mode)
            elif autopilot == "ArduPilot":
                if not isinstance(value, int):
                    return {"error": "Invalid ArduPilot mode encoding"}
                params = (1, value, 0)
            else:
                return {"error": "Unknown autopilot"}
            ack = self._long(mavutil.mavlink.MAV_CMD_DO_SET_MODE, *params)
        if ack == "NOT_CONNECTED":
            return {"error": "Not connected"}
        if ack is None:
            return {"error": "No ACK received"}
        if ack.result == mavutil.mavlink.MAV_RESULT_ACCEPTED:
            return {"status": f"Mode set to {mode}"}
        return {"error": f"Mode rejected ({_result_name(ack.result)})"}

    # ----------------------------------------------------------------------- ARM
    def arm(self):
        """Arm once. Retries only when NO ack arrived (lost packet). A DENIED /
        FAILED answer is final — the old loop re-sent the arm request five
        times against an explicit refusal and blocked the worker ~30 s."""
        for attempt in range(2):
            ack = self._long(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 1)
            if ack == "NOT_CONNECTED":
                return {"error": "Not connected"}
            if ack is None:
                continue
            if ack.result == mavutil.mavlink.MAV_RESULT_ACCEPTED:
                return {"status": "Armed"}
            return {"error": f"Arm rejected ({_result_name(ack.result)})"}
        return {"error": "Arm failed (no ACK)"}

    def disarm(self):
        if self._is_armed() is False:
            return {"status": "Already disarmed"}
        ack = self._long(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 0)
        return self._verdict(ack, "Disarmed", "disarm")

    # ------------------------------------------------------------------- TAKEOFF
    def takeoff(self, altitude=10):
        try:
            altitude = float(altitude)
        except (TypeError, ValueError):
            return {"error": "Invalid takeoff altitude"}
        if not 1.0 <= altitude <= 120.0:
            return {"error": "Takeoff altitude must be 1-120 m"}

        pos = self._latest_position()
        lpos = self._latest_local_pos()
        has_gps = self._has_valid_gps()
        if pos is not None:
            rel = pos.relative_alt / 1000.0
        elif lpos is not None:
            rel = -float(lpos.z)
        else:
            return {"error": "No position data"}
        if rel > 0.5:
            return {"error": "Already airborne"}

        autopilot = self._get_autopilot()
        if autopilot == "PX4" and not has_gps:
            # GPS-denied FlowRange/VIO takeoff via native PX4 GUIDED_NOGPS + single-shot local NED
            if lpos is None:
                return {"error": "No local position (FlowRange) for GPS-denied takeoff"}
            if self._current_mode() != "GUIDED_NOGPS":
                res = self.set_mode("GUIDED_NOGPS")
                if "error" in res:
                    return res
                time.sleep(0.25)
            if self._is_armed() is not True:
                res = self.arm()
                if "error" in res:
                    return res
                time.sleep(0.2)
            lpos_now = self._latest_local_pos() or lpos
            target_z = float(lpos_now.z) - altitude
            if not self._send_local_target(float(lpos_now.x), float(lpos_now.y), target_z):
                return {"error": "Not connected"}
            return {"status": f"Guided No-GPS takeoff to {altitude:.1f} m"}

        if autopilot == "ArduPilot":
            target_mode = "GUIDED" if has_gps else "GUIDED_NOGPS"
        else:
            target_mode = "HOLD"
        res = self.set_mode(target_mode)
        if "error" in res:
            return res

        if self._is_armed() is not True:
            time.sleep(0.5)
            res = self.arm()
            if "error" in res:
                return res
            time.sleep(1.0)

        if autopilot == "ArduPilot":
            target = altitude                              # relative to home
        else:
            if pos is None:
                return {"error": "No global position data for NAV_TAKEOFF"}
            # PX4 reads NAV_TAKEOFF altitude as AMSL. Relative+offset put the
            # target below ground anywhere above sea level.
            home_amsl = pos.alt / 1000.0 - rel
            target = home_amsl + altitude
        nan = float("nan")                                 # NaN lat/lon = "here"
        ack = self._long(mavutil.mavlink.MAV_CMD_NAV_TAKEOFF, 0, 0, 0, nan, nan, nan, target)
        return self._verdict(ack, f"Takeoff to {altitude:.0f} m", "takeoff")

    # ------------------------------------------------------------ GUIDED / RTL
    def _send_local_target(self, x: float, y: float, z: float, yaw: float | None = None) -> bool:
        master, ts, tc = self._get_master()
        if not master:
            return False
        yaw_ok = yaw is not None and math.isfinite(float(yaw))
        mask = _POS_MASK_XYZ_YAW if yaw_ok else _POS_MASK_XYZ
        yaw_val = float(yaw) if yaw_ok else 0.0
        return bool(self.mav_conn.send_mavlink(
            "set_position_target_local_ned_send",
            0, ts, tc,
            mavutil.mavlink.MAV_FRAME_LOCAL_NED,
            mask,
            float(x), float(y), float(z),
            0.0, 0.0, 0.0,
            0.0, 0.0, 0.0,
            yaw_val, 0.0,
        ))

    def _send_global_target(self, lat: float, lon: float, rel_alt: float, yaw: float | None = None) -> bool:
        master, ts, tc = self._get_master()
        if not master:
            return False
        yaw_ok = yaw is not None and math.isfinite(float(yaw))
        mask = _POS_MASK_XYZ_YAW if yaw_ok else _POS_MASK_XYZ
        yaw_val = float(yaw) if yaw_ok else 0.0
        return bool(self.mav_conn.send_mavlink(
            "set_position_target_global_int_send",
            0, ts, tc,
            mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
            mask,
            round(float(lat) * 1e7),
            round(float(lon) * 1e7),
            float(rel_alt),
            0.0, 0.0, 0.0,
            0.0, 0.0, 0.0,
            yaw_val, 0.0,
        ))

    def goto_global(self, lat, lon, alt=15.0, yaw=None):
        try:
            lat = float(lat)
            lon = float(lon)
            alt = float(alt)
        except (TypeError, ValueError):
            return {"error": "Invalid Go-To coordinates or altitude"}
        if not math.isfinite(lat) or not math.isfinite(lon) or not 0.5 <= alt <= 500.0:
            return {"error": "Go-To altitude must be 0.5-500 m with finite lat/lon"}
        if self._is_armed() is False:
            return {"error": "Vehicle is not armed"}
        if not self._has_valid_gps():
            return {"error": "Global Go-To requires GPS lock (use local nudge in GPS-denied mode)"}
        if self._current_mode() != "GUIDED":
            res = self.set_mode("GUIDED")
            if "error" in res:
                return res
            time.sleep(0.15)
        if not self._send_global_target(lat, lon, alt, yaw=yaw):
            return {"error": "Not connected"}
        return {"status": f"Guided Go-To {lat:.5f}, {lon:.5f} @ {alt:.1f} m"}

    def goto_local(self, north, east, alt_m, yaw=None):
        try:
            north = float(north)
            east = float(east)
            alt_m = float(alt_m)
        except (TypeError, ValueError):
            return {"error": "Invalid local NED target"}
        if not all(math.isfinite(v) for v in (north, east, alt_m)) or not 0.3 <= alt_m <= 200.0:
            return {"error": "Local Go-To altitude must be 0.3-200 m"}
        if self._is_armed() is False:
            return {"error": "Vehicle is not armed"}
        autopilot = self._get_autopilot()
        has_gps = self._has_valid_gps()
        if autopilot == "PX4":
            target_mode = "GUIDED" if (has_gps and self._current_mode() != "GUIDED_NOGPS") else "GUIDED_NOGPS"
        elif autopilot == "ArduPilot":
            if not has_gps:
                return {"error": "ArduPilot NED position targets require GPS or local position in GUIDED"}
            target_mode = "GUIDED"
        else:
            return {"error": "Unknown autopilot"}
        if self._current_mode() != target_mode:
            res = self.set_mode(target_mode)
            if "error" in res:
                return res
            time.sleep(0.15)
        if not self._send_local_target(north, east, -alt_m, yaw=yaw):
            return {"error": "Not connected"}
        return {"status": f"Guided Local ({north:+.1f}N, {east:+.1f}E, {alt_m:.1f}m)"}

    def nudge(self, forward_m=0.0, right_m=0.0, up_m=0.0):
        try:
            fwd = float(forward_m)
            right = float(right_m)
            up = float(up_m)
        except (TypeError, ValueError):
            return {"error": "Invalid nudge offset"}
        if not all(math.isfinite(v) for v in (fwd, right, up)):
            return {"error": "Invalid nudge offset"}
        if self._is_armed() is False:
            return {"error": "Vehicle is not armed"}
        lpos = self._latest_local_pos()
        if lpos is None:
            return {"error": "No local position data (LOCAL_POSITION_NED)"}
        yaw = self._latest_yaw()
        cos_y, sin_y = math.cos(yaw), math.sin(yaw)
        d_north = fwd * cos_y - right * sin_y
        d_east = fwd * sin_y + right * cos_y
        tx = float(lpos.x) + d_north
        ty = float(lpos.y) + d_east
        tz = float(lpos.z) - up
        target_alt = max(0.3, -tz)
        return self.goto_local(tx, ty, target_alt)

    def traceback(self):
        autopilot = self._get_autopilot()
        if autopilot == "PX4":
            if not self._mode_exists("TRACEBACK"):
                return {"error": "TRACEBACK mode not available on this firmware"}
            return self.set_mode("TRACEBACK")
        if self._mode_exists("SMART_RTL"):
            return self.set_mode("SMART_RTL")
        return self.rtl()

    def hold(self, allow_gps: bool = True):
        autopilot = self._get_autopilot()
        has_gps = self._has_valid_gps() if allow_gps else False
        if autopilot == "PX4":
            if has_gps:
                return self.set_mode("LOITER")
            if self._latest_local_pos() is not None and self._mode_exists("GUIDED_NOGPS"):
                return self.set_mode("GUIDED_NOGPS")
            return self.set_mode("ALTCTL")
        if autopilot == "ArduPilot":
            return self.set_mode("LOITER" if has_gps else "ALT_HOLD")
        return self.set_mode("LOITER" if has_gps else "ALTCTL")

    # ---------------------------------------------------------------------- LAND
    def land(self):
        """Command a landing and return as soon as it is ACKed. The old version
        polled for up to 45 s (always answering "Landed", even on timeout),
        which froze the worker and delayed KILL/RTL behind it."""
        if self._get_autopilot() == "ArduPilot":
            res = self.set_mode("LAND")
            return {"status": "Landing"} if "error" not in res else res
        ack = self._long(mavutil.mavlink.MAV_CMD_NAV_LAND, 0, 0, 0, float("nan"), 0, 0, 0)
        return self._verdict(ack, "Landing", "land")

    def rtl(self):
        ekf_global_ok = self._ekf_has_global_pos()
        if self._get_autopilot() == "PX4" and (not self._has_valid_gps() or not ekf_global_ok) and self._mode_exists("TRACEBACK"):
            res = self.set_mode("TRACEBACK")
            if "error" not in res:
                return {"status": "Traceback (Smart RTL) triggered — no GPS"}
        ack = self._long(mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH)
        if ack not in (None, "NOT_CONNECTED") and ack.result != mavutil.mavlink.MAV_RESULT_ACCEPTED and not ekf_global_ok:
            return {"error": f"RTL rejected ({_result_name(ack.result)}) — EKF2 rejected GPS; use ALTCTL / STABILIZED or LAND"}
        return self._verdict(ack, "RTL triggered", "RTL")

    # ------------------------------------------------------------------- MISSION
    def start_mission(self):
        if self._is_armed() is False:
            return {"error": "Vehicle is not armed — arm first, then start the mission"}
        if self._get_autopilot() == "ArduPilot":
            res = self.set_mode("AUTO")
            if "error" in res:
                return res
        ack = self._long(mavutil.mavlink.MAV_CMD_MISSION_START, 0, 0)
        return self._verdict(ack, "Mission started", "mission start")

    # ---------------------------------------------------------------------- KILL
    def kill_switch(self):
        ack = self._long(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 0, 21196, timeout=3)
        if ack == "NOT_CONNECTED":
            return {"error": "Not connected"}
        if ack is None:
            return {"status": "Kill switch sent (no ACK — motors may already be cut)"}
        if ack.result == mavutil.mavlink.MAV_RESULT_ACCEPTED:
            return {"status": "Kill switch engaged — motors cut"}
        return {"error": f"Kill switch rejected ({_result_name(ack.result)})"}

    # ------------------------------------------------------------- CLEAR MISSION
    def clear_mission(self):
        self.mission_ack_queue.clear()
        master, ts, tc = self._get_master()
        if not master:
            return {"error": "Not connected"}
        self.mav_conn.send_mavlink("mission_clear_all_send", ts, tc,
                                   mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
        deadline = time.time() + 5
        while time.time() < deadline:
            if self.mission_ack_queue:
                ack = self.mission_ack_queue.popleft()
                if ack.type == mavutil.mavlink.MAV_MISSION_ACCEPTED:
                    return {"status": "Mission cleared"}
                return {"error": f"Clear failed ({ack.type})"}
            time.sleep(0.05)
        return {"error": "No MISSION_ACK received"}

    # --------------------------------------------------------------------- ORBIT
    def orbit(self, lat, lon, alt=10.0, radius=15.0, velocity=2.0):
        if lat is None or lon is None:
            return {"error": "Orbit needs a latitude and longitude"}
        master, ts, tc = self._get_master()
        if not master:
            return {"error": "Not connected"}
        ardu = self._get_autopilot() == "ArduPilot"
        cmd = mavutil.mavlink.MAV_CMD_NAV_LOITER_UNLIM if ardu else 31   # 31 = DO_ORBIT

        def send():
            return self.mav_conn.send_mavlink(
                "command_int_send", ts, tc,
                mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT, cmd, 0, 0,
                float(radius), float(velocity), 0.0, 0.0,
                int(float(lat) * 1e7), int(float(lon) * 1e7), float(alt))

        ack = self._send_and_wait(cmd, send)
        return self._verdict(ack, "Orbiting target location", "orbit")

    # -------------------------------------------------------------------- REBOOT
    def reboot(self):
        """Reboot the autopilot via MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN."""
        if self._is_armed() is True:
            return {"error": "Vehicle is armed — disarm before rebooting"}
        ack = self._long(
            mavutil.mavlink.MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN,
            1, 0, 0, 0, 0, 0, 0,
            timeout=3.0,
        )
        if ack == "NOT_CONNECTED":
            return {"error": "Not connected"}
        if ack is None:
            return {"status": "Reboot command sent (no ACK — vehicle may already be rebooting)"}
        if ack.result == mavutil.mavlink.MAV_RESULT_ACCEPTED:
            return {"status": "Vehicle rebooting — waiting for reconnect"}
        return {"error": f"Reboot rejected ({_result_name(ack.result)})"}
