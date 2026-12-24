"""Legacy JoystickController compatibility shim (Zero-TX enforced).

All virtual on-screen and USB joystick MAVLink `MANUAL_CONTROL` transmission
was removed so Ghost Controller cannot inject neutral or stray stick packets
under PX4 `COM_RC_IN_MODE=3`. Use `RcMonitorController` (`app.bridge.rc_monitor`)
for read-only `RC_CHANNELS` stick monitoring and `COM_RC_IN_MODE` guard.
"""
from __future__ import annotations

from PySide6.QtCore import Property, QObject, Signal, Slot


class JoystickController(QObject):
    stateChanged = Signal()
    axesChanged = Signal()
    devicesChanged = Signal()
    panelOpenChanged = Signal()

    def __init__(self, runtime=None, parent=None) -> None:
        super().__init__(parent)
        self._sender = getattr(runtime, "manual_control", None) if runtime is not None else None
        if self._sender is not None:
            self._sender.set_tx_enabled(False)
        self._panel_open = False

    @Property(bool, constant=True)
    def available(self) -> bool:
        return False

    @Property(bool, constant=True)
    def txEnabled(self) -> bool:
        return False

    @Property(str, constant=True)
    def sourceMode(self) -> str:
        return "off"

    @Property(str, constant=True)
    def stickMode(self) -> str:
        return "mode2"

    @Property("QVariantList", constant=True)
    def devices(self) -> list:
        return []

    @Property(str, constant=True)
    def selectedDevice(self) -> str:
        return ""

    @Property(bool, constant=True)
    def deviceConnected(self) -> bool:
        return False

    @Property(int, constant=True)
    def x(self) -> int:
        return 0

    @Property(int, constant=True)
    def y(self) -> int:
        return 0

    @Property(int, constant=True)
    def z(self) -> int:
        return 500

    @Property(int, constant=True)
    def r(self) -> int:
        return 0

    @Property(bool, notify=panelOpenChanged)
    def panelOpen(self) -> bool:
        return self._panel_open

    @Slot(bool)
    def setPanelOpen(self, open_flag: bool) -> None:
        flag = bool(open_flag)
        if flag != self._panel_open:
            self._panel_open = flag
            self.panelOpenChanged.emit()

    @Slot()
    def refreshDevices(self) -> None:
        return

    @Slot(str)
    def setSourceMode(self, _mode: str) -> None:
        return

    @Slot(str)
    def setStickMode(self, _mode: str) -> None:
        return

    @Slot(bool)
    def setTxEnabled(self, _enabled: bool) -> None:
        if self._sender is not None:
            self._sender.set_tx_enabled(False)

    @Slot(float, float, float, float)
    def setVirtualSticks(self, *_args) -> None:
        return

    @Slot(float, float, float, float)
    def setVirtualAxes(self, *_args, **_kw) -> None:
        return

    @Slot(str)
    def takeManualControl(self, _mode: str = "ALTCTL") -> None:
        return

    def shutdown(self) -> None:
        if self._sender is not None:
            self._sender.set_tx_enabled(False)
