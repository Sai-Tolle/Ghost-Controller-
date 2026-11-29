"""ROS 2 camera node decoding PX4/Gazebo UDP RTP/H.264 stream (port 5600) via PyAV."""
from __future__ import annotations

import os
import tempfile
import threading
import time

import av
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


SDP_TEMPLATE = """v=0
o=- 0 0 IN IP4 0.0.0.0
s=PX4 Vision Camera
c=IN IP4 0.0.0.0
t=0 0
m=video {port} RTP/AVP 96
a=rtpmap:96 H264/90000
a=fmtp:96 packetization-mode=1
"""


class RtpCameraNode(Node):
    def __init__(self) -> None:
        super().__init__("rtp_camera_node")
        self.declare_parameter("port", 5600)
        self.declare_parameter("topic", "/camera/image_raw")
        self.declare_parameter("max_pub_hz", 15.0)
        self.port = int(self.get_parameter("port").value)
        self.topic = str(self.get_parameter("topic").value)
        self.max_pub_hz = float(self.get_parameter("max_pub_hz").value)

        self.pub = self.create_publisher(Image, self.topic, IMAGE_QOS)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.get_logger().info(f"RtpCameraNode listening on UDP :{self.port} -> {self.topic}")

    def _run(self) -> None:
        fd, sdp_path = tempfile.mkstemp(prefix="px4_rtp_", suffix=".sdp")
        with os.fdopen(fd, "w") as fh:
            fh.write(SDP_TEMPLATE.format(port=self.port))
        try:
            while not self._stop.is_set() and rclpy.ok():
                try:
                    container = av.open(
                        sdp_path,
                        format="sdp",
                        options={
                            "timeout": "2000000",
                            "protocol_whitelist": "file,udp,rtp",
                            "buffer_size": "65536",
                            "probesize": "32768",
                            "analyzeduration": "0",
                            "fflags": "nobuffer",
                            "flags": "low_delay",
                            "max_delay": "0",
                        },
                    )
                except Exception as exc:
                    self.get_logger().debug(f"Waiting for RTP stream on :{self.port}: {exc}")
                    time.sleep(0.5)
                    continue

                try:
                    stream = next((s for s in container.streams if s.type == "video"), None)
                    if stream is None:
                        time.sleep(0.5)
                        continue
                    min_interval = (1.0 / self.max_pub_hz) if self.max_pub_hz > 0.0 else 0.0
                    last_pub_t = 0.0
                    for packet in container.demux(stream):
                        if self._stop.is_set() or not rclpy.ok():
                            break
                        if packet.dts is None:
                            continue
                        try:
                            for frame in packet.decode():
                                now = time.monotonic()
                                if (now - last_pub_t) < min_interval:
                                    continue
                                last_pub_t = now
                                bgr = frame.to_ndarray(format="bgr24")
                                msg = bgr_to_imgmsg(
                                    bgr,
                                    frame_id="camera_link",
                                    stamp=self.get_clock().now().to_msg(),
                                )
                                self.pub.publish(msg)
                        except Exception:
                            # Wait for next IDR keyframe without tearing down SDP session
                            continue
                except Exception as exc:
                    self.get_logger().warn(f"RTP stream interrupted: {type(exc).__name__}: {exc!r}")
                    time.sleep(0.3)
                finally:
                    try:
                        container.close()
                    except Exception:
                        pass
        finally:
            try:
                os.unlink(sdp_path)
            except OSError:
                pass

    def destroy_node(self) -> bool:
        self._stop.set()
        return super().destroy_node()


def main(args=None) -> None:
    rclpy.init(args=args)
    node = RtpCameraNode()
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
