"""Telemetry bridge: the single seam between vehicle state and the QML HUD.

The controller owns a frame dict exposed to QML as a QVariantMap
(`Telemetry.telemetry`) plus a derived alert list (`Telemetry.alerts`).
Sources push frames via `ingest_frame()`; the controller normalizes and
notifies. `start()` activates the built-in simulated source; milestone 2
calls `attach_source(RealBackendSource(...))` instead — see backend.py.
"""
from __future__ import annotations

import re
import threading
import time

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

_FRAME_DEFAULTS: dict = {
    "connected": False,
    "armed": False,
    "mode": "STANDBY",
    "state": "DISCONNECTED",
    "speed": 0.0,
    "altitude": 0.0,
    "climb": 0.0,
    "heading": 0.0,
    "yawspeed": 0.0,
    "throttle": -1,
    "roll": 0.0,
    "pitch": 0.0,
    "lat": None,
    "lon": None,
    "raw_lat": None,
    "raw_lon": None,
    "ekf_gps_fused": None,
    "ekf_gps_diff_m": None,
    "ekf_pos_horiz_acc": None,
    "battery_pct": -1.0,      # -1 = unknown (no reading yet); never show 0 %
    "battery_v": 0.0,
    "gps_fix": 0,
    "sats": 0,
    "rssi": 0,
    # web-gcs parity fields
    "cog": None,
    "hdop": None,
    "vdop": None,
    "gps_vel": None,
    "ready": False,
    "health_reason": "INIT",
    "health_message": "",
    "prearm_ok": None,
    "rangefinder_health_ok": None,
    "battery_health_ok": None,
    "gyro_ok": None,
    "accel_ok": None,
    "mag_ok": None,
    "gps_health_ok": None,
    "flow_health_ok": None,
    "rc_ok": None,
    "ekf_ok": None,
    "failsafe_active": None,
    "system_status": "",
    # raw sub-dicts for panels (velocity.source drives the SPEED "EKF" note).
    # Missing from the defaults, _normalize() dropped it and the note never showed.
    "extra": {},
    "battery_pct_vehicle": -1.0,     # raw vehicle reading (kept when a voltage profile is active)
    "battery_cell_v": None,
    "battery_source": "vehicle",     # "vehicle" | "voltage"
    "battery_warn": 30.0,
    "battery_crit": 15.0,
    "course": None,          # GPS course over ground while moving (deg) or None
    "alt_msl": None,
    # GPS-denied / FlowRange telemetry
    "nav_source": "NONE",    # "GPS" | "GPS+FLOW" | "FLOW+RNG" | "FLOW" | "LOCAL" | "NONE"
    "flow_quality": -1,      # 0..255 (-1 = no optical flow sensor)
    "flow_x": None,
    "flow_y": None,
    "rangefinder_m": None,   # downward rangefinder distance (m)
    "rangefinder_ok": False,
    "local_x": None,         # LOCAL_POSITION_NED.x (N, m)
    "local_y": None,         # LOCAL_POSITION_NED.y (E, m)
    "local_z": None,         # LOCAL_POSITION_NED.z (D, m)
    "local_pos_ok": False,
    "rc_channels": {},       # Read-only RC_CHANNELS telemetry {chancount, chans, rssi, rx_ok}
}


def _normalize(frame: dict) -> dict:
    out = dict(_FRAME_DEFAULTS)
    for key in out:
        if key in frame:
            out[key] = frame[key]
    return out


def derive_alerts(frame: dict) -> list[dict]:
    """Safety-first derived alerts. NOTE: no alert for a missing link — the
    TopBar and the flight view both render a dedicated NO LINK state, and a
    duplicate red banner added nothing but noise.

    Each alert carries a stable `id` so the HUD banner can retire (mute) it
    on click; conditions re-arm after the mute TTL expires or the value
    returns to healthy and trips again."""
    alerts: list[dict] = []
    if not frame["connected"]:
        return alerts
    pct = frame["battery_pct"]
    # pct < 0 means "no battery reading yet" — it used to read as 0 % and raised
    # a false "Battery critical 0%" the moment a vehicle connected.
    crit, warn = frame.get("battery_crit", 15.0), frame.get("battery_warn", 30.0)
    if 0 <= pct < crit:
        alerts.append({"id": "batt-critical", "level": "danger",
                       "text": f"Battery critical {pct:.0f}%"})
    elif 0 <= pct < warn:
        alerts.append({"id": "batt-low", "level": "warn",
                       "text": f"Battery low {pct:.0f}%"})
    nav_src = str(frame.get("nav_source") or "NONE")
    flow_q = int(frame.get("flow_quality", -1) if frame.get("flow_quality") is not None else -1)
    local_ok = bool(frame.get("local_pos_ok", False))
    flow_nav = nav_src in ("FLOW", "FLOW+RNG", "LOCAL") and local_ok
    if frame["gps_fix"] <= 1 and not flow_nav:
        alerts.append({"id": "gps-nofix", "level": "warn", "text": "No GPS / Flow lock"})
    elif 1 < frame["gps_fix"] < 3 and not flow_nav:
        alerts.append({"id": "gps-2d", "level": "warn", "text": "GPS 2D fix only"})
    if frame.get("armed") and nav_src in ("FLOW", "FLOW+RNG") and 0 <= flow_q < 30:
        alerts.append({"id": "flow-weak", "level": "warn",
                       "text": f"Weak optical flow (Q {flow_q})"})
    if frame.get("ekf_gps_fused") is False and (frame.get("gps_fix") or 0) >= 3:
        alerts.append({"id": "ekf-gps-rej", "level": "danger",
                       "text": "EKF2 rejected GPS — dead-reckoning active"})
    diff_m = frame.get("ekf_gps_diff_m")
    if diff_m is not None and float(diff_m) >= 15.0:
        alerts.append({"id": "ekf-gps-div", "level": "danger",
                       "text": f"EKF vs Raw GPS offset {float(diff_m):.0f} m"})
    if frame.get("armed") and frame.get("rangefinder_m") is not None and not frame.get("rangefinder_ok", True):
        alerts.append({"id": "lidar-oob", "level": "warn",
                       "text": "LiDAR out of range — no AGL fallback"})
    # rssi == 0 means the radio does not report a signal quality (e.g. USB
    # telemetry) — alerting "Weak signal 0%" on every such link was noise.
    if 0 < frame["rssi"] < 40:
        alerts.append({"id": "weak-signal", "level": "warn",
                       "text": f"Weak signal {frame['rssi']}%"})
    return alerts


class TelemetryController(QObject):
    telemetryChanged = Signal()
    sourceChanged = Signal()
    alertsChanged = Signal()
    historyChanged = Signal()
    positionTrackChanged = Signal()
    localTrackChanged = Signal()

    MAX_HISTORY = 200

    def __init__(self, parent=None, data_lake=None) -> None:
        super().__init__(parent)
        self._owner_thread = threading.current_thread()
        self._frame = dict(_FRAME_DEFAULTS)
        self._alerts: list[dict] = []
        self._history: list[dict] = []
        self._active_alert_keys: set[str] = set()
        self._history_seq = 0
        self._arm_started_at: float | None = None
        self._flight_elapsed_s: int = 0
        self._pending_lock = threading.Lock()
        self._pending_events: list[tuple] = []
        self._track: list[list[float]] = []
        self._local_track: list[list[float]] = []
        self._source_name = "disconnected"
        self._external = None  # M2: BackendRuntimeSource / SimulatedSource
        self._battery = None   # BatteryController (operator battery profile)
        self._lake = data_lake  # M3: DataLakeController (producer-side feed)
        self._backend_alerts: list[dict] = []  # {id, level, text, expires_at}
        self._backend_alert_seq = 0
        # Click-dismissed derived alerts: id → muted-until (monotonic).
        self._muted: dict[str, float] = {}
        self._MUTE_TTL = 60.0
        self._dismissed_keys: set[str] = set()
        self._expired_keys: set[str] = set()
        self._timer = QTimer(self)
        self._timer.setInterval(100)  # 10 Hz — matches backend telemetry cadence
        self._timer.timeout.connect(self._tick)
        self._event_timer = QTimer(self)
        self._event_timer.setInterval(50)
        self._event_timer.timeout.connect(self._drain_pending)

    def set_battery(self, battery) -> None:
        """Attach the battery profile; re-derive the frame whenever it changes."""
        self._battery = battery
        battery.profileChanged.connect(self._reapply_battery)

    def _reapply_battery(self) -> None:
        if self._battery is not None:
            self._frame = self._battery.apply_to_frame(self._frame)
            self._sync_backend_alerts()
            self.telemetryChanged.emit()

    # ---- QML API ---------------------------------------------------------

    @Property("QVariantMap", notify=telemetryChanged)
    def telemetry(self) -> dict:
        return self._frame

    @Property(str, notify=sourceChanged)
    def source(self) -> str:
        return self._source_name

    @Property("QVariantList", notify=alertsChanged)
    def alerts(self) -> list:
        return self._alerts

    @Property(int, notify=alertsChanged)
    def activeAlertCount(self) -> int:
        return len(self._alerts)

    @Property(int, notify=alertsChanged)
    def dangerCount(self) -> int:
        return sum(1 for a in self._alerts if a.get("level") == "danger")

    @Property(int, notify=alertsChanged)
    def warnCount(self) -> int:
        return sum(1 for a in self._alerts if a.get("level") != "danger")

    @Property("QVariantList", notify=historyChanged)
    def messageHistory(self) -> list:
        return self._history

    @Slot()
    def clearHistory(self) -> None:
        kept = [item for item in self._history if item.get("active")]
        if len(kept) != len(self._history):
            self._history = kept
            self.historyChanged.emit()

    @Property("QVariantList", notify=positionTrackChanged)
    def positionTrack(self) -> list:
        """Flown track as [[lat, lon], ...], capped for the map canvas."""
        return self._track

    @Property("QVariantList", notify=localTrackChanged)
    def localTrack(self) -> list:
        """Local NED track as [[north_m, east_m, alt_m], ...], capped at 600 points."""
        return self._local_track

    @Property(str, notify=telemetryChanged)
    def tlogPath(self) -> str:
        rt = getattr(self._external, "_runtime", None) if self._external is not None else None
        rec = getattr(rt, "tlog_recorder", None) if rt is not None else None
        return (rec.current_log_path or "") if rec is not None else ""

    @Property(str, notify=telemetryChanged)
    def flightTimeText(self) -> str:
        secs = max(0, int(self._flight_elapsed_s))
        mins, rem = divmod(secs, 60)
        return f"{mins:02d}:{rem:02d}"

    @Property("QVariantMap", notify=telemetryChanged)
    def rcChannels(self) -> dict:
        rc = self._frame.get("rc_channels")
        return dict(rc) if isinstance(rc, dict) else {}

    def _sync_flight_timer(self, frame: dict) -> None:
        if not frame.get("connected"):
            self._arm_started_at = None
            self._flight_elapsed_s = 0
            return
        if frame.get("armed"):
            now = time.monotonic()
            if self._arm_started_at is None:
                self._arm_started_at = now
                self._flight_elapsed_s = 0
            else:
                self._flight_elapsed_s = int(now - self._arm_started_at)
        else:
            if self._arm_started_at is not None:
                self._flight_elapsed_s = int(time.monotonic() - self._arm_started_at)
                self._arm_started_at = None

    @Property("QVariantMap", notify=telemetryChanged)
    def lastKnownLocation(self) -> dict:
        rt = getattr(self._external, "_runtime", None) if self._external is not None else None
        rec = getattr(rt, "tlog_recorder", None) if rt is not None else None
        return rec.last_known_location() if rec is not None else {}

    @Slot()
    def clearLocalTrack(self) -> None:
        if self._local_track:
            self._local_track = []
            self.localTrackChanged.emit()

    def _append_track(self, frame: dict) -> None:
        lat, lon = frame.get("lat"), frame.get("lon")
        if lat is None or lon is None or not frame.get("connected"):
            return
        if self._track and self._track[-1] == [lat, lon]:
            return
        self._track.append([float(lat), float(lon)])
        if len(self._track) > 600:
            self._track = self._track[-600:]
        self.positionTrackChanged.emit()

    def _append_local_track(self, frame: dict) -> None:
        if not frame.get("connected"):
            return
        lx, ly = frame.get("local_x"), frame.get("local_y")
        if lx is None or ly is None:
            return
        lz = frame.get("local_z")
        alt = frame.get("altitude")
        if lz is not None:
            alt_m = -float(lz)
        elif alt is not None:
            alt_m = float(alt)
        else:
            alt_m = 0.0
        nx, ey = float(lx), float(ly)
        if self._local_track:
            px, py, _ = self._local_track[-1]
            if ((nx - px) ** 2 + (ey - py) ** 2) ** 0.5 < 0.05:
                return
        self._local_track.append([nx, ey, alt_m])
        if len(self._local_track) > 600:
            self._local_track = self._local_track[-600:]
        self.localTrackChanged.emit()

    # NOTE: no setMode slot on purpose — mode changes must go through
    # Vehicle.setMode so the backend command_guard/preflight stack applies.
    # (The old slot mutated the local frame only, faking a mode change that
    # was never sent to the vehicle.)

    @Slot(str, str, result=int)
    def pushBackendAlert(self, level: str, message: str) -> int:
        """Surface a proven-backend alert event (state/health worker) in the
        HUD alert stream. Returns the alert's id so callers can retire it
        early; otherwise it self-expires after `ttl_s`."""
        return self._push_backend_alert(level, message)

    @Slot(str, "QVariantMap")
    def recordCommand(self, command: str, result: dict | None = None) -> None:
        """Record a vehicle command and its ACK/guard outcome into messageHistory."""
        if threading.current_thread() is not self._owner_thread:
            with self._pending_lock:
                self._pending_events.append(("cmd", str(command), dict(result or {})))
            return
        self._apply_command(command, result)

    def _apply_command(self, command: str, result: dict | None) -> None:
        cmd = str(command or "").strip()
        if not cmd:
            return
        r = dict(result or {})
        err = r.get("error")
        status = r.get("status")
        detail = str(err if err else (status if status else "done"))
        self._history_seq += 1
        entry = {
            "id": self._history_seq,
            "kind": "command",
            "level": "danger" if err else "ok",
            "text": f"{cmd} — {detail}",
            "time": time.strftime("%H:%M:%S"),
            "active": False,
            "resolved": False,
            "resolvedTime": "",
            "alertKey": "",
        }
        self._history = [entry] + self._history[: self.MAX_HISTORY - 1]
        self.historyChanged.emit()

    def _push_backend_alert(self, level: str, message: str, ttl_s: float | None = None) -> int:
        ttl = float(ttl_s) if ttl_s is not None else None
        with self._pending_lock:
            self._backend_alert_seq += 1
            alert_id = self._backend_alert_seq
            if threading.current_thread() is not self._owner_thread:
                self._pending_events.append(("alert", alert_id, level, str(message), ttl))
                return alert_id
        self._apply_backend_alert(alert_id, level, message, ttl)
        return alert_id

    @staticmethod
    def _canonical_backend_key(text: str) -> str:
        norm = " ".join(text.strip().split()).lower()
        for prefix, key in (
            ("low battery (", "low_battery"),
            ("ekf vs raw gps diverged", "ekf_gps_diverged"),
            ("ekf2 rejected gps", "ekf_gps_rejected"),
            ("lidar out of range", "lidar_oob"),
            ("auto disarmed", "auto_disarmed"),
            ("gps lost in ", "gps_lost"),
        ):
            if norm.startswith(prefix):
                return key
        return norm

    def _observe_fault_state(self, item: dict) -> None:
        f = self._frame
        if not f.get("connected"):
            return
        faults: set[str] = item.setdefault("faults", set())
        gps_fix = int(f.get("gps_fix") or 0)
        ekf_fused = f.get("ekf_gps_fused")
        diff_m = f.get("ekf_gps_diff_m")
        if (
            gps_fix < 3
            or ekf_fused is False
            or (diff_m is not None and float(diff_m) >= 15.0)
            or f.get("gps_health_ok") is False
        ):
            faults.add("gps")
        if f.get("ekf_ok") is False or f.get("local_pos_ok") is False or ekf_fused is False:
            faults.add("ekf")
        if f.get("mag_ok") is False:
            faults.add("mag")
        if f.get("accel_ok") is False:
            faults.add("accel")
        if f.get("gyro_ok") is False:
            faults.add("gyro")
        if f.get("rc_ok") is False:
            faults.add("rc")
        if f.get("prearm_ok") is False or f.get("ready") is False:
            faults.add("not_ready")
        sys_status = str(f.get("system_status") or "").upper()
        if f.get("failsafe_active") is True or sys_status in ("CRITICAL", "EMERGENCY"):
            faults.add("failsafe")

    def _apply_backend_alert(self, alert_id: int, level: str, message: str, ttl_s: float | None = None) -> None:
        # Avoid stacking identical / case-variant / numeric-update active backend alerts
        text = " ".join(str(message or "").strip().split())
        if not text:
            return
        if ttl_s is None and text.lower().startswith("auto disarmed"):
            ttl_s = 15.0
        lvl = "danger" if str(level).lower() in ("danger", "critical", "error") else "warn"
        expires_at = (time.monotonic() + ttl_s) if ttl_s is not None else None
        canon = self._canonical_backend_key(text)
        for existing in self._backend_alerts:
            if existing.get("canon") == canon or existing["text"].lower() == text.lower():
                existing["expires_at"] = expires_at
                if lvl == "danger":
                    existing["level"] = "danger"
                elif existing["text"].lower() != text.lower():
                    existing["level"] = lvl
                # Keep mixed-case wording if an uppercase duplicate arrives
                if not (text.isupper() and not existing["text"].isupper()):
                    existing["text"] = text
                self._observe_fault_state(existing)
                self._sync_backend_alerts()
                return
        item = {
            "id": alert_id,
            "level": lvl,
            "text": text,
            "canon": canon,
            "expires_at": expires_at,
            "faults": set(),
        }
        self._observe_fault_state(item)
        self._backend_alerts.append(item)
        self._sync_backend_alerts()

    @Slot(str)
    def clearBackendAlertsByScope(self, scope: str) -> None:
        sc = str(scope or "").strip().lower()
        if not sc:
            return
        if threading.current_thread() is not self._owner_thread:
            with self._pending_lock:
                self._pending_events.append(("clear_scope", sc))
            return
        self._apply_clear_scope(sc)

    def _apply_clear_scope(self, scope: str) -> None:
        if not self._backend_alerts:
            return
        kept = []
        for a in self._backend_alerts:
            tl = a.get("text", "").lower()
            if scope == "failsafe" and "failsafe" in tl:
                continue
            if scope == "preflight" and ("preflight fail" in tl or "prearm" in tl or "arming denied" in tl):
                continue
            if scope == "gps" and ("gps" in tl or "jamming" in tl):
                continue
            kept.append(a)
        if len(kept) != len(self._backend_alerts):
            self._backend_alerts = kept
            self._sync_backend_alerts()

    def _drain_pending(self) -> None:
        with self._pending_lock:
            if not self._pending_events:
                return
            items, self._pending_events = self._pending_events, []
        for item in items:
            if item[0] == "alert":
                _, aid, lvl, msg, ttl_s = item
                self._apply_backend_alert(aid, lvl, msg, ttl_s)
            elif item[0] == "clear_scope":
                self._apply_clear_scope(item[1])
            elif item[0] == "cmd":
                _, cmd, res = item
                self._apply_command(cmd, res)

    def retireBackendAlert(self, alert_id: int) -> None:
        if any(a["id"] == alert_id for a in self._backend_alerts):
            self._dismissed_keys.add(str(alert_id))
        self._backend_alerts = [a for a in self._backend_alerts if a["id"] != alert_id]
        self._sync_backend_alerts()

    @Slot("QVariant")
    def retireAlert(self, alert_id) -> None:
        """Dismiss an active alert from the current-errors view (history keeps it)."""
        if isinstance(alert_id, bool):
            return
        if isinstance(alert_id, int):
            self.retireBackendAlert(alert_id)
            return
        if isinstance(alert_id, float) and alert_id.is_integer():
            self.retireBackendAlert(int(alert_id))
            return
        key = str(alert_id)
        if key and key not in ("None", "undefined"):
            self._dismissed_keys.add(key)
            self._muted[key] = time.monotonic() + self._MUTE_TTL
            self._sync_backend_alerts()

    def _is_backend_alert_resolved(self, a: dict, f: dict) -> bool:
        self._observe_fault_state(a)
        t = a.get("text", "")
        tl = t.lower()
        faults: set[str] = a.get("faults") or set()

        ekf_fused = f.get("ekf_gps_fused")
        diff_m = f.get("ekf_gps_diff_m")
        rf_ok = bool(f.get("rangefinder_ok", False))
        rf_h_ok = f.get("rangefinder_health_ok")
        prearm_ok = f.get("prearm_ok")
        batt_h_ok = f.get("battery_health_ok")
        gyro_ok = f.get("gyro_ok")
        accel_ok = f.get("accel_ok")
        mag_ok = f.get("mag_ok")
        gps_h_ok = f.get("gps_health_ok")
        flow_h_ok = f.get("flow_health_ok")
        flow_q = int(f.get("flow_quality", -1) if f.get("flow_quality") is not None else -1)
        rc_ok = f.get("rc_ok")
        ekf_ok = f.get("ekf_ok")
        local_pos_ok = bool(f.get("local_pos_ok", False))
        ready = bool(f.get("ready", False))
        health_reason = str(f.get("health_reason") or "").upper()
        failsafe_active = f.get("failsafe_active")
        sys_status = str(f.get("system_status") or "").upper()
        armed = bool(f.get("armed", False))
        mode = str(f.get("mode") or "").upper()
        gps_fix = int(f.get("gps_fix") or 0)
        pct = float(f.get("battery_pct", -1.0) if f.get("battery_pct") is not None else -1.0)
        batt_v = float(f.get("battery_v", 0.0) if f.get("battery_v") is not None else 0.0)
        crit = float(f.get("battery_crit", 15.0) if f.get("battery_crit") is not None else 15.0)
        warn = float(f.get("battery_warn", 30.0) if f.get("battery_warn") is not None else 30.0)

        rng_healthy = rf_ok or (rf_h_ok is True)
        batt_crit_ok = (pct >= crit) or (pct < 0 and (batt_v >= 6.0 or batt_h_ok is True))
        batt_warn_ok = (pct >= warn) or (pct < 0 and (batt_v >= 6.0 or batt_h_ok is True))
        gps_healthy = gps_fix >= 3 and ekf_fused is not False and (diff_m is None or float(diff_m) < 15.0) and gps_h_ok is not False
        is_rc_msg = bool(re.search(r"\brc\b", tl) or "manual control" in tl or "radio" in tl)

        if ekf_fused is True and "ekf2 rejected gps" in tl:
            return True
        if "ekf vs raw gps diverged" in tl:
            if (diff_m is not None and float(diff_m) < 15.0) or (diff_m is None and ekf_fused is True and gps_fix >= 3):
                return True
        if (not armed or rf_ok) and tl.startswith("lidar out of range"):
            return True
        if rng_healthy and any(k in tl for k in ("distance sensor", "rangefinder", "lidar", "rngfnd")):
            return True
        if (pct >= crit or (pct < 0 and (batt_v >= 6.0 or batt_h_ok is True))) and tl.startswith("low battery ("):
            return True
        if batt_crit_ok and any(k in tl for k in ("critical battery", "battery failsafe", "no battery", "battery emergency")):
            return True
        if batt_warn_ok and any(k in tl for k in ("battery", "low voltage", "power module")):
            return True
        if (not armed or gps_fix >= 3) and tl.startswith(("gps lost in ", "auto hold fallback failed")):
            return True
        if "jamming" in tl:
            if armed or prearm_ok is True:
                return True
            if ("gps" in faults or "not_ready" in faults) and gps_healthy and ekf_fused is True and prearm_ok is not False and ready:
                return True
        if ("gps" in tl or "need 3d fix" in tl) and any(
            k in tl for k in ("preflight", "prearm", "missing", "no gps", "no valid", "3d fix", "fix", "lost", "unhealthy")
        ):
            if gps_healthy:
                return True
        if any(k in tl for k in ("compass", "mag ", "mag0", "mag1", "magnet")):
            if armed or prearm_ok is True or (mag_ok is True and ekf_ok is not False):
                return True
            if ("mag" in faults or "not_ready" in faults) and ready and health_reason == "OK" and mag_ok is not False and ekf_ok is not False:
                return True
        if "accel" in tl:
            if armed or prearm_ok is True or accel_ok is True:
                return True
            if ("accel" in faults or "not_ready" in faults) and ready and health_reason == "OK" and accel_ok is not False:
                return True
        if "gyro" in tl:
            if armed or prearm_ok is True or gyro_ok is True:
                return True
            if ("gyro" in faults or "not_ready" in faults) and ready and health_reason == "OK" and gyro_ok is not False:
                return True
        if "optical flow" in tl or "flow" in tl:
            if armed or prearm_ok is True or flow_q > 0 or flow_h_ok is True:
                return True
        if any(k in tl for k in ("ekf", "estimator", "yaw estimate", "horizontal pos", "speed accuracy", "attitude failure", "no valid data")):
            if armed or prearm_ok is True:
                return True
            if ekf_ok is True and local_pos_ok and ekf_fused is not False:
                return True
            if ("ekf" in faults or "not_ready" in faults) and ekf_ok is not False and local_pos_ok and ekf_fused is not False and prearm_ok is not False and ready:
                return True
        if is_rc_msg and rc_ok is True:
            return True
        if ("no connection to the gcs" in tl or "gcs link" in tl) and f.get("connected"):
            return True
        if "preflight fail" in tl or "prearm" in tl or "arming denied" in tl:
            if armed or prearm_ok is True:
                return True
            if "not_ready" in faults and ready and health_reason == "OK" and prearm_ok is not False:
                return True
        if (
            failsafe_active is False
            and sys_status not in ("CRITICAL", "EMERGENCY")
            and batt_crit_ok
            and "failsafe" in tl
            and not (is_rc_msg and rc_ok is not True)
            and not ("gps" in tl and gps_fix < 3)
        ):
            return True
        if "switching to return" in tl and (not armed or mode not in ("RTL", "RTGS")):
            return True
        if armed and tl.startswith("auto disarmed"):
            return True
        return False

    def _clear_resolved_backend_alerts(self) -> None:
        f = self._frame
        if not f.get("connected"):
            self._backend_alerts = []
            return
        self._backend_alerts = [
            a for a in self._backend_alerts
            if not self._is_backend_alert_resolved(a, f)
        ]

    _DERIVED_COVERS: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("ekf-gps-rej", ("EKF2 rejected GPS",)),
        ("ekf-gps-div", ("EKF vs Raw GPS diverged",)),
        ("lidar-oob", ("LiDAR out of range",)),
        ("batt-critical", ("LOW BATTERY (",)),
    )

    def _sync_backend_alerts(self) -> None:
        now = time.monotonic()
        connected = bool(self._frame.get("connected"))
        kept_backend = []
        for a in self._backend_alerts:
            exp = a.get("expires_at")
            if exp is not None and exp <= now:
                self._expired_keys.add(str(a["id"]))
                continue
            kept_backend.append(a)
        self._backend_alerts = kept_backend
        self._clear_resolved_backend_alerts()

        derived = derive_alerts(self._frame)
        derived_ids = {a["id"] for a in derived}
        if self._muted:
            # Un-mute automatically once the underlying condition resolves
            self._muted = {
                k: until for k, until in self._muted.items()
                if until > now and k in derived_ids
            }

        covered_prefixes: list[tuple[str, str]] = [
            (prefix.lower(), did)
            for did, prefixes in self._DERIVED_COVERS
            if did in derived_ids
            for prefix in prefixes
        ]

        visible_derived = [a for a in derived if a["id"] not in self._muted]
        seen_texts = {a["text"].strip().lower() for a in visible_derived}
        visible_backend = []
        superseded_by: dict[str, str] = {}
        for a in self._backend_alerts:
            t = a["text"]
            tl = t.lower()
            covering_did = next((did for pfx, did in covered_prefixes if tl.startswith(pfx)), None)
            if covering_did is not None:
                superseded_by[str(a["id"])] = covering_did
                continue
            if tl in seen_texts:
                continue
            seen_texts.add(tl)
            visible_backend.append({"id": a["id"], "level": a["level"], "text": t})

        alerts = visible_derived + visible_backend
        alerts_changed = alerts != self._alerts
        self._alerts = alerts

        # Track active vs resolved/cleared transitions in chronological history
        alerts_by_key = {str(a["id"]): a for a in alerts}
        new_keys = set(alerts_by_key)
        hist_changed = False
        if new_keys != self._active_alert_keys:
            added = new_keys - self._active_alert_keys
            removed = self._active_alert_keys - new_keys
            now_str = time.strftime("%H:%M:%S")
            coalesced_added: set[str] = set()
            if removed:
                updated_hist = []
                for item in self._history:
                    ak = item.get("alertKey")
                    if item.get("active") and ak in removed:
                        target_did = superseded_by.get(ak)
                        if target_did and target_did in added and target_did not in coalesced_added:
                            # Upgrade the active backend entry in-place into the derived HUD alert
                            # instead of leaving an "ACTIVE IN HUD" duplicate row in history.
                            da = alerts_by_key[target_did]
                            lvl = da.get("level", "warn")
                            item = dict(item)
                            item["alertKey"] = target_did
                            item["text"] = da["text"]
                            item["level"] = lvl
                            item["kind"] = "error" if lvl == "danger" else "warning"
                            coalesced_added.add(target_did)
                            hist_changed = True
                        else:
                            item = dict(item)
                            item["active"] = False
                            item["resolvedTime"] = now_str
                            if ak in self._dismissed_keys:
                                item["resolved"] = False
                                item["dismissed"] = True
                                item["statusText"] = "CLEARED"
                            elif ak in superseded_by:
                                item["resolved"] = False
                                item["dismissed"] = False
                                item["statusText"] = "ACTIVE IN HUD"
                            elif not connected:
                                item["resolved"] = False
                                item["dismissed"] = False
                                item["statusText"] = "LINK LOST"
                            elif ak in self._expired_keys:
                                item["resolved"] = False
                                item["dismissed"] = False
                                item["statusText"] = "EXPIRED"
                            else:
                                item["resolved"] = True
                                item["dismissed"] = False
                                item["statusText"] = "FIXED"
                            hist_changed = True
                    updated_hist.append(item)
                self._history = updated_hist
                self._dismissed_keys.difference_update(removed)
                self._expired_keys.difference_update(removed)
            if added:
                for a in alerts:
                    ak = str(a["id"])
                    if ak not in added or ak in coalesced_added:
                        continue
                    self._history_seq += 1
                    lvl = a.get("level", "warn")
                    entry = {
                        "id": self._history_seq,
                        "kind": "error" if lvl == "danger" else "warning",
                        "level": lvl,
                        "text": a["text"],
                        "time": now_str,
                        "active": True,
                        "resolved": False,
                        "dismissed": False,
                        "statusText": "",
                        "resolvedTime": "",
                        "alertKey": ak,
                    }
                    self._history = [entry] + self._history[: self.MAX_HISTORY - 1]
                    hist_changed = True
            self._active_alert_keys = new_keys
        elif alerts_changed:
            # Keep active history text/level in sync when an alert updates in place
            updated_hist = []
            for item in self._history:
                ak = item.get("alertKey")
                if item.get("active") and ak in alerts_by_key:
                    cur = alerts_by_key[ak]
                    lvl = cur.get("level", "warn")
                    if item.get("text") != cur["text"] or item.get("level") != lvl:
                        item = dict(item)
                        item["text"] = cur["text"]
                        item["level"] = lvl
                        item["kind"] = "error" if lvl == "danger" else "warning"
                        hist_changed = True
                updated_hist.append(item)
            if hist_changed:
                self._history = updated_hist

        if alerts_changed:
            self.alertsChanged.emit()
        if hist_changed:
            self.historyChanged.emit()

    # ---- lifecycle -------------------------------------------------------

    @Slot()
    def start(self) -> None:
        # Source selection/attachment happens in application.py (build_source);
        # this only starts the 10 Hz UI timer.
        self._timer.start()
        self._event_timer.start()

    def attach_source(self, source) -> None:
        """Milestone-2 seam: object exposing .name and .poll() -> dict|None."""
        self._external = source
        self._source_name = getattr(source, "name", "external")
        self.sourceChanged.emit()

    def ingest_frame(self, frame: dict) -> None:
        self._frame = _normalize(frame)
        self._sync_flight_timer(self._frame)
        self._sync_backend_alerts()
        self._append_track(self._frame)
        self._append_local_track(self._frame)
        self.telemetryChanged.emit()

    # ---- internal --------------------------------------------------------

    def _tick(self) -> None:
        self._drain_pending()
        # One frame source only (attached in application.py). No implicit
        # fallback: with nothing attached the controller keeps the last
        # normalized frame — which is the DISCONNECTED defaults.
        if self._external is None:
            return
        frame = self._external.poll()
        if frame is None:
            return
        self._frame = _normalize(frame)
        if self._battery is not None:
            self._frame = self._battery.apply_to_frame(self._frame)
        self._sync_flight_timer(self._frame)
        self._sync_backend_alerts()
        self._append_track(self._frame)
        self._append_local_track(self._frame)
        self._publish_lake()
        self.telemetryChanged.emit()

    _LAKE_MAP: tuple[tuple[str, str], ...] = (
        ("vehicle/speed", "speed"),
        ("vehicle/altitude", "altitude"),
        ("vehicle/climb", "climb"),
        ("vehicle/heading", "heading"),
        ("vehicle/battery_pct", "battery_pct"),
        ("vehicle/battery_v", "battery_v"),
        ("vehicle/sats", "sats"),
        ("vehicle/rssi", "rssi"),
        ("vehicle/gps_fix", "gps_fix"),
    )

    def _publish_lake(self) -> None:
        """Mirror the frame into the DataLake at the telemetry cadence.
        Dict writes are cheap; DataLake coalesces QML notification."""
        if self._lake is None:
            return
        for var_id, key in self._LAKE_MAP:
            self._lake.set(var_id, self._frame.get(key))
        self._lake.set("vehicle/connected", self._frame.get("connected", False))
        self._lake.set("vehicle/armed", self._frame.get("armed", False))
        self._lake.set("vehicle/mode", self._frame.get("mode", ""))
