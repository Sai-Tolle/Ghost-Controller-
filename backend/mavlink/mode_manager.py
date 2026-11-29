"""
Unified mode management for both PX4 and ArduPilot autopilots.

Supports dynamic MAVLink Standard Modes discovery (`AVAILABLE_MODES` /
`CURRENT_MODE` / `AVAILABLE_MODES_MONITOR`, msg IDs 435–437) so custom built-in
and ROS 2 / external PX4 modes appear and switch automatically without
hardcoding. Keeps the static `PX4_MODES` / `ARDUCOPTER_MODES` tables as a
fallback for older firmware.
"""
from __future__ import annotations

import threading
import time

MAV_CMD_REQUEST_MESSAGE = 512
MAV_CMD_DO_SET_STANDARD_MODE = 262
MSG_AVAILABLE_MODES = 435
MAV_MODE_PROPERTY_ADVANCED = 1
MAV_MODE_PROPERTY_NOT_USER_SELECTABLE = 2

# MAV_STANDARD_MODE -> (canonical_id_px4, canonical_id_ardu, default_label, group, color)
_STANDARD_MODE_META: dict[int, tuple[str, str, str, str, str]] = {
    1: ("POSCTL", "POSHOLD", "Position", "ASSISTED", "lime"),
    2: ("ORBIT", "CIRCLE", "Orbit", "AUTO", "info"),
    3: ("CRUISE", "CRUISE", "Cruise", "ASSISTED", "lime"),
    4: ("ALTCTL", "ALT_HOLD", "Altitude", "ASSISTED", "lime"),
    5: ("RTL", "RTL", "RTL", "AUTO", "warn"),
    6: ("MISSION", "AUTO", "Mission", "AUTO", "warn"),
    7: ("LAND", "LAND", "Land", "AUTO", "warn"),
    8: ("TAKEOFF", "TAKEOFF", "Takeoff", "AUTO", "warn"),
}

# Canonical ID -> (group, color) for UI display when firmware supplies modes
_CANONICAL_UI_META: dict[str, tuple[str, str]] = {
    "MANUAL":      ("MANUAL",   "danger"),
    "STABILIZED":  ("MANUAL",   "lime"),
    "STABILIZE":   ("MANUAL",   "lime"),
    "ACRO":        ("MANUAL",   "danger"),
    "RATTITUDE":   ("MANUAL",   "danger"),
    "DRIFT":       ("MANUAL",   "danger"),
    "SPORT":       ("MANUAL",   "danger"),
    "ALTCTL":      ("ASSISTED", "lime"),
    "ALT_HOLD":    ("ASSISTED", "lime"),
    "POSCTL":      ("ASSISTED", "lime"),
    "POSHOLD":     ("ASSISTED", "lime"),
    "ALT_CRUISE":  ("ASSISTED", "lime"),
    "POS_SLOW":    ("ASSISTED", "lime"),
    "LOITER":      ("AUTO",     "lime"),
    "HOLD":        ("AUTO",     "lime"),
    "MISSION":     ("AUTO",     "warn"),
    "AUTO":        ("AUTO",     "warn"),
    "GUIDED":      ("AUTO",     "info"),
    "GUIDED_NOGPS":("AUTO",     "info"),
    "CIRCLE":      ("AUTO",     "lime"),
    "ORBIT":       ("AUTO",     "info"),
    "RTL":         ("AUTO",     "warn"),
    "TRACEBACK":   ("AUTO",     "warn"),
    "LAND":        ("AUTO",     "warn"),
    "TAKEOFF":     ("AUTO",     "warn"),
    "FOLLOW_ME":   ("AUTO",     "info"),
    "PRECLAND":    ("AUTO",     "warn"),
    "AUTO_READY":  ("AUTO",     "warn"),
    "PERSON_TRACK": ("VISION",  "lime"),
    "DEPTH_EXPLORE": ("VISION", "info"),
    "OFFBOARD":    ("ADVANCED", "info"),
}
_GROUP_ORDER = ("MANUAL", "ASSISTED", "AUTO", "VISION", "ADVANCED", "CUSTOM")


def _text(value) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "ignore")
    return str(value or "").rstrip("\x00").strip()


# PX4 MODE CONSTANTS
PX4_MODES = {
    "MANUAL":      (1, 0),
    "ALTCTL":      (2, 0),
    "POSCTL":      (3, 0),
    "ACRO":        (5, 0),
    "OFFBOARD":    (6, 0),
    "STABILIZED":  (7, 0),
    "RATTITUDE":   (8, 0),
    # AUTO sub-modes
    "AUTO_READY":  (4, 1),
    "TAKEOFF":     (4, 2),
    "LOITER":      (4, 3),
    "HOLD":        (4, 3),
    "MISSION":     (4, 4),
    "RTL":         (4, 5),
    "LAND":        (4, 6),
    "RTGS":        (4, 7),
    "FOLLOW_ME":   (4, 8),
    "PRECLAND":    (4, 9),
    # Native custom Guided / Smart-RTL modes (PX4 v1.17+)
    "GUIDED":      (12, 0),
    "GUIDED_NOGPS":(13, 0),
    "TRACEBACK":   (14, 0),
}

# ArduCopter MODE CONSTANTS
ARDUCOPTER_MODES = {
    "STABILIZE":   0,
    "ACRO":        1,
    "ALT_HOLD":    2,
    "AUTO":        3,
    "GUIDED":      4,
    "LOITER":      5,
    "RTL":         6,
    "CIRCLE":      7,
    "LAND":        9,
    "DRIFT":       11,
    "SPORT":       13,
    "FLIP":        14,
    "AUTOTUNE":    15,
    "POSHOLD":     16,
    "BRAKE":       17,
    "THROW":       18,
    "AVOID_ADGPS": 19,
    "GUIDED_NOGPS":20,
}

# Reverse mappings for decoding
# "HOLD" is an alias of "LOITER" (same (4, 3) tuple). A plain {v: k} dict
# comprehension lets the LAST key win, which decoded Loiter as "HOLD" — a name
# the UI mode list and the health GPS gate (requires_gps) do not know. Keep the
# FIRST name for each tuple so the canonical LOITER survives.
PX4_MODES_ALIASES = {"HOLD"}
PX4_MODES_REVERSE = {}
for _name, _tuple in PX4_MODES.items():
    if _name in PX4_MODES_ALIASES:
        continue
    PX4_MODES_REVERSE.setdefault(_tuple, _name)
ARDUCOPTER_MODES_REVERSE = {v: k for k, v in ARDUCOPTER_MODES.items()}


def decode_px4_mode(custom_mode: int) -> str:
    """Decode PX4 custom mode format"""
    main_mode = (custom_mode >> 16) & 0xFF
    sub_mode  = (custom_mode >> 24) & 0xFF
    
    mode_tuple = (main_mode, sub_mode)
    if mode_tuple in PX4_MODES_REVERSE:
        return PX4_MODES_REVERSE[mode_tuple]
    
    return f"UNKNOWN_PX4({main_mode},{sub_mode})"


def decode_arducopter_mode(custom_mode: int) -> str:
    """Decode ArduCopter mode (simple integer)"""
    if custom_mode in ARDUCOPTER_MODES_REVERSE:
        return ARDUCOPTER_MODES_REVERSE[custom_mode]
    
    return f"UNKNOWN_ARDUPILOT({custom_mode})"


def decode_mode(custom_mode: int, autopilot: str = "PX4") -> str:
    """
    Universal mode decoder
    
    Args:
        custom_mode: The mode value from heartbeat
        autopilot: "PX4" or "ArduPilot"
    
    Returns:
        Human-readable mode string
    """
    if autopilot == "PX4":
        return decode_px4_mode(custom_mode)
    elif autopilot == "ArduPilot":
        return decode_arducopter_mode(custom_mode)
    else:
        return f"UNKNOWN({custom_mode})"


def get_mode_map(autopilot: str):
    """Get the mode map for the specified autopilot"""
    if autopilot == "PX4":
        return PX4_MODES
    elif autopilot == "ArduPilot":
        return ARDUCOPTER_MODES
    else:
        return {}


def encode_px4_mode(mode_name: str) -> tuple | None:
    """
    Encode mode name to PX4 format
    
    Returns:
        (main_mode, sub_mode) tuple or None if not found
    """
    return PX4_MODES.get(mode_name)


def encode_arducopter_mode(mode_name: str) -> int | None:
    """
    Encode mode name to ArduCopter format
    
    Returns:
        Custom mode integer or None if not found
    """
    return ARDUCOPTER_MODES.get(mode_name)


class ModeRegistry:
    """Thread-safe dynamic flight-mode table populated via MAVLink AVAILABLE_MODES.

    Keeps the static `PX4_MODES` / `ARDUCOPTER_MODES` tables as a fallback for
    older firmware that does not implement MAVLink Standard Modes (435–437).
    """

    def __init__(self, mav_conn=None, event_bus=None) -> None:
        self.mav_conn = mav_conn
        self.event_bus = event_bus
        self._lock = threading.Lock()
        self._by_index: dict[int, dict] = {}
        self._by_custom: dict[int, dict] = {}
        self._by_name: dict[str, dict] = {}
        self._number_modes = 0
        self._monitor_seq: int | None = None
        self._last_rx = 0.0
        self._request_token = 0
        self._last_published_modes: list[dict] | None = None

    def on_session(self, status: str) -> None:
        if status == "connected":
            self.reset()
            self.request_all_async()
        elif status in ("lost", "disabled"):
            self.reset()

    def reset(self) -> None:
        with self._lock:
            self._request_token += 1
            self._by_index.clear()
            self._by_custom.clear()
            self._by_name.clear()
            self._number_modes = 0
            self._monitor_seq = None
            self._last_rx = 0.0
            self._last_published_modes = None

    def _autopilot(self) -> str:
        return (self.mav_conn.get_autopilot() if self.mav_conn else None) or "PX4"

    def _entry_from_msg(self, msg, autopilot: str) -> dict:
        idx = int(getattr(msg, "mode_index", 0) or 0)
        std_mode = int(getattr(msg, "standard_mode", 0) or 0)
        custom = int(getattr(msg, "custom_mode", 0) or 0)
        props = int(getattr(msg, "properties", 0) or 0)
        raw_name = _text(getattr(msg, "mode_name", ""))

        std_meta = _STANDARD_MODE_META.get(std_mode)
        static_id: str | None = None
        if autopilot == "PX4":
            static_id = PX4_MODES_REVERSE.get(((custom >> 16) & 0xFF, (custom >> 24) & 0xFF))
        elif autopilot == "ArduPilot":
            static_id = ARDUCOPTER_MODES_REVERSE.get(custom)

        std_id = None
        if std_meta is not None:
            std_id = std_meta[1] if autopilot == "ArduPilot" else std_meta[0]

        mode_id = static_id or std_id or raw_name or f"MODE_{custom}"
        label = raw_name or (std_meta[2] if std_meta is not None else "") or mode_id

        ui_meta = _CANONICAL_UI_META.get(mode_id) or _CANONICAL_UI_META.get(
            raw_name.upper().replace(" ", "_")
        )
        if ui_meta is not None:
            group, color = ui_meta
        elif std_meta is not None:
            group, color = std_meta[3], std_meta[4]
        else:
            group, color = "CUSTOM", "info"

        return {
            "index": idx,
            "id": mode_id,
            "label": label,
            "custom_mode": custom,
            "standard_mode": std_mode,
            "properties": props,
            "group": group,
            "color": color,
            "user_selectable": not bool(props & MAV_MODE_PROPERTY_NOT_USER_SELECTABLE),
            "advanced": bool(props & MAV_MODE_PROPERTY_ADVANCED),
        }

    def handle_message(self, msg) -> bool:
        mtype = msg.get_type()
        if mtype == "AVAILABLE_MODES":
            num = int(getattr(msg, "number_modes", 0) or 0)
            idx = int(getattr(msg, "mode_index", 0) or 0)
            if idx <= 0:
                return True
            entry = self._entry_from_msg(msg, self._autopilot())
            should_publish = False
            with self._lock:
                if num > 0:
                    if num != self._number_modes:
                        stale = [k for k in self._by_index if k > num]
                        for k in stale:
                            self._by_index.pop(k, None)
                    self._number_modes = num
                self._by_index[idx] = entry
                self._by_custom = {e["custom_mode"]: e for e in self._by_index.values()}
                new_by_name: dict[str, dict] = {}
                for e in self._by_index.values():
                    new_by_name[e["id"]] = e
                    if e["label"]:
                        new_by_name[e["label"]] = e
                        new_by_name[e["label"].upper()] = e
                self._by_name = new_by_name
                self._last_rx = time.monotonic()
                if self._number_modes > 0 and len(self._by_index) >= self._number_modes:
                    should_publish = True
            if should_publish:
                self._publish_modes()
            return True

        if mtype == "AVAILABLE_MODES_MONITOR":
            seq = int(getattr(msg, "seq", 0) or 0)
            changed = False
            with self._lock:
                if self._monitor_seq is None:
                    if seq > 0 and self._number_modes > 0:
                        changed = True
                elif seq != self._monitor_seq:
                    changed = True
                self._monitor_seq = seq
            if changed:
                self.request_all_async()
            return True

        return mtype == "CURRENT_MODE"

    def has_modes(self) -> bool:
        with self._lock:
            return bool(self._by_custom)

    def decode_mode(self, custom_mode: int, autopilot: str = "PX4") -> str:
        with self._lock:
            entry = self._by_custom.get(int(custom_mode))
            if entry is not None:
                return entry["id"]
        return decode_mode(int(custom_mode), autopilot)

    def resolve(self, mode_name_or_id: str) -> dict | None:
        key = str(mode_name_or_id or "").strip()
        if not key:
            return None
        with self._lock:
            entry = self._by_name.get(key) or self._by_name.get(key.upper())
            if entry is not None:
                return dict(entry)
            for item in self._by_custom.values():
                if item["id"].lower() == key.lower() or item["label"].lower() == key.lower():
                    return dict(item)
        return None

    def ui_modes(self) -> list[dict]:
        with self._lock:
            entries = sorted(self._by_index.values(), key=lambda e: e["index"])
        out: list[dict] = []
        seen_ids: set[str] = set()
        for group in _GROUP_ORDER:
            for e in entries:
                if not e["user_selectable"] or e["group"] != group:
                    continue
                if e["id"] in seen_ids:
                    continue
                seen_ids.add(e["id"])
                out.append({
                    "id": e["id"],
                    "label": e["label"],
                    "group": e["group"],
                    "color": e["color"],
                    "custom_mode": e["custom_mode"],
                    "standard_mode": e["standard_mode"],
                    "advanced": e["advanced"],
                })
        return out

    def _publish_modes(self) -> None:
        modes = self.ui_modes()
        if not modes:
            return
        with self._lock:
            if modes == self._last_published_modes:
                return
            self._last_published_modes = modes
        if self.event_bus is not None:
            self.event_bus.publish_sync({"type": "modes", "modes": modes})

    def _send_request(self, mode_index: int = 0) -> bool:
        if self.mav_conn is None:
            return False
        m = self.mav_conn.get_master()
        if m is None:
            return False
        return self.mav_conn.send_mavlink(
            "command_long_send",
            m.target_system,
            m.target_component,
            MAV_CMD_REQUEST_MESSAGE,
            0,
            float(MSG_AVAILABLE_MODES),
            float(mode_index),
            0.0, 0.0, 0.0, 0.0, 0.0,
        )

    def request_all_async(self) -> None:
        with self._lock:
            self._request_token += 1
            token = self._request_token
        threading.Thread(target=self._fetch_loop, args=(token,), daemon=True, name="mode-discovery").start()

    def _fetch_loop(self, token: int) -> None:
        # Wait briefly if called from session_listeners right before connected=True flips.
        deadline_conn = time.monotonic() + 2.0
        while time.monotonic() < deadline_conn:
            with self._lock:
                if token != self._request_token:
                    return
            if self.mav_conn is not None and self.mav_conn.get_master() is not None:
                break
            time.sleep(0.05)

        if not self._send_request(0):
            return

        # Wait up to 1.5 s for the full list; if partial, retry missing indices once.
        for _round in range(2):
            deadline = time.monotonic() + 1.2
            while time.monotonic() < deadline:
                with self._lock:
                    if token != self._request_token:
                        return
                    if self._number_modes > 0 and len(self._by_index) >= self._number_modes:
                        break
                time.sleep(0.05)
            with self._lock:
                if token != self._request_token:
                    return
                num = self._number_modes
                have = set(self._by_index)
            if num == 0 or len(have) >= num:
                break
            missing = [i for i in range(1, num + 1) if i not in have]
            for idx in missing[:32]:
                self._send_request(idx)
                time.sleep(0.01)

        self._publish_modes()
