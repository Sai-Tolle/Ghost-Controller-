#!/usr/bin/env python3
"""Gazebo Harmonic -> Ghost Controller HTTP MJPEG camera bridge.

Subscribes to one or more Gazebo `gz.msgs.Image` topics (EO/RGB, Depth, or
Thermal) via `gz.transport13` and serves each as a low-latency HTTP MJPEG
stream (`http://127.0.0.1:<port>/stream.mjpg`) compatible with
`VideoController.setSource("http", ...)` and `VideoController.setPipSource("http", ...)`.

Usage:
    PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python python3 tools/gz_camera_bridge.py \
        --stream /world/baylands/model/x500_mono_cam_0/link/camera_link/sensor/imager/image:8081
"""
from __future__ import annotations

import argparse
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import cv2
import numpy as np
from gz.msgs10.image_pb2 import Image
from gz.transport13 import Node

# Gazebo PixelFormatType enum values
_FMT_L_INT8 = 1
_FMT_L_INT16 = 2
_FMT_RGB_INT8 = 3
_FMT_RGBA_INT8 = 4
_FMT_BGR_INT8 = 8
_FMT_R_FLOAT32 = 16


def _image_to_bgr(msg: Image) -> np.ndarray | None:
    """Convert a Gazebo Image protobuf message to an OpenCV BGR uint8 frame."""
    w, h, fmt = int(msg.width), int(msg.height), int(msg.pixel_format_type)
    if w <= 0 or h <= 0 or not msg.data:
        return None
    buf = msg.data
    if fmt == _FMT_RGB_INT8:
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3))
        return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    if fmt == _FMT_BGR_INT8:
        return np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3)).copy()
    if fmt == _FMT_RGBA_INT8:
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4))
        return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    if fmt == _FMT_L_INT8:
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w))
        return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    if fmt == _FMT_L_INT16:
        arr = np.frombuffer(buf, dtype=np.uint16).reshape((h, w)).astype(np.float32)
        lo, hi = float(np.min(arr)), float(np.max(arr))
        if hi > lo:
            norm = ((arr - lo) / (hi - lo) * 255.0).clip(0, 255).astype(np.uint8)
        else:
            norm = np.zeros((h, w), dtype=np.uint8)
        return cv2.cvtColor(norm, cv2.COLOR_GRAY2BGR)
    if fmt == _FMT_R_FLOAT32:
        arr = np.frombuffer(buf, dtype=np.float32).reshape((h, w))
        finite = np.nan_to_num(arr, nan=12.0, posinf=12.0, neginf=0.0)
        # Map 0.2m..12.0m depth -> bright-near / dark-far 8-bit grayscale
        norm = (1.0 - np.clip((finite - 0.2) / 11.8, 0.0, 1.0)) * 255.0
        return cv2.cvtColor(norm.astype(np.uint8), cv2.COLOR_GRAY2BGR)
    # Generic fallback for 3-channel byte payloads
    expected = w * h * 3
    if len(buf) == expected:
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3))
        return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    return None


class _FrameSlot:
    """Thread-safe latest-JPEG frame holder."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._jpeg: bytes | None = None
        self._seq = 0

    def update(self, jpeg: bytes) -> None:
        with self._cond:
            self._jpeg = jpeg
            self._seq += 1
            self._cond.notify_all()

    def wait_next(self, last_seq: int, timeout: float = 1.0) -> tuple[int, bytes | None]:
        with self._cond:
            if self._seq == last_seq:
                self._cond.wait(timeout)
            return self._seq, self._jpeg


def _serve_slot(slot: _FrameSlot, port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path not in ("/", "/stream.mjpg", "/stream.mjpeg"):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            seq = 0
            try:
                while True:
                    seq, jpg = slot.wait_next(seq, timeout=1.0)
                    if not jpg:
                        continue
                    self.wfile.write(
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpg)).encode()
                        + b"\r\n\r\n"
                        + jpg
                        + b"\r\n"
                    )
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def log_message(self, format: str, *args) -> None:
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main() -> None:
    parser = argparse.ArgumentParser(description="Bridge Gazebo camera topics to HTTP MJPEG.")
    parser.add_argument(
        "--stream",
        action="append",
        required=True,
        help="Mapping <gz_topic>:<port>, e.g. /world/.../image:8081",
    )
    parser.add_argument("--quality", type=int, default=85, help="JPEG quality 1..100")
    args = parser.parse_args()

    node = Node()
    servers: list[ThreadingHTTPServer] = []
    for spec in args.stream:
        topic, port_s = spec.rsplit(":", 1)
        port = int(port_s)
        slot = _FrameSlot()

        def _on_msg(msg: Image, s: _FrameSlot = slot) -> None:
            bgr = _image_to_bgr(msg)
            if bgr is None:
                return
            ok, enc = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, args.quality])
            if ok:
                s.update(enc.tobytes())

        if not node.subscribe(Image, topic, _on_msg):
            raise RuntimeError(f"Failed to subscribe to Gazebo topic: {topic}")
        servers.append(_serve_slot(slot, port))
        print(f"[gz_bridge] {topic} -> http://127.0.0.1:{port}/stream.mjpg", flush=True)

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        for srv in servers:
            srv.shutdown()


if __name__ == "__main__":
    main()
