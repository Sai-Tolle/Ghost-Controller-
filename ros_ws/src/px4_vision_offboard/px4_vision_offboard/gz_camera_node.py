"""ROS 2 camera bridge reading uncompressed Gazebo Harmonic images via gz.transport13."""
from __future__ import annotations

import os

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import threading
import time
import cv2
import gz.msgs10.image_pb2 as gz_image_pb2
import gz.transport13 as gz_transport
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image

from px4_vision_offboard.ros_image import bgr_to_imgmsg

IMAGE_QOS = QoSProfile(
    reliability=ReliabilityPolicy.BEST_EFFORT,
    history=HistoryPolicy.KEEP_LAST,
    depth=1,
)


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
        self.gz_node = gz_transport.Node()

        self._lock = threading.Lock()
        self._latest_raw: tuple[int, int, bytes] | None = None
        self._has_new = False
        self._last_rx_ts = 0.0
        self._subscribed_topic = ""

        self._try_subscribe()
        self.create_timer(1.0, self._discover_tick)
        self.create_timer(1.0 / pub_hz, self._pub_tick)
        self.get_logger().info(f"GzCameraNode ready (pub -> {self.topic} @ {pub_hz:.0f} Hz)")

    def _discover_image_topic_once(self) -> str:
        if self.gz_topic:
            return self.gz_topic
        for t in self.gz_node.topic_list():
            if t.endswith("/image") and "/world/" in t and "imager" in t:
                return t
        return ""

    def _try_subscribe(self) -> None:
        candidate = self._discover_image_topic_once()
        with self._lock:
            prev = self._subscribed_topic
        if not candidate or candidate == prev:
            return
        if prev:
            try:
                self.gz_node.unsubscribe(prev)
            except Exception:
                pass
        if self.gz_node.subscribe(gz_image_pb2.Image, candidate, self._on_gz_image):
            with self._lock:
                self._subscribed_topic = candidate
                self._last_rx_ts = time.monotonic()
            self.get_logger().info(f"GzCameraNode subscribed: {candidate} -> {self.topic}")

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
        if w <= 0 or h <= 0 or not msg.data:
            return
        with self._lock:
            self._latest_raw = (w, h, msg.data)
            self._has_new = True
            self._last_rx_ts = time.monotonic()

    def _pub_tick(self) -> None:
        if not rclpy.ok():
            return
        with self._lock:
            if not self._has_new or self._latest_raw is None:
                return
            w, h, raw = self._latest_raw
            self._has_new = False

        arr = np.frombuffer(raw, dtype=np.uint8)
        if arr.size == h * w * 3:
            bgr = cv2.cvtColor(arr.reshape((h, w, 3)), cv2.COLOR_RGB2BGR)
        elif arr.size == h * w * 4:
            bgr = cv2.cvtColor(arr.reshape((h, w, 4)), cv2.COLOR_RGBA2BGR)
        else:
            return

        ros_msg = bgr_to_imgmsg(
            bgr,
            frame_id="camera_link",
            stamp=self.get_clock().now().to_msg(),
        )
        self.pub.publish(ros_msg)


def main(args=None) -> None:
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
