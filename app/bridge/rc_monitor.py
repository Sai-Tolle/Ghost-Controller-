"""RcMonitorController: strictly read-only physical RC transmitter monitor
+ PX4 `COM_RC_IN_MODE` guard bridge.

Zero GCS / USB `MANUAL_CONTROL` packets are ever transmitted. Stick and AUX
switch readouts are driven exclusively by incoming MAVLink `RC_CHANNELS`
telemetry (`Telemetry.rcChannels`). When connected to PX4, the guard reads
`COM_RC_IN_MODE` so pilots see immediately whether PX4 is locked to physical
RC Transmitter Only (`0`) or vulnerable to external MAVLink override (`3`).
"""
from __future__ import annotations

from PySide6.QtCore import Property, QObject, Signal, Slot

from app.bridge.settings import app_settings


def _pwm_to_norm(pwm: int) -> float:
    if pwm < 800 or pwm > 2200:
        return 0.0
    return max(-1.0, min(1.0, (pwm - 1500) / 500.0))


class RcMonitorController(QObject):
    """Read-only `RC_CHANNELS` visualizer & PX4 `COM_RC_IN_MODE` protection."""

    panelOpenChanged = Signal()
    channelsChanged = Signal()
    guardChanged = Signal()
    stickModeChanged = Signal()
    guardActionMessage = Signal(str, bool)

    def __init__(self, telemetry=None, params=None, vehicle=None, parent=None) -> None:
        super().__init__(parent)
        self._telemetry = telemetry
        self._params = params
        self._vehicle = vehicle
        self._settings = app_settings()

        saved_mode = str(self._settings.value("rcMonitor/stickMode", "mode2") or "mode2").lower()
        self._stick_mode = saved_mode if saved_mode in ("mode1", "mode2") else "mode2"
        self._panel_open = False
        self._last_msg = ""

        if self._telemetry is not None:
            self._telemetry.telemetryChanged.connect(self.channelsChanged.emit)
            self._telemetry.telemetryChanged.connect(self._check_guard)
        if self._params is not None:
            self._params.viewChanged.connect(self._check_guard)
            self._params.stateChanged.connect(self._check_guard)
            self._params.writeChanged.connect(self._check_guard)
        if self._vehicle is not None:
            self._vehicle.connectionChanged.connect(self._check_guard)

    # ---- Zero-TX invariant ------------------------------------------------

    @Property(bool, constant=True)
    def txEnabled(self) -> bool:
        """Always False: GCS & USB MANUAL_CONTROL TX permanently removed."""
        return False

    # ---- Panel & stick mode -----------------------------------------------

    @Property(bool, notify=panelOpenChanged)
    def panelOpen(self) -> bool:
        return self._panel_open

    @Slot(bool)
    def setPanelOpen(self, open_flag: bool) -> None:
        flag = bool(open_flag)
        if flag == self._panel_open:
            return
        self._panel_open = flag
        self.panelOpenChanged.emit()

    @Property(str, notify=stickModeChanged)
    def stickMode(self) -> str:
        return self._stick_mode

    @Slot(str)
    def setStickMode(self, mode: str) -> None:
        m = "mode1" if str(mode).lower() == "mode1" else "mode2"
        if m == self._stick_mode:
            return
        self._stick_mode = m
        self._settings.setValue("rcMonitor/stickMode", m)
        self._settings.sync()
        self.stickModeChanged.emit()
        self.channelsChanged.emit()

    # ---- Live RC_CHANNELS read-only state ---------------------------------

    def _rc(self) -> dict:
        if self._telemetry is None:
            return {}
        rc = self._telemetry.telemetry.get("rc_channels")
        return rc if isinstance(rc, dict) else {}

    def _chan(self, idx_1based: int) -> int:
        chans = self._rc().get("chans") or []
        i = idx_1based - 1
        if 0 <= i < len(chans):
            v = int(chans[i] or 0)
            return v if 800 <= v <= 2200 else 0
        return 0

    @Property(bool, notify=channelsChanged)
    def rcConnected(self) -> bool:
        return bool(self._rc().get("rx_ok", False))

    @Property(int, notify=channelsChanged)
    def rollUs(self) -> int:
        return self._chan(1)

    @Property(int, notify=channelsChanged)
    def pitchUs(self) -> int:
        return self._chan(2)

    @Property(int, notify=channelsChanged)
    def throttleUs(self) -> int:
        return self._chan(3)

    @Property(int, notify=channelsChanged)
    def yawUs(self) -> int:
        return self._chan(4)

    @Property(float, notify=channelsChanged)
    def leftNormX(self) -> float:
        return _pwm_to_norm(self.yawUs)

    @Property(float, notify=channelsChanged)
    def leftNormY(self) -> float:
        return _pwm_to_norm(self.pitchUs if self._stick_mode == "mode1" else self.throttleUs)

    @Property(float, notify=channelsChanged)
    def rightNormX(self) -> float:
        return _pwm_to_norm(self.rollUs)

    @Property(float, notify=channelsChanged)
    def rightNormY(self) -> float:
        return _pwm_to_norm(self.throttleUs if self._stick_mode == "mode1" else self.pitchUs)

    @Property(int, notify=channelsChanged)
    def rssiPct(self) -> int:
        if self._telemetry is None:
            return 0
        return int(self._telemetry.telemetry.get("rssi") or 0)

    @Property("QVariantList", notify=channelsChanged)
    def auxChannels(self) -> list[dict]:
        c5, c6, c7 = self._chan(5), self._chan(6), self._chan(7)
        rssi = self.rssiPct
        return [
            {
                "label": "CH5 ARM",
                "text": f"{c5} · HIGH" if c5 >= 1700 else (f"{c5} · LOW" if c5 > 0 else "—"),
                "ok": c5 >= 1700,
            },
            {
                "label": "CH6 MODE",
                "text": str(c6) if c6 > 0 else "—",
                "ok": c6 > 0,
            },
            {
                "label": "CH7 AUX",
                "text": f"{c7} · ON" if c7 >= 1700 else (f"{c7} · OFF" if c7 > 0 else "—"),
                "ok": c7 >= 1700,
            },
            {
                "label": "RC RSSI",
                "text": f"{rssi}%" if rssi > 0 else "—",
                "ok": rssi >= 40,
            },
        ]

    # ---- PX4 COM_RC_IN_MODE Hardware Guard --------------------------------

    def _check_guard(self) -> None:
        self.guardChanged.emit()

    def _com_rc_in_mode_raw(self) -> int:
        if self._params is None:
            return -1
        for k, entry in getattr(self._params, "_params", {}).items():
            if entry.get("name") == "COM_RC_IN_MODE":
                try:
                    return int(round(float(entry["value"])))
                except (KeyError, TypeError, ValueError):
                    return -1
        return -1

    @Property(int, notify=guardChanged)
    def rcInMode(self) -> int:
        return self._com_rc_in_mode_raw()

    @Property(bool, notify=guardChanged)
    def isPx4(self) -> bool:
        if self._vehicle is None:
            return False
        return str(getattr(self._vehicle, "firmware", "")).upper() == "PX4"

    @Property(bool, notify=guardChanged)
    def rcProtected(self) -> bool:
        return self._com_rc_in_mode_raw() == 0

    @Property(bool, notify=guardChanged)
    def rcWarning(self) -> bool:
        mode = self._com_rc_in_mode_raw()
        return self.isPx4 and mode > 0

    @Property(str, notify=guardChanged)
    def guardActionText(self) -> str:
        return self._last_msg

    @Slot(result="QVariantMap")
    def lockRcOnly(self) -> dict:
        """Set PX4 COM_RC_IN_MODE = 0 so MAVLink MANUAL_CONTROL cannot override RC."""
        if self._telemetry is not None and self._telemetry.telemetry.get("armed"):
            msg = "Disarm vehicle before changing COM_RC_IN_MODE"
            self._last_msg = msg
            self.guardChanged.emit()
            self.guardActionMessage.emit(msg, False)
            return {"ok": False, "error": msg}
        if self._params is None or not getattr(self._params, "available", False):
            msg = "Parameters unavailable on current link"
            self._last_msg = msg
            self.guardChanged.emit()
            self.guardActionMessage.emit(msg, False)
            return {"ok": False, "error": msg}
        self._params.ensureLoaded()
        target_key = None
        for k, entry in getattr(self._params, "_params", {}).items():
            if entry.get("name") == "COM_RC_IN_MODE":
                target_key = k
                break
        if target_key is None:
            msg = "Reading parameters — press Lock again once COM_RC_IN_MODE finishes loading"
            self._last_msg = msg
            self.guardChanged.emit()
            self.guardActionMessage.emit(msg, False)
            return {"ok": False, "error": msg}
        res = self._params.stage(target_key, "0")
        if not res.get("ok"):
            err = str(res.get("error", "Failed to stage COM_RC_IN_MODE=0"))
            self._last_msg = err
            self.guardChanged.emit()
            self.guardActionMessage.emit(err, False)
            return {"ok": False, "error": err}
        self._params.writeAll()
        msg = "Writing COM_RC_IN_MODE = 0 (RC Transmitter Only)..."
        self._last_msg = msg
        self.guardChanged.emit()
        self.guardActionMessage.emit(msg, True)
        return {"ok": True, "error": ""}

    def shutdown(self) -> None:
        return
