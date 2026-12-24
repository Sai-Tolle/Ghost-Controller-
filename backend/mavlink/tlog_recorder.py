"""Local MAVLink telemetry (.tlog) & last-known-location recorder.

Writes QGroundControl-compatible `.tlog` files (8-byte big-endian UTC
microsecond timestamp followed by raw MAVLink v1/v2 packet bytes) plus an
atomic `last_known_location.json` recovery snapshot containing both EKF2
(`GLOBAL_POSITION_INT`) and raw GNSS (`GPS_RAW_INT`) coordinates.
"""
from __future__ import annotations

import json
import math
import os
import struct
import threading
import time
from pathlib import Path
from typing import Any

_UINT16_MAX = 65535
_IMMEDIATE_FLUSH_TYPES = frozenset({
    "HEARTBEAT",
    "STATUSTEXT",
    "GPS_RAW_INT",
    "GLOBAL_POSITION_INT",
    "HOME_POSITION",
    "ESTIMATOR_STATUS",
    "COMMAND_ACK",
})


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _valid_lat_lon_e7(lat_e7: Any, lon_e7: Any) -> bool:
    if lat_e7 is None or lon_e7 is None:
        return False
    return (
        not (lat_e7 == 0 and lon_e7 == 0)
        and -900_000_000 <= lat_e7 <= 900_000_000
        and -1_800_000_000 <= lon_e7 <= 1_800_000_000
    )


def default_telemetry_log_dir() -> Path:
    override = os.environ.get("GH_TELEMETRY_LOG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    docs = Path.home() / "Documents" / "Ghost Controller" / "Telemetry"
    try:
        docs.mkdir(parents=True, exist_ok=True)
        return docs
    except OSError:
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
        return data_home / "ghost-controller" / "telemetry"


class TelemetryRecorder:
    """Thread-safe `.tlog` writer and recovery coordinate persister."""

    def __init__(self, log_dir: Path | str | None = None) -> None:
        self._explicit_dir = log_dir is not None or bool(os.environ.get("GH_TELEMETRY_LOG_DIR", "").strip())
        self._log_dir = Path(log_dir).expanduser() if log_dir is not None else default_telemetry_log_dir()
        self._lock = threading.Lock()
        self._fh = None
        self._log_path: Path | None = None
        self._last_flush = 0.0
        self._last_snapshot_write = 0.0
        self._snapshot_dirty = False
        self._packet_count = 0
        self._recovery: dict[str, Any] = {}

    @property
    def log_dir(self) -> Path:
        return self._log_dir

    @property
    def current_log_path(self) -> str | None:
        with self._lock:
            return str(self._log_path) if self._log_path is not None else None

    @property
    def packet_count(self) -> int:
        with self._lock:
            return self._packet_count

    def last_known_location(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._recovery)

    def _ensure_open_locked(self, now: float) -> None:
        if self._fh is not None:
            return
        self._log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(now))
        candidate = self._log_dir / f"{stamp}.tlog"
        idx = 1
        while candidate.exists():
            candidate = self._log_dir / f"{stamp}-{idx}.tlog"
            idx += 1
        self._fh = open(candidate, "ab")
        self._log_path = candidate
        self._last_flush = now
        self._recovery["tlog_path"] = str(candidate)

    def _write_packet_locked(self, buf: bytes, now: float, immediate_flush: bool = False) -> None:
        if not buf:
            return
        self._ensure_open_locked(now)
        ts_us = max(0, int(now * 1_000_000))
        self._fh.write(struct.pack(">Q", ts_us))
        self._fh.write(buf)
        self._packet_count += 1
        if immediate_flush or (now - self._last_flush >= 0.5):
            self._fh.flush()
            self._last_flush = now

    def _update_recovery_locked(self, msg: Any, msg_type: str, now: float) -> None:
        rec = self._recovery
        updated = False

        if msg_type == "GLOBAL_POSITION_INT" and _valid_lat_lon_e7(getattr(msg, "lat", None), getattr(msg, "lon", None)):
            rec["ekf_lat"] = round(msg.lat / 1e7, 7)
            rec["ekf_lon"] = round(msg.lon / 1e7, 7)
            rec["alt_rel_m"] = round(float(getattr(msg, "relative_alt", 0) or 0) / 1000.0, 2)
            rec["ekf_alt_msl_m"] = round(float(getattr(msg, "alt", 0) or 0) / 1000.0, 2)
            rec["ekf_ts"] = now
            updated = True
        elif msg_type == "GPS_RAW_INT":
            fix = int(getattr(msg, "fix_type", 0) or 0)
            rec["gps_fix"] = fix
            rec["sats"] = int(getattr(msg, "satellites_visible", 0) or 0)
            eph = getattr(msg, "eph", _UINT16_MAX)
            rec["eph_m"] = round(eph / 100.0, 2) if eph not in (None, _UINT16_MAX) else None
            if fix >= 2 and _valid_lat_lon_e7(getattr(msg, "lat", None), getattr(msg, "lon", None)):
                rec["raw_lat"] = round(msg.lat / 1e7, 7)
                rec["raw_lon"] = round(msg.lon / 1e7, 7)
                raw_alt = getattr(msg, "alt", None)
                if raw_alt is not None:
                    rec["raw_alt_msl_m"] = round(float(raw_alt) / 1000.0, 2)
                rec["raw_gps_ts"] = now
            updated = True
        elif msg_type == "HOME_POSITION" and _valid_lat_lon_e7(getattr(msg, "latitude", None), getattr(msg, "longitude", None)):
            rec["home_lat"] = round(msg.latitude / 1e7, 7)
            rec["home_lon"] = round(msg.longitude / 1e7, 7)
            updated = True
        elif msg_type == "LOCAL_POSITION_NED":
            rec["local_n_m"] = round(float(getattr(msg, "x", 0.0) or 0.0), 2)
            rec["local_e_m"] = round(float(getattr(msg, "y", 0.0) or 0.0), 2)
            rec["local_d_m"] = round(float(getattr(msg, "z", 0.0) or 0.0), 2)
            updated = True
        elif msg_type == "ESTIMATOR_STATUS":
            flags = int(getattr(msg, "flags", 0) or 0)
            rec["ekf_flags"] = flags
            rec["ekf_gps_fused"] = bool(flags & 16)
            rec["ekf_pos_horiz_acc_m"] = round(float(getattr(msg, "pos_horiz_accuracy", 0.0) or 0.0), 2)
            updated = True
        elif msg_type == "HEARTBEAT":
            rec["armed"] = bool(int(getattr(msg, "base_mode", 0) or 0) & 128)
            rec["custom_mode"] = int(getattr(msg, "custom_mode", 0) or 0)
            updated = True
        elif msg_type == "SYS_STATUS":
            mv = int(getattr(msg, "voltage_battery", 0) or 0)
            if 0 < mv < _UINT16_MAX:
                rec["battery_v"] = round(mv / 1000.0, 2)
            rem = int(getattr(msg, "battery_remaining", -1) or -1)
            if 0 <= rem <= 100:
                rec["battery_pct"] = rem
            updated = True

        if updated:
            if all(k in rec for k in ("ekf_lat", "ekf_lon", "raw_lat", "raw_lon")):
                rec["ekf_gps_diff_m"] = round(
                    _haversine_m(rec["ekf_lat"], rec["ekf_lon"], rec["raw_lat"], rec["raw_lon"]),
                    2,
                )
            rec["updated_at"] = now
            rec["updated_iso"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))
            self._snapshot_dirty = True

    def _write_snapshot_locked(self, force: bool = False, now: float | None = None) -> None:
        if not self._snapshot_dirty or not self._recovery:
            return
        t = time.time() if now is None else now
        if not force and (t - self._last_snapshot_write < 1.0):
            return
        payload = json.dumps(self._recovery, indent=2, sort_keys=True) + "\n"
        targets = [self._log_dir / "last_known_location.json"]
        if not self._explicit_dir:
            cache_dir = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ghost-controller"
            targets.append(cache_dir / "last_known_location.json")
        for target in targets:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_text(payload, encoding="utf-8")
                tmp.replace(target)
            except OSError:
                pass
        self._last_snapshot_write = t
        self._snapshot_dirty = False

    def record_message(self, msg: Any, timestamp: float | None = None) -> None:
        """Record an incoming MAVLink message to `.tlog` and update recovery state."""
        if msg is None:
            return
        msg_type = msg.get_type()
        if msg_type == "BAD_DATA":
            return
        now = time.time() if timestamp is None else float(timestamp)
        buf = None
        get_msgbuf = getattr(msg, "get_msgbuf", None)
        if callable(get_msgbuf):
            raw = get_msgbuf()
            if raw:
                buf = bytes(raw)

        with self._lock:
            if buf:
                self._write_packet_locked(buf, now, immediate_flush=(msg_type in _IMMEDIATE_FLUSH_TYPES))
            self._update_recovery_locked(msg, msg_type, now)
            self._write_snapshot_locked(force=False, now=now)

    def record_raw_packet(self, packet_bytes: bytes, timestamp: float | None = None, flush: bool = False) -> None:
        """Record an already-packed MAVLink packet (e.g., outbound MANUAL_CONTROL)."""
        if not packet_bytes:
            return
        now = time.time() if timestamp is None else float(timestamp)
        with self._lock:
            if self._fh is None:
                return
            self._write_packet_locked(bytes(packet_bytes), now, immediate_flush=flush)

    def on_session(self, status: str) -> None:
        """Rotate/flush `.tlog` when a MAVLink connection session starts or ends."""
        if status in ("lost", "disabled"):
            self.close()

    def close(self) -> None:
        with self._lock:
            self._write_snapshot_locked(force=True)
            if self._fh is not None:
                try:
                    self._fh.flush()
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
                self._log_path = None
