"""MAVLink camera protocol: discovery, capture, zoom and thermal readings.

Works with any camera (or gimbal-camera) that implements the standard MAVLink
camera protocol — on the vehicle's companion computer, as a MAVLink-native
payload (SIYI, Topotek, Gremsy and others via their MAVLink bridges), or the
autopilot's own camera driver (ArduPilot CAM / MNT, PX4 camera trigger).

Nothing is assumed: every control the UI offers comes from the camera's own
CAMERA_INFORMATION capability flags, and temperatures are shown only when the
camera publishes CAMERA_THERMAL_RANGE (a radiometric thermal camera). With no
camera on the link this module stays idle and the UI hides the camera tools.

The camera messages are MAVLink 2 only (ids > 255). pymavlink switches the
connection to MAVLink 2 by itself when the vehicle speaks it, so message types
are matched by NAME and command ids are literal numbers — the constants are
not present in the MAVLink 1 dialect the app starts with.
"""
from __future__ import annotations

import math
import threading
import time

MAV_CMD_REQUEST_MESSAGE = 512
MAV_CMD_SET_CAMERA_ZOOM = 531
MAV_CMD_SET_CAMERA_SOURCE = 534
MAV_CMD_IMAGE_START_CAPTURE = 2000
MAV_CMD_VIDEO_START_CAPTURE = 2500
MAV_CMD_VIDEO_STOP_CAPTURE = 2501
MAV_CMD_VIDEO_START_STREAMING = 2502
MAV_CMD_VIDEO_STOP_STREAMING = 2503
ZOOM_TYPE_STEP = 0
ZOOM_TYPE_CONTINUOUS = 1
ZOOM_TYPE_RANGE = 2

MSG_CAMERA_INFORMATION = 259
MSG_CAMERA_CAPTURE_STATUS = 262
MSG_VIDEO_STREAM_INFORMATION = 269
MSG_VIDEO_STREAM_STATUS = 270

CAP_CAPTURE_VIDEO = 1
CAP_CAPTURE_IMAGE = 2
CAP_HAS_BASIC_ZOOM = 64
CAP_HAS_VIDEO_STREAM = 256
VIDEO_STREAM_FLAG_THERMAL = 2

_STREAM_TYPE_NAMES = {
    0: "RTSP",
    1: "RTP",
    2: "MPEG-TS",
    3: "MJPEG",
}

THERMAL_STALE_S = 3.0          # thermal readings older than this are not shown
INFO_RETRY_S = 5.0
INFO_MAX_REQUESTS = 3


def _text(value) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "ignore")
    return str(value or "").rstrip("\x00").strip()


def _finite(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


class CameraManager:
    """State of the camera(s) on the current link. Thread-safe: messages
    arrive on the MAVLink reader thread, the UI reads `snapshot()`."""

    def __init__(self, mav_conn) -> None:
        self.mav_conn = mav_conn
        self._lock = threading.Lock()
        self.reset()

    # ---- session ----------------------------------------------------------

    def reset(self, _status=None) -> None:
        """Forget everything (new / lost link): the next vehicle may carry a
        different camera, or none."""
        with getattr(self, "_lock", threading.Lock()):
            self._cameras: dict[int, dict] = {}
            self._streams: dict[tuple[int, int], dict] = {}
            self._active_component = 0
            self._requests = 0
            self._last_request = 0.0
            self._version = getattr(self, "_version", 0) + 1

    def _ensure_cam_locked(self, comp_id: int) -> dict:
        cam = self._cameras.get(comp_id)
        if cam is None:
            cam = {
                "comp": comp_id,
                "vendor": "",
                "model": "",
                "flags": 0,
                "has_info": False,
                "recording": False,
                "images": 0,
                "zoom": None,
                "thermal_stream": False,
                "thermal": None,
                "thermal_ts": 0.0,
            }
            self._cameras[comp_id] = cam
        if not self._active_component:
            self._active_component = comp_id
        return cam

    @staticmethod
    def _cam_name(cam: dict) -> str:
        name = " ".join(p for p in (cam.get("vendor", ""), cam.get("model", "")) if p)
        return name or f"Camera {cam['comp']}"

    # ---- reader-thread entry ----------------------------------------------

    def handle_message(self, msg) -> bool:
        """Consume camera messages; returns True when `msg` was one."""
        mtype = msg.get_type()
        comp = int(msg.get_srcComponent() or 100)
        if mtype == "CAMERA_INFORMATION":
            flags = int(getattr(msg, "flags", 0) or 0)
            with self._lock:
                cam = self._ensure_cam_locked(comp)
                cam["vendor"] = _text(getattr(msg, "vendor_name", ""))
                cam["model"] = _text(getattr(msg, "model_name", ""))
                cam["flags"] = flags
                cam["has_info"] = True
                if not any(c.get("has_info") for c in self._cameras.values() if c["comp"] != comp):
                    self._active_component = comp
                self._version += 1
            return True
        if mtype == "CAMERA_CAPTURE_STATUS":
            with self._lock:
                cam = self._ensure_cam_locked(comp)
                cam["recording"] = int(getattr(msg, "video_status", 0) or 0) == 1
                cam["images"] = int(getattr(msg, "image_count", 0) or 0)
                self._version += 1
            return True
        if mtype == "CAMERA_IMAGE_CAPTURED":
            with self._lock:
                cam = self._ensure_cam_locked(comp)
                idx = getattr(msg, "image_index", None)
                if idx is not None and int(idx) > cam["images"]:
                    cam["images"] = int(idx)
                else:
                    cam["images"] += 1
                self._version += 1
            return True
        if mtype == "CAMERA_SETTINGS":
            zoom = _finite(getattr(msg, "zoomLevel", None))
            with self._lock:
                cam = self._ensure_cam_locked(comp)
                cam["zoom"] = None if zoom is None else max(0.0, min(100.0, zoom))
                self._version += 1
            return True
        if mtype in ("VIDEO_STREAM_INFORMATION", "VIDEO_STREAM_STATUS"):
            stream_id = int(getattr(msg, "stream_id", 1) or 1)
            flags = int(getattr(msg, "flags", 0) or 0)
            is_thermal = bool(flags & VIDEO_STREAM_FLAG_THERMAL)
            with self._lock:
                cam = self._ensure_cam_locked(comp)
                if is_thermal:
                    cam["thermal_stream"] = True
                key = (comp, stream_id)
                st = dict(self._streams.get(key) or {
                    "key": f"{comp}:{stream_id}",
                    "comp": comp,
                    "stream_id": stream_id,
                    "name": "",
                    "uri": "",
                    "type": "",
                    "thermal": False,
                    "width": 0,
                    "height": 0,
                    "fps": 0.0,
                })
                if mtype == "VIDEO_STREAM_INFORMATION":
                    st_name = _text(getattr(msg, "name", ""))
                    st_uri = _text(getattr(msg, "uri", ""))
                    raw_type = getattr(msg, "type", None)
                    st_type = _STREAM_TYPE_NAMES.get(int(raw_type), "") if raw_type is not None else ""
                    st["name"] = st_name or (f"Thermal {stream_id}" if is_thermal else f"Stream {stream_id}")
                    if st_uri:
                        st["uri"] = st_uri
                    if st_type:
                        st["type"] = st_type
                st["thermal"] = st["thermal"] or is_thermal
                w = int(getattr(msg, "resolution_h", 0) or 0)
                h = int(getattr(msg, "resolution_v", 0) or 0)
                fps = _finite(getattr(msg, "framerate", None))
                if w > 0 and h > 0:
                    st["width"], st["height"] = w, h
                if fps is not None and fps > 0:
                    st["fps"] = round(fps, 1)
                self._streams[key] = st
                self._version += 1
            return True
        if mtype == "CAMERA_THERMAL_RANGE":
            reading = {
                "max": _finite(getattr(msg, "max", None)),
                "min": _finite(getattr(msg, "min", None)),
                "max_x": _finite(getattr(msg, "max_point_x", None)),
                "max_y": _finite(getattr(msg, "max_point_y", None)),
                "min_x": _finite(getattr(msg, "min_point_x", None)),
                "min_y": _finite(getattr(msg, "min_point_y", None)),
            }
            with self._lock:
                cam = self._ensure_cam_locked(comp)
                cam["thermal"] = reading
                cam["thermal_ts"] = time.monotonic()
                cam["thermal_stream"] = True
                self._version += 1
            return True
        return False

    # ---- UI side ----------------------------------------------------------

    def snapshot(self) -> dict:
        now = time.monotonic()
        with self._lock:
            cam = self._cameras.get(self._active_component)
            if cam is None and self._cameras:
                cam = self._cameras[min(self._cameras)]
            cameras_list = [
                {
                    "comp": c["comp"],
                    "name": self._cam_name(c),
                    "can_photo": bool(c["flags"] & CAP_CAPTURE_IMAGE),
                    "can_video": bool(c["flags"] & CAP_CAPTURE_VIDEO),
                    "can_zoom": bool(c["flags"] & CAP_HAS_BASIC_ZOOM),
                    "thermal_stream": bool(c["thermal_stream"]),
                    "recording": bool(c["recording"]),
                }
                for _, c in sorted(self._cameras.items())
                if c.get("has_info") or c.get("thermal") is not None
            ]
            streams_list = [dict(v) for _, v in sorted(self._streams.items())]
            available = bool(cam and (cam.get("has_info") or cam.get("thermal") is not None))
            flags = cam["flags"] if cam else 0
            thermal = None
            if cam and cam["thermal"] and now - cam["thermal_ts"] <= THERMAL_STALE_S:
                thermal = dict(cam["thermal"])
            return {
                "available": available,
                "component": cam["comp"] if cam else 0,
                "name": self._cam_name(cam) if cam else "",
                "can_photo": bool(flags & CAP_CAPTURE_IMAGE),
                "can_video": bool(flags & CAP_CAPTURE_VIDEO),
                "can_zoom": bool(flags & CAP_HAS_BASIC_ZOOM),
                "recording": bool(cam["recording"]) if cam else False,
                "images": int(cam["images"]) if cam else 0,
                "zoom": cam["zoom"] if cam else None,
                "thermal_stream": bool(cam["thermal_stream"]) if cam else False,
                "thermal": thermal,
                "cameras": cameras_list,
                "streams": streams_list,
                "version": self._version,
            }

    def wants_info(self) -> bool:
        """True while discovery is still worth a request (cheap check)."""
        with self._lock:
            has_any = any(c.get("has_info") for c in self._cameras.values())
            return (not has_any and self._requests < INFO_MAX_REQUESTS
                    and time.monotonic() - self._last_request >= INFO_RETRY_S)

    def poll(self) -> None:
        """Ask the vehicle for CAMERA_INFORMATION & VIDEO_STREAM_INFORMATION."""
        if self.mav_conn.get_master() is None:
            return
        with self._lock:
            has_any = any(c.get("has_info") for c in self._cameras.values())
            if has_any or self._requests >= INFO_MAX_REQUESTS:
                return
            now = time.monotonic()
            if now - self._last_request < INFO_RETRY_S:
                return
            self._requests += 1
            self._last_request = now
        # target component 0 = every component on the vehicle answers
        self._command(MAV_CMD_REQUEST_MESSAGE, MSG_CAMERA_INFORMATION, component=0)
        self._command(MAV_CMD_REQUEST_MESSAGE, MSG_VIDEO_STREAM_INFORMATION, component=0)

    def select_camera(self, comp_id: int) -> dict:
        comp_id = int(comp_id)
        with self._lock:
            if comp_id not in self._cameras:
                return {"error": f"Unknown camera component {comp_id}"}
            self._active_component = comp_id
            name = self._cam_name(self._cameras[comp_id])
            self._version += 1
        return {"status": f"Active camera: {name}", "component": comp_id}

    def select_stream(self, comp_id: int, stream_id: int) -> dict:
        key = (int(comp_id), int(stream_id))
        with self._lock:
            st = self._streams.get(key)
            if st is None:
                return {"error": f"Stream {comp_id}:{stream_id} not found"}
            if int(comp_id) in self._cameras:
                self._active_component = int(comp_id)
            st_copy = dict(st)
            self._version += 1
        self._command(MAV_CMD_SET_CAMERA_SOURCE, 0, int(stream_id), component=int(comp_id))
        return {"status": f"Stream: {st_copy['name']}", **st_copy}

    def take_photo(self) -> dict:
        snap = self.snapshot()
        if not snap["can_photo"]:
            return {"error": "Camera cannot take photos"}
        return self._command(MAV_CMD_IMAGE_START_CAPTURE, 0, 0, 1, 0,
                             component=snap["component"] or 100, status="Photo requested")

    def set_recording(self, on: bool) -> dict:
        snap = self.snapshot()
        if not snap["can_video"]:
            return {"error": "Camera cannot record video"}
        comp = snap["component"] or 100
        if on:
            result = self._command(MAV_CMD_VIDEO_START_CAPTURE, 0, 0, component=comp, status="Recording started")
        else:
            result = self._command(MAV_CMD_VIDEO_STOP_CAPTURE, 0, component=comp, status="Recording stopped")
        if "error" not in result:
            with self._lock:
                if comp in self._cameras:
                    self._cameras[comp]["recording"] = bool(on)
                self._version += 1
        return result

    def set_zoom(self, percent: float) -> dict:
        snap = self.snapshot()
        if not snap["can_zoom"]:
            return {"error": "Camera has no zoom"}
        pct = _finite(percent)
        if pct is None:
            return {"error": "Invalid zoom"}
        pct = max(0.0, min(100.0, pct))
        comp = snap["component"] or 100
        result = self._command(MAV_CMD_SET_CAMERA_ZOOM, ZOOM_TYPE_RANGE, pct, component=comp, status=f"Zoom {pct:.0f}%")
        if "error" not in result:
            with self._lock:
                if comp in self._cameras:
                    self._cameras[comp]["zoom"] = pct
                self._version += 1
        return result

    # ---- internals ---------------------------------------------------------

    def _command(self, command: int, *params, component=None, status="Sent") -> dict:
        master = self.mav_conn.get_master()
        if master is None:
            return {"error": "No vehicle link"}
        p = [float(v) for v in params] + [0.0] * (7 - len(params))
        with self._lock:
            comp = self._active_component if component is None else component
        if component is None and not comp:
            comp = 100                       # MAV_COMP_ID_CAMERA
        ok = self.mav_conn.send_mavlink("command_long_send", master.target_system, int(comp),
                                        int(command), 0, *p[:7])
        return {"status": status} if ok else {"error": "Send failed"}
