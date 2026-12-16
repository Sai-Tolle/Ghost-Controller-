"""Pure-NumPy conversion between OpenCV BGR images and sensor_msgs/msg/Image (no cv_bridge/NumPy-1.x ABI issues)."""
from __future__ import annotations

import array
import numpy as np
from sensor_msgs.msg import Image


def bgr_to_imgmsg(bgr: np.ndarray, frame_id: str = "camera_link", stamp=None) -> Image:
    if not bgr.flags["C_CONTIGUOUS"]:
        bgr = np.ascontiguousarray(bgr)
    h, w = bgr.shape[:2]
    msg = Image()
    if stamp is not None:
        msg.header.stamp = stamp
    msg.header.frame_id = frame_id
    msg.height = int(h)
    msg.width = int(w)
    msg.encoding = "bgr8"
    msg.is_bigendian = 0
    msg.step = int(w * 3)
    buf = array.array("B")
    buf.frombytes(bgr.tobytes())
    msg.data = buf
    return msg


def imgmsg_to_bgr(msg: Image) -> np.ndarray:
    h = int(msg.height)
    w = int(msg.width)
    enc = (msg.encoding or "").lower()
    buf = np.frombuffer(msg.data, dtype=np.uint8)
    if enc in ("bgr8", "8uc3"):
        arr = buf.reshape((h, msg.step // 3 if msg.step else w, 3))[:, :w, :]
        return arr.copy()
    if enc == "rgb8":
        arr = buf.reshape((h, msg.step // 3 if msg.step else w, 3))[:, :w, :]
        return arr[:, :, ::-1].copy()
    if enc in ("bgra8", "rgba8"):
        arr = buf.reshape((h, msg.step // 4 if msg.step else w, 4))[:, :w, :]
        bgr = arr[:, :, :3] if enc == "bgra8" else arr[:, :, [2, 1, 0]]
        return bgr.copy()
    if enc in ("mono8", "8uc1"):
        arr = buf.reshape((h, msg.step if msg.step else w))[:, :w]
        return np.repeat(arr[:, :, None], 3, axis=2)
    raise ValueError(f"Unsupported Image encoding: {msg.encoding}")
