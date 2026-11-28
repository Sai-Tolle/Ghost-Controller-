"""CameraController: the HUD's view of backend/mavlink/camera.py.

`available` stays false until a camera on the vehicle answers the MAVLink
camera protocol, so every camera / thermal control in QML is hidden on
vehicles without one. Capabilities (photo, video, zoom) come from the camera's
own CAMERA_INFORMATION; temperatures only from CAMERA_THERMAL_RANGE.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Property, QTimer, Signal, Slot

_EMPTY = {
    "available": False, "component": 0, "name": "", "can_photo": False, "can_video": False,
    "can_zoom": False, "recording": False, "images": 0, "zoom": None,
    "thermal_stream": False, "thermal": None, "cameras": [], "streams": [], "version": 0,
}


class CameraController(QObject):
    changed = Signal()

    def __init__(self, runtime=None, poll_ms: int = 500) -> None:
        super().__init__()
        self._runtime = runtime
        self._cam = getattr(runtime, "camera", None)
        self._state = dict(_EMPTY)
        self._timer = QTimer(self)
        self._timer.setInterval(poll_ms)
        self._timer.timeout.connect(self._tick)
        if self._cam is not None:
            self._timer.start()

    # ---- polling -----------------------------------------------------------

    def _tick(self) -> None:
        cam = self._cam
        if cam is None:
            return
        conn = getattr(self._runtime, "mav_conn", None)
        if conn is not None and getattr(conn, "connected", False) and cam.wants_info():
            # Cheap: a no-op once a camera answered or after a few tries.
            threading.Thread(target=cam.poll, daemon=True, name="camera-poll").start()
        snap = cam.snapshot()
        if snap != self._state:
            self._state = snap
            self.changed.emit()

    def _run(self, name: str, fn) -> None:
        """Send off the GUI thread; feedback through the normal action toast."""
        def run() -> None:
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                result = {"error": str(exc)}
            publish = getattr(self._runtime, "_publish_result", None)
            if publish is not None:
                publish(name, result)
        threading.Thread(target=run, daemon=True, name=f"camera-{name}").start()

    # ---- QML API -----------------------------------------------------------

    @Property(bool, notify=changed)
    def available(self) -> bool:
        return bool(self._state["available"])

    @Property(str, notify=changed)
    def name(self) -> str:
        return self._state["name"] or "Camera"

    @Property(bool, notify=changed)
    def canPhoto(self) -> bool:  # noqa: N802
        return bool(self._state["can_photo"])

    @Property(bool, notify=changed)
    def canVideo(self) -> bool:  # noqa: N802
        return bool(self._state["can_video"])

    @Property(bool, notify=changed)
    def canZoom(self) -> bool:  # noqa: N802
        return bool(self._state["can_zoom"])

    @Property(bool, notify=changed)
    def recording(self) -> bool:
        return bool(self._state["recording"])

    @Property(int, notify=changed)
    def imageCount(self) -> int:  # noqa: N802
        return int(self._state["images"])

    @Property(float, notify=changed)
    def zoom(self) -> float:
        """0..100 %, or -1 when the camera has not reported a zoom level."""
        z = self._state["zoom"]
        return -1.0 if z is None else float(z)

    @Property(bool, notify=changed)
    def thermalStream(self) -> bool:  # noqa: N802
        """The camera advertises a thermal stream (VIDEO_STREAM_INFORMATION)
        or publishes thermal readings."""
        return bool(self._state["thermal_stream"])

    @Property(bool, notify=changed)
    def radiometric(self) -> bool:
        """Live temperatures are available (fresh CAMERA_THERMAL_RANGE)."""
        t = self._state["thermal"]
        return bool(t) and t.get("max") is not None and t.get("min") is not None

    @Property("QVariantMap", notify=changed)
    def thermal(self) -> dict:
        """{max, min, max_x, max_y, min_x, min_y} in °C / normalised 0..1
        image coordinates; empty when no fresh radiometric reading."""
        t = self._state["thermal"]
        return {k: v for k, v in t.items() if v is not None} if t else {}

    @Slot()
    def takePhoto(self) -> None:  # noqa: N802
        if self._cam is not None:
            self._run("PHOTO", self._cam.take_photo)

    @Slot()
    def toggleRecording(self) -> None:  # noqa: N802
        if self._cam is not None:
            want = not self.recording
            self._run("VIDEO", lambda: self._cam.set_recording(want))

    @Slot(float)
    def setZoom(self, percent: float) -> None:  # noqa: N802
        if self._cam is not None:
            self._run("ZOOM", lambda: self._cam.set_zoom(percent))

    @Property(int, notify=changed)
    def activeComponent(self) -> int:  # noqa: N802
        return int(self._state.get("component") or 0)

    @Property("QVariantList", notify=changed)
    def cameras(self) -> list:
        return list(self._state.get("cameras") or [])

    @Property("QVariantList", notify=changed)
    def streams(self) -> list:
        return list(self._state.get("streams") or [])

    @Slot(int)
    def selectCamera(self, comp_id: int) -> None:  # noqa: N802
        if self._cam is not None:
            res = self._cam.select_camera(comp_id)
            snap = self._cam.snapshot()
            self._state = snap
            self.changed.emit()
            publish = getattr(self._runtime, "_publish_result", None)
            if publish is not None:
                publish("CAMERA", res)

    @Slot(int, int, result="QVariantMap")
    def selectStream(self, comp_id: int, stream_id: int) -> dict:  # noqa: N802
        if self._cam is None:
            return {}
        res = self._cam.select_stream(comp_id, stream_id)
        snap = self._cam.snapshot()
        self._state = snap
        self.changed.emit()
        return res
