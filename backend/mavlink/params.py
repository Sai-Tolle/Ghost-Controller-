"""Vehicle parameter read / write (MAVLink parameter protocol).

Read all:   PARAM_REQUEST_LIST (sent to MAV_COMP_ID_ALL with fallback to
            target_component), then collect PARAM_VALUE across ALL responding
            MAVLink components (autopilot, camera, gimbal, companion, etc.).
            Radios drop packets, so once the stream stalls the missing indices
            are re-requested in paced batches per component until every
            parameter arrives (or several consecutive rounds make no progress).
Write:      PARAM_SET, then wait for the vehicle component to echo the parameter
            back in a PARAM_VALUE. The echo is the only proof the write landed,
            so the value is compared and the set is retried (3x) when needed.
Encoding:   MAVLink carries every value in a float32 field. PX4 packs integer
            parameters BYTEWISE (the int's bits sit in the float's bytes);
            ArduPilot C-CASTS (the float holds the numeric value). Getting this
            wrong turns e.g. PX4 SYS_AUTOSTART=4001 into 5.6e-42.

The reader thread hands PARAM_VALUE messages to `handle_message`; every other
method may be called from any thread.
"""
from __future__ import annotations

import math
import os
import re
import struct
import threading
import time
from typing import Callable, Optional

os.environ.setdefault("MAVLINK20", "1")
from pymavlink import mavutil
mavutil.set_dialect("all")

M = mavutil.mavlink

# MAV_PARAM_TYPE -> (struct code, is_integer, label)
_TYPES = {
    M.MAV_PARAM_TYPE_UINT8: ("<B", True, "UINT8"),
    M.MAV_PARAM_TYPE_INT8: ("<b", True, "INT8"),
    M.MAV_PARAM_TYPE_UINT16: ("<H", True, "UINT16"),
    M.MAV_PARAM_TYPE_INT16: ("<h", True, "INT16"),
    M.MAV_PARAM_TYPE_UINT32: ("<I", True, "UINT32"),
    M.MAV_PARAM_TYPE_INT32: ("<i", True, "INT32"),
    M.MAV_PARAM_TYPE_REAL32: ("<f", False, "FLOAT"),
}
_INT_RANGES = {
    "<B": (0, 0xFF), "<b": (-0x80, 0x7F), "<H": (0, 0xFFFF), "<h": (-0x8000, 0x7FFF),
    "<I": (0, 0xFFFFFFFF), "<i": (-0x80000000, 0x7FFFFFFF),
}


def type_label(ptype: int) -> str:
    return _TYPES.get(ptype, ("<f", False, f"T{ptype}"))[2]


def is_integer_type(ptype: int) -> bool:
    return _TYPES.get(ptype, ("<f", False, ""))[1]


def decode_value(raw: float, ptype: int, bytewise: bool):
    """PARAM_VALUE.param_value -> Python int/float."""
    code, is_int, _ = _TYPES.get(ptype, ("<f", False, ""))
    if not is_int:
        return float(raw)
    if not bytewise:
        return int(round(raw))
    buf = struct.pack("<f", raw)
    size = struct.calcsize(code)
    return struct.unpack(code, buf[:size])[0]


def encode_value(value, ptype: int, bytewise: bool) -> float:
    """Python value -> float32 field for PARAM_SET. Raises ValueError."""
    code, is_int, _ = _TYPES.get(ptype, ("<f", False, ""))
    if not is_int:
        v = float(value)
        if math.isnan(v) or math.isinf(v):
            raise ValueError("value must be a finite number")
        return v
    fv = float(value)
    if fv != int(fv):
        raise ValueError("this parameter takes a whole number")
    iv = int(fv)
    lo, hi = _INT_RANGES[code]
    if not lo <= iv <= hi:
        raise ValueError(f"out of range for {type_label(ptype)} ({lo} … {hi})")
    if not bytewise:
        return float(iv)
    size = struct.calcsize(code)
    buf = struct.pack(code, iv) + b"\x00" * (4 - size)
    return struct.unpack("<f", buf)[0]


def values_equal(a, b, ptype: int) -> bool:
    if is_integer_type(ptype):
        return int(a) == int(b)
    fa = struct.unpack("<f", struct.pack("<f", float(a)))[0]
    fb = struct.unpack("<f", struct.pack("<f", float(b)))[0]
    return fa == fb or abs(fa - fb) <= 1e-6 * max(1.0, abs(fa), abs(fb))


def format_value(value, ptype: int) -> str:
    if is_integer_type(ptype):
        return str(int(value))
    v = float(value)
    if v == int(v) and abs(v) < 1e7:
        return f"{v:.1f}"
    return f"{v:.7g}"


# ---------------------------------------------------------------- files

def param_key(comp_id: int, name: str) -> str:
    """Unique parameter key across MAVLink components: '<comp_id>:<name>'."""
    return f"{int(comp_id)}:{name}"


def split_param_key(key: str) -> tuple[int | None, str]:
    """Split '<comp_id>:<name>' -> (comp_id, name); bare '<name>' -> (None, name)."""
    if ":" in key:
        prefix, _, rest = key.partition(":")
        if prefix.isdigit() and rest:
            return int(prefix), rest
    return None, key


def component_label(comp_id: int) -> str:
    """Human-readable MAVLink component label."""
    cid = int(comp_id)
    if cid == 1:
        return "Autopilot (1)"
    if 100 <= cid <= 105:
        return f"Camera ({cid})"
    if cid == 154:
        return "Gimbal (154)"
    if cid == 190:
        return "Companion (190)"
    return f"Component {cid}"


def export_text(params: dict, sysid: int = 1, compid: int = 1) -> str:
    """QGroundControl .params format (also read by Mission Planner)."""
    lines = ["# Onboard parameters for Vehicle %d" % sysid, "#",
             "# Stack: Ghost Handler GCS", "#",
             "# Vehicle-Id Component-Id Name Value Type"]
    items = []
    for k, p in params.items():
        c, n = split_param_key(str(k))
        cid = int(p.get("comp", c if c is not None else compid))
        pname = str(p.get("name", n))
        items.append((cid, pname, p))
    for cid, pname, p in sorted(items, key=lambda item: (item[0], item[1])):
        lines.append(f"{sysid}\t{cid}\t{pname}\t{format_value(p['value'], p['type'])}\t{p['type']}")
    return "\n".join(lines) + "\n"


_SPLIT = re.compile(r"[,\t ]+")


def parse_text_entries(text: str) -> list[tuple[int | None, str, float]]:
    """Read QGC (.params, 5 columns), Mission Planner (NAME,VALUE) and
    MAVProxy (NAME VALUE) files. Returns [(comp_id_or_None, name, value)]."""
    out: list[tuple[int | None, str, float]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p for p in _SPLIT.split(line) if p]
        comp: int | None = None
        try:
            if len(parts) >= 5 and parts[0].isdigit() and parts[1].isdigit():
                comp, name, value = int(parts[1]), parts[2], float(parts[3])
            elif len(parts) >= 2:
                name, value = parts[0], float(parts[1])
            else:
                continue
        except ValueError:
            continue
        if re.fullmatch(r"[A-Za-z0-9_]{1,16}", name):
            out.append((comp, name, value))
    return out


def parse_text(text: str) -> dict:
    """Read QGC (.params, 5 columns), Mission Planner (NAME,VALUE) and
    MAVProxy (NAME VALUE) files. Returns {name: float}."""
    return {name: value for _comp, name, value in parse_text_entries(text)}


# ---------------------------------------------------------------- manager

class ParamManager:
    INITIAL_STALL_S = 2.0   # wait this long on initial PARAM_REQUEST_LIST burst
    STALL_S = 1.5           # no PARAM_VALUE for this long -> re-request missing batch
    BATCH_SIZE = 24         # bounded radio-friendly batch per retry round
    BATCH_GAP_S = 0.008     # spacing between individual PARAM_REQUEST_READ packets
    MAX_IDLE_ROUNDS = 5     # consecutive rounds with zero new params before giving up
    MAX_TOTAL_ROUNDS = 50   # hard safety cap on retry rounds
    TOTAL_TIMEOUT_S = 240.0
    SET_TIMEOUT_S = 1.5
    SET_RETRIES = 3

    def __init__(self, mav_conn, is_armed: Optional[Callable[[], bool]] = None) -> None:
        self.mav_conn = mav_conn
        self._cond = threading.Condition()
        self._params: dict[tuple[int, str], dict] = {}
        self._comp_index: dict[int, dict[int, str]] = {}
        self._comp_total: dict[int, int] = {}
        self._comp_unindexed: dict[int, set[str]] = {}
        self._state = "idle"           # idle | loading | ready | partial | error
        self._message = ""
        self._version = 0
        self._last_rx = 0.0
        self._echo: dict[tuple[int, str], tuple] = {}     # (comp, name) -> (monotonic, value)
        self._load_token = 0
        self._target = (0, 0)
        self.is_armed = is_armed or (lambda: False)

    # ---- helpers ---------------------------------------------------------

    def _bytewise(self) -> bool:
        return (self.mav_conn.get_autopilot() or "") == "PX4"

    def _master(self):
        return self.mav_conn.get_master()

    def _default_comp(self) -> int:
        m = self._master()
        if m is not None:
            comp = int(getattr(m, "target_component", 0) or 0)
            if comp:
                return comp
        return 1

    def _bump(self) -> None:
        self._version += 1
        self._cond.notify_all()

    def _progress_locked(self) -> tuple[int, int, bool]:
        """Return (total, received_capped, all_complete) across all seen components."""
        if not self._comp_total:
            return 0, len(self._params), False
        total = 0
        received = 0
        complete = True
        for cid, ctotal in self._comp_total.items():
            total += ctotal
            indexed = len(self._comp_index.get(cid, {}))
            unindexed = len(self._comp_unindexed.get(cid, set()))
            have_c = min(ctotal, indexed + unindexed)
            received += have_c
            if have_c < ctotal:
                complete = False
        return total, received, complete

    def _resolve_key_locked(self, name_or_key: str, comp_id: Optional[int] = None) -> tuple[int, str] | None:
        cid, pname = split_param_key(name_or_key)
        if comp_id is not None:
            cid = int(comp_id)
        if cid is not None:
            return (cid, pname) if (cid, pname) in self._params else None
        # Bare name: prefer autopilot / target_component, else unique match.
        dcomp = self._default_comp()
        if (dcomp, pname) in self._params:
            return (dcomp, pname)
        matches = [k for k in self._params if k[1] == pname]
        return matches[0] if matches else None

    # ---- reader-thread entry --------------------------------------------

    def handle_message(self, msg) -> None:
        if msg.get_type() != "PARAM_VALUE":
            return
        comp = int(msg.get_srcComponent() or self._default_comp())
        name = msg.param_id
        if isinstance(name, (bytes, bytearray)):
            name = name.decode("ascii", "ignore")
        name = name.rstrip("\x00").strip()
        if not name:
            return
        ptype = int(msg.param_type)
        value = decode_value(msg.param_value, ptype, self._bytewise())
        idx = int(msg.param_index)
        count = int(msg.param_count)
        with self._cond:
            self._params[(comp, name)] = {
                "comp": comp,
                "name": name,
                "value": value,
                "type": ptype,
                "index": idx,
            }
            if 0 <= idx < 65535:
                self._comp_index.setdefault(comp, {})[idx] = name
                if comp in self._comp_unindexed:
                    self._comp_unindexed[comp].discard(name)
            else:
                self._comp_unindexed.setdefault(comp, set()).add(name)
            if 0 < count < 65535:
                self._comp_total[comp] = count
            self._echo[(comp, name)] = (time.monotonic(), value)
            self._last_rx = time.monotonic()
            self._bump()

    # ---- state -------------------------------------------------------------

    def reset(self) -> None:
        """New vehicle / new link: the cached set belongs to the old one."""
        with self._cond:
            self._load_token += 1
            self._params.clear()
            self._comp_index.clear()
            self._comp_total.clear()
            self._comp_unindexed.clear()
            self._echo.clear()
            self._state = "idle"
            self._message = ""
            self._bump()

    def snapshot(self) -> dict:
        with self._cond:
            total, received, _complete = self._progress_locked()
            comps = {}
            for cid in sorted(set(self._comp_total) | {k[0] for k in self._params}):
                ctot = self._comp_total.get(cid, 0)
                idx_cnt = len(self._comp_index.get(cid, {}))
                unidx_cnt = len(self._comp_unindexed.get(cid, set()))
                crecv = min(ctot, idx_cnt + unidx_cnt) if ctot else sum(1 for k in self._params if k[0] == cid)
                comps[cid] = {"id": cid, "label": component_label(cid), "total": ctot, "received": crecv}
            return {
                "version": self._version,
                "state": self._state,
                "message": self._message,
                "received": received,
                "total": total,
                "components": comps,
                "params": {param_key(c, n): dict(v) for (c, n), v in self._params.items()},
            }

    def version(self) -> int:
        return self._version

    # ---- read all / missing -----------------------------------------------

    def request_all(self) -> bool:
        """Start a full multi-component download in the background. False = no vehicle."""
        master = self._master()
        if master is None:
            with self._cond:
                self._state, self._message = "error", "No vehicle link"
                self._bump()
            return False
        with self._cond:
            self._load_token += 1
            token = self._load_token
            self._params.clear()
            self._comp_index.clear()
            self._comp_total.clear()
            self._comp_unindexed.clear()
            self._state, self._message = "loading", "Requesting parameter list…"
            self._last_rx = time.monotonic()
            self._bump()
        threading.Thread(target=self._load, args=(token, False), daemon=True, name="param-load").start()
        return True

    def request_missing(self) -> bool:
        """Incrementally fetch only missing parameter indices without clearing cache."""
        master = self._master()
        if master is None:
            with self._cond:
                self._state, self._message = "error", "No vehicle link"
                self._bump()
            return False
        with self._cond:
            if not self._comp_total:
                pass_to_all = True
            else:
                pass_to_all = False
                self._load_token += 1
                token = self._load_token
                total, have, complete = self._progress_locked()
                if complete:
                    self._state, self._message = "ready", f"{len(self._params)} parameters"
                    self._bump()
                    return True
                self._state, self._message = "loading", f"Retrying missing ({have}/{total})…"
                self._last_rx = time.monotonic()
                self._bump()
        if pass_to_all:
            return self.request_all()
        threading.Thread(target=self._load, args=(token, True), daemon=True, name="param-retry").start()
        return True

    def _send_list(self, comp_id: int = 0) -> bool:
        m = self._master()
        if m is None:
            return False
        return self.mav_conn.send_mavlink("param_request_list_send", m.target_system, int(comp_id))

    def _send_read_index(self, idx: int, comp_id: Optional[int] = None) -> bool:
        m = self._master()
        if m is None:
            return False
        tc = int(comp_id) if comp_id is not None else int(m.target_component)
        return self.mav_conn.send_mavlink("param_request_read_send", m.target_system, tc, b"", int(idx))

    def _send_read_name(self, name: str, comp_id: Optional[int] = None) -> bool:
        m = self._master()
        if m is None:
            return False
        tc = int(comp_id) if comp_id is not None else int(m.target_component)
        return self.mav_conn.send_mavlink("param_request_read_send", m.target_system, tc, name.encode("ascii"), -1)

    def _load(self, token: int, missing_only: bool = False) -> None:
        m = self._master()
        if m is None:
            self._finish(token, "error", "No vehicle link")
            return
        primary_comp = int(getattr(m, "target_component", 0) or 0)
        if not missing_only:
            # Broadcast MAV_COMP_ID_ALL (0) so autopilot + camera/gimbal/companion
            # components all report their parameter lists.
            if not self._send_list(0):
                self._finish(token, "error", "No vehicle link")
                return
        list_attempts = 0
        fallback_sent = missing_only or primary_comp == 0
        rounds = 0
        idle_rounds = 0
        with self._cond:
            _, prev_have, _ = self._progress_locked()
        started = time.monotonic()
        while True:
            with self._cond:
                if token != self._load_token:
                    return
                self._cond.wait(0.25)
                if token != self._load_token:
                    return
                total, have, complete = self._progress_locked()
                stall_limit = self.INITIAL_STALL_S if (rounds == 0 and not missing_only) else self.STALL_S
                stalled = time.monotonic() - self._last_rx > stall_limit
                if total:
                    self._message = f"Loading {have}/{total}"
                if total and complete and fallback_sent:
                    break
            m = self._master()
            if m is None:
                self._finish(token, "error", "Link lost while loading")
                return
            if not stalled:
                if time.monotonic() - started > self.TOTAL_TIMEOUT_S:
                    break
                continue
            # Ensure the primary autopilot component answered even if a vehicle/bridge
            # ignored MAV_COMP_ID_ALL (0).
            if not fallback_sent and primary_comp not in self._comp_total:
                fallback_sent = True
                self._send_list(primary_comp)
                with self._cond:
                    self._last_rx = time.monotonic()
                continue
            fallback_sent = True
            if total == 0:
                list_attempts += 1
                if list_attempts > 3:
                    self._finish(token, "error", "Vehicle did not answer the parameter request")
                    return
                self._send_list(0)
                if primary_comp:
                    self._send_list(primary_comp)
                with self._cond:
                    self._last_rx = time.monotonic()
                continue
            if complete:
                break
            if have > prev_have:
                idle_rounds = 0
                prev_have = have
            elif rounds > 0:
                idle_rounds += 1
            if idle_rounds >= self.MAX_IDLE_ROUNDS or rounds >= self.MAX_TOTAL_ROUNDS:
                break
            rounds += 1
            with self._cond:
                missing_pairs = []
                for cid, ctotal in sorted(self._comp_total.items()):
                    indexed = self._comp_index.get(cid, {})
                    unidx = len(self._comp_unindexed.get(cid, set()))
                    if len(indexed) + unidx >= ctotal:
                        continue
                    for idx in range(ctotal):
                        if idx not in indexed:
                            missing_pairs.append((cid, idx))
            if not missing_pairs:
                break
            for cid, idx in missing_pairs[:self.BATCH_SIZE]:
                if token != self._load_token:
                    return
                self._send_read_index(idx, cid)
                time.sleep(self.BATCH_GAP_S)
            with self._cond:
                self._last_rx = time.monotonic()
        with self._cond:
            total, have, complete = self._progress_locked()
            count = len(self._params)
        if total and complete:
            self._finish(token, "ready", f"{count} parameters")
        else:
            self._finish(token, "partial", f"Loaded {have} of {total} — some parameters did not arrive")

    def _finish(self, token: int, state: str, message: str) -> None:
        with self._cond:
            if token != self._load_token:
                return
            self._state, self._message = state, message
            self._bump()

    # ---- single read / write ----------------------------------------------

    def refresh(self, name_or_key: str, comp_id: Optional[int] = None) -> bool:
        with self._cond:
            resolved = self._resolve_key_locked(name_or_key, comp_id)
        if resolved is not None:
            cid, pname = resolved
        else:
            parsed_cid, pname = split_param_key(name_or_key)
            cid = comp_id if comp_id is not None else parsed_cid
        return self._send_read_name(pname, cid)

    def set_param(self, name_or_key: str, value, comp_id: Optional[int] = None) -> dict:
        """Blocking write with echo verification. Returns
        {"ok": bool, "value": confirmed value or None, "error": str}."""
        if self.is_armed():
            return {"ok": False, "value": None, "error": "Vehicle is armed — disarm to write parameters"}
        with self._cond:
            resolved = self._resolve_key_locked(name_or_key, comp_id)
            current = self._params.get(resolved) if resolved is not None else None
        if current is None or resolved is None:
            return {"ok": False, "value": None, "error": "Unknown parameter (not on this vehicle)"}
        target_comp, pname = resolved
        ptype = current["type"]
        try:
            wire = encode_value(value, ptype, self._bytewise())
        except (TypeError, ValueError) as exc:
            return {"ok": False, "value": None, "error": str(exc)}
        target = decode_value(wire, ptype, self._bytewise())
        last_seen = None
        for _attempt in range(self.SET_RETRIES):
            master = self._master()
            if master is None:
                return {"ok": False, "value": None, "error": "No vehicle link"}
            sent_at = time.monotonic()
            if not self.mav_conn.send_mavlink("param_set_send", master.target_system,
                                              int(target_comp), pname.encode("ascii"),
                                              wire, ptype):
                return {"ok": False, "value": None, "error": "Send failed"}
            deadline = sent_at + self.SET_TIMEOUT_S
            with self._cond:
                while True:
                    echo = self._echo.get(resolved)
                    if echo and echo[0] >= sent_at:
                        last_seen = echo[1]
                        if values_equal(echo[1], target, ptype):
                            return {"ok": True, "value": echo[1], "error": ""}
                        break       # vehicle answered with something else: retry
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self._cond.wait(left)
        if last_seen is not None:
            return {"ok": False, "value": last_seen,
                    "error": f"Vehicle kept {format_value(last_seen, ptype)} (rejected or clamped)"}
        return {"ok": False, "value": None, "error": "No confirmation from vehicle"}

    def fetch(self, names, timeout: float = 2.5, comp_id: Optional[int] = None) -> dict:
        """Read specific parameters by name (no full download needed).
        Returns {name: {"value", "type"}} for the ones the vehicle has;
        names the vehicle does not know simply never answer."""
        names = [n for n in dict.fromkeys(names) if n]
        if self._master() is None or not names:
            return {}
        cid = int(comp_id) if comp_id is not None else self._default_comp()
        started = time.monotonic()
        for _attempt in range(2):
            with self._cond:
                missing = [n for n in names if not ((cid, n) in self._echo and self._echo[(cid, n)][0] >= started)]
            if not missing:
                break
            for n in missing:
                self._send_read_name(n, cid)
                time.sleep(0.003)
            deadline = time.monotonic() + timeout / 2
            with self._cond:
                while time.monotonic() < deadline:
                    if all((cid, n) in self._echo and self._echo[(cid, n)][0] >= started for n in names):
                        break
                    self._cond.wait(0.1)
        with self._cond:
            return {n: {"value": self._params[(cid, n)]["value"], "type": self._params[(cid, n)]["type"]}
                    for n in names
                    if (cid, n) in self._params and (cid, n) in self._echo and self._echo[(cid, n)][0] >= started}
