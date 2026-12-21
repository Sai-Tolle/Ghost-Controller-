import threading
import time
from collections import deque

from pymavlink import mavutil


class MissionUploader:
    def __init__(self, mav_conn):
        self.mav_conn = mav_conn

        self._cv = threading.Condition()
        self.request_queue = deque()
        self.ack_queue = deque()

        self.command_map = {
            "WAYPOINT": mavutil.mavlink.MAV_CMD_NAV_WAYPOINT,
            "LOITER": mavutil.mavlink.MAV_CMD_NAV_LOITER_UNLIM,
            "LOITER_TIME": mavutil.mavlink.MAV_CMD_NAV_LOITER_TIME,
            "LAND": mavutil.mavlink.MAV_CMD_NAV_LAND,
            "RTL": mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH,
            "TAKEOFF": mavutil.mavlink.MAV_CMD_NAV_TAKEOFF,
            "LOITER_TO_ALT": mavutil.mavlink.MAV_CMD_NAV_LOITER_TO_ALT,
        }

        # Human-readable names for MISSION_ACK failure codes so the operator
        # sees why PX4 rejected a mission instead of a bare integer.
        # Hardcoded from the MAVLink spec's MAV_MISSION_RESULT enum: some
        # pymavlink releases lack MAV_MISSION_INVALID_PARAM5..7 in the
        # ardupilotmega dialect, and dialect numbering can differ from what
        # PX4 (common dialect) actually sends.
        self.ack_names = {
            0: "ACCEPTED",
            1: "GENERIC_ERROR",
            2: "UNSUPPORTED_FRAME",
            3: "UNSUPPORTED",
            4: "NO_SPACE",
            5: "INVALID",
            6: "INVALID_PARAM1",
            7: "INVALID_PARAM2",
            8: "INVALID_PARAM3",
            9: "INVALID_PARAM4",
            10: "INVALID_PARAM5_X",
            11: "INVALID_PARAM6_Y",
            12: "INVALID_PARAM7_ALT",
            13: "INVALID_SEQUENCE",
            14: "DENIED",
            15: "OPERATION_CANCELLED",
        }

    @staticmethod
    def _mission_item_params(command: int):
        """Per-command param1..param4 for MISSION_ITEM_INT uploads.

        PX4 validates every param against its per-MAV_CMD support table
        (mavlink_command_params.hpp) and rejects the whole transfer with
        "IGN MISSION_ITEM: Invalid item" when an unsupported param is not
        NaN/0. Most notably MAV_CMD_NAV_RETURN_TO_LAUNCH (RTL) declares zero
        supported params, so lat/lon/alt must arrive as INT32_MAX/NaN.

        Returns (param1, param2, param3, param4, use_coords).
        """
        if command == mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH:
            # RTL takes no params at all.
            return 0.0, 0.0, 0.0, 0.0, False

        if command == mavutil.mavlink.MAV_CMD_NAV_WAYPOINT:
            # param1: hold time (s), param2: acceptance radius (0 = default),
            # param4: yaw (NaN = face next waypoint).
            return 0.0, 0.0, 0.0, float('nan'), True

        if command == mavutil.mavlink.MAV_CMD_NAV_TAKEOFF:
            # param1: minimum pitch for FW (ignored for MC, 0 is accepted);
            # param4: yaw (NaN = current heading).
            return 0.0, 0.0, 0.0, float('nan'), True

        if command == mavutil.mavlink.MAV_CMD_NAV_LAND:
            # param1: abort altitude (0 = use MIS_LND_ABRT_ALT),
            # param2: precision (0 = default), param4: yaw (NaN = auto).
            return 0.0, 0.0, 0.0, float('nan'), True

        return 0.0, 0.0, 0.0, 0.0, True

    def _get_master(self):
        master = self.mav_conn.get_master()

        if not master:
            print("[MISSION UPLOAD] No MAVLink connection")
            return None, None, None

        return master, master.target_system, master.target_component

    def handle_message(self, msg):
        msg_type = msg.get_type()
        if msg_type not in ("MISSION_REQUEST", "MISSION_REQUEST_INT", "MISSION_ACK"):
            return
        mission_type = getattr(msg, "mission_type", mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
        if mission_type != mavutil.mavlink.MAV_MISSION_TYPE_MISSION:
            return
        with self._cv:
            if msg_type == "MISSION_ACK":
                self.ack_queue.append(msg)
            else:
                self.request_queue.append(msg)
            self._cv.notify_all()

    def _request_cb(self, msg):
        with self._cv:
            self.request_queue.append(msg)
            self._cv.notify_all()

    def _ack_cb(self, msg):
        with self._cv:
            self.ack_queue.append(msg)
            self._cv.notify_all()

    def _send_item(self, ts, tc, seq, wp, use_int: bool) -> bool:
        cmd = str(wp.get("command", "WAYPOINT")).upper()
        mav_cmd = self.command_map.get(cmd, mavutil.mavlink.MAV_CMD_NAV_WAYPOINT)
        p1, p2, p3, p4, use_coords = self._mission_item_params(mav_cmd)
        frame = (
            mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT
            if use_coords
            else mavutil.mavlink.MAV_FRAME_MISSION
        )
        alt = float(wp["alt"]) if use_coords else float("nan")
        if use_int:
            return bool(self.mav_conn.send_mavlink(
                "mission_item_int_send",
                ts,
                tc,
                seq,
                frame,
                mav_cmd,
                1 if seq == 0 else 0,
                1,
                p1, p2, p3, p4,
                # PX4 rejects coordinate values on param-less commands
                # (e.g. RTL): it expects INT32_MAX lat/lon and NaN alt.
                round(wp["lat"] * 1e7) if use_coords else 2147483647,
                round(wp["lon"] * 1e7) if use_coords else 2147483647,
                alt,
                mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
            ))
        return bool(self.mav_conn.send_mavlink(
            "mission_item_send",
            ts,
            tc,
            seq,
            frame,
            mav_cmd,
            1 if seq == 0 else 0,
            1,
            p1, p2, p3, p4,
            float(wp["lat"]) if use_coords else 0.0,
            float(wp["lon"]) if use_coords else 0.0,
            alt,
            mavutil.mavlink.MAV_MISSION_TYPE_MISSION,
        ))

    def upload_mission(self, mission):
        with self._cv:
            self.request_queue.clear()
            self.ack_queue.clear()

        count = len(mission)
        print(f"Uploading {count} mission items...")

        master, ts, tc = self._get_master()
        if not master:
            return {"error": "No MAVLink connection"}

        if not self.mav_conn.send_mavlink(
            "mission_count_send",
            ts,
            tc,
            count,
            mavutil.mavlink.MAV_MISSION_TYPE_MISSION
        ):
            return {"error": "Failed to send mission count (not connected)"}

        retries = 0
        last_activity = time.monotonic()
        last_req = None  # (seq, use_int) of last item sent

        while True:
            master, ts, tc = self._get_master()
            if not master:
                return {"error": "Connection lost during upload"}

            with self._cv:
                if not self.request_queue and not self.ack_queue:
                    self._cv.wait(timeout=0.5)
                req_msg = self.request_queue.popleft() if self.request_queue else None
                ack_msg = self.ack_queue.popleft() if (req_msg is None and self.ack_queue) else None

            if req_msg is not None:
                seq = req_msg.seq
                retries = 0
                last_activity = time.monotonic()

                if seq >= count:
                    return {"error": f"Invalid seq requested: {seq}"}

                use_int = req_msg.get_type() == "MISSION_REQUEST_INT"
                last_req = (seq, use_int)
                if not self._send_item(ts, tc, seq, mission[seq], use_int):
                    return {"error": "Connection lost while sending mission item"}

            elif ack_msg is not None:
                if ack_msg.type == mavutil.mavlink.MAV_MISSION_ACCEPTED:
                    return {"status": "Mission uploaded"}

                name = self.ack_names.get(ack_msg.type, f"CODE_{ack_msg.type}")
                return {"error": f"Mission rejected ({name})"}

            elif time.monotonic() - last_activity > 5.0:
                retries += 1
                last_activity = time.monotonic()
                print(f"[MISSION] Retry timeout {retries}")
                if retries > 3:
                    return {"error": "Mission upload timeout"}
                if last_req is None:
                    self.mav_conn.send_mavlink(
                        "mission_count_send",
                        ts, tc, count, mavutil.mavlink.MAV_MISSION_TYPE_MISSION
                    )
                else:
                    seq, use_int = last_req
                    self._send_item(ts, tc, seq, mission[seq], use_int)
