"""Edge / touchscreen support: auto-detection, persistent toggle, and real
Qt key-event synthesis for the built-in QML virtual keyboard/keypad."""
from __future__ import annotations

import os

from PySide6.QtCore import Property, QCoreApplication, QEvent, QObject, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication, QInputDevice, QKeyEvent

from app.bridge.settings import app_settings

_KEY = "ui/touchMode"  # "auto" | "true" | "false"


def _detect_edge_touch(app: QGuiApplication | None) -> bool:
    env = os.environ.get("GH_EDGE_TOUCH", "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False

    plat = (app.platformName() if app is not None else "").lower()
    if plat in ("eglfs", "linuxfb"):
        return True

    try:
        devs = list(QInputDevice.devices())
    except Exception:  # noqa: BLE001
        devs = []
    return _is_touch_only_devices(devs)


def _is_touch_only_devices(devs) -> bool:
    """True only when a touchscreen is present with no keyboard and no desktop
    pointer (mouse/touchpad). On Wayland, Qt omits keyboards from
    QInputDevice.devices(), so checking TouchPad/Mouse prevents laptops with
    touchscreens from falsely triggering edge touch mode."""
    has_touch = any(d.type() == QInputDevice.DeviceType.TouchScreen for d in devs)
    has_kbd = any(d.type() == QInputDevice.DeviceType.Keyboard for d in devs)
    has_pointer = any(
        d.type() in (QInputDevice.DeviceType.Mouse, QInputDevice.DeviceType.TouchPad)
        for d in devs
    )
    return has_touch and not has_kbd and not has_pointer


def _detect_single_window(app: QGuiApplication | None) -> bool:
    plat = (app.platformName() if app is not None else "").lower()
    return plat in ("eglfs", "linuxfb")


class TouchController(QObject):
    changed = Signal()

    def __init__(self, app: QGuiApplication | None = None) -> None:
        super().__init__()
        self._app = app or QGuiApplication.instance()
        self._single_window = _detect_single_window(self._app)
        self._pref = self._load_pref()

    def _load_pref(self) -> str:
        env = os.environ.get("GH_EDGE_TOUCH", "").strip().lower()
        if env in ("1", "true", "yes", "on"):
            return "true"
        if env in ("0", "false", "no", "off"):
            return "false"
        raw = str(app_settings().value(_KEY, "auto")).strip().lower()
        return raw if raw in ("auto", "true", "false") else "auto"

    @Property(bool, notify=changed)
    def touchMode(self) -> bool:
        if self._pref == "true":
            return True
        if self._pref == "false":
            return False
        return _detect_edge_touch(self._app)

    @Property(str, notify=changed)
    def touchPreference(self) -> str:
        return self._pref

    @Property(bool, constant=True)
    def singleWindow(self) -> bool:
        return self._single_window

    @Slot(bool)
    def setTouchMode(self, on: bool) -> None:
        val = "true" if bool(on) else "false"
        if val == self._pref:
            return
        self._pref = val
        s = app_settings()
        s.setValue(_KEY, val)
        s.sync()
        self.changed.emit()

    @Slot()
    def resetTouchMode(self) -> None:
        if self._pref == "auto":
            return
        self._pref = "auto"
        s = app_settings()
        s.setValue(_KEY, "auto")
        s.sync()
        self.changed.emit()

    @Slot(QObject, int, str)
    def sendKey(self, target: QObject | None, key: int, text: str = "") -> None:
        """Send genuine KeyPress + KeyRelease events to `target` (or current
        focusObject) so QML validators, shortcuts, onAccepted, and cursors act
        identically to a hardware keyboard."""
        dest = target
        if dest is None and self._app is not None:
            dest = self._app.focusObject()
        if dest is None:
            return
        qt_key = int(key) if key else 0
        if qt_key == 0 and text:
            qt_key = Qt.Key.Key_Space if text == " " else ord(text[0].upper())
        press = QKeyEvent(QEvent.Type.KeyPress, qt_key, Qt.KeyboardModifier.NoModifier, text)
        release = QKeyEvent(QEvent.Type.KeyRelease, qt_key, Qt.KeyboardModifier.NoModifier, text)
        QCoreApplication.sendEvent(dest, press)
        QCoreApplication.sendEvent(dest, release)
