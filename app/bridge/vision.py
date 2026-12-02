"""Vision Offboard controller: Person Tracking & Monocular Depth + 3D Map bridge to QML."""
from __future__ import annotations

from datetime import datetime
import json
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


def _resolve_vision_ws() -> Path:
    env_ws = os.environ.get("PX4_VISION_WS", "").strip()
    if env_ws:
        return Path(env_ws)
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "ros_ws")
    candidates.append(Path(sys.executable).resolve().parent / "ros_ws")
    candidates.append(Path(__file__).resolve().parents[2] / "ros_ws")
    candidates.append(Path.home() / "px4_vision_ws")
    for cand in candidates:
        if (cand / "install" / "local_setup.bash").exists() or (cand / "src").exists():
            return cand
    return candidates[-1]


VISION_WS = _resolve_vision_ws()
DEFAULT_MAPS_DIR = Path.home() / ".local" / "share" / "GhostHandler" / "maps"

_CMD_PORT = int(os.environ.get("GH_VISION_CMD_PORT", "14660"))
_TM_PORT = int(os.environ.get("GH_VISION_TM_PORT", "14661"))
_MJPEG_PORT = int(os.environ.get("GH_VISION_MJPEG_PORT", "14662"))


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
            self._stack_running = False
            self.stackChanged.emit()

        if emit_state:
            self.stateChanged.emit()
        if just_connected and self._vision_mode in ("person_track", "depth"):
            self._sync_vision_video(with_depth_pip=(self._vision_mode == "depth"))
        if emit_map:
            self.mapChanged.emit()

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
                self.launchUnifiedStack(os.environ.get("GH_VISION_CAMERA", "gz"), 1.5)
            self._sync_vision_video(with_depth_pip=True)
        else:
            if self._video is not None and self._video.pipUrl == self.depthPreviewUrl:
                self._video.setPipSource("off", "")
            if m == "person_track":
                if (
                    not (self._connected or self._stack_running or self._external_bridge_alive())
                    and os.environ.get("GH_VISION_AUTOSTART", "1") != "0"
                ):
                    self.launchUnifiedStack(os.environ.get("GH_VISION_CAMERA", "gz"), 2.0)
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
                os.environ.get("GH_VISION_CAMERA", "gz"),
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
        DEFAULT_MAPS_DIR.mkdir(parents=True, exist_ok=True)
        out = path.strip()
        if not out:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out = str(DEFAULT_MAPS_DIR / f"depth_map_{stamp}.ply")
        with self._lock:
            self._last_saved_ply = out
        self._send_cmd({"cmd": "depth_gesture", "payload": {"type": "save_map", "path": out}})
        self.gestureFeedback.emit(f"Saved PLY -> {Path(out).name}")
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
        self._autostart_camera = str(cameraSource or os.environ.get("GH_VISION_CAMERA", "gz")).strip().lower()
        self._autostart_timer.start(max(100, int(delay_ms)))

    def _autostart_tick(self) -> None:
        if self._stop.is_set() or self._connected or self._stack_running or self._external_bridge_alive():
            return
        self.launchUnifiedStack(self._autostart_camera, 1.5)

    def _find_micro_xrce_agent(self) -> str | None:
        candidates: list[Path] = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "MicroXRCEAgent")
        candidates.append(Path(sys.executable).resolve().parent / "MicroXRCEAgent")
        candidates.append(Path(__file__).resolve().parents[2] / "ros_ws" / "bin" / "MicroXRCEAgent")
        for cand in candidates:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        return shutil.which("MicroXRCEAgent")

    def _ensure_micro_xrce_agent(self) -> None:
        """Start MicroXRCEAgent automatically if installed and not already running."""
        agent_bin = self._find_micro_xrce_agent()
        if not agent_bin:
            return
        try:
            if subprocess.run(["pgrep", "-x", "MicroXRCEAgent"], capture_output=True).returncode == 0:
                return
        except OSError:
            pass
        custom_args = os.environ.get("GH_UXRCE_ARGS", "").strip()
        if custom_args:
            args = [agent_bin, *shlex.split(custom_args)]
        elif os.environ.get("GH_UXRCE_DEV", "").strip():
            dev = os.environ["GH_UXRCE_DEV"].strip()
            baud = os.environ.get("GH_UXRCE_BAUD", "921600").strip()
            args = [agent_bin, "serial", "--dev", dev, "-b", baud]
        else:
            port = os.environ.get("GH_UXRCE_PORT", "8888").strip()
            args = [agent_bin, "udp4", "-p", port]
        try:
            with open("/tmp/gcs_micro_xrce.log", "w") as log_file:
                proc = subprocess.Popen(
                    args,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    preexec_fn=os.setsid,
                )
            self._procs.append(proc)
        except OSError:
            pass

    @Slot(str, float)
    def launchUnifiedStack(self, cameraSource: str = "gz", targetAlt: float = 1.5) -> None:
        """Start MicroXRCEAgent + unified ROS 2 vision stack + px4_vision_modes."""
        self._ensure_micro_xrce_agent()
        if self._connected or self._stack_running or self._external_bridge_alive():
            return
        cam_src = str(cameraSource or os.environ.get("GH_VISION_CAMERA", "gz")).strip().lower()
        if cam_src not in ("gz", "rtp", "none"):
            cam_src = "gz"
        DEFAULT_MAPS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        ply_out = DEFAULT_MAPS_DIR / f"depth_map_{stamp}.ply"
        launch_cmd = (
            f"source /opt/ros/humble/setup.bash && "
            f"source {VISION_WS}/install/local_setup.bash && "
            f"exec ros2 launch px4_vision_offboard vision_modes.launch.py "
            f"camera_source:={cam_src} target_alt_m:={float(targetAlt):.2f} save_map_path:={ply_out}"
        )
        # Clean environment so ~/.bashrc underlays (like px4_ros2_ws) cannot shadow px4_vision_ws
        clean_env = {
            "HOME": os.environ.get("HOME", ""),
            "USER": os.environ.get("USER", ""),
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "ROS_DOMAIN_ID": os.environ.get("ROS_DOMAIN_ID", "0"),
            "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION": "python",
            "DISPLAY": os.environ.get("DISPLAY", ":0"),
            "PX4_VISION_WS": str(VISION_WS),
        }
        for key in ("GZ_PARTITION", "GZ_IP", "GZ_RELAY", "ROS_LOCALHOST_ONLY"):
            if key in os.environ:
                clean_env[key] = os.environ[key]
        with open("/tmp/gcs_vision_ros2.log", "w") as log_file:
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
        if self._stack_running:
            self._stack_running = False
            self.stackChanged.emit()

    def shutdown(self) -> None:
        self._stop.set()
        self._poll_timer.stop()
        self.stopStack()
        try:
            self._rx_sock.close()
        except OSError:
            pass
        try:
            self._tx_sock.close()
        except OSError:
            pass
