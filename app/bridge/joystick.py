"""JoystickController: QML bridge for safe MAVLink MANUAL_CONTROL override.

Supports both USB hardware gamepads/joysticks (via native OS APIs) and
on-screen virtual dual-sticks. Transmission is strictly opt-in (`txEnabled`
always boots False) so Ghost Controller never sends idle neutral packets that
could lock out a pilot's physical RC transmitter under COM_RC_IN_MODE=3.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from app.bridge.settings import app_settings

try:
    from mavlink.manual_control import (
        HardwareJoystickReader,
        list_hardware_joysticks,
        map_sticks_to_mavlink,
    )
except ImportError:  # tests without backend on sys.path yet
    _BACKEND = Path(__file__).resolve().parents[2] / "backend"
    if str(_BACKEND) not in sys.path:
        sys.path.insert(0, str(_BACKEND))
    from mavlink.manual_control import (
        HardwareJoystickReader,
        list_hardware_joysticks,
        map_sticks_to_mavlink,
    )


def _clamp_int(v: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(round(v))))


class JoystickController(QObject):
    stateChanged = Signal()
    axesChanged = Signal()
    devicesChanged = Signal()
    panelOpenChanged = Signal()

    def __init__(self, runtime=None, parent=None) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._sender = getattr(runtime, "manual_control", None) if runtime is not None else None
        self._reader = HardwareJoystickReader()
        self._settings = app_settings()

        saved_mode = str(self._settings.value("joystick/stickMode", "mode2") or "mode2").lower()
        self._stick_mode = saved_mode if saved_mode in ("mode1", "mode2") else "mode2"

        self._tx_enabled = False
        self._source_mode = "off"  # "off" | "hardware" | "virtual"
        self._panel_open = False
        self._devices: list[dict[str, str]] = []
        self._selected_device = ""
        self._device_connected = False

        # Preview / outbound MAVLink axes: x,y,r in [-1000,1000], z in [0,1000]
        self._x = 0
        self._y = 0
        self._z = 500
        self._r = 0
        self._buttons = 0

        # Virtual stick raw state (left/right normalized in [-1..1])
        self._v_lx = 0.0
        self._v_ly = 0.0
        self._v_rx = 0.0
        self._v_ry = 0.0

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(40)  # 25 Hz
        self._poll_timer.timeout.connect(self._poll_hardware)

        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(2000)
        self._scan_timer.timeout.connect(self.refreshDevices)

    # ---- Properties ------------------------------------------------------

    @Property(bool, constant=True)
    def available(self) -> bool:
        return self._sender is not None

    @Property(bool, notify=stateChanged)
    def txEnabled(self) -> bool:
        return self._tx_enabled

    @Property(str, notify=stateChanged)
    def sourceMode(self) -> str:
        return self._source_mode

    @Property(str, notify=stateChanged)
    def stickMode(self) -> str:
        return self._stick_mode

    @Property("QVariantList", notify=devicesChanged)
    def devices(self) -> list:
        return list(self._devices)

    @Property(str, notify=stateChanged)
    def selectedDevice(self) -> str:
        return self._selected_device

    @Property(bool, notify=stateChanged)
    def deviceConnected(self) -> bool:
        return self._device_connected

    @Property(int, notify=axesChanged)
    def x(self) -> int:
        return self._x

    @Property(int, notify=axesChanged)
    def y(self) -> int:
        return self._y

    @Property(int, notify=axesChanged)
    def z(self) -> int:
        return self._z

    @Property(int, notify=axesChanged)
    def r(self) -> int:
        return self._r

    @Property(bool, notify=panelOpenChanged)
    def panelOpen(self) -> bool:
        return self._panel_open

    # ---- Internals -------------------------------------------------------

    def _sync_timers(self) -> None:
        need_poll = self._source_mode == "hardware" and (self._tx_enabled or self._panel_open)
        if need_poll and not self._poll_timer.isActive():
            self._poll_timer.start()
        elif not need_poll and self._poll_timer.isActive():
            self._poll_timer.stop()

        need_scan = self._panel_open
        if need_scan and not self._scan_timer.isActive():
            self._scan_timer.start()
        elif not need_scan and self._scan_timer.isActive():
            self._scan_timer.stop()

    def _push_axes(self, x: int, y: int, z: int, r: int, buttons: int = 0) -> None:
        x = _clamp_int(x, -1000, 1000)
        y = _clamp_int(y, -1000, 1000)
        z = _clamp_int(z, 0, 1000)
        r = _clamp_int(r, -1000, 1000)
        buttons = int(buttons) & 0xFFFF
        changed = (x, y, z, r) != (self._x, self._y, self._z, self._r)
        self._x, self._y, self._z, self._r, self._buttons = x, y, z, r, buttons
        if self._sender is not None:
            self._sender.set_axes(x, y, z, r, buttons)
        if changed:
            self.axesChanged.emit()

    def _poll_hardware(self) -> None:
        if self._source_mode != "hardware":
            return
        if not self._reader.connected and self._selected_device:
            self._reader.open(self._selected_device)
        connected, axes, buttons = self._reader.poll()
        if connected != self._device_connected:
            self._device_connected = connected
            if not connected and self._tx_enabled:
                # Safety: stop transmitting if USB joystick unplugged mid-session
                self._tx_enabled = False
                if self._sender is not None:
                    self._sender.set_tx_enabled(False)
            self.stateChanged.emit()
        if not connected:
            return
        # Standard Linux/gamepad axis indices: 0=LX, 1=LY (up=-1), 2 or 3=RX, 3 or 4=RY (up=-1)
        lx = axes.get(0, 0.0)
        ly = -axes.get(1, 0.0)
        # Prefer axis 3/4 (Xbox/PS/TX16S style) if present, else 2/3
        rx = axes.get(3, axes.get(2, 0.0)) if 4 in axes else axes.get(2, 0.0)
        ry = -axes.get(4, axes.get(3, 0.0)) if 4 in axes else -axes.get(3, 0.0)
        x, y, z, r = map_sticks_to_mavlink(lx, ly, rx, ry, stick_mode=self._stick_mode)
        self._push_axes(x, y, z, r, buttons)

    # ---- Slots -----------------------------------------------------------

    @Slot(bool)
    def setPanelOpen(self, open_flag: bool) -> None:
        flag = bool(open_flag)
        if flag == self._panel_open:
            return
        self._panel_open = flag
        if flag:
            self.refreshDevices()
        self._sync_timers()
        self.panelOpenChanged.emit()

    @Slot()
    def refreshDevices(self) -> None:
        devs = list_hardware_joysticks()
        if devs != self._devices:
            self._devices = devs
            self.devicesChanged.emit()
        if devs and not self._selected_device:
            self.selectDevice(devs[0]["path"])
        elif not devs and self._device_connected:
            self._reader.close()
            self._device_connected = False
            self.stateChanged.emit()

    @Slot(str)
    def selectDevice(self, path: str) -> None:
        p = str(path or "").strip()
        if p == self._selected_device and self._reader.connected:
            return
        self._selected_device = p
        opened = self._reader.open(p) if p else False
        self._device_connected = opened
        if not opened and not p:
            self._reader.close()
        self.stateChanged.emit()
        self._sync_timers()

    @Slot(str)
    def setStickMode(self, mode: str) -> None:
        m = str(mode or "").lower()
        if m not in ("mode1", "mode2") or m == self._stick_mode:
            return
        self._stick_mode = m
        self._settings.setValue("joystick/stickMode", m)
        self._settings.sync()
        if self._source_mode == "virtual":
            x, y, z, r = map_sticks_to_mavlink(
                self._v_lx, self._v_ly, self._v_rx, self._v_ry, stick_mode=self._stick_mode, deadzone=0.0
            )
            self._push_axes(x, y, z, r)
        self.stateChanged.emit()

    @Slot(str)
    def setSourceMode(self, mode: str) -> None:
        m = str(mode or "").lower()
        if m not in ("off", "hardware", "virtual"):
            return
        if m == self._source_mode:
            return
        self._source_mode = m
        if m == "off":
            self._tx_enabled = False
            if self._sender is not None:
                self._sender.set_tx_enabled(False)
            self._reader.close()
            self._device_connected = False
            self._push_axes(0, 0, 500, 0, 0)
        elif m == "hardware":
            self.refreshDevices()
            if self._selected_device:
                self._device_connected = self._reader.open(self._selected_device)
        elif m == "virtual":
            self._reader.close()
            self._device_connected = False
            x, y, z, r = map_sticks_to_mavlink(
                self._v_lx, self._v_ly, self._v_rx, self._v_ry, stick_mode=self._stick_mode, deadzone=0.0
            )
            self._push_axes(x, y, z, r)
        self._sync_timers()
        self.stateChanged.emit()

    @Slot(bool)
    def setTxEnabled(self, enabled: bool) -> None:
        flag = bool(enabled)
        if flag and self._source_mode == "off":
            self.refreshDevices()
            self._source_mode = "hardware" if self._devices else "virtual"
            if self._source_mode == "hardware" and self._selected_device:
                self._device_connected = self._reader.open(self._selected_device)
        if flag and self._source_mode == "hardware" and not self._device_connected:
            flag = False
        self._tx_enabled = flag
        if self._sender is not None:
            self._sender.set_tx_enabled(flag)
        self._sync_timers()
        self.stateChanged.emit()

    @Slot(float, float, float, float)
    def setVirtualSticks(self, left_x: float, left_y: float, right_x: float, right_y: float) -> None:
        self._v_lx = max(-1.0, min(1.0, float(left_x)))
        self._v_ly = max(-1.0, min(1.0, float(left_y)))
        self._v_rx = max(-1.0, min(1.0, float(right_x)))
        self._v_ry = max(-1.0, min(1.0, float(right_y)))
        if self._source_mode != "virtual":
            self._source_mode = "virtual"
            self.stateChanged.emit()
        x, y, z, r = map_sticks_to_mavlink(
            self._v_lx, self._v_ly, self._v_rx, self._v_ry, stick_mode=self._stick_mode, deadzone=0.0
        )
        self._push_axes(x, y, z, r)

    @Slot(float, float, float, float)
    def setVirtualAxes(self, roll: float, pitch: float, throttle: float, yaw: float) -> None:
        """Direct virtual stick input: roll/pitch/yaw in [-1..1], throttle in [0..1]."""
        thr_01 = max(0.0, min(1.0, float(throttle)))
        x = _clamp_int(max(-1.0, min(1.0, float(pitch))) * 1000.0, -1000, 1000)
        y = _clamp_int(max(-1.0, min(1.0, float(roll))) * 1000.0, -1000, 1000)
        z = _clamp_int(thr_01 * 1000.0, 0, 1000)
        r = _clamp_int(max(-1.0, min(1.0, float(yaw))) * 1000.0, -1000, 1000)
        if self._source_mode != "virtual":
            self._source_mode = "virtual"
            self.stateChanged.emit()
        self._push_axes(x, y, z, r)

    @Slot(str)
    def takeManualControl(self, mode: str = "ALTCTL") -> None:
        """Enable GCS stick TX (if off) and switch vehicle into a manual-capable mode."""
        if not self._tx_enabled:
            self.setTxEnabled(True)
        if self._runtime is not None and mode:
            self._runtime.set_mode(str(mode))

    def shutdown(self) -> None:
        self._poll_timer.stop()
        self._scan_timer.stop()
        self.setTxEnabled(False)
        self._reader.close()
