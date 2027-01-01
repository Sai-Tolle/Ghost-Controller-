"""Vision Offboard controller: Person Tracking & Monocular Depth + 3D Map bridge to QML."""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot


_MANAGED_ROOT = Path.home() / ".local" / "share" / "GhostHandler"
_MANAGED_ENV = _MANAGED_ROOT / "vision-env"
_MANAGED_MAMBA = _MANAGED_ROOT / "bin" / "micromamba"
_MANAGED_WS = _MANAGED_ROOT / "ros_ws"


def _resolve_vision_ws() -> Path:
    env_ws = os.environ.get("PX4_VISION_WS", "").strip()
    if env_ws:
        return Path(env_ws)
    candidates: list[Path] = []
    if (_MANAGED_ENV / "conda-meta").is_dir() and (_MANAGED_WS / "install" / "local_setup.bash").exists():
        candidates.append(_MANAGED_WS)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "ros_ws")
    candidates.append(Path(sys.executable).resolve().parent / "ros_ws")
    candidates.append(Path(__file__).resolve().parents[2] / "ros_ws")
    candidates.append(Path.home() / "px4_vision_ws")
    for cand in candidates:
        if (cand / "install" / "local_setup.bash").exists():
            return cand
    for cand in candidates:
        if (cand / "src").exists():
            return cand
    return candidates[-1]


VISION_WS = _resolve_vision_ws()
DEFAULT_MAPS_DIR = _MANAGED_ROOT / "maps"
_MANAGED_LOGS_DIR = _MANAGED_ROOT / "logs"

_CMD_PORT = int(os.environ.get("GH_VISION_CMD_PORT", "14660"))
_TM_PORT = int(os.environ.get("GH_VISION_TM_PORT", "14661"))
_MJPEG_PORT = int(os.environ.get("GH_VISION_MJPEG_PORT", "14662"))
_CAM_PORT = int(os.environ.get("GH_VISION_CAM_PORT", "14663"))
_UXRCE_LOG = _MANAGED_LOGS_DIR / "gcs_micro_xrce.log"
_ROS2_LOG = _MANAGED_LOGS_DIR / "gcs_vision_ros2.log"
_UXRCE_PROBE_S = 5.0
_UXRCE_BAUDS = ("921600", "115200")


def _open_private_log(path: Path):
    """Open a user-private log file (0600, O_NOFOLLOW) inside a 0700 directory."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8")


def _serial_port_priority(dev: str, desc: str) -> tuple[int, str]:
    low = f"{dev} {desc}".lower()
    if any(k in low for k in ("px4", "pixhawk", "fmu", "holybro", "cube", "ark", "matek")):
        return (0, dev)
    if "ttyacm" in low or "usbmodem" in low:
        return (1, dev)
    if any(k in low for k in ("ftdi", "cp210", "ch340", "uart", "usb")):
        return (2, dev)
    return (3, dev)


def _extract_serial_target(target: str | None) -> str:
    """Normalize a MAVLink target string (e.g. '/dev/ttyUSB0 @ 57600') to a bare serial device path."""
    s = str(target or "").strip()
    if not s or s.startswith(("udp", "tcp", "mcast", "auto")):
        return ""
    if " @ " in s:
        s = s.split(" @ ", 1)[0].strip()
    if "," in s:
        s = s.split(",", 1)[0].strip()
    if s.startswith("/dev/") and ":" in s:
        s = s.split(":", 1)[0].strip()
    return s


def _excluded_serial_paths(exclude_targets: tuple[str, ...]) -> set[str]:
    excluded: set[str] = set()
    for tgt in exclude_targets:
        s = _extract_serial_target(tgt)
        if not s:
            continue
        excluded.add(s)
        try:
            excluded.add(os.path.realpath(s))
        except OSError:
            pass
    return excluded


def detect_uxrce_serial_ports(exclude_targets: tuple[str, ...] = ()) -> list[str]:
    """Return candidate hardware serial ports for PX4 uXRCE-DDS, excluding active MAVLink ports."""
    excluded_real = _excluded_serial_paths(exclude_targets)

    candidates: list[tuple[tuple[int, str], str]] = []
    try:
        from serial.tools import list_ports

        for port in list_ports.comports():
            dev = str(port.device or "")
            if not (
                any(k in dev for k in ("ttyUSB", "ttyACM", "usbmodem", "usbserial"))
                or dev.upper().startswith("COM")
            ):
                continue
            try:
                real = os.path.realpath(dev)
            except OSError:
                real = dev
            if dev in excluded_real or real in excluded_real:
                continue
            desc = " ".join(
                str(x or "") for x in (port.description, getattr(port, "manufacturer", ""), getattr(port, "product", ""))
            )
            candidates.append((_serial_port_priority(dev, desc), dev))
    except ImportError:
        pass

    if os.path.exists("/dev/serial0"):
        try:
            real0 = os.path.realpath("/dev/serial0")
            cmdline = Path("/proc/cmdline").read_text(encoding="utf-8", errors="ignore")
            is_console = any(f"console={n}" in cmdline for n in ("serial0", "serial1", os.path.basename(real0)))
        except OSError:
            real0 = "/dev/serial0"
            is_console = False
        if not is_console and "/dev/serial0" not in excluded_real and real0 not in excluded_real:
            candidates.append(((2, "/dev/serial0"), "/dev/serial0"))

    candidates.sort(key=lambda item: item[0])
    return [dev for _prio, dev in candidates]


def build_uxrce_candidates(
    mav_target: str | tuple[str, ...] | list[str] | None = None,
    sitl_running: bool = False,
    ports: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[list[list[str]], bool]:
    """Build MicroXRCEAgent transport argument lists. Returns (candidates, auto_mode)."""
    e = os.environ if env is None else env
    custom_args = e.get("GH_UXRCE_ARGS", "").strip()
    if custom_args:
        return ([shlex.split(custom_args)], False)
    if e.get("GH_UXRCE_DEV", "").strip():
        dev = e["GH_UXRCE_DEV"].strip()
        baud = e.get("GH_UXRCE_BAUD", "921600").strip() or "921600"
        return ([["serial", "-D", dev, "-b", baud]], False)
    if e.get("GH_UXRCE_PORT", "").strip():
        port = e["GH_UXRCE_PORT"].strip()
        return ([["udp4", "-p", port]], False)

    candidates: list[list[str]] = [["udp4", "-p", "8888"]]
    if not sitl_running:
        if isinstance(mav_target, (tuple, list)):
            exclude = tuple(str(t) for t in mav_target if t)
        else:
            exclude = (mav_target,) if mav_target else ()
        if ports is not None:
            excluded = _excluded_serial_paths(exclude)
            serial_ports = []
            for p in ports:
                try:
                    rp = os.path.realpath(p)
                except OSError:
                    rp = p
                if p not in excluded and rp not in excluded:
                    serial_ports.append(p)
        else:
            serial_ports = detect_uxrce_serial_ports(exclude_targets=exclude)
        for dev in serial_ports:
            for baud in _UXRCE_BAUDS:
                candidates.append(["serial", "-D", dev, "-b", baud])
    return (candidates, True)


def encode_cam_frame(frame: Any, max_dim: int = 640, max_bytes: int = 58000) -> bytes | None:
    """Resize and JPEG-encode a BGR frame under the localhost UDP datagram limit."""
    if frame is None:
        return None
    try:
        import cv2
    except Exception:
        return None
    h, w = frame.shape[:2]
    if h <= 0 or w <= 0:
        return None
    img = frame
    if max(h, w) > max_dim:
        scale = float(max_dim) / float(max(h, w))
        img = cv2.resize(frame, (max(1, int(round(w * scale))), max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    for quality in (82, 60, 42):
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if ok and len(buf) <= max_bytes:
            return buf.tobytes()
    return None


class VisionController(QObject):
    """Exposes Person Tracking & Monocular Depth Exploration + 3D voxel map to QML."""

    stateChanged = Signal()
    mapChanged = Signal()
    stackChanged = Signal()
    gestureFeedback = Signal(str)

    def __init__(self, video=None, vehicle=None, telemetry=None) -> None:
        super().__init__()
        self._video = video
        self._vehicle = vehicle
        self._telemetry = telemetry

        self._lock = threading.Lock()
        self._last_rx_ts = 0.0
        self._connected = False
        self._vision_mode = "off"          # "off" | "person_track" | "depth"
        self._engaged = False
        self._depth_submode = "MANUAL"     # "MANUAL" | "EXPLORE" | "GESTURE" | "HOVER"
        self._gestures_armed = True
        self._person_state: dict[str, Any] = {}
        self._depth_state: dict[str, Any] = {}
        self._map_points: list[list[float]] = []
        self._map_trail: list[list[float]] = []
        self._pending_dirty = False
        self._pending_map_dirty = False
        self._registered_modes: dict[str, bool] = {"person_track": False, "depth": False}
        self._last_px4_vision_mode = ""

        self._procs: list[subprocess.Popen] = []
        self._stack_running = False
        self._last_saved_ply = ""
        self._uxrce_proc: subprocess.Popen | None = None
        self._uxrce_candidates: list[list[str]] = []
        self._uxrce_idx = 0
        self._uxrce_started_ts = 0.0
        self._uxrce_auto = False
        self._uxrce_transport = ""

        self._tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._rx_sock.bind(("127.0.0.1", _TM_PORT))
            self._rx_sock.settimeout(0.25)
            self._rx_bound = True
        except OSError:
            self._rx_bound = False

        self._stop = threading.Event()
        self._rx_thread = threading.Thread(target=self._rx_loop, name="gh-vision-rx", daemon=True)
        self._rx_thread.start()
        self._cam_tx_thread: threading.Thread | None = None
        if self._video is not None and hasattr(self._video, "_hub"):
            self._cam_tx_thread = threading.Thread(target=self._cam_tx_loop, name="gh-vision-cam-tx", daemon=True)
            self._cam_tx_thread.start()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(100)  # 10 Hz GUI signal pump
        self._poll_timer.timeout.connect(self._pump_ui)
        self._poll_timer.start()

        self._autostart_timer = QTimer(self)
        self._autostart_timer.setSingleShot(True)
        self._autostart_timer.timeout.connect(self._autostart_tick)
        self._autostart_camera = ""

        if self._vehicle is not None:
            self._vehicle.modesChanged.connect(self._on_modes_changed)
            self._on_modes_changed()
        if self._telemetry is not None:
            self._telemetry.telemetryChanged.connect(self._on_telemetry_changed)

    # ---- background UDP listener -----------------------------------------

    def _rx_loop(self) -> None:
        if not self._rx_bound:
            return
        while not self._stop.is_set():
            try:
                raw, _addr = self._rx_sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                pkt = json.loads(raw.decode("utf-8"))
            except Exception:
                continue
            if pkt.get("type") != "vision_status":
                continue
            p_st = pkt.get("person")
            d_st = pkt.get("depth")
            pts = pkt.get("map_points")
            with self._lock:
                self._last_rx_ts = time.monotonic()
                if isinstance(p_st, dict):
                    self._person_state = p_st
                if isinstance(d_st, dict):
                    self._depth_state = d_st
                    if d_st.get("last_saved_ply"):
                        self._last_saved_ply = str(d_st["last_saved_ply"])
                    pos = d_st.get("pos_ned")
                    if isinstance(pos, list) and len(pos) >= 3 and (d_st.get("armed") or d_st.get("is_ready")):
                        enu = [round(float(pos[1]), 2), round(float(pos[0]), 2), round(-float(pos[2]), 2)]
                        if self._map_trail:
                            jump = abs(enu[0] - self._map_trail[-1][0]) + abs(enu[1] - self._map_trail[-1][1])
                            if jump > 10.0:
                                self._map_trail = [enu]
                                self._pending_map_dirty = True
                            elif (
                                abs(enu[0] - self._map_trail[-1][0]) > 0.12
                                or abs(enu[1] - self._map_trail[-1][1]) > 0.12
                            ):
                                self._map_trail.append(enu)
                                if len(self._map_trail) > 400:
                                    self._map_trail = self._map_trail[-400:]
                                self._pending_map_dirty = True
                        else:
                            self._map_trail.append(enu)
                            self._pending_map_dirty = True
                if isinstance(pts, list):
                    self._map_points = pts
                    self._pending_map_dirty = True
                self._pending_dirty = True

    def _pump_ui(self) -> None:
        now = time.monotonic()
        emit_state = False
        emit_map = False
        just_connected = False
        with self._lock:
            is_conn = self._last_rx_ts > 0.0 and (now - self._last_rx_ts) < 3.0
            if is_conn != self._connected:
                just_connected = is_conn
                self._connected = is_conn
                emit_state = True
            if self._pending_dirty:
                self._pending_dirty = False
                emit_state = True
            if self._pending_map_dirty:
                self._pending_map_dirty = False
                emit_map = True

        # Reap dead child processes if stack was started from GUI
        if self._stack_running and all(p.poll() is not None for p in self._procs):
            self._procs.clear()
            self._uxrce_proc = None
            self._stack_running = False
            self.stackChanged.emit()
        elif self._stack_running and self._uxrce_auto and self._uxrce_proc is not None:
            conflict = self._uxrce_conflicts_with_mav()
            proc_dead = self._uxrce_proc.poll() is not None
            timed_out = (now - self._uxrce_started_ts) >= _UXRCE_PROBE_S
            if conflict:
                self._cycle_uxrce_candidate(force=True)
            elif (proc_dead or timed_out) and not self._uxrce_has_session() and not self._is_sitl_running():
                self._cycle_uxrce_candidate()

        if emit_state:
            self.stateChanged.emit()
        if just_connected and self._vision_mode in ("person_track", "depth"):
            self._sync_vision_video(with_depth_pip=(self._vision_mode == "depth"))
        if emit_map:
            self.mapChanged.emit()

    def _is_vision_mjpeg_primary(self) -> bool:
        if self._video is None:
            return False
        cfg = getattr(self._video, "_config", None)
        if cfg is not None:
            try:
                if cfg.get_mode() == "mjpeg":
                    url = str(cfg.get_custom_url("mjpeg") or "")
                    if f":{_MJPEG_PORT}/" in url or url in (self.mjpegUrl, self.depthPreviewUrl):
                        return True
            except Exception:
                pass
        lbl = str(getattr(self._video, "sourceLabel", "") or "")
        return f":{_MJPEG_PORT}/" in lbl

    def _cam_tx_loop(self) -> None:
        """Forward primary VideoController frames to gcs_bridge_node for real hardware & Gazebo fallback."""
        last_seen = -1
        while not self._stop.wait(1.0 / 15.0):
            if not self._connected or self._vision_mode not in ("person_track", "depth"):
                continue
            if self._video is None or self._is_vision_mjpeg_primary():
                continue
            hub = getattr(self._video, "_hub", None)
            if hub is None:
                continue
            frame_seq = getattr(hub, "frames", 0)
            if frame_seq == last_seen:
                continue
            frame = hub.latest(max_age=0.5)
            if frame is None:
                continue
            last_seen = frame_seq
            jpg = encode_cam_frame(frame)
            if jpg is None:
                continue
            try:
                self._tx_sock.sendto(jpg, ("127.0.0.1", _CAM_PORT))
            except OSError:
                pass

    def _send_cmd(self, payload: dict[str, Any]) -> None:
        try:
            raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self._tx_sock.sendto(raw, ("127.0.0.1", _CMD_PORT))
        except OSError:
            pass

    # ---- QML properties --------------------------------------------------

    @Property(bool, notify=stateChanged)
    def connected(self) -> bool:
        return self._connected

    @Property(str, notify=stateChanged)
    def visionMode(self) -> str:
        return self._vision_mode

    @Property(bool, notify=stateChanged)
    def engaged(self) -> bool:
        return self._engaged

    @Property(str, notify=stateChanged)
    def depthSubmode(self) -> str:
        return self._depth_submode

    @Property(bool, notify=stateChanged)
    def gesturesArmed(self) -> bool:
        return self._gestures_armed

    @Property("QVariantMap", notify=stateChanged)
    def personState(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._person_state)

    @Property("QVariantMap", notify=stateChanged)
    def depthState(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._depth_state)

    @Property("QVariantList", notify=mapChanged)
    def mapPoints(self) -> list[list[float]]:
        with self._lock:
            return list(self._map_points)

    @Property("QVariantList", notify=mapChanged)
    def mapTrail(self) -> list[list[float]]:
        with self._lock:
            return list(self._map_trail)

    @Property(bool, notify=stackChanged)
    def stackRunning(self) -> bool:
        return self._stack_running

    @Property(str, notify=stackChanged)
    def uxrceTransport(self) -> str:
        return self._uxrce_transport

    @Property(str, notify=stateChanged)
    def lastSavedPly(self) -> str:
        with self._lock:
            return self._last_saved_ply

    @Property(str, constant=True)
    def mjpegUrl(self) -> str:
        return f"http://127.0.0.1:{_MJPEG_PORT}/raw.mjpeg"

    @Property(str, constant=True)
    def depthPreviewUrl(self) -> str:
        return f"http://127.0.0.1:{_MJPEG_PORT}/depth.mjpeg"

    # ---- QML slots: mode & engagement ------------------------------------

    @Property(bool, notify=stateChanged)
    def px4ModesRegistered(self) -> bool:
        return bool(self._registered_modes.get("person_track") or self._registered_modes.get("depth"))

    def _on_modes_changed(self) -> None:
        if self._vehicle is None:
            return
        modes = self._vehicle.availableModes or []
        names = {str(m.get("id", "")).strip().lower().replace("_", " ") for m in modes}
        labels = {str(m.get("label", "")).strip().lower().replace("_", " ") for m in modes}
        both = names | labels
        reg = {
            "person_track": "person track" in both,
            "depth": "depth explore" in both,
        }
        if reg != self._registered_modes:
            self._registered_modes = reg
            self.stateChanged.emit()

    def _on_telemetry_changed(self) -> None:
        if self._telemetry is None:
            return
        tm = self._telemetry.telemetry or {}
        norm = str(tm.get("mode", "") or "").strip().lower().replace("_", " ")
        if norm == "person track":
            mapped = "person_track"
        elif norm == "depth explore":
            mapped = "depth"
        else:
            mapped = ""

        if mapped == self._last_px4_vision_mode:
            return
        self._last_px4_vision_mode = mapped
        if mapped in ("person_track", "depth"):
            self._vision_mode = mapped
            self._engaged = True
            self.stateChanged.emit()
            self._sync_vision_video(with_depth_pip=(mapped == "depth"))
        else:
            self._engaged = False
            self._vision_mode = "off"
            if self._video is not None and self._video.pipUrl == self.depthPreviewUrl:
                self._video.setPipSource("off", "")
            self.stateChanged.emit()

    @Slot(str)
    def setVisionMode(self, mode: str) -> None:
        m = str(mode or "off").strip().lower()
        if m not in ("off", "person_track", "depth"):
            return
        if m == self._vision_mode:
            return
        # Always disengage previous active offboard node cleanly before switching
        if self._engaged:
            self.setEngaged(False)
        self._vision_mode = m
        if m == "depth":
            if (
                not (self._connected or self._stack_running or self._external_bridge_alive())
                and os.environ.get("GH_VISION_AUTOSTART", "1") != "0"
            ):
                self.launchUnifiedStack(os.environ.get("GH_VISION_CAMERA", "auto"), 1.5)
            self._sync_vision_video(with_depth_pip=True)
        else:
            if self._video is not None and self._video.pipUrl == self.depthPreviewUrl:
                self._video.setPipSource("off", "")
            if m == "person_track":
                if (
                    not (self._connected or self._stack_running or self._external_bridge_alive())
                    and os.environ.get("GH_VISION_AUTOSTART", "1") != "0"
                ):
                    self.launchUnifiedStack(os.environ.get("GH_VISION_CAMERA", "auto"), 2.0)
                self._sync_vision_video(with_depth_pip=False)
        self.stateChanged.emit()

    @Slot(bool)
    def setEngaged(self, on: bool) -> None:
        want = bool(on)
        self._engaged = want
        if (
            want
            and self._vision_mode in ("person_track", "depth")
            and not (self._connected or self._stack_running or self._external_bridge_alive())
            and os.environ.get("GH_VISION_AUTOSTART", "1") != "0"
        ):
            self.launchUnifiedStack(
                os.environ.get("GH_VISION_CAMERA", "auto"),
                1.5 if self._vision_mode == "depth" else 2.0,
            )
        if want and self._vision_mode in ("person_track", "depth"):
            if self._registered_modes.get(self._vision_mode) and self._vehicle is not None:
                px4_name = "Person Track" if self._vision_mode == "person_track" else "Depth Explore"
                self._vehicle.setMode(px4_name)
                self.stateChanged.emit()
                return
        if not want and (
            self._last_px4_vision_mode in ("person_track", "depth")
            or self._registered_modes.get(self._vision_mode)
        ) and self._vehicle is not None:
            self._vehicle.hold()
            self.stateChanged.emit()
            return

        if self._vision_mode == "person_track":
            self._send_cmd({"cmd": "depth_enable", "enabled": False})
            self._send_cmd({"cmd": "person_enable", "enabled": want})
        elif self._vision_mode == "depth":
            self._send_cmd({"cmd": "person_enable", "enabled": False})
            self._send_cmd({"cmd": "depth_enable", "enabled": want})
        else:
            self._send_cmd({"cmd": "person_enable", "enabled": False})
            self._send_cmd({"cmd": "depth_enable", "enabled": False})
        self.stateChanged.emit()

    @Slot(bool)
    def setGesturesArmed(self, on: bool) -> None:
        self._gestures_armed = bool(on)
        self.stateChanged.emit()

    @Slot(str)
    def setDepthSubmode(self, submode: str) -> None:
        s = str(submode or "MANUAL").strip().upper()
        if s not in ("MANUAL", "EXPLORE", "GESTURE", "HOVER"):
            return
        self._depth_submode = s
        self._send_cmd({"cmd": "depth_submode", "submode": s})
        self.stateChanged.emit()

    # ---- QML slots: UI camera-view gestures ------------------------------

    @Slot(float, float)
    def sendPersonClick(self, u: float, v: float) -> None:
        un = max(0.0, min(1.0, float(u)))
        vn = max(0.0, min(1.0, float(v)))
        self._send_cmd({"cmd": "person_gesture", "payload": {"type": "click_lock", "u": un, "v": vn}})
        self.gestureFeedback.emit(f"Target Lock ({un:.2f}, {vn:.2f})")

    @Slot(float, float, float, float)
    def sendPersonBox(self, x1: float, y1: float, x2: float, y2: float) -> None:
        payload = {
            "type": "box_lock",
            "x1": max(0.0, min(1.0, float(min(x1, x2)))),
            "y1": max(0.0, min(1.0, float(min(y1, y2)))),
            "x2": max(0.0, min(1.0, float(max(x1, x2)))),
            "y2": max(0.0, min(1.0, float(max(y1, y2)))),
        }
        self._send_cmd({"cmd": "person_gesture", "payload": payload})
        self.gestureFeedback.emit("Target Box Lock")

    @Slot()
    def sendPersonUnlock(self) -> None:
        self._send_cmd({"cmd": "person_gesture", "payload": {"type": "clear"}})
        self.gestureFeedback.emit("Target Cleared")

    @Slot(float, float)
    def sendDepthClickSteer(self, u: float, v: float) -> None:
        un = max(0.0, min(1.0, float(u)))
        vn = max(0.0, min(1.0, float(v)))
        self._depth_submode = "GESTURE"
        self._send_cmd({
            "cmd": "depth_gesture",
            "payload": {"type": "click_steer", "u": un, "v": vn, "duration_s": 2.0},
        })
        self.gestureFeedback.emit(f"Steer ({un:.2f}, {vn:.2f})")
        self.stateChanged.emit()

    @Slot(float, float)
    def sendDepthDrag(self, dx: float, dy: float) -> None:
        dxn = max(-1.0, min(1.0, float(dx)))
        dyn = max(-1.0, min(1.0, float(dy)))
        self._depth_submode = "GESTURE"
        self._send_cmd({
            "cmd": "depth_gesture",
            "payload": {"type": "drag", "dx": dxn, "dy": dyn, "duration_s": 1.6},
        })
        self.gestureFeedback.emit(f"Gesture Nudge dx={dxn:+.2f} dy={dyn:+.2f}")
        self.stateChanged.emit()

    @Slot()
    def sendDepthBrake(self) -> None:
        self._depth_submode = "HOVER"
        self._send_cmd({"cmd": "depth_gesture", "payload": {"type": "double_click"}})
        self.gestureFeedback.emit("Hover Brake")
        self.stateChanged.emit()

    @Slot(bool)
    def sendDepthExplore(self, enabled: bool) -> None:
        on = bool(enabled)
        self._depth_submode = "EXPLORE" if on else "HOVER"
        self._send_cmd({"cmd": "depth_gesture", "payload": {"type": "explore", "enabled": on}})
        self.gestureFeedback.emit("Auto Explore ON" if on else "Hover Hold")
        self.stateChanged.emit()

    @Slot(float, float, float, float)
    def sendDepthTeleop(self, vx: float, vy: float, vz: float, yawZ: float) -> None:
        if self._depth_submode != "MANUAL":
            self._depth_submode = "MANUAL"
            self._send_cmd({"cmd": "depth_submode", "submode": "MANUAL"})
        self._send_cmd({
            "cmd": "depth_teleop",
            "vx": float(vx),
            "vy": float(vy),
            "vz": float(vz),
            "yaw_z": float(yawZ),
        })

    @Slot(str)
    def saveDepthMap(self, path: str = "") -> None:
        DEFAULT_MAPS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        raw = path.strip()
        if not raw:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_path = DEFAULT_MAPS_DIR / f"depth_map_{stamp}.ply"
        else:
            out_path = Path(raw).expanduser()
            if out_path.suffix.lower() != ".ply":
                out_path = out_path.with_suffix(".ply")
            if out_path.is_symlink():
                self.gestureFeedback.emit("Refused symlink PLY target")
                return
        out = str(out_path)
        with self._lock:
            self._last_saved_ply = out
        self._send_cmd({"cmd": "depth_gesture", "payload": {"type": "save_map", "path": out}})
        self.gestureFeedback.emit(f"Saved PLY -> {out_path.name}")
        self.stateChanged.emit()

    @Slot()
    def clearDepthMap(self) -> None:
        with self._lock:
            self._map_points = []
            self._map_trail = []
        self._send_cmd({"cmd": "depth_gesture", "payload": {"type": "clear_map"}})
        self.mapChanged.emit()
        self.gestureFeedback.emit("3D Map Cleared")

    # ---- QML slots: video & ROS 2 stack helpers --------------------------

    def _sync_vision_video(self, with_depth_pip: bool = False) -> None:
        """Preserve an already-live primary feed (e.g. auto/UDP RTP) when
        entering a Vision mode; only fall back to raw.mjpeg if no primary feed
        is active and the Vision MJPEG bridge is reachable."""
        if self._video is None:
            return
        bridge_up = self._connected or self._external_bridge_alive()
        has_primary = bool(self._video.hasFrame or self._video.state == "live")
        if not has_primary and bridge_up:
            self._video.setCustomUrl("mjpeg", self.mjpegUrl)
            self._video.setMode("mjpeg")
        if with_depth_pip and bridge_up:
            self._video.setPipSource("mjpeg", self.depthPreviewUrl)
        elif not with_depth_pip and self._video.pipUrl == self.depthPreviewUrl:
            self._video.setPipSource("off", "")

    @Slot(bool)
    def connectVisionVideo(self, withDepthPip: bool = False) -> None:
        if self._video is None:
            return
        self._video.setCustomUrl("mjpeg", self.mjpegUrl)
        self._video.setMode("mjpeg")
        if withDepthPip:
            self._video.setPipSource("mjpeg", self.depthPreviewUrl)
        elif self._video.pipUrl == self.depthPreviewUrl:
            self._video.setPipSource("off", "")

    @staticmethod
    def _external_bridge_alive() -> bool:
        try:
            with socket.create_connection(("127.0.0.1", _MJPEG_PORT), timeout=0.15):
                return True
        except OSError:
            return False

    def scheduleAutoStart(self, delay_ms: int = 2000, cameraSource: str = "") -> None:
        """Schedule automatic Vision ROS 2 stack startup unless an external stack attaches first."""
        self._autostart_camera = str(cameraSource or os.environ.get("GH_VISION_CAMERA", "auto")).strip().lower()
        self._autostart_timer.start(max(100, int(delay_ms)))

    def _autostart_tick(self) -> None:
        if self._stop.is_set() or self._connected or self._stack_running or self._external_bridge_alive():
            return
        self.launchUnifiedStack(self._autostart_camera, 1.5)

    def _find_micro_xrce_agent(self) -> str | None:
        candidates: list[Path] = [
            _MANAGED_ROOT / "bin" / "MicroXRCEAgent",
            _MANAGED_ENV / "bin" / "MicroXRCEAgent",
        ]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "MicroXRCEAgent")
        candidates.append(Path(sys.executable).resolve().parent / "MicroXRCEAgent")
        candidates.append(Path(__file__).resolve().parents[2] / "ros_ws" / "bin" / "MicroXRCEAgent")
        for cand in candidates:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        return shutil.which("MicroXRCEAgent")

    def _mav_conn(self):
        ext = getattr(self._telemetry, "_external", None) if self._telemetry is not None else None
        rt = getattr(ext, "_runtime", None)
        return getattr(rt, "mav_conn", None)

    def _active_mav_targets(self) -> tuple[str, ...]:
        mav = self._mav_conn()
        if mav is None:
            return ()
        targets: list[str] = []
        for raw in (getattr(mav, "active_target", ""), getattr(mav, "connection_string", "")):
            s = str(raw or "").strip()
            if s and s not in targets:
                targets.append(s)
        return tuple(targets)

    def _is_mav_auto_probing(self) -> bool:
        """True while MAVLinkConnection is in its initial AUTO scan across serial ports."""
        mav = self._mav_conn()
        if mav is None or not getattr(mav, "enabled", False):
            return False
        if getattr(mav, "connection_string", None):
            return False
        try:
            if mav.is_vehicle_alive():
                return False
        except Exception:
            return False
        return int(getattr(mav, "attempts", 0) or 0) < 4

    def _uxrce_conflicts_with_mav(self) -> bool:
        if not self._uxrce_transport.startswith("serial "):
            return False
        try:
            tokens = shlex.split(self._uxrce_transport)
            idx = tokens.index("-D")
            dev = tokens[idx + 1]
        except (ValueError, IndexError):
            return False
        excluded = _excluded_serial_paths(self._active_mav_targets())
        if not excluded:
            return False
        try:
            real = os.path.realpath(dev)
        except OSError:
            real = dev
        return dev in excluded or real in excluded

    def _uxrce_candidates_for_runtime(self) -> tuple[list[list[str]], bool]:
        ports = [] if self._is_mav_auto_probing() else None
        return build_uxrce_candidates(
            mav_target=self._active_mav_targets(),
            sitl_running=self._is_sitl_running(),
            ports=ports,
        )

    @staticmethod
    def _is_sitl_running() -> bool:
        for pat in ("^px4$", "gz sim"):
            try:
                if subprocess.run(["pgrep", "-f" if " " in pat else "-x", pat], capture_output=True).returncode == 0:
                    return True
            except OSError:
                pass
        return False

    def _uxrce_has_session(self) -> bool:
        if self.px4ModesRegistered:
            return True
        try:
            if not _UXRCE_LOG.is_symlink() and _UXRCE_LOG.is_file():
                txt = _UXRCE_LOG.read_text(encoding="utf-8", errors="ignore")
                return "session established" in txt or "participant created" in txt
        except OSError:
            pass
        return False

    def _stop_uxrce_proc(self) -> None:
        proc = self._uxrce_proc
        if proc is None:
            return
        self._uxrce_proc = None
        if proc in self._procs:
            self._procs.remove(proc)
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGINT)
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:
                    pass

    def _start_uxrce_candidate(self, agent_bin: str, args: list[str]) -> bool:
        self._stop_uxrce_proc()
        try:
            with _open_private_log(_UXRCE_LOG) as log_file:
                proc = subprocess.Popen(
                    [agent_bin, *args],
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    preexec_fn=os.setsid,
                )
            self._uxrce_proc = proc
            self._procs.append(proc)
            self._uxrce_started_ts = time.monotonic()
            self._uxrce_transport = " ".join(args)
            self.stackChanged.emit()
            return True
        except OSError:
            return False

    def _cycle_uxrce_candidate(self, force: bool = False) -> None:
        agent_bin = self._find_micro_xrce_agent()
        if not agent_bin:
            return
        candidates, auto = self._uxrce_candidates_for_runtime()
        if not auto or not candidates:
            return
        if len(candidates) <= 1 and not force:
            return
        self._uxrce_candidates = candidates
        self._uxrce_idx = 0 if len(candidates) <= 1 else (self._uxrce_idx + 1) % len(self._uxrce_candidates)
        self._start_uxrce_candidate(agent_bin, self._uxrce_candidates[self._uxrce_idx])

    def _ensure_micro_xrce_agent(self) -> None:
        """Start MicroXRCEAgent automatically (auto-detecting UDP vs hardware serial) if not already running."""
        if self.px4ModesRegistered:
            self._uxrce_transport = "external"
            return
        agent_bin = self._find_micro_xrce_agent()
        if not agent_bin:
            return
        try:
            if self._uxrce_proc is None and subprocess.run(["pgrep", "-x", "MicroXRCEAgent"], capture_output=True).returncode == 0:
                self._uxrce_transport = "external"
                return
        except OSError:
            pass
        if self._uxrce_proc is not None and self._uxrce_proc.poll() is None:
            return

        candidates, auto = self._uxrce_candidates_for_runtime()
        self._uxrce_candidates = candidates
        self._uxrce_auto = auto
        self._uxrce_idx = 0
        if candidates:
            self._start_uxrce_candidate(agent_bin, candidates[0])

    @staticmethod
    def _is_gz_running() -> bool:
        try:
            return subprocess.run(["pgrep", "-f", "gz sim"], capture_output=True).returncode == 0
        except OSError:
            return False

    @staticmethod
    def _resolve_ros_activation(vision_ws: Path) -> str | None:
        """Return bash snippet that activates either the managed micromamba ROS 2 env or /opt/ros/humble."""
        local_setup = vision_ws / "install" / "local_setup.bash"
        use_managed = (
            (_MANAGED_ENV / "conda-meta").is_dir()
            and _MANAGED_MAMBA.is_file()
            and (vision_ws == _MANAGED_WS or not Path("/opt/ros/humble/setup.bash").exists())
        )
        if use_managed and local_setup.exists():
            return (
                f"export MAMBA_ROOT_PREFIX={shlex.quote(str(_MANAGED_ROOT / 'mamba'))} && "
                f'eval "$({shlex.quote(str(_MANAGED_MAMBA))} shell hook -s bash)" && '
                f"micromamba activate {shlex.quote(str(_MANAGED_ENV))} && "
                f"source {shlex.quote(str(local_setup))}"
            )
        if Path("/opt/ros/humble/setup.bash").exists() and local_setup.exists():
            return (
                f"source /opt/ros/humble/setup.bash && "
                f"source {shlex.quote(str(local_setup))}"
            )
        return None

    @Slot(str, float)
    def launchUnifiedStack(self, cameraSource: str = "auto", targetAlt: float = 1.5) -> None:
        """Start MicroXRCEAgent + unified ROS 2 vision stack + px4_vision_modes."""
        self._ensure_micro_xrce_agent()
        if self._connected or self._stack_running or self._external_bridge_alive():
            return
        vision_ws = _resolve_vision_ws()
        ros_activate = self._resolve_ros_activation(vision_ws)
        if ros_activate is None:
            self.gestureFeedback.emit("Vision runtime not installed (run tools/setup_vision_env.sh)")
            return

        cam_src = str(cameraSource or os.environ.get("GH_VISION_CAMERA", "auto")).strip().lower()
        if cam_src == "auto":
            cam_src = "gz" if self._is_gz_running() else "none"
        elif cam_src not in ("gz", "rtp", "gcs", "none"):
            cam_src = "none"
        try:
            alt = float(targetAlt)
        except (TypeError, ValueError):
            alt = 1.5
        if not math.isfinite(alt):
            alt = 1.5
        alt = max(0.2, min(120.0, alt))
        DEFAULT_MAPS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        ply_out = DEFAULT_MAPS_DIR / f"depth_map_{stamp}.ply"
        launch_cmd = (
            f"{ros_activate} && "
            f"exec ros2 launch px4_vision_offboard vision_modes.launch.py "
            f"{shlex.quote(f'camera_source:={cam_src}')} "
            f"{shlex.quote(f'target_alt_m:={alt:.2f}')} "
            f"{shlex.quote(f'save_map_path:={ply_out}')}"
        )
        # Clean environment so ~/.bashrc underlays (like px4_ros2_ws) cannot shadow px4_vision_ws
        clean_env = {
            "HOME": os.environ.get("HOME", ""),
            "USER": os.environ.get("USER", ""),
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "ROS_DOMAIN_ID": os.environ.get("ROS_DOMAIN_ID", "0"),
            "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION": "python",
            "DISPLAY": os.environ.get("DISPLAY", ":0"),
            "PX4_VISION_WS": str(vision_ws),
        }
        for key in (
            "GZ_PARTITION",
            "GZ_IP",
            "GZ_RELAY",
            "ROS_LOCALHOST_ONLY",
            "RMW_IMPLEMENTATION",
            "ROS_DISCOVERY_SERVER",
            "CYCLONEDDS_URI",
            "FASTRTPS_DEFAULT_PROFILES_FILE",
            "GH_ONNX_PROVIDERS",
            "GH_CAM_HFOV_RAD",
            "GH_CAM_PITCH_RAD",
            "GH_CAM_OFFSET_FRD",
        ):
            if key in os.environ:
                clean_env[key] = os.environ[key]
        with _open_private_log(_ROS2_LOG) as log_file:
            proc = subprocess.Popen(
                ["bash", "-c", launch_cmd],
                env=clean_env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                preexec_fn=os.setsid,
            )
        self._procs.append(proc)
        self._stack_running = True
        self.stackChanged.emit()

    @Slot(str, str, float)
    def launchStack(self, mode: str, cameraSource: str = "gz", targetAlt: float = 1.5) -> None:
        """Start/attach ROS 2 px4_vision_offboard + px4_vision_modes stack cleanly from GUI."""
        m = str(mode or "depth").strip().lower()
        if m not in ("person_track", "depth"):
            m = "depth"
        if not (self._connected or self._stack_running):
            self.launchUnifiedStack(cameraSource=cameraSource, targetAlt=targetAlt)
        self._vision_mode = m
        self.stateChanged.emit()
        self._sync_vision_video(with_depth_pip=(m == "depth"))

    @Slot()
    def stopStack(self) -> None:
        self._autostart_timer.stop()
        if self._engaged:
            self.setEngaged(False)
        for p in reversed(self._procs):
            if p.poll() is None:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGINT)
                    p.wait(timeout=3)
                except Exception:
                    try:
                        os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                    except Exception:
                        pass
        self._procs.clear()
        self._uxrce_proc = None
        self._uxrce_auto = False
        if self._stack_running:
            self._stack_running = False
            self.stackChanged.emit()

    def shutdown(self) -> None:
        self._stop.set()
        self._poll_timer.stop()
        self.stopStack()
        for t in (self._rx_thread, self._cam_tx_thread):
            if t is not None and t.is_alive():
                t.join(timeout=0.6)
        try:
            self._rx_sock.close()
        except OSError:
            pass
        try:
            self._tx_sock.close()
        except OSError:
            pass
