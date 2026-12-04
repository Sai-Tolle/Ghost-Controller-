"""ROS 2 camera bridge reading uncompressed Gazebo Harmonic images via gz.transport13."""
from __future__ import annotations

import os

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import json
import math
import threading
import time
import cv2
import numpy as np

try:
    import gz.msgs10.camera_info_pb2 as gz_caminfo_pb2
    import gz.msgs10.image_pb2 as gz_image_pb2
    import gz.transport13 as gz_transport
except ImportError:
    gz_caminfo_pb2 = None
    gz_image_pb2 = None
    gz_transport = None

try:
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
    from sensor_msgs.msg import CameraInfo, Image
    from std_msgs.msg import String
    from px4_vision_offboard.ros_image import bgr_to_imgmsg

    IMAGE_QOS = QoSProfile(
        reliability=ReliabilityPolicy.BEST_EFFORT,
        history=HistoryPolicy.KEEP_LAST,
        depth=1,
    )
    PROFILE_QOS = QoSProfile(
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.TRANSIENT_LOCAL,
        history=HistoryPolicy.KEEP_LAST,
        depth=1,
    )
except ImportError:
    rclpy = None
    Node = object
    CameraInfo = object
    Image = object
    String = object
    bgr_to_imgmsg = None
    IMAGE_QOS = None
    PROFILE_QOS = None

# gz.msgs10.image_pb2.PixelFormatType values for supported RGB/Gray images
_FMT_UNKNOWN = 0
_FMT_L_INT8 = 1
_FMT_RGB_INT8 = 3
_FMT_RGBA_INT8 = 4
_FMT_BGRA_INT8 = 5
_FMT_BGR_INT8 = 8
_SUPPORTED_FORMATS = frozenset({_FMT_UNKNOWN, _FMT_L_INT8, _FMT_RGB_INT8, _FMT_RGBA_INT8, _FMT_BGRA_INT8, _FMT_BGR_INT8})


def select_camera_topic(topics: list[str], explicit_topic: str = "") -> str:
    """Pick the best Gazebo RGB camera topic across x500_mono_cam, OakD-Lite, gimbal, etc."""
    if explicit_topic:
        return explicit_topic

    best_score = -10**9
    best_topic = ""
    for topic in sorted(topics):
        if not topic.endswith("/image"):
            continue
        low = topic.lower()
        sensor_part = low.split("/sensor/", 1)[-1] if "/sensor/" in low else "/".join(low.rsplit("/", 2)[-2:])
        if any(tok in sensor_part for tok in ("depth", "disparity")):
            continue

        score = 0
        if "/world/" in low:
            score += 100
        if "imager" in sensor_part:
            score += 50
        elif "imx" in sensor_part:
            score += 45
        elif "rgb" in sensor_part or "color" in sensor_part:
            score += 40
        elif "fpv" in sensor_part or "front" in sensor_part or "fwd" in sensor_part:
            score += 35
        elif sensor_part.startswith("camera/") or sensor_part == "camera/image":
            score += 30

        if "downward" in sensor_part:
            score -= 20
        if "flow_camera" in sensor_part or "optical_flow" in sensor_part:
            score -= 60

        if score > best_score:
            best_score = score
            best_topic = topic
    return best_topic


def gz_image_to_bgr(
    raw: bytes,
    width: int,
    height: int,
    pixel_format_type: int = _FMT_UNKNOWN,
) -> np.ndarray | None:
    """Decode raw gz.msgs10.Image payload into a BGR8 numpy image, skipping non-color buffers."""
    if width <= 0 or height <= 0 or not raw:
        return None
    if pixel_format_type not in _SUPPORTED_FORMATS:
        return None

    arr = np.frombuffer(raw, dtype=np.uint8)
    px = width * height
    if pixel_format_type == _FMT_L_INT8 and arr.size == px:
        return cv2.cvtColor(arr.reshape((height, width)), cv2.COLOR_GRAY2BGR)
    if pixel_format_type == _FMT_BGR_INT8 and arr.size == px * 3:
        return arr.reshape((height, width, 3)).copy()
    if pixel_format_type in (_FMT_RGB_INT8, _FMT_UNKNOWN) and arr.size == px * 3:
        return cv2.cvtColor(arr.reshape((height, width, 3)), cv2.COLOR_RGB2BGR)
    if pixel_format_type in (_FMT_RGBA_INT8, _FMT_UNKNOWN) and arr.size == px * 4:
        return cv2.cvtColor(arr.reshape((height, width, 4)), cv2.COLOR_RGBA2BGR)
    if pixel_format_type == _FMT_BGRA_INT8 and arr.size == px * 4:
        return cv2.cvtColor(arr.reshape((height, width, 4)), cv2.COLOR_BGRA2BGR)
    return None


def infer_camera_profile(gz_topic: str, width: int = 0, height: int = 0, fx: float = 0.0) -> dict:
    """Infer camera intrinsics and mounting geometry from Gazebo topic & CameraInfo."""
    low = (gz_topic or "").lower()
    aspect = (float(height) / float(width)) if (width > 0 and height > 0) else 0.75
    if fx > 1.0 and width > 0:
        hfov = 2.0 * math.atan(float(width) / (2.0 * float(fx)))
    elif "x500_vision_flow" in low or "x500_vision_fwd" in low:
        hfov = 1.5708
    elif "mono_cam" in low or width >= 1200:
        hfov = 1.74
    else:
        hfov = 1.5708

    if "x500_vision_flow" in low:
        pitch_rad = 0.18
        offset_frd = [0.16, 0.0, -0.04]
    elif "x500_vision_fwd" in low:
        pitch_rad = 0.20
        offset_frd = [0.16, 0.0, -0.04]
    elif "mono_cam" in low:
        pitch_rad = 0.0
        offset_frd = [0.12, 0.03, -0.002]
    else:
        pitch_rad = 0.0
        offset_frd = [0.12, 0.0, 0.0]

    return {
        "gz_topic": gz_topic,
        "width": int(width),
        "height": int(height),
        "aspect_ratio": round(aspect, 6),
        "hfov_rad": round(hfov, 6),
        "pitch_rad": round(pitch_rad, 6),
        "offset_frd": offset_frd,
    }


class GzCameraNode(Node):
    def __init__(self) -> None:
        super().__init__("gz_camera_node")
        self.declare_parameter("gz_topic", "")
        self.declare_parameter("topic", "/camera/image_raw")
        self.declare_parameter("pub_hz", 15.0)

        self.gz_topic = str(self.get_parameter("gz_topic").value)
        self.topic = str(self.get_parameter("topic").value)
        pub_hz = max(1.0, float(self.get_parameter("pub_hz").value))

        self.pub = self.create_publisher(Image, self.topic, IMAGE_QOS)
        self.info_pub = self.create_publisher(CameraInfo, "/camera/camera_info", IMAGE_QOS)
        self.profile_pub = self.create_publisher(String, "/camera/profile", PROFILE_QOS)
        self.gz_node = gz_transport.Node()

        self._lock = threading.Lock()
        self._latest_raw: tuple[int, int, int, bytes] | None = None
        self._has_new = False
        self._last_rx_ts = 0.0
        self._subscribed_topic = ""
        self._subscribed_info_topic = ""
        self._gz_fx = 0.0
        self._gz_cam_info: dict | None = None
        self._published_profile_key: tuple | None = None

        self._try_subscribe()
        self.create_timer(1.0, self._discover_tick)
        self.create_timer(1.0 / pub_hz, self._pub_tick)
        self.get_logger().info(f"GzCameraNode ready (pub -> {self.topic} @ {pub_hz:.0f} Hz)")

    def _discover_image_topic_once(self) -> str:
        return select_camera_topic(list(self.gz_node.topic_list()), self.gz_topic)

    def _try_subscribe(self) -> None:
        candidate = self._discover_image_topic_once()
        with self._lock:
            prev = self._subscribed_topic
            prev_info = self._subscribed_info_topic
        if not candidate or candidate == prev:
            return
        if prev:
            try:
                self.gz_node.unsubscribe(prev)
            except Exception:
                pass
        if prev_info:
            try:
                self.gz_node.unsubscribe(prev_info)
            except Exception:
                pass
        if self.gz_node.subscribe(gz_image_pb2.Image, candidate, self._on_gz_image):
            info_topic = candidate[:-6] + "/camera_info" if candidate.endswith("/image") else ""
            sub_info = ""
            if info_topic and gz_caminfo_pb2 is not None:
                if self.gz_node.subscribe(gz_caminfo_pb2.CameraInfo, info_topic, self._on_gz_caminfo):
                    sub_info = info_topic
            with self._lock:
                self._subscribed_topic = candidate
                self._subscribed_info_topic = sub_info
                self._last_rx_ts = time.monotonic()
                self._gz_fx = 0.0
                self._gz_cam_info = None
                self._published_profile_key = None
            self.get_logger().info(f"GzCameraNode subscribed: {candidate} -> {self.topic}")

    def _on_gz_caminfo(self, msg: gz_caminfo_pb2.CameraInfo) -> None:
        w = int(msg.width)
        h = int(msg.height)
        k = list(msg.intrinsics.k) if msg.HasField("intrinsics") else []
        fx = float(k[0]) if len(k) >= 9 and k[0] > 1.0 else 0.0
        with self._lock:
            self._gz_fx = fx
            self._gz_cam_info = {"width": w, "height": h, "k": [float(v) for v in k[:9]]}

    def _discover_tick(self) -> None:
        if not rclpy.ok():
            return
        with self._lock:
            sub = self._subscribed_topic
            last_rx = self._last_rx_ts
        if not sub or (time.monotonic() - last_rx) > 5.0:
            self._try_subscribe()

    def _on_gz_image(self, msg: gz_image_pb2.Image) -> None:
        w = int(msg.width)
        h = int(msg.height)
        fmt = int(getattr(msg, "pixel_format_type", _FMT_UNKNOWN))
        if w <= 0 or h <= 0 or not msg.data or fmt not in _SUPPORTED_FORMATS:
            return
        with self._lock:
            self._latest_raw = (w, h, fmt, msg.data)
            self._has_new = True
            self._last_rx_ts = time.monotonic()

    def _pub_tick(self) -> None:
        if not rclpy.ok():
            return
        with self._lock:
            if not self._has_new or self._latest_raw is None:
                return
            w, h, fmt, raw = self._latest_raw
            self._has_new = False
            sub_topic = self._subscribed_topic
            fx = self._gz_fx
            ci_snap = self._gz_cam_info

        bgr = gz_image_to_bgr(raw, w, h, fmt)
        if bgr is None:
            return

        stamp = self.get_clock().now().to_msg()
        ros_msg = bgr_to_imgmsg(
            bgr,
            frame_id="camera_link",
            stamp=stamp,
        )
        self.pub.publish(ros_msg)

        profile = infer_camera_profile(sub_topic, width=w, height=h, fx=fx)
        pkey = (profile["gz_topic"], profile["width"], profile["height"], profile["hfov_rad"])
        if pkey != self._published_profile_key:
            self._published_profile_key = pkey
            pmsg = String()
            pmsg.data = json.dumps(profile)
            self.profile_pub.publish(pmsg)

        if ci_snap and len(ci_snap.get("k", [])) == 9:
            ci_msg = CameraInfo()
            ci_msg.header.stamp = stamp
            ci_msg.header.frame_id = "camera_link"
            ci_msg.width = w
            ci_msg.height = h
            ci_msg.k = ci_snap["k"]
            self.info_pub.publish(ci_msg)


def main(args=None) -> None:
    if rclpy is None or gz_transport is None or gz_image_pb2 is None:
        return
    rclpy.init(args=args)
    node = GzCameraNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
