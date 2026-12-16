"""Phase 1 ROS 2 node: Person detection & tracking in PX4 OFFBOARD mode.

Runs YOLO11n ONNX in a non-blocking inference worker while publishing 20 Hz
TrajectorySetpoint (body-frame velocity converted to NED + yawspeed) to PX4.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Optional

import cv2
import numpy as np
import rclpy
from px4_msgs.msg import TrajectorySetpoint
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup
from rclpy.executors import ExternalShutdownException, MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image
from std_msgs.msg import Bool, String

from px4_vision_offboard.ros_image import bgr_to_imgmsg, imgmsg_to_bgr

from px4_vision_offboard.person_detector import (
    DEFAULT_YOLO_MODEL,
    OnnxPersonDetector,
    PersonDetection,
    PersonTracker,
    TrackState,
)
from px4_vision_offboard.px4_interface import Px4OffboardBridge, body_to_ned_vel


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _wrap_angle(a: float) -> float:
    while a > math.pi:
        a -= 2.0 * math.pi
    while a < -math.pi:
        a += 2.0 * math.pi
    return a


class PersonTrackNode(Node):
    def __init__(self) -> None:
        super().__init__("person_track_node")

        # Parameters
        self.declare_parameter("camera_topic", "/camera/image_raw")
        self.declare_parameter("model_path", DEFAULT_YOLO_MODEL)
        self.declare_parameter("conf_thresh", 0.30)
        self.declare_parameter("target_alt_m", 2.2)
        self.declare_parameter("min_alt_m", 1.2)
        self.declare_parameter("max_alt_m", 4.0)
        self.declare_parameter("target_height_frac", 0.16)
        self.declare_parameter("height_deadband", 0.03)
        self.declare_parameter("kp_yaw", 1.1)
        self.declare_parameter("kd_yaw", 0.15)
        self.declare_parameter("max_yawspeed", 0.60)
        self.declare_parameter("kp_fwd", 5.0)
        self.declare_parameter("max_fwd_speed", 1.5)
        self.declare_parameter("max_back_speed", 1.0)
        self.declare_parameter("kp_z", 1.2)
        self.declare_parameter("lost_grace_s", 1.8)
        self.declare_parameter("search_yawspeed", 0.35)
        self.declare_parameter("auto_engage", False)
        self.declare_parameter("external_mode_ctrl", False)
        self.declare_parameter("show_gui", False)
        self.declare_parameter("save_dir", "")

        self.camera_topic = str(self.get_parameter("camera_topic").value)
        model_path = str(self.get_parameter("model_path").value)
        conf_thresh = float(self.get_parameter("conf_thresh").value)

        self.target_alt_m = float(self.get_parameter("target_alt_m").value)
        self.min_alt_m = float(self.get_parameter("min_alt_m").value)
        self.max_alt_m = float(self.get_parameter("max_alt_m").value)
        self.target_height_frac = float(self.get_parameter("target_height_frac").value)
        self.height_deadband = float(self.get_parameter("height_deadband").value)
        self.kp_yaw = float(self.get_parameter("kp_yaw").value)
        self.kd_yaw = float(self.get_parameter("kd_yaw").value)
        self.max_yawspeed = float(self.get_parameter("max_yawspeed").value)
        self.kp_fwd = float(self.get_parameter("kp_fwd").value)
        self.max_fwd_speed = float(self.get_parameter("max_fwd_speed").value)
        self.max_back_speed = float(self.get_parameter("max_back_speed").value)
        self.kp_z = float(self.get_parameter("kp_z").value)
        self.lost_grace_s = float(self.get_parameter("lost_grace_s").value)
        self.search_yawspeed = float(self.get_parameter("search_yawspeed").value)
        self.auto_engage = bool(self.get_parameter("auto_engage").value)
        self.external_mode_ctrl = bool(self.get_parameter("external_mode_ctrl").value)
        self.show_gui = bool(self.get_parameter("show_gui").value)
        save_dir_str = str(self.get_parameter("save_dir").value).strip()
        self.save_dir = Path(save_dir_str) if save_dir_str else None
        if self.save_dir is not None:
            self.save_dir.mkdir(parents=True, exist_ok=True)

        self.px4 = Px4OffboardBridge(self)
        self.detector = OnnxPersonDetector(model_path=model_path, conf_thresh=conf_thresh)
        self.tracker = PersonTracker()

        self._lock = threading.Lock()
        self._latest_bgr: Optional[np.ndarray] = None
        self._latest_frame_ts: float = 0.0
        self._latest_dets: list[PersonDetection] = []
        self._infer_wh: tuple[int, int] = (640, 480)
        self._latest_track: TrackState = TrackState(
            active=False, box=None, conf=0.0, cx_norm=0.5, cy_norm=0.5,
            h_norm=0.0, last_seen_cx_norm=0.5, lost_s=999.0, locked_manual=False
        )
        self._latest_annotated: Optional[np.ndarray] = None
        self._infer_ms: float = 0.0
        self._enabled: bool = self.auto_engage
        self._prestream_ticks: int = 0
        self._last_cmd_req_ts: float = 0.0
        self._state_label: str = "IDLE"
        self._last_saved_ts: float = 0.0
        self._save_idx: int = 0
        self._drag_start: Optional[tuple[int, int]] = None
        self._drag_now: Optional[tuple[int, int]] = None
        self._prev_err_x: float = 0.0
        self._prev_err_ts: float = 0.0
        self._target_yaw: Optional[float] = None
        self._running = True

        # ROS pubs/subs
        img_qos = QoSProfile(
            reliability=ReliabilityPolicy.BEST_EFFORT,
            history=HistoryPolicy.KEEP_LAST,
            depth=1,
        )
        self._cam_cb_group = MutuallyExclusiveCallbackGroup()
        self._timer_cb_group = MutuallyExclusiveCallbackGroup()
        self.create_subscription(
            Image, self.camera_topic, self._on_image, img_qos, callback_group=self._cam_cb_group
        )
        self.create_subscription(Bool, "/vision/person_track/enable", self._on_enable, 10)
        self.create_subscription(String, "/vision/person_track/gesture", self._on_gesture, 10)
        self.debug_img_pub = self.create_publisher(Image, "/vision/person_track/image", img_qos)
        self.status_pub = self.create_publisher(String, "/vision/person_track/status", 10)
        self.cmd_sp_pub = self.create_publisher(TrajectorySetpoint, "/vision/person_track/cmd_sp", 10)

        self._infer_thread = threading.Thread(target=self._inference_loop, daemon=True)
        self._infer_thread.start()

        self.ctrl_timer = self.create_timer(0.05, self._control_tick, callback_group=self._timer_cb_group)  # 20 Hz
        self.get_logger().info(
            f"PersonTrackNode ready: camera={self.camera_topic}, model={model_path}, "
            f"provider={self.detector.active_provider}, target_alt={self.target_alt_m:.1f}m, "
            f"auto_engage={self.auto_engage}"
        )

    def _on_image(self, msg: Image) -> None:
        if self.external_mode_ctrl and not self._enabled:
            return
        try:
            bgr = imgmsg_to_bgr(msg)
        except Exception as exc:
            self.get_logger().warn(f"image decode error: {exc}")
            return
        with self._lock:
            self._latest_bgr = bgr
            self._latest_frame_ts = time.monotonic()

    def _on_enable(self, msg: Bool) -> None:
        want = bool(msg.data)
        if want and not self._enabled:
            self._prestream_ticks = 0
            self._target_yaw = self.px4.yaw
            self._prev_err_ts = 0.0
        self._enabled = want
        if not want and not self.external_mode_ctrl and self.px4.is_offboard:
            self.px4.set_hold_mode()
        self.get_logger().info(f"Person tracking enabled={self._enabled}")

    def _on_gesture(self, msg: String) -> None:
        try:
            data = json.loads(msg.data)
        except Exception:
            return
        gtype = str(data.get("type", "")).lower()
        if gtype in ("click", "click_lock"):
            px = float(data.get("u", data.get("x", 0.5)))
            py = float(data.get("v", data.get("y", 0.5)))
            self.tracker.request_lock_pixel(px, py)
        elif gtype in ("box", "box_lock"):
            self.tracker.request_lock_box(
                float(data.get("x1", 0.3)), float(data.get("y1", 0.3)),
                float(data.get("x2", 0.7)), float(data.get("y2", 0.7)),
            )
        elif gtype == "clear":
            self.tracker.clear()
        elif gtype == "nudge_alt":
            dz = float(data.get("dz", 0.0))
            self.target_alt_m = _clamp(self.target_alt_m + dz, self.min_alt_m, self.max_alt_m)

    def _inference_loop(self) -> None:
        last_processed_ts = 0.0
        while self._running and rclpy.ok():
            if self.external_mode_ctrl and not self._enabled:
                time.sleep(0.05)
                continue
            with self._lock:
                frame = None if self._latest_bgr is None else self._latest_bgr.copy()
                fts = self._latest_frame_ts
            if frame is None or fts <= last_processed_ts:
                time.sleep(0.01)
                continue
            last_processed_ts = fts
            t0 = time.monotonic()
            dets = self.detector.detect(frame)
            infer_ms = (time.monotonic() - t0) * 1000.0
            h, w = frame.shape[:2]
            track = self.tracker.update(dets, w, h, now=time.monotonic())
            annotated = self._render_overlay(frame, dets, track, infer_ms)
            with self._lock:
                self._latest_dets = dets
                self._latest_track = track
                self._latest_annotated = annotated
                self._infer_ms = infer_ms
                self._infer_wh = (w, h)

            try:
                out_msg = bgr_to_imgmsg(annotated, frame_id="camera_link")
                self.debug_img_pub.publish(out_msg)
            except Exception:
                pass

            if self.save_dir is not None and (time.monotonic() - self._last_saved_ts) >= 0.5:
                self._last_saved_ts = time.monotonic()
                out_file = self.save_dir / f"frame_{self._save_idx:04d}.jpg"
                cv2.imwrite(str(out_file), annotated)
                self._save_idx += 1

    def _render_overlay(
        self,
        frame: np.ndarray,
        dets: list[PersonDetection],
        track: TrackState,
        infer_ms: float,
    ) -> np.ndarray:
        vis = frame.copy()
        h, w = vis.shape[:2]
        # Draw all candidate person boxes dimly
        for d in dets:
            cv2.rectangle(vis, (int(d.x1), int(d.y1)), (int(d.x2), int(d.y2)), (180, 180, 180), 1)
            cv2.putText(
                vis, f"person {d.conf:.2f}", (int(d.x1), max(15, int(d.y1) - 5)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (200, 200, 200), 1,
            )

        # Draw active tracked target
        if track.box is not None:
            x1, y1, x2, y2 = [int(v) for v in track.box]
            color = (0, 255, 0) if track.active else (0, 180, 255)
            cv2.rectangle(vis, (x1, y1), (x2, y2), color, 3)
            cx = int(track.cx_norm * w)
            cy = int(track.cy_norm * h)
            cv2.drawMarker(vis, (cx, cy), color, cv2.MARKER_CROSS, 18, 2)

        # Center deadband & crosshair
        cv2.line(vis, (w // 2, 0), (w // 2, h), (90, 90, 90), 1)
        banner = (
            f"STATE: {self._state_label} | ALT: {self.px4.altitude_agl:.2f}m/{self.target_alt_m:.1f}m | "
            f"CONF: {track.conf:.2f} | H: {track.h_norm:.2f} | YOLO: {infer_ms:.0f}ms"
        )
        cv2.rectangle(vis, (0, 0), (w, 28), (20, 20, 20), -1)
        cv2.putText(vis, banner, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1)
        return vis

    def _compute_velocity_cmd(self, track: TrackState, frame_age_s: float) -> tuple[float, float, float, str]:
        """Return (v_fwd, v_right, yawspeed, label)."""
        if frame_age_s > 1.5:
            return 0.0, 0.0, 0.0, "NO_VIDEO_HOVER"

        if not self.px4.is_ready or self.px4.altitude_agl < (self.target_alt_m - 0.6):
            # Climb safely to target altitude before tracking horizontally
            return 0.0, 0.0, 0.0, "CLIMBING"

        if track.active:
            err_x = track.cx_norm - 0.5
            now = time.monotonic()
            d_err_x = 0.0
            if self._prev_err_ts > 0.0 and 0.02 < (now - self._prev_err_ts) < 0.5:
                d_err_x = (err_x - self._prev_err_x) / (now - self._prev_err_ts)
            self._prev_err_x = err_x
            self._prev_err_ts = now

            yawspeed = _clamp(
                self.kp_yaw * err_x + self.kd_yaw * d_err_x,
                -self.max_yawspeed,
                self.max_yawspeed,
            )
            if abs(err_x) < 0.04 and abs(d_err_x) < 0.15:
                yawspeed = 0.0

            err_h = self.target_height_frac - track.h_norm
            if abs(err_h) <= self.height_deadband:
                v_fwd = 0.0
            elif err_h > 0.0:
                v_fwd = _clamp(self.kp_fwd * err_h, 0.0, self.max_fwd_speed)
            else:
                v_fwd = _clamp(self.kp_fwd * err_h, -self.max_back_speed, 0.0)

            # Reduce forward speed while turning strongly so target stays in FOV
            v_fwd *= max(0.25, 1.0 - abs(err_x) * 1.4)
            # Proximity guard: never fly over a person near the bottom edge of the frame
            if track.cy_norm > 0.78 and v_fwd > 0.0:
                v_fwd = 0.0
            return v_fwd, 0.0, yawspeed, "TRACKING"

        if track.lost_s <= self.lost_grace_s:
            return 0.0, 0.0, 0.0, "LOST_HOLD"

        # Slow in-place yaw scan toward the side where the person was last seen
        direction = -1.0 if track.last_seen_cx_norm < 0.5 else 1.0
        return 0.0, 0.0, direction * self.search_yawspeed, "SEARCH_YAW"

    def _control_tick(self) -> None:
        now = time.monotonic()
        with self._lock:
            track = self._latest_track
            frame_age_s = (now - self._latest_frame_ts) if self._latest_frame_ts > 0.0 else 999.0
            infer_ms = self._infer_ms
            dets_snap = list(self._latest_dets)
            det_count = len(dets_snap)
            fw, fh = self._infer_wh

        if self._enabled:
            v_fwd, v_right, yawspeed, label = self._compute_velocity_cmd(track, frame_age_s)
            self._state_label = label

            alt_err = self.target_alt_m - self.px4.altitude_agl
            # NED z is down -> climbing (alt_err > 0) requires negative vz
            vz_ned = _clamp(-self.kp_z * alt_err, -1.0, 1.0)
            vx_ned, vy_ned = body_to_ned_vel(v_fwd, v_right, self.px4.yaw)

            if self._target_yaw is None or abs(_wrap_angle(self._target_yaw - self.px4.yaw)) > 0.6:
                self._target_yaw = self.px4.yaw
            self._target_yaw = _wrap_angle(self._target_yaw + yawspeed * 0.05)

            if self.external_mode_ctrl:
                sp = TrajectorySetpoint()
                sp.timestamp = int(self.get_clock().now().nanoseconds // 1000)
                sp.position = [float("nan"), float("nan"), float("nan")]
                sp.acceleration = [float("nan"), float("nan"), float("nan")]
                sp.jerk = [float("nan"), float("nan"), float("nan")]
                sp.velocity = [float(vx_ned), float(vy_ned), float(vz_ned)]
                sp.yaw = float(self._target_yaw)
                sp.yawspeed = float(yawspeed)
                self.cmd_sp_pub.publish(sp)
            else:
                # PX4 requires continuous setpoints before & during OFFBOARD
                self.px4.publish_velocity_setpoint(vx_ned, vy_ned, vz_ned, yawspeed, yaw=self._target_yaw)
                self._prestream_ticks += 1

                if self._prestream_ticks >= 20 and self.px4.is_ready:
                    if (now - self._last_cmd_req_ts) > 1.0:
                        if not self.px4.is_offboard:
                            self.px4.set_offboard_mode()
                            self._last_cmd_req_ts = now
                        elif not self.px4.is_armed:
                            self.px4.arm()
                            self._last_cmd_req_ts = now
        else:
            self._state_label = "IDLE"
            v_fwd, v_right, yawspeed = 0.0, 0.0, 0.0

        target_bbox = None
        if track.box is not None and fw > 0 and fh > 0:
            bx1, by1, bx2, by2 = track.box
            target_bbox = [
                round(bx1 / fw, 4),
                round(by1 / fh, 4),
                round(bx2 / fw, 4),
                round(by2 / fh, 4),
            ]
        candidates = []
        if fw > 0 and fh > 0:
            for d in dets_snap[:8]:
                candidates.append({
                    "bbox": [round(d.x1 / fw, 4), round(d.y1 / fh, 4), round(d.x2 / fw, 4), round(d.y2 / fh, 4)],
                    "conf": round(d.conf, 3),
                })

        status = {
            "enabled": self._enabled,
            "state": self._state_label,
            "armed": self.px4.is_armed,
            "offboard": self.px4.is_offboard,
            "alt_m": round(self.px4.altitude_agl, 3),
            "target_alt_m": round(self.target_alt_m, 2),
            "pos_ned": [round(v, 3) for v in self.px4.pos_ned],
            "yaw_rad": round(self.px4.yaw, 3),
            "detections": det_count,
            "track_active": track.active,
            "track_conf": round(track.conf, 3),
            "locked_manual": track.locked_manual,
            "target_bbox": target_bbox,
            "candidates": candidates,
            "cx_norm": round(track.cx_norm, 3),
            "h_norm": round(track.h_norm, 3),
            "lost_s": round(track.lost_s, 2),
            "cmd_fwd": round(v_fwd, 3),
            "cmd_yawspeed": round(yawspeed, 3),
            "infer_ms": round(infer_ms, 1),
        }
        msg = String()
        msg.data = json.dumps(status)
        self.status_pub.publish(msg)

        if self.show_gui:
            self._pump_gui()

    def _pump_gui(self) -> None:
        with self._lock:
            img = None if self._latest_annotated is None else self._latest_annotated.copy()
        if img is None:
            return
        win = "PersonTrack Offboard (Click/Drag=Lock, RightClick=Clear, E=Toggle, L=Land, Q=Quit)"
        cv2.namedWindow(win, cv2.WINDOW_NORMAL)
        cv2.setMouseCallback(win, self._on_mouse, param=(img.shape[1], img.shape[0]))
        if self._drag_start and self._drag_now:
            cv2.rectangle(img, self._drag_start, self._drag_now, (255, 220, 0), 2)
        cv2.imshow(win, img)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("e"):
            self._on_enable(Bool(data=not self._enabled))
        elif key == ord("l"):
            self._enabled = False
            self.px4.land()
        elif key == ord("c"):
            self.tracker.clear()
        elif key == ord("q"):
            self._running = False
            rclpy.shutdown()

    def _on_mouse(self, event: int, x: int, y: int, _flags: int, param) -> None:
        w, h = param
        if event == cv2.EVENT_LBUTTONDOWN:
            self._drag_start = (x, y)
            self._drag_now = (x, y)
        elif event == cv2.EVENT_MOUSEMOVE and self._drag_start is not None:
            self._drag_now = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and self._drag_start is not None:
            sx, sy = self._drag_start
            self._drag_start = None
            self._drag_now = None
            if math.hypot(x - sx, y - sy) < 12:
                self.tracker.request_lock_pixel(x / max(1, w), y / max(1, h))
            else:
                self.tracker.request_lock_box(
                    sx / max(1, w), sy / max(1, h), x / max(1, w), y / max(1, h)
                )
        elif event == cv2.EVENT_RBUTTONDOWN:
            self.tracker.clear()

    def destroy_node(self) -> bool:
        self._running = False
        if self._infer_thread.is_alive():
            self._infer_thread.join(timeout=1.5)
        if self.show_gui:
            cv2.destroyAllWindows()
        return super().destroy_node()


def main(args=None) -> None:
    rclpy.init(args=args)
    node = PersonTrackNode()
    executor = MultiThreadedExecutor(num_threads=2)
    executor.add_node(node)
    try:
        executor.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        executor.shutdown()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
