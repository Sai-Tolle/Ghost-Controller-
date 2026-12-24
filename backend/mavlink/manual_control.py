"""Safe MAVLink MANUAL_CONTROL sender + native USB joystick reader.

Design safety rule (from 22_12_26 incident analysis):
    NEVER transmit idle/neutral MANUAL_CONTROL(0, 0, 500, 0) packets when
    GCS manual control is disabled. Under PX4 COM_RC_IN_MODE=3, continuous
    neutral MAVLink packets override a pilot's physical RC transmitter sticks.
    MANUAL_CONTROL is transmitted ONLY while `tx_enabled` is explicitly True
    and the vehicle link is alive.
"""
from __future__ import annotations

import os
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any

_JS_EVENT = struct.Struct("IhBB")
_JS_EVENT_BUTTON = 0x01
_JS_EVENT_AXIS = 0x02
_JS_EVENT_INIT = 0x80


def _clamp_int(value: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(round(value))))


def apply_deadzone(norm: float, deadzone: float = 0.06) -> float:
    """Apply symmetric deadzone to normalized axis in [-1.0, 1.0]."""
    val = max(-1.0, min(1.0, float(norm)))
    dz = max(0.0, min(0.45, float(deadzone)))
    if abs(val) <= dz:
        return 0.0
    sign = 1.0 if val >= 0.0 else -1.0
    return sign * (abs(val) - dz) / (1.0 - dz)


def map_sticks_to_mavlink(
    left_x: float,
    left_y: float,
    right_x: float,
    right_y: float,
    stick_mode: str = "mode2",
    deadzone: float = 0.06,
) -> tuple[int, int, int, int]:
    """Map normalized stick inputs [-1..1] (up=+1, right=+1) to MAVLink MANUAL_CONTROL.

    Returns (x_pitch, y_roll, z_throttle, r_yaw) where:
        x, y, r in [-1000, 1000]
        z in [0, 1000] (500 = mid-stick)
    """
    lx = apply_deadzone(left_x, deadzone)
    ly = apply_deadzone(left_y, deadzone)
    rx = apply_deadzone(right_x, deadzone)
    ry = apply_deadzone(right_y, deadzone)

    if stick_mode == "mode1":
        pitch_n, roll_n, thr_n, yaw_n = ly, rx, ry, lx
    else:  # mode2 (standard)
        pitch_n, roll_n, thr_n, yaw_n = ry, rx, ly, lx

    x = _clamp_int(pitch_n * 1000.0, -1000, 1000)
    y = _clamp_int(roll_n * 1000.0, -1000, 1000)
    z = _clamp_int((thr_n + 1.0) * 500.0, 0, 1000)
    r = _clamp_int(yaw_n * 1000.0, -1000, 1000)
    return x, y, z, r


def _js_ioctl_name(fd: int) -> str:
    if sys.platform != "linux":
        return "Joystick"
    try:
        import fcntl
        buf = bytearray(128)
        # JSIOCGNAME(len) = _IOC(_IOC_READ, 'j', 0x13, len) = 0x80806a13 for len=128
        fcntl.ioctl(fd, 0x80006A13 | (len(buf) << 16), buf)
        return buf.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip() or "USB Joystick"
    except OSError:
        return "USB Joystick"


def list_hardware_joysticks() -> list[dict[str, str]]:
    """Enumerate available USB joysticks/gamepads with zero external deps."""
    out: list[dict[str, str]] = []
    if sys.platform == "linux":
        input_dir = Path("/dev/input")
        if input_dir.is_dir():
            for dev in sorted(input_dir.glob("js*")):
                try:
                    fd = os.open(str(dev), os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    continue
                try:
                    name = _js_ioctl_name(fd)
                finally:
                    os.close(fd)
                out.append({"path": str(dev), "name": name})
    elif sys.platform == "win32":  # pragma: no cover - Windows runtime only
        try:
            import ctypes

            class _JOYCAPS(ctypes.Structure):
                _fields_ = [
                    ("wMid", ctypes.c_ushort),
                    ("wPid", ctypes.c_ushort),
                    ("szPname", ctypes.c_wchar * 32),
                    ("wXmin", ctypes.c_uint), ("wXmax", ctypes.c_uint),
                    ("wYmin", ctypes.c_uint), ("wYmax", ctypes.c_uint),
                    ("wZmin", ctypes.c_uint), ("wZmax", ctypes.c_uint),
                    ("wNumButtons", ctypes.c_uint),
                    ("wPeriodMin", ctypes.c_uint), ("wPeriodMax", ctypes.c_uint),
                    ("wRmin", ctypes.c_uint), ("wRmax", ctypes.c_uint),
                    ("wUmin", ctypes.c_uint), ("wUmax", ctypes.c_uint),
                    ("wVmin", ctypes.c_uint), ("wVmax", ctypes.c_uint),
                    ("wCaps", ctypes.c_uint), ("wMaxAxes", ctypes.c_uint),
                    ("wNumAxes", ctypes.c_uint), ("wMaxButtons", ctypes.c_uint),
                    ("szRegKey", ctypes.c_wchar * 32),
                    ("szOEMVxD", ctypes.c_wchar * 260),
                ]

            winmm = ctypes.windll.winmm
            n = winmm.joyGetNumDevs()
            for idx in range(min(n, 8)):
                caps = _JOYCAPS()
                if winmm.joyGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                    out.append({"path": f"winmm:{idx}", "name": caps.szPname or f"Joystick {idx}"})
        except Exception:
            pass
    return out


class HardwareJoystickReader:
    """Non-blocking reader for Linux `/dev/input/js*` (and Windows `winmm`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._path: str = ""
        self._fd: int | None = None
        self._axes: dict[int, float] = {}
        self._buttons: int = 0
        self._connected = False

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    def open(self, path: str) -> bool:
        self.close()
        if not path:
            return False
        if sys.platform == "linux":
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                return False
            with self._lock:
                self._path = path
                self._fd = fd
                self._axes = {}
                self._buttons = 0
                self._connected = True
            return True
        if sys.platform == "win32" and path.startswith("winmm:"):  # pragma: no cover
            with self._lock:
                self._path = path
                self._connected = True
            return True
        return False

    def close(self) -> None:
        with self._lock:
            fd = self._fd
            self._fd = None
            self._path = ""
            self._connected = False
            self._axes.clear()
            self._buttons = 0
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def poll(self) -> tuple[bool, dict[int, float], int]:
        """Drain pending events and return `(connected, axes_norm, buttons_mask)`."""
        if sys.platform == "linux":
            with self._lock:
                fd = self._fd
            if fd is None:
                return False, {}, 0
            try:
                while True:
                    chunk = os.read(fd, _JS_EVENT.size * 16)
                    if not chunk:
                        break
                    for offset in range(0, len(chunk) - _JS_EVENT.size + 1, _JS_EVENT.size):
                        _t, raw_val, ev_type, num = _JS_EVENT.unpack_from(chunk, offset)
                        kind = ev_type & ~_JS_EVENT_INIT
                        if kind == _JS_EVENT_AXIS:
                            with self._lock:
                                self._axes[int(num)] = max(-1.0, min(1.0, raw_val / 32767.0))
                        elif kind == _JS_EVENT_BUTTON:
                            with self._lock:
                                if raw_val:
                                    self._buttons |= (1 << (int(num) & 15))
                                else:
                                    self._buttons &= ~(1 << (int(num) & 15))
            except BlockingIOError:
                pass
            except OSError:
                self.close()
                return False, {}, 0
            with self._lock:
                return self._connected, dict(self._axes), self._buttons

        if sys.platform == "win32" and self._path.startswith("winmm:"):  # pragma: no cover
            try:
                import ctypes

                class _JOYINFOEX(ctypes.Structure):
                    _fields_ = [
                        ("dwSize", ctypes.c_uint32),
                        ("dwFlags", ctypes.c_uint32),
                        ("dwXpos", ctypes.c_uint32),
                        ("dwYpos", ctypes.c_uint32),
                        ("dwZpos", ctypes.c_uint32),
                        ("dwRpos", ctypes.c_uint32),
                        ("dwUpos", ctypes.c_uint32),
                        ("dwVpos", ctypes.c_uint32),
                        ("dwButtons", ctypes.c_uint32),
                        ("dwButtonNumber", ctypes.c_uint32),
                        ("dwPOV", ctypes.c_uint32),
                        ("dwReserved1", ctypes.c_uint32),
                        ("dwReserved2", ctypes.c_uint32),
                    ]

                idx = int(self._path.split(":", 1)[1])
                info = _JOYINFOEX()
                info.dwSize = ctypes.sizeof(_JOYINFOEX)
                info.dwFlags = 0xFF
                if ctypes.windll.winmm.joyGetPosEx(idx, ctypes.byref(info)) == 0:
                    axes = {
                        0: (info.dwXpos - 32767.5) / 32767.5,
                        1: (info.dwYpos - 32767.5) / 32767.5,
                        2: (info.dwZpos - 32767.5) / 32767.5,
                        3: (info.dwRpos - 32767.5) / 32767.5,
                    }
                    return True, axes, int(info.dwButtons & 0xFFFF)
            except Exception:
                pass
            self.close()
            return False, {}, 0
        return False, {}, 0


class ManualControlSender:
    """25 Hz MAVLink `MANUAL_CONTROL` transmitter (strictly opt-in)."""

    TX_HZ = 25.0

    def __init__(self, mav_conn: Any, tlog_recorder: Any = None) -> None:
        self._mav_conn = mav_conn
        self._tlog_recorder = tlog_recorder
        self._lock = threading.Lock()
        self._tx_enabled = False
        self._x = 0
        self._y = 0
        self._z = 500
        self._r = 0
        self._buttons = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def tx_enabled(self) -> bool:
        with self._lock:
            return self._tx_enabled

    @property
    def axes(self) -> tuple[int, int, int, int, int]:
        with self._lock:
            return self._x, self._y, self._z, self._r, self._buttons

    def set_tx_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._tx_enabled = bool(enabled)

    def set_axes(self, x: int, y: int, z: int, r: int, buttons: int = 0) -> None:
        with self._lock:
            self._x = _clamp_int(x, -1000, 1000)
            self._y = _clamp_int(y, -1000, 1000)
            self._z = _clamp_int(z, 0, 1000)
            self._r = _clamp_int(r, -1000, 1000)
            self._buttons = int(buttons) & 0xFFFF

    def send_once(self) -> bool:
        with self._lock:
            if not self._tx_enabled:
                return False
            x, y, z, r, buttons = self._x, self._y, self._z, self._r, self._buttons
        master = self._mav_conn.get_master() if self._mav_conn is not None else None
        if master is None:
            return False
        target = int(getattr(master, "target_system", 1) or 1)
        ok = bool(self._mav_conn.send_mavlink("manual_control_send", target, x, y, z, r, buttons))
        if ok and self._tlog_recorder is not None:
            try:
                msg = master.mav.manual_control_encode(target, x, y, z, r, buttons)
                self._tlog_recorder.record_raw_packet(msg.pack(master.mav))
            except Exception:  # noqa: BLE001 - logging must never break manual control
                pass
        return ok

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def _loop() -> None:
            period = 1.0 / self.TX_HZ
            while not self._stop.is_set():
                t0 = time.monotonic()
                if self.tx_enabled:
                    self.send_once()
                elapsed = time.monotonic() - t0
                self._stop.wait(max(0.005, period - elapsed))

        self._thread = threading.Thread(target=_loop, daemon=True, name="manual-control-tx")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.set_tx_enabled(False)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
