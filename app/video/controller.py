"""VideoController — the single seam between video acquisition and QML.

Owns a VideoWorker thread plus a FrameHub; a QTimer (default 30 Hz) copies
the newest BGR frame into a QImage and repaints the bound QML item. Status
(state/label/fps) updates like the web HUD's video panel; all source
selection mirrors the backend's mode semantics (auto probe order
udp_rtp → rtsp → mjpeg → webcam, custom-URL-first within each family).
USB capture devices (analog receivers, HDMI capture cards) are listed on a
background thread because finding them can mean opening each one.

QML API:
    readonly frame        QImage (valid while hasFrame)
    readonly hasFrame     bool
    readonly state        "idle"|"connecting"|"live"|"error"
    readonly label        human status ("LIVE · udp_rtp:5600", errors, ...)
    readonly sourceLabel  configured source ("auto", "udp_rtp:5600", ...)
    readonly fps          measured frames per second
    readonly captureDevices  [{id, label}] of USB capture devices
    readonly captureDevice   selected capture device id
    Slots: setMode(mode), setCustomUrl(mode, url) → bool, forceReconnect(),
           scanCaptureDevices()
"""
from __future__ import annotations

import os
import re
import threading
import time
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Property, QTimer, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickImageProvider

from app.video.config import DEFAULT_RTP_PORT, MODES, UDP_MODES, VideoConfig
from app.video.devices import list_capture_devices
from app.video import thermal as _thermal
from app.bridge.settings import app_settings
from app.video.worker import URL_SCHEMES, FrameHub, VideoWorker, redact_url

class VideoImageProvider(QQuickImageProvider):
    """Serves the newest frame as image://video/<seq> or image://video_pip/<seq>."""

    def __init__(self, controller: "VideoController", attr: str = "_image") -> None:
        super().__init__(QQuickImageProvider.Image)
        self._controller = controller
        self._attr = attr

    def requestImage(self, id: str, size, requestedSize):  # noqa: N802
        # PySide6 wants ONLY the QImage here — returning a tuple makes every
        # fetch fail ("Invalid return value ... got tuple"), so the panel
        # would never paint. Size is reported via the passed-in `size` object.
        img = getattr(self._controller, self._attr)
        if img.isNull():
            if size is not None:
                size.setWidth(0)
                size.setHeight(0)
            return QImage()
        if size is not None:
            size.setWidth(img.width())
            size.setHeight(img.height())
        return img.copy()


class VideoController(QObject):
    frameChanged = Signal()
    statusChanged = Signal()
    pipFrameChanged = Signal()
    pipStatusChanged = Signal()
    devicesChanged = Signal()
    _devicesFound = Signal("QVariantList")  # scan thread → GUI thread

    def __init__(self, parent=None, data_lake=None) -> None:
        super().__init__(parent)
        self._config = VideoConfig()
        self._lake = data_lake
        self._hub = FrameHub()
        self._worker = VideoWorker(self._hub)
        self._image = QImage()
        self._frame_seq = 0  # bumped per rendered frame (image://video/<seq>)
        self._provider = VideoImageProvider(self, "_image")
        self._pip_hub = FrameHub()
        self._pip_worker = VideoWorker(self._pip_hub)
        self._pip_thread: threading.Thread | None = None
        self._pip_image = QImage()
        self._pip_seq = 0
        self._pip_has_frame = False
        self._pip_provider = VideoImageProvider(self, "_pip_image")
        self._pip_mode = "off"
        self._pip_url = ""
        self._pip_label = ""
        self._has_frame = False
        self._state = "idle"
        self._label = ""
        self._fps = 0.0
        self._resolution = ""  # "1280x720" from the last frame
        self._seen_frames = 0  # hub count at last fps sample
        self._last_fps_ts = time.monotonic()
        self._devices: list[dict] = []
        self._scanning = False
        self._devicesFound.connect(self._on_devices_found)
        # Thermal / IR enhancement (GCS-side). Off by default; persisted.
        st = app_settings()
        pal = str(st.value("video/thermalPalette", "off"))
        self._palette = pal if pal in _thermal.PALETTE_IDS else "off"
        ir = str(st.value("video/irMode", "off"))
        self._ir_mode = ir if ir in _thermal.IR_MODE_IDS else "off"
        try:
            iso = int(st.value("video/isotherm", -1))
        except (TypeError, ValueError):
            iso = -1
        self._isotherm = iso if 0 <= iso <= 255 else -1
        saved_pip = str(st.value("video/pipMode", "off"))
        saved_pip_url = str(st.value("video/pipUrl", ""))

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 Hz paint tick
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        self._fps_timer = QTimer(self)
        self._fps_timer.setInterval(1000)
        self._fps_timer.timeout.connect(self._measure_fps)
        self._fps_timer.start()

        self._thread = threading.Thread(target=self._worker._loop, name="gh-video", daemon=True)
        self._thread.start()
        self._apply_mode(self._config.get_mode())
        if saved_pip != "off" and saved_pip in MODES:
            self.setPipSource(saved_pip, saved_pip_url)

    # ---- QML properties ---------------------------------------------------

    @Property(int, notify=frameChanged)
    def frameSeq(self) -> int:  # noqa: N802
        """Frame counter — QML Image sources use image://video/<frameSeq>."""
        return self._frame_seq

    @Property(QImage, notify=frameChanged)
    def frame(self) -> QImage:  # noqa: N802
        return self._image

    @Property(bool, notify=frameChanged)
    def hasFrame(self) -> bool:  # noqa: N802
        return self._has_frame

    @Property(str, notify=statusChanged)
    def state(self) -> str:  # noqa: N802
        return self._state

    @Property(str, notify=statusChanged)
    def label(self) -> str:  # noqa: N802
        return self._label

    @Property(str, notify=statusChanged)
    def sourceLabel(self) -> str:  # noqa: N802
        mode = self._config.get_mode()
        if mode in UDP_MODES:
            return f"{mode}:{self._config.get_custom_url(mode) or self._config.default_url(mode)}"
        url = self._config.get_custom_url(mode)
        if url:
            return f"{mode}:{redact_url(url)}"     # never paint camera passwords on the HUD
        if mode == "webcam":
            return f"webcam:{self._config.default_url('webcam')}"
        return mode

    @Property(float, notify=statusChanged)
    def fps(self) -> float:  # noqa: N802
        return round(self._fps, 1)

    @Property(str, notify=frameChanged)
    def resolution(self) -> str:  # noqa: N802
        """Last frame size as "WxH" (empty until the first frame)."""
        return self._resolution

    @Property(str, constant=True)
    def rtpPort(self) -> str:  # noqa: N802
        return str(os.environ.get("GH_VIDEO_RTP_PORT", DEFAULT_RTP_PORT))

    @Property("QVariantMap", notify=statusChanged)
    def customUrls(self) -> dict:  # noqa: N802
        """{mode: url} — bindable. The old customUrl() slot was evaluated once
        per delegate, so the URL badge and clear button never updated after SET."""
        return {m: redact_url(self._config.get_custom_url(m)) for m in UDP_MODES + ("rtsp", "mjpeg", "url")}

    @Property("QVariantList", constant=True)
    def modeHints(self) -> list:  # noqa: N802
        return [
            {"mode": "auto", "label": "Automatic", "hint": "Detects H.264 / H.265 RTP or MPEG-TS on UDP 5600"},
            {"mode": "udp_rtp", "label": "RTP H.264", "hint": "PX4 SITL / drone H.264 on UDP 5600"},
            {"mode": "udp_h265", "label": "RTP H.265", "hint": "Digital FPV link H.265 on UDP 5600"},
            {"mode": "udp_ts", "label": "MPEG-TS", "hint": "IP radio encoder MPEG-TS on UDP 5000"},
            {"mode": "rtsp", "label": "RTSP", "hint": "rtsp://127.0.0.1:8554 or custom URL"},
            {"mode": "mjpeg", "label": "MJPEG", "hint": "http://192.168.4.1/vision or custom URL"},
            {"mode": "url", "label": "Stream URL", "hint": "Any rtsp, rtmp, srt, udp, rtp or http stream"},
            {"mode": "webcam", "label": "USB / HDMI Capture", "hint": "Analog receiver or HDMI through a USB capture device"},
        ]

    @Property("QVariantList", notify=devicesChanged)
    def captureDevices(self) -> list:  # noqa: N802
        return list(self._devices)

    @Property(bool, notify=devicesChanged)
    def scanningDevices(self) -> bool:  # noqa: N802
        return self._scanning

    @Property(str, notify=statusChanged)
    def captureDevice(self) -> str:  # noqa: N802
        return self._config.get_custom_url("webcam") or self._config.default_url("webcam")

    # ---- thermal colouring -------------------------------------------------

    @Property("QVariantList", constant=True)
    def thermalPalettes(self) -> list:  # noqa: N802
        return [dict(p, gradient=_thermal.palette_gradient(p["id"])) for p in _thermal.PALETTES]

    @Property(str, notify=statusChanged)
    def thermalPalette(self) -> str:  # noqa: N802
        """"off" or a palette id; anything else means the stream is treated
        as grayscale thermal and coloured here."""
        return self._palette

    @Property(bool, notify=statusChanged)
    def thermal(self) -> bool:
        return self._palette != "off"

    @Property(int, notify=statusChanged)
    def isotherm(self) -> int:
        """Isotherm threshold 0..255 (relative brightness), -1 = off."""
        return self._isotherm

    @Slot(str)
    def setThermalPalette(self, palette: str) -> None:  # noqa: N802
        if palette not in _thermal.PALETTE_IDS or palette == self._palette:
            return
        self._palette = palette
        app_settings().setValue("video/thermalPalette", palette)
        self.statusChanged.emit()

    @Slot(int)
    def setIsotherm(self, level: int) -> None:  # noqa: N802
        level = int(level)
        level = level if 0 <= level <= 255 else -1
        if level == self._isotherm:
            return
        self._isotherm = level
        app_settings().setValue("video/isotherm", level)
        self.statusChanged.emit()

    @Property("QVariantList", constant=True)
    def irModes(self) -> list:  # noqa: N802
        return [dict(m) for m in _thermal.IR_MODES]

    @Property(str, notify=statusChanged)
    def irMode(self) -> str:  # noqa: N802
        return self._ir_mode

    @Slot(str)
    def setIrMode(self, mode: str) -> None:  # noqa: N802
        if mode not in _thermal.IR_MODE_IDS or mode == self._ir_mode:
            return
        self._ir_mode = mode
        app_settings().setValue("video/irMode", mode)
        self.statusChanged.emit()

    # ---- secondary PiP stream & MAVLink URI helpers -----------------------

    @Property(bool, notify=pipStatusChanged)
    def pipEnabled(self) -> bool:  # noqa: N802
        return self._pip_mode != "off"

    @Property(bool, notify=pipFrameChanged)
    def pipHasFrame(self) -> bool:  # noqa: N802
        return self._pip_has_frame

    @Property(int, notify=pipFrameChanged)
    def pipFrameSeq(self) -> int:  # noqa: N802
        return self._pip_seq

    @Property(str, notify=pipStatusChanged)
    def pipMode(self) -> str:  # noqa: N802
        return self._pip_mode

    @Property(str, notify=pipStatusChanged)
    def pipUrl(self) -> str:  # noqa: N802
        return redact_url(self._pip_url)

    @Property(str, notify=pipStatusChanged)
    def pipLabel(self) -> str:  # noqa: N802
        return self._pip_label

    @Slot(result=QQuickImageProvider)
    def pipProvider(self) -> QQuickImageProvider:  # noqa: N802
        return self._pip_provider

    @Slot(str, result=bool)
    def applyStreamUri(self, uri: str) -> bool:  # noqa: N802
        """Switch primary video to a MAVLink VIDEO_STREAM_INFORMATION URI."""
        u = str(uri or "").strip()
        if not u:
            return False
        low = u.lower()
        if low.startswith(("rtsp://", "rtsps://")):
            mode, detail = "rtsp", u
        elif low.startswith(("http://", "https://")):
            mode, detail = "mjpeg", u
        else:
            mode, detail = "url", u
        if not self.setCustomUrl(mode, detail):
            return False
        self.setMode(mode)
        return True

    @Slot(str, str)
    def setPipSource(self, mode: str, url: str = "") -> None:  # noqa: N802
        m = str(mode or "off").strip()
        u = str(url or "").strip()
        if m == "off" or m not in MODES:
            self._pip_mode = "off"
            self._pip_url = ""
            self._pip_label = ""
            self._pip_has_frame = False
            self._pip_image = QImage()
            self._pip_worker.stop()
            app_settings().setValue("video/pipMode", "off")
            app_settings().setValue("video/pipUrl", "")
            self.pipFrameChanged.emit()
            self.pipStatusChanged.emit()
            return
        self._pip_mode = m
        self._pip_url = u
        app_settings().setValue("video/pipMode", m)
        app_settings().setValue("video/pipUrl", u)
        if self._pip_thread is None or not self._pip_thread.is_alive():
            self._pip_thread = threading.Thread(target=self._pip_worker._loop, name="gh-video-pip", daemon=True)
            self._pip_thread.start()
        detail, spec, lbl = self._build_worker_spec(m, u)
        self._pip_worker.detail = detail
        self._pip_worker.start(spec)
        self._pip_label = f"PiP · {redact_url(detail) if detail else m}"
        self.pipStatusChanged.emit()

    @Slot()
    def swapStreams(self) -> None:  # noqa: N802
        """Swap primary and PiP video sources in one tap."""
        if self._pip_mode == "off":
            return
        old_pri_mode = self._config.get_mode()
        old_pri_url = self._config.get_custom_url(old_pri_mode)
        new_pri_mode, new_pri_url = self._pip_mode, self._pip_url
        if new_pri_url:
            self._config.set_custom_url(new_pri_mode, new_pri_url)
        self.setMode(new_pri_mode)
        self.setPipSource(old_pri_mode, old_pri_url)

    @Slot(str, result=str)
    def customUrl(self, mode: str) -> str:  # noqa: N802
        return self._config.get_custom_url(mode)

    @Slot(str, result=str)
    def defaultUrl(self, mode: str) -> str:  # noqa: N802
        return self._config.default_url(mode)

    @Slot(result=QQuickImageProvider)
    def provider(self) -> QQuickImageProvider:  # noqa: N802
        return self._provider

    # ---- QML slots --------------------------------------------------------

    @Slot(str)
    def setMode(self, mode: str) -> None:  # noqa: N802
        if mode not in MODES:
            return
        self._apply_mode(mode)

    @Slot(str, str, result=bool)
    def setCustomUrl(self, mode: str, url: str) -> bool:  # noqa: N802
        if mode not in MODES:
            return False
        url = url.strip()
        if len(url) > 2048 or any(ord(ch) < 0x20 for ch in url):
            self._label = f"{mode}: invalid URL"
            self._state = "error"
            self.statusChanged.emit()
            return False
        if mode in UDP_MODES and url and not (url.isdecimal() and 1 <= int(url) <= 65535):
            self._label = f"{mode}: UDP port must be 1–65535"
            self._state = "error"
            self.statusChanged.emit()
            return False
        if mode == "url" and url and urlsplit(url).scheme.lower() not in URL_SCHEMES:
            self._label = "url: must start with " + ", ".join(s + "://" for s in URL_SCHEMES[:6]) + " …"
            self._state = "error"
            self.statusChanged.emit()
            return False
        if mode == "webcam" and url and not re.fullmatch(r"\d+|/dev/video\d+", url):
            self._label = "capture: device must be a number or /dev/videoN"
            self._state = "error"
            self.statusChanged.emit()
            return False
        if mode in ("rtsp", "mjpeg") and url:
            ok = url.lower().startswith("rtsp://") if mode == "rtsp" else url.lower().startswith(("http://", "https://"))
            if not ok:
                self._label = f"{mode}: URL must start with " + ("rtsp://" if mode == "rtsp" else "http:// or https://")
                self._state = "error"
                self.statusChanged.emit()
                return False
        self._config.set_custom_url(mode, url)
        self.statusChanged.emit()
        if mode == self._config.get_mode():
            self._restart()
        return True

    @Slot()
    def forceReconnect(self) -> None:  # noqa: N802
        self._restart()

    @Slot()
    def scanCaptureDevices(self) -> None:  # noqa: N802
        if self._scanning:
            return
        self._scanning = True
        self.devicesChanged.emit()
        selected = self.captureDevice

        def scan() -> None:
            try:
                found = list_capture_devices(selected)
            except Exception:  # noqa: BLE001 — a failed scan is just an empty list
                found = []
            self._devicesFound.emit(found)

        threading.Thread(target=scan, name="gh-video-scan", daemon=True).start()

    @Slot("QVariantList")
    def _on_devices_found(self, devices: list) -> None:
        self._devices = list(devices)
        self._scanning = False
        self.devicesChanged.emit()

    # ---- internals ---------------------------------------------------------

    def _apply_mode(self, mode: str) -> None:
        self._config.set_mode(mode)
        self.statusChanged.emit()
        self._restart()
        if mode == "webcam":
            self.scanCaptureDevices()

    def _build_worker_spec(self, mode: str, url: str) -> tuple[str, dict, str]:
        if mode == "auto":
            try:
                port = int(url or DEFAULT_RTP_PORT)
            except ValueError:
                port = DEFAULT_RTP_PORT
            return str(port), {"kind": "udp_auto", "port": port}, f"auto · listening UDP {port} — no stream yet"
        if mode in UDP_MODES:
            default_port = self._config.default_url(mode)
            try:
                detail = str(int(url or default_port))
            except ValueError:
                detail = default_port
            return detail, {"kind": mode, "port": int(detail)}, f"connecting · {mode}"
        if mode == "url":
            return url, {"kind": "url"}, f"connecting · {mode}"
        if mode == "test":
            return "", {"kind": "test"}, f"connecting · {mode}"
        if mode == "mjpeg":
            detail = url or self._config.default_url("mjpeg")
            return detail, {"kind": "mjpeg", "url": detail}, f"connecting · {mode}"
        if mode == "rtsp":
            detail = url or self._config.default_url("rtsp")
            return detail, {"kind": "rtsp", "url": detail}, f"connecting · {mode}"
        if mode == "webcam":
            detail = (url or self._config.default_url("webcam")).strip()
            try:
                detail = str(int(detail))
            except ValueError:
                pass
            return detail, {"kind": "webcam", "index": detail}, f"connecting · {mode}"
        return "", {"kind": "test"}, f"connecting · {mode}"

    def _restart(self) -> None:
        """Resolve the configured mode into a worker spec (source_detector
        semantics: custom URL first, family defaults second)."""
        if not self._thread.is_alive():
            self._thread = threading.Thread(target=self._worker._loop, name="gh-video", daemon=True)
            self._thread.start()
        self._hub.last_error = None
        mode = self._config.get_mode()
        url = self._config.get_custom_url(mode)
        detail, spec, lbl = self._build_worker_spec(mode, url)
        self._worker.detail = detail
        self._worker.start(spec)
        self._state = "connecting"
        self._label = lbl
        self.statusChanged.emit()

    def _tick(self) -> None:
        frame = self._hub.latest(max_age=1.0)
        if frame is not None:
            if self._palette != "off":
                frame = _thermal.colorize(frame, self._palette,
                                          self._isotherm if self._isotherm >= 0 else None)
            elif self._ir_mode != "off":
                frame = _thermal.enhance_ir(frame, self._ir_mode)
            h, w = frame.shape[:2]
            self._image = QImage(frame.data, w, h, 3 * w, QImage.Format_BGR888).copy()
            self._has_frame = True
            resolution = f"{w}x{h}"
            self._frame_seq += 1
            if resolution != self._resolution:
                self._resolution = resolution
                self.statusChanged.emit()
            self.frameChanged.emit()
            if self._state != "live":
                self._state = "live"
                detected = self._worker.detected
                self._label = f"LIVE · {self.sourceLabel}" + (f" ({detected})" if detected else "")
                self.statusChanged.emit()
        else:
            if self._has_frame:
                self._has_frame = False
                self.frameChanged.emit()
            if self._state == "live":
                self._state = "connecting"
                self._label = "signal lost — waiting for frames"
                self.statusChanged.emit()
            elif self._state == "connecting" and self._hub.last_error:
                self._state = "error"
                self._label = self._hub.last_error
                self.statusChanged.emit()

        if self._pip_mode != "off":
            pip_frame = self._pip_hub.latest(max_age=1.0)
            if pip_frame is not None:
                ph, pw = pip_frame.shape[:2]
                self._pip_image = QImage(pip_frame.data, pw, ph, 3 * pw, QImage.Format_BGR888).copy()
                self._pip_has_frame = True
                self._pip_seq += 1
                self.pipFrameChanged.emit()
            elif self._pip_has_frame:
                self._pip_has_frame = False
                self.pipFrameChanged.emit()

    def _measure_fps(self) -> None:
        now = time.monotonic()
        total = self._hub.frames
        elapsed = now - self._last_fps_ts
        if elapsed <= 0:
            return
        delta = total - self._seen_frames
        self._seen_frames = total
        self._last_fps_ts = now
        self._fps = delta / elapsed
        if self._state == "live":
            self.statusChanged.emit()
        if self._lake is not None:
            self._lake.set("video/fps", round(self._fps, 1))
            self._lake.set("video/state", self._state)

    # ---- shutdown ----------------------------------------------------------

    def shutdown(self) -> None:
        self._timer.stop()
        self._fps_timer.stop()
        self._worker.stop()
        self._pip_worker.stop()
