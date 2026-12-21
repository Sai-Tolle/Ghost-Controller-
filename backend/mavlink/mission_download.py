import math
import threading
import time
from collections import deque

from pymavlink import mavutil


def safe_float(value):
    if value is None:
        return 0.0
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return 0.0
    return float(value)


class MissionDownloader:
    def __init__(self, mav_conn):
        self.mav_conn = mav_conn

        self._cv = threading.Condition()
        self.count_queue = deque()
        self.item_queue = deque()
        self.ack_queue = deque()

        self.command_map = {
            16: "WAYPOINT",
            20: "RTL",
            21: "LAND",
            22: "TAKEOFF",
            17: "LOITER",
            19: "LOITER_TIME",
            31: "LOITER_TO_ALT",
        }
        self.ack_names = {
            0: "ACCEPTED",
            1: "GENERIC_ERROR",
            2: "UNSUPPORTED_FRAME",
            3: "UNSUPPORTED",
            4: "NO_SPACE",
            5: "INVALID",
            13: "INVALID_SEQUENCE",
            14: "DENIED",
            15: "OPERATION_CANCELLED",
        }

    # SAFE MASTER 
    def _get_master(self):
        master = self.mav_conn.get_master()

        if not master:
            print("[MISSION DOWNLOAD] No MAVLink connection")
            return None, None, None

        return master, master.target_system, master.target_component

    # MESSAGE HANDLER
    def handle_message(self, msg):
        msg_type = msg.get_type()
        if msg_type not in ("MISSION_COUNT", "MISSION_ITEM", "MISSION_ITEM_INT", "MISSION_ACK"):
            return
        mission_type = getattr(msg, "mission_type", mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
        if mission_type != mavutil.mavlink.MAV_MISSION_TYPE_MISSION:
            return
        with self._cv:
            if msg_type == "MISSION_COUNT":
                self.count_queue.append(msg)
            elif msg_type == "MISSION_ACK":
                self.ack_queue.append(msg)
            else:
                self.item_queue.append(msg)
            self._cv.notify_all()

    # MAIN DOWNLOAD 
    def download_mission(self):
        with self._cv:
            self.count_queue.clear()
            self.item_queue.clear()
            self.ack_queue.clear()

        max_retries = 3

        # REQUEST COUNT 
        count_msg = None

        for attempt in range(max_retries):
            print(f"Requesting mission list (attempt {attempt + 1}/{max_retries})")

            master, ts, tc = self._get_master()
            if not master:
                return {"error": "Not connected"}

            if not self.mav_conn.send_mavlink(
                "mission_request_list_send",
                ts,
                tc,
                mavutil.mavlink.MAV_MISSION_TYPE_MISSION
            ):
                return {"error": "Not connected"}

            deadline = time.monotonic() + 5.0
            with self._cv:
                while True:
                    if self.count_queue:
                        count_msg = self.count_queue.popleft()
                        break
                    if self.ack_queue:
                        ack = self.ack_queue.popleft()
                        if ack.type != mavutil.mavlink.MAV_MISSION_ACCEPTED:
                            name = self.ack_names.get(ack.type, f"CODE_{ack.type}")
                            return {"error": f"Mission download rejected ({name})"}
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cv.wait(timeout=min(remaining, 0.25))

            if count_msg:
                break

        if not count_msg:
            return {"error": "No mission count received after retries"}

        total = count_msg.count
        print(f"Mission count: {total}")

        if total == 0:
            master, ts, tc = self._get_master()
            if master:
                self.mav_conn.send_mavlink(
                    "mission_ack_send",
                    ts,
                    tc,
                    mavutil.mavlink.MAV_MISSION_ACCEPTED,
                    mavutil.mavlink.MAV_MISSION_TYPE_MISSION
                )
            return {"mission": []}

        mission = []
        use_int = True

        # FETCH ITEMS 
        for i in range(total):
            item = None

            for attempt in range(max_retries):

                # Refresh connection EVERY retry
                master, ts, tc = self._get_master()
                if not master:
                    return {"error": "Connection lost during download"}

                with self._cv:
                    # Remove items for earlier seqs that arrived out-of-order.
                    self.item_queue = deque(m for m in self.item_queue if m.seq >= i)
                    self.ack_queue.clear()

                req_method = "mission_request_int_send" if use_int else "mission_request_send"
                if not self.mav_conn.send_mavlink(
                    req_method,
                    ts,
                    tc,
                    i,
                    mavutil.mavlink.MAV_MISSION_TYPE_MISSION
                ):
                    return {"error": "Connection lost during download"}

                deadline = time.monotonic() + 5.0
                switch_to_float = False
                with self._cv:
                    while True:
                        for idx, msg in enumerate(self.item_queue):
                            if msg.seq == i:
                                item = self.item_queue[idx]
                                del self.item_queue[idx]
                                break
                        if item is not None:
                            break
                        if self.ack_queue:
                            ack = self.ack_queue.popleft()
                            if (
                                ack.type == mavutil.mavlink.MAV_MISSION_UNSUPPORTED
                                and use_int
                            ):
                                use_int = False
                                switch_to_float = True
                                break
                            if ack.type != mavutil.mavlink.MAV_MISSION_ACCEPTED:
                                name = self.ack_names.get(ack.type, f"CODE_{ack.type}")
                                return {"error": f"Mission download rejected ({name})"}
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._cv.wait(timeout=min(remaining, 0.25))

                if item is not None:
                    break
                if switch_to_float:
                    # Retry immediately with legacy MISSION_REQUEST
                    if self.mav_conn.send_mavlink(
                        "mission_request_send",
                        ts, tc, i, mavutil.mavlink.MAV_MISSION_TYPE_MISSION
                    ):
                        deadline = time.monotonic() + 5.0
                        with self._cv:
                            while time.monotonic() < deadline:
                                for idx, msg in enumerate(self.item_queue):
                                    if msg.seq == i:
                                        item = self.item_queue[idx]
                                        del self.item_queue[idx]
                                        break
                                if item is not None:
                                    break
                                self._cv.wait(timeout=0.25)
                        if item is not None:
                            break
                elif use_int and attempt == max_retries - 2:
                    # Final retry falls back to MISSION_REQUEST in case firmware
                    # ignores MISSION_REQUEST_INT silently.
                    use_int = False

                print(f"Retry item {i} (attempt {attempt + 1}/{max_retries})")

            if not item:
                # Send NACK before exit
                master, ts, tc = self._get_master()
                if master:
                    self.mav_conn.send_mavlink(
                        "mission_ack_send",
                        ts,
                        tc,
                        mavutil.mavlink.MAV_MISSION_ERROR,
                        mavutil.mavlink.MAV_MISSION_TYPE_MISSION
                    )

                return {"error": f"Failed to get item {i}"}

            #  EXTRACT DATA 

            if item.get_type() == 'MISSION_ITEM_INT':
                lat = item.x / 1e7
                lon = item.y / 1e7
            else:
                lat = item.x
                lon = item.y

            cmd_name = self.command_map.get(item.command, f"UNKNOWN_{item.command}")
            lat_f = safe_float(lat)
            lon_f = safe_float(lon)
            if (
                item.frame == mavutil.mavlink.MAV_FRAME_MISSION
                or cmd_name == "RTL"
                or not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0)
            ):
                lat_f = 0.0
                lon_f = 0.0

            mission.append({
                "seq": item.seq,
                "command": cmd_name,
                "frame": item.frame,
                "lat": lat_f,
                "lon": lon_f,
                "alt": safe_float(item.z),
                "params": {
                    "param1": safe_float(item.param1),
                    "param2": safe_float(item.param2),
                    "param3": safe_float(item.param3),
                    "param4": safe_float(item.param4),
                }
            })

            print(f"Downloaded item {i}")

        # FINAL ACK 
        master, ts, tc = self._get_master()
        if master:
            self.mav_conn.send_mavlink(
                "mission_ack_send",
                ts,
                tc,
                mavutil.mavlink.MAV_MISSION_ACCEPTED,
                mavutil.mavlink.MAV_MISSION_TYPE_MISSION
            )

        print("Mission download complete")

        return {"mission": mission}
