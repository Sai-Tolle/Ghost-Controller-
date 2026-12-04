"""Localhost UDP + HTTP MJPEG bridge connecting px4_vision_offboard ROS 2 nodes to GCS-Desktop."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from typing import Optional

import cv2
from geometry_msgs.msg import Twist
import numpy as np
import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image, PointCloud2
from std_msgs.msg import Bool, String

from .ros_image import bgr_to_imgmsg, imgmsg_to_bgr


class _MjpegServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_mjpeg_handler(bridge: "GcsBridgeNode"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args) -> None:  # silence per-request stdout noise
            return

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path not in ("/raw.mjpeg", "/depth.mjpeg"):
                self.send_response(404)
                self.end_headers()
                return
            is_depth = path == "/depth.mjpeg"
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            last_seq = -1
            try:
                while bridge.running:
                    seq, jpg = bridge.get_jpeg(depth=is_depth)
                    if jpg is None or seq == last_seq:
                        time.sleep(0.02)
                        continue
                    last_seq = seq
                    hdr = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                    )
                    self.wfile.write(hdr)
                    self.wfile.write(jpg)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    return Handler


class GcsBridgeNode(Node):
    """Bridges ROS 2 vision telemetry/3D map/MJPEG <-> GCS-Desktop over localhost."""

    def __init__(self) -> None:
        super().__init__("gcs_vision_bridge")

        self.declare_parameter("cmd_port", 14660)
        self.declare_parameter("telemetry_port", 14661)
        self.declare_parameter("mjpeg_port", 14662)
        self.declare_parameter("cam_port", 14663)
        self.declare_parameter("gcs_cam_fallback_timeout_s", 1.5)
        self.declare_parameter("max_udp_points", 1600)

        self.cmd_port = int(self.get_parameter("cmd_port").value)
        self.telemetry_port = int(self.get_parameter("telemetry_port").value)
        self.mjpeg_port = int(self.get_parameter("mjpeg_port").value)
        self.cam_port = int(self.get_parameter("cam_port").value)
        self.gcs_cam_fallback_timeout_s = float(self.get_parameter("gcs_cam_fallback_timeout_s").value)
        self.max_udp_points = int(self.get_parameter("max_udp_points").value)
        self.running = True

        self._lock = threading.Lock()
        self._person_status: Optional[dict] = None
        self._depth_status: Optional[dict] = None
        self._map_points: list[list[float]] = []
        self._raw_jpg: Optional[bytes] = None
        self._raw_seq = 0
        self._depth_jpg: Optional[bytes] = None
        self._depth_seq = 0
        self._last_ext_cam_ts = 0.0

        # Publishers to px4_vision_offboard nodes
        self.person_enable_pub = self.create_publisher(Bool, "/vision/person_track/enable", 10)
        self.person_gesture_pub = self.create_publisher(String, "/vision/person_track/gesture", 10)
        self.depth_enable_pub = self.create_publisher(Bool, "/vision/depth/enable", 10)
        self.depth_submode_pub = self.create_publisher(String, "/vision/depth/submode", 10)
        self.depth_gesture_pub = self.create_publisher(String, "/vision/depth/gesture", 10)
        self.depth_teleop_pub = self.create_publisher(Twist, "/vision/depth/teleop", 10)

        # Subscriptions from px4_vision_offboard nodes
        cam_qos = QoSProfile(
            reliability=ReliabilityPolicy.BEST_EFFORT,
            history=HistoryPolicy.KEEP_LAST,
            depth=1,
        )
        self.gcs_cam_pub = self.create_publisher(Image, "/camera/image_raw", cam_qos)
        self.create_subscription(String, "/vision/person_track/status", self._on_person_status, 10)
        self.create_subscription(String, "/vision/depth/status", self._on_depth_status, 10)
        self.create_subscription(PointCloud2, "/vision/depth/map_cloud", self._on_cloud, 2)
        self.create_subscription(Image, "/camera/image_raw", self._on_raw_image, cam_qos)
        self.create_subscription(Image, "/vision/depth/preview", self._on_depth_image, cam_qos)

        self._tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rx_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._rx_sock.bind(("127.0.0.1", self.cmd_port))
        self._rx_sock.settimeout(0.2)

        self._cam_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._cam_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._cam_sock.bind(("127.0.0.1", self.cam_port))
        self._cam_sock.settimeout(0.2)

        self._rx_thread = threading.Thread(target=self._cmd_loop, daemon=True)
        self._rx_thread.start()
        self._cam_thread = threading.Thread(target=self._cam_rx_loop, daemon=True)
        self._cam_thread.start()

        self._httpd = _MjpegServer(("127.0.0.1", self.mjpeg_port), _make_mjpeg_handler(self))
        self._http_thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._http_thread.start()

        self.create_timer(0.15, self._publish_udp_tick)  # ~6.7 Hz telemetry + map points
        self.get_logger().info(
            f"GCS Vision Bridge active: cmd=udp:{self.cmd_port} tm=udp:{self.telemetry_port} "
            f"cam=udp:{self.cam_port} mjpeg=http://127.0.0.1:{self.mjpeg_port}/raw.mjpeg"
        )

    def get_jpeg(self, depth: bool = False) -> tuple[int, Optional[bytes]]:
        with self._lock:
            if depth:
                return self._depth_seq, self._depth_jpg
            return self._raw_seq, self._raw_jpg

    def _on_person_status(self, msg: String) -> None:
        try:
            d = json.loads(msg.data)
            with self._lock:
                self._person_status = d
        except Exception:
            pass

    def _on_depth_status(self, msg: String) -> None:
        try:
            d = json.loads(msg.data)
            with self._lock:
                self._depth_status = d
        except Exception:
            pass

    def _on_raw_image(self, msg: Image) -> None:
        is_external = msg.header.frame_id != "gcs_video"
        bgr = imgmsg_to_bgr(msg)
        if bgr is None:
            return
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        if ok:
            with self._lock:
                if is_external:
                    self._last_ext_cam_ts = time.monotonic()
                self._raw_jpg = buf.tobytes()
                self._raw_seq += 1

    def _cam_rx_loop(self) -> None:
        """Accept JPEG frames from GCS VideoController when no Gazebo/onboard ROS 2 camera is active."""
        while self.running:
            try:
                data, _addr = self._cam_sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data or not rclpy.ok():
                continue
            with self._lock:
                ext_active = (
                    self._last_ext_cam_ts > 0.0
                    and (time.monotonic() - self._last_ext_cam_ts) < self.gcs_cam_fallback_timeout_s
                )
            if ext_active:
                continue
            bgr = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
            if bgr is None:
                continue
            msg = bgr_to_imgmsg(bgr, frame_id="gcs_video", stamp=self.get_clock().now().to_msg())
            try:
                self.gcs_cam_pub.publish(msg)
            except Exception:
                pass

    def _on_depth_image(self, msg: Image) -> None:
        bgr = imgmsg_to_bgr(msg)
        if bgr is None:
            return
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
        if ok:
            with self._lock:
                self._depth_jpg = buf.tobytes()
                self._depth_seq += 1

    def _on_cloud(self, msg: PointCloud2) -> None:
        if msg.width <= 0 or not msg.data:
            return
        try:
            arr = np.frombuffer(msg.data, dtype=np.float32).reshape((-1, 4))
        except Exception:
            return
        n = len(arr)
        if n == 0:
            return
        cap = self.max_udp_points
        if n > cap:
            # Prioritize architectural structures (Z >= 0.22 m) over ground clutter
            struct_mask = arr[:, 2] >= 0.22
            arr_s = arr[struct_mask]
            arr_f = arr[~struct_mask]
            s_cap = min(len(arr_s), int(cap * 0.78))
            f_cap = min(len(arr_f), cap - s_cap)
            if f_cap < (cap - s_cap) and len(arr_s) > s_cap:
                s_cap = min(len(arr_s), cap - f_cap)
            parts = []
            if s_cap > 0:
                step_s = max(1, len(arr_s) // s_cap)
                parts.append(arr_s[::step_s][:s_cap])
            if f_cap > 0:
                step_f = max(1, len(arr_f) // f_cap)
                parts.append(arr_f[::step_f][:f_cap])
            sub = np.vstack(parts) if parts else arr[:cap]
        else:
            sub = arr
        rgb_u32 = sub[:, 3].copy().view(np.uint32)
        rs = ((rgb_u32 >> 16) & 0xFF).astype(np.int32)
        gs = ((rgb_u32 >> 8) & 0xFF).astype(np.int32)
        bs = (rgb_u32 & 0xFF).astype(np.int32)
        pts = [
            [round(float(sub[i, 0]), 2), round(float(sub[i, 1]), 2), round(float(sub[i, 2]), 2), int(rs[i]), int(gs[i]), int(bs[i])]
            for i in range(len(sub))
        ]
        with self._lock:
            self._map_points = pts

    def _publish_udp_tick(self) -> None:
        if not self.running or not rclpy.ok():
            return
        with self._lock:
            pkt = {
                "type": "vision_status",
                "ts": time.time(),
                "person": self._person_status,
                "depth": self._depth_status,
                "map_points": self._map_points,
            }
        raw = json.dumps(pkt, separators=(",", ":")).encode("utf-8")
        # Keep strictly under UDP safe payload size (<60 KB)
        while len(raw) > 58000 and len(pkt["map_points"]) > 10:
            pkt["map_points"] = pkt["map_points"][::2]
            raw = json.dumps(pkt, separators=(",", ":")).encode("utf-8")
        try:
            self._tx_sock.sendto(raw, ("127.0.0.1", self.telemetry_port))
        except OSError:
            pass

    def _cmd_loop(self) -> None:
        while self.running:
            try:
                data, _addr = self._rx_sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                cmd = json.loads(data.decode("utf-8"))
                self._handle_cmd(cmd)
            except Exception:
                pass

    def _handle_cmd(self, data: dict) -> None:
        ctype = str(data.get("cmd", "")).lower()
        if ctype == "person_enable":
            m = Bool()
            m.data = bool(data.get("enabled", False))
            self.person_enable_pub.publish(m)
        elif ctype == "person_gesture":
            m = String()
            m.data = json.dumps(data.get("payload", {}))
            self.person_gesture_pub.publish(m)
        elif ctype == "depth_enable":
            m = Bool()
            m.data = bool(data.get("enabled", False))
            self.depth_enable_pub.publish(m)
        elif ctype == "depth_submode":
            m = String()
            m.data = str(data.get("submode", "MANUAL")).upper()
            self.depth_submode_pub.publish(m)
        elif ctype == "depth_gesture":
            m = String()
            m.data = json.dumps(data.get("payload", {}))
            self.depth_gesture_pub.publish(m)
        elif ctype == "depth_teleop":
            t = Twist()
            t.linear.x = float(data.get("vx", 0.0))
            t.linear.y = float(data.get("vy", 0.0))
            t.linear.z = float(data.get("vz", 0.0))
            t.angular.z = float(data.get("yaw_z", 0.0))
            self.depth_teleop_pub.publish(t)

    def shutdown(self) -> None:
        self.running = False
        try:
            self._httpd.shutdown()
            self._httpd.server_close()
        except Exception:
            pass
        try:
            self._rx_sock.close()
            self._tx_sock.close()
            self._cam_sock.close()
        except Exception:
            pass


def main(args=None) -> None:
    rclpy.init(args=args)
    node = GcsBridgeNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.shutdown()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
