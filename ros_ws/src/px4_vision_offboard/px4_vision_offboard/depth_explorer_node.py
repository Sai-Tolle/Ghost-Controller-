"""ROS 2 Monocular Depth Explorer + Live 3D Voxel Mapping + UI Camera Gesture Node."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Optional

import cv2
from geometry_msgs.msg import Twist
import numpy as np
from px4_msgs.msg import TrajectorySetpoint
import rclpy
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup
from rclpy.executors import ExternalShutdownException, MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image, PointCloud2
from std_msgs.msg import Bool, String

from .depth_estimator import (
    DEFAULT_DEPTH_ONNX,
    SECTOR_NAMES,
    DepthPrediction,
    OnnxDepthEstimator,
    VoxelMap3D,
)
from .px4_interface import Px4OffboardBridge, body_to_ned_vel
from .ros_image import bgr_to_imgmsg, imgmsg_to_bgr


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _wrap_pi(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


class DepthExplorerNode(Node):
    """Monocular depth exploration, teleop + live/saved 3D map, and camera-view gestures."""

    def __init__(self) -> None:
        super().__init__("depth_explorer_node")

        self.declare_parameter("model_path", str(DEFAULT_DEPTH_ONNX))
        self.declare_parameter("input_size", 252)
        self.declare_parameter("camera_topic", "/camera/image_raw")
        self.declare_parameter("auto_engage", False)
        self.declare_parameter("external_mode_ctrl", False)
        self.declare_parameter("submode", "MANUAL")
        self.declare_parameter("target_alt_m", 1.2)
        self.declare_parameter("min_alt_m", 0.8)
        self.declare_parameter("max_alt_m", 2.5)
        self.declare_parameter("max_fwd_speed", 0.65)
        self.declare_parameter("max_lat_speed", 0.45)
        self.declare_parameter("stop_dist_m", 1.25)
        self.declare_parameter("resume_dist_m", 1.75)
        self.declare_parameter("explore_yaw_rate", 0.48)
        self.declare_parameter("manual_collision_guard", True)
        self.declare_parameter("voxel_size_m", 0.08)
        self.declare_parameter("map_update_hz", 3.0)
        self.declare_parameter("save_map_path", "/tmp/depth_map.ply")
        self.declare_parameter("save_dir", "")
        self.declare_parameter("show_gui", False)
        self.declare_parameter("cam_hfov_rad", float(os.environ.get("GH_CAM_HFOV_RAD", "1.5708")))
        self.declare_parameter("cam_pitch_rad", float(os.environ.get("GH_CAM_PITCH_RAD", "0.18")))

        model_path = str(self.get_parameter("model_path").value)
        input_size = int(self.get_parameter("input_size").value)
        cam_topic = str(self.get_parameter("camera_topic").value)
        self.engaged = bool(self.get_parameter("auto_engage").value)
        self.external_mode_ctrl = bool(self.get_parameter("external_mode_ctrl").value)
        self.submode = str(self.get_parameter("submode").value).upper()
        self.min_alt_m = float(self.get_parameter("min_alt_m").value)
        self.max_alt_m = float(self.get_parameter("max_alt_m").value)
        self.target_alt_m = _clamp(
            float(self.get_parameter("target_alt_m").value), self.min_alt_m, self.max_alt_m
        )
        self.max_fwd_speed = float(self.get_parameter("max_fwd_speed").value)
        self.max_lat_speed = float(self.get_parameter("max_lat_speed").value)
        self.stop_dist_m = float(self.get_parameter("stop_dist_m").value)
        self.resume_dist_m = float(self.get_parameter("resume_dist_m").value)
        self.explore_yaw_rate = float(self.get_parameter("explore_yaw_rate").value)
        self.manual_collision_guard = bool(self.get_parameter("manual_collision_guard").value)
        voxel_size = float(self.get_parameter("voxel_size_m").value)
        self.map_update_period_s = 1.0 / max(0.5, float(self.get_parameter("map_update_hz").value))
        self.save_map_path = Path(str(self.get_parameter("save_map_path").value))
        save_dir_str = str(self.get_parameter("save_dir").value).strip()
        self.save_dir = Path(save_dir_str) if save_dir_str else None
        if self.save_dir is not None:
            self.save_dir.mkdir(parents=True, exist_ok=True)
        self.show_gui = bool(self.get_parameter("show_gui").value)

        cam_hfov = float(self.get_parameter("cam_hfov_rad").value)
        cam_pitch = float(self.get_parameter("cam_pitch_rad").value)
        cam_offset_env = os.environ.get("GH_CAM_OFFSET_FRD", "").strip()
        cam_offset = [0.16, 0.0, -0.04]
        if cam_offset_env:
            try:
                parts = [float(x) for x in cam_offset_env.split(",")]
                if len(parts) == 3:
                    cam_offset = parts
            except ValueError:
                pass

        self.px4 = Px4OffboardBridge(self)
        self.estimator = OnnxDepthEstimator(
            model_path=model_path,
            input_size=input_size,
            cam_hfov_rad=cam_hfov,
            cam_pitch_rad=cam_pitch,
        )
        self.voxel_map = VoxelMap3D(
            voxel_size_m=voxel_size,
            cam_hfov_rad=cam_hfov,
            cam_pitch_rad=cam_pitch,
            cam_offset_frd=tuple(cam_offset),
        )
        self._has_camera_profile = False
        self._inferred_aspect: Optional[float] = None

        # Thread-safe camera & inference state
        self._frame_lock = threading.Lock()
        self._latest_bgr: Optional[np.ndarray] = None
        self._latest_pose: Optional[tuple[tuple[float, float, float], list[float], float]] = None
        self._frame_seq = 0

        self._pred_lock = threading.Lock()
        self._latest_pred: Optional[DepthPrediction] = None
        self._latest_pred_bgr: Optional[np.ndarray] = None
        self._latest_pred_ts = 0.0
        self._last_map_ts = 0.0
        self._map_lock = threading.Lock()
        self._hud_xyz = np.zeros((0, 3), dtype=np.float32)
        self._hud_traj: list[tuple[float, float, float]] = []
        self._hud_vox_cnt = 0

        # Operator teleop & gesture state
        self._teleop_fwd = 0.0
        self._teleop_lat = 0.0
        self._teleop_up = 0.0
        self._teleop_yaw_rate = 0.0
        self._teleop_ts = 0.0

        self._gesture_until = 0.0
        self._gesture_fwd = 0.0
        self._gesture_lat = 0.0
        self._gesture_yaw_goal: Optional[float] = None
        self._gesture_action = "none"

        self._target_yaw: Optional[float] = None
        self._turn_bias_sign = 1.0
        self._turning_obstacle = False
        self._away_sign = 1.0
        self._away_until = 0.0
        self._smooth_sectors_m: Optional[dict[str, float]] = None
        self._smooth_sector_close: Optional[dict[str, float]] = None
        self._smooth_yaw_rate = 0.0
        self._smooth_v_lat = 0.0
        self._ply_saved_count = 0
        self._last_saved_ply = ""
        self._last_saved_idx = 0
        self._was_armed = False
        self._last_frame_save_ts = 0.0
        self._stop_evt = threading.Event()
        self._arm_req_ts = 0.0

        cam_qos = QoSProfile(
            reliability=ReliabilityPolicy.BEST_EFFORT,
            history=HistoryPolicy.KEEP_LAST,
            depth=1,
        )
        profile_qos = QoSProfile(
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
            history=HistoryPolicy.KEEP_LAST,
            depth=1,
        )
        self._cam_cb_group = MutuallyExclusiveCallbackGroup()
        self._timer_cb_group = MutuallyExclusiveCallbackGroup()
        self._cloud_cb_group = MutuallyExclusiveCallbackGroup()
        self.create_subscription(
            Image, cam_topic, self._on_image, cam_qos, callback_group=self._cam_cb_group
        )
        self.create_subscription(String, "/camera/profile", self._on_camera_profile, profile_qos)
        self.create_subscription(Bool, "/vision/depth/enable", self._on_enable, 10)
        self.create_subscription(String, "/vision/depth/submode", self._on_submode, 10)
        self.create_subscription(Twist, "/vision/depth/teleop", self._on_teleop, 10)
        self.create_subscription(String, "/vision/depth/gesture", self._on_gesture, 10)

        self.status_pub = self.create_publisher(String, "/vision/depth/status", 10)
        self.preview_pub = self.create_publisher(Image, "/vision/depth/preview", cam_qos)
        self.cloud_pub = self.create_publisher(PointCloud2, "/vision/depth/map_cloud", 2)
        self.cmd_sp_pub = self.create_publisher(TrajectorySetpoint, "/vision/depth/cmd_sp", 10)

        self._worker_thread = threading.Thread(target=self._infer_worker, daemon=True)
        self._worker_thread.start()

        self.create_timer(0.05, self._control_tick, callback_group=self._timer_cb_group)
        self.create_timer(0.20, self._status_tick, callback_group=self._timer_cb_group)
        self.create_timer(0.65, self._cloud_tick, callback_group=self._cloud_cb_group)

        if self.show_gui:
            self._gui_drag_start: Optional[tuple[int, int]] = None
            cv2.namedWindow("Depth Explorer", cv2.WINDOW_NORMAL)
            cv2.setMouseCallback("Depth Explorer", self._on_mouse)

        self.get_logger().info(
            f"DepthExplorerNode ready: model={model_path}, provider={self.estimator.active_provider}, "
            f"submode={self.submode}, target_alt={self.target_alt_m:.2f}m, save_map={self.save_map_path}"
        )

    def _on_camera_profile(self, msg: String) -> None:
        try:
            p = json.loads(msg.data)
            hfov = float(p.get("hfov_rad", 1.5708))
            pitch = float(p.get("pitch_rad", 0.18))
            aspect = float(p.get("aspect_ratio", 0.75))
            offset = p.get("offset_frd", [0.16, 0.0, -0.04])
        except Exception:
            return
        with self._map_lock:
            self._has_camera_profile = True
            self.estimator.configure_camera(
                hfov, pitch, aspect_ratio=aspect, cam_offset_frd=offset
            )
            self.voxel_map.configure_camera(hfov, pitch, offset, aspect_ratio=aspect)
        self.get_logger().info(
            f"Configured camera profile: hfov={hfov:.3f}rad pitch={pitch:.3f}rad offset={offset}"
        )

    def _on_image(self, msg: Image) -> None:
        if self.external_mode_ctrl and not self.engaged:
            return
        bgr = imgmsg_to_bgr(msg)
        if bgr is None:
            return
        if not self._has_camera_profile and bgr.shape[1] > 0 and bgr.shape[0] > 0:
            aspect = round(float(bgr.shape[0]) / float(bgr.shape[1]), 4)
            if self._inferred_aspect is None or abs(aspect - self._inferred_aspect) > 0.03:
                self._inferred_aspect = aspect
                with self._map_lock:
                    self.estimator.configure_camera(
                        self.estimator.cam_hfov_rad,
                        self.estimator.cam_pitch_rad,
                        aspect_ratio=aspect,
                    )
                    self.voxel_map.configure_camera(
                        self.voxel_map.cam_hfov_rad,
                        self.voxel_map.cam_pitch_rad,
                        tuple(self.voxel_map.cam_offset_frd),
                        aspect_ratio=aspect,
                    )
        pose = None
        if self.px4.is_ready and self.px4.attitude is not None:
            pose = (self.px4.pos_ned, list(self.px4.attitude.q), self.px4.altitude_agl)
        with self._frame_lock:
            self._latest_bgr = bgr
            self._latest_pose = pose
            self._frame_seq += 1

    def _on_enable(self, msg: Bool) -> None:
        want = bool(msg.data)
        if want == self.engaged:
            return
        self.engaged = want
        if self.engaged:
            self._target_yaw = self.px4.yaw
            with self._pred_lock:
                self._smooth_sectors_m = None
                self._smooth_sector_close = None
            self._away_until = 0.0
            self.get_logger().info(f"DepthExplorer ENGAGED (submode={self.submode})")
        else:
            self.get_logger().info("DepthExplorer DISENGAGED")
            if not self.external_mode_ctrl and self.px4.is_armed and self.px4.is_offboard:
                self.px4.set_hold_mode()

    def _on_submode(self, msg: String) -> None:
        val = str(msg.data).strip().upper()
        if val in ("MANUAL", "EXPLORE", "GESTURE", "HOVER"):
            self.submode = val
            self._turning_obstacle = False
            self.get_logger().info(f"DepthExplorer submode -> {self.submode}")

    def _on_teleop(self, msg: Twist) -> None:
        self._teleop_fwd = _clamp(float(msg.linear.x), -self.max_fwd_speed, self.max_fwd_speed)
        # ROS FLU linear.y (+left) -> right velocity
        self._teleop_lat = _clamp(-float(msg.linear.y), -self.max_lat_speed, self.max_lat_speed)
        self._teleop_up = _clamp(float(msg.linear.z), -0.6, 0.6)
        # ROS FLU angular.z (+CCW left) -> NED yawspeed (+CW right)
        self._teleop_yaw_rate = _clamp(-float(msg.angular.z), -0.8, 0.8)
        self._teleop_ts = time.monotonic()

    def _on_gesture(self, msg: String) -> None:
        try:
            data = json.loads(msg.data)
        except Exception as exc:
            self.get_logger().warning(f"Invalid depth gesture JSON: {exc}")
            return
        gtype = str(data.get("type", "")).lower()
        now = time.monotonic()

        if gtype == "click_steer":
            u = _clamp(float(data.get("u", 0.5)), 0.0, 1.0)
            v = _clamp(float(data.get("v", 0.5)), 0.0, 1.0)
            offset_yaw = (u - 0.5) * self.estimator.cam_hfov_rad
            base_yaw = self._target_yaw if self._target_yaw is not None else self.px4.yaw
            self._gesture_yaw_goal = _wrap_pi(base_yaw + offset_yaw)
            with self._pred_lock:
                pred = self._latest_pred
            click_depth = 3.0
            if pred is not None:
                click_depth, _ = self.estimator.sample_point(pred, u, v)
            if click_depth > self.stop_dist_m:
                self._gesture_fwd = _clamp(0.40 * (click_depth - 0.8), 0.25, self.max_fwd_speed)
                self._gesture_action = f"click_steer(u={u:.2f},d={click_depth:.2f}m)"
                if pred is not None:
                    l_close = max(pred.sector_closeness["far_left"], pred.sector_closeness["left"])
                    r_close = max(pred.sector_closeness["far_right"], pred.sector_closeness["right"])
                    if (u < 0.5 and l_close > 0.65) or (u > 0.5 and r_close > 0.65):
                        self._gesture_fwd = 0.0
                        self._gesture_yaw_goal = base_yaw
                        self._gesture_action = f"click_wall_guard(u={u:.2f})"
            else:
                # Obstacle too close at clicked point: turn away instead of advancing into it
                self._gesture_fwd = 0.0
                self._gesture_yaw_goal = _wrap_pi(base_yaw + (0.55 if u < 0.5 else -0.55))
                self._gesture_action = f"click_avoid(d={click_depth:.2f}m)"
            self._gesture_lat = 0.0
            self._gesture_until = now + float(data.get("duration_s", 2.0))
            self.submode = "GESTURE"

        elif gtype == "drag":
            dx = _clamp(float(data.get("dx", 0.0)), -1.0, 1.0)
            dy = _clamp(float(data.get("dy", 0.0)), -1.0, 1.0)
            base_yaw = self._target_yaw if self._target_yaw is not None else self.px4.yaw
            self._gesture_yaw_goal = _wrap_pi(base_yaw + dx * 0.75)
            self._gesture_fwd = 0.15 if abs(dx) < 0.15 else 0.0
            # Keep lateral nudge gentle & guarded in narrow tunnels
            self._gesture_lat = _clamp(dx * 0.18, -0.20, 0.20)
            # Dragging upward on image (dy < 0) climbs; dragging down descends within safety limits
            self.target_alt_m = _clamp(
                self.target_alt_m - dy * 0.8, self.min_alt_m, self.max_alt_m
            )
            self._gesture_until = now + float(data.get("duration_s", 1.5))
            self._gesture_action = f"drag(dx={dx:+.2f},alt={self.target_alt_m:.2f}m)"
            self.submode = "GESTURE"

        elif gtype in ("double_click", "hover", "brake"):
            self._gesture_fwd = 0.0
            self._gesture_lat = 0.0
            self._gesture_yaw_goal = self.px4.yaw
            self._gesture_until = 0.0
            self._gesture_action = "hover_brake"
            self.submode = "HOVER"

        elif gtype == "explore":
            on = bool(data.get("enabled", True))
            self.submode = "EXPLORE" if on else "HOVER"
            self._turning_obstacle = False
            self._gesture_action = f"explore={on}"

        elif gtype == "mode":
            m = str(data.get("submode", "MANUAL")).upper()
            if m in ("MANUAL", "EXPLORE", "GESTURE", "HOVER"):
                self.submode = m
                self._gesture_action = f"mode={m}"

        elif gtype == "save_map":
            raw_path = str(data.get("path", "") or "").strip()
            out = Path(raw_path).expanduser() if raw_path else self.save_map_path
            if out.suffix.lower() != ".ply" or out.is_symlink():
                return
            self.save_ply_now(out)
            self._gesture_action = f"saved_ply({self._ply_saved_count})"

        elif gtype == "clear_map":
            with self._map_lock:
                self.voxel_map.clear()
            self._gesture_action = "clear_map"

    def save_ply_now(self, out_path: Optional[Path] = None) -> int:
        target = out_path or self.save_map_path
        with self._map_lock:
            cnt = self.voxel_map.save_ply(target)
        self._ply_saved_count = cnt
        self._last_saved_ply = str(target)
        if rclpy.ok():
            try:
                self.get_logger().info(f"Saved 3D PLY map: {target} ({cnt} voxels)")
            except Exception:
                pass
        return cnt

    def _on_mouse(self, event: int, x: int, y: int, _flags: int, _param) -> None:
        if self._latest_pred_bgr is None:
            return
        h, w = self._latest_pred_bgr.shape[:2]
        if w <= 0 or h <= 0:
            return
        if event == cv2.EVENT_LBUTTONDBLCLK:
            m = String()
            m.data = json.dumps({"type": "double_click"})
            self._on_gesture(m)
        elif event == cv2.EVENT_LBUTTONDOWN:
            self._gui_drag_start = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and self._gui_drag_start is not None:
            sx, sy = self._gui_drag_start
            self._gui_drag_start = None
            dx_px = x - sx
            dy_px = y - sy
            m = String()
            if math.hypot(dx_px, dy_px) < 12.0:
                m.data = json.dumps({"type": "click_steer", "u": x / float(w), "v": y / float(h)})
            else:
                m.data = json.dumps({"type": "drag", "dx": dx_px / float(w), "dy": dy_px / float(h)})
            self._on_gesture(m)

    def _infer_worker(self) -> None:
        last_seq = -1
        while not self._stop_evt.is_set():
            if self.external_mode_ctrl and not self.engaged:
                time.sleep(0.05)
                continue
            with self._frame_lock:
                seq = self._frame_seq
                bgr = self._latest_bgr
                pose = self._latest_pose
            if seq == last_seq or bgr is None:
                time.sleep(0.01)
                continue
            last_seq = seq

            alt = pose[2] if pose is not None else self.px4.altitude_agl
            q_ned = pose[1] if pose is not None else None
            pred = self.estimator.estimate(bgr, altitude_agl=alt, q_ned=q_ned)
            now_pred = time.monotonic()
            with self._pred_lock:
                self._latest_pred = pred
                self._latest_pred_bgr = bgr
                self._latest_pred_ts = now_pred
                if self._smooth_sectors_m is None or self._smooth_sector_close is None:
                    self._smooth_sectors_m = dict(pred.sectors_m)
                    self._smooth_sector_close = dict(pred.sector_closeness)
                else:
                    # Asymmetric EMA: react fast when obstacles get closer, decay jumps slowly
                    for name in SECTOR_NAMES:
                        new_d = pred.sectors_m[name]
                        prev_d = self._smooth_sectors_m[name]
                        a_d = 0.65 if new_d < prev_d else 0.35
                        self._smooth_sectors_m[name] = (1.0 - a_d) * prev_d + a_d * new_d

                        new_c = pred.sector_closeness[name]
                        prev_c = self._smooth_sector_close[name]
                        a_c = 0.65 if new_c > prev_c else 0.35
                        self._smooth_sector_close[name] = (1.0 - a_c) * prev_c + a_c * new_c

            now = time.monotonic()
            if pose is not None and (now - self._last_map_ts) >= self.map_update_period_s:
                pos_ned, q_ned, agl = pose
                if agl >= 0.25 or len(self.voxel_map) < 500:
                    with self._map_lock:
                        self.voxel_map.integrate(
                            bgr,
                            pred.depth_m,
                            pos_ned,
                            q_ned,
                            valid_mask=pred.valid_mask,
                        )
                        self._hud_vox_cnt = len(self.voxel_map)
                    self._last_map_ts = now

    def _compute_explore_cmd(
        self,
        pred: DepthPrediction,
        smooth_sectors: Optional[dict[str, float]] = None,
        smooth_close: Optional[dict[str, float]] = None,
    ) -> tuple[float, float, float]:
        sm = smooth_sectors if smooth_sectors is not None else pred.sectors_m
        sc = smooth_close if smooth_close is not None else pred.sector_closeness
        center = sm["center"]
        left_min = min(sm["left"], sm["far_left"])
        right_min = min(sm["right"], sm["far_right"])
        left_avg = 0.55 * sm["left"] + 0.45 * sm["far_left"]
        right_avg = 0.55 * sm["right"] + 0.45 * sm["far_right"]
        front_min = min(sm["left"], sm["center"], sm["right"])
        side_min = min(left_min, right_min)

        blocked_metric = center < self.stop_dist_m or front_min < 0.85 * self.stop_dist_m
        blocked_close = max(sc["center"], sc["left"], sc["right"]) > 0.74
        wing_too_close = side_min < 1.05 or max(sc["far_left"], sc["far_right"]) > 0.75

        if not self._turning_obstacle:
            if blocked_metric or blocked_close:
                self._turning_obstacle = True
                self._turn_bias_sign = 1.0 if right_avg >= left_avg else -1.0
        else:
            if center >= self.resume_dist_m and front_min >= 0.90 * self.stop_dist_m and sc["center"] < 0.58:
                self._turning_obstacle = False

        if self._turning_obstacle:
            v_fwd = -0.10 if (center < 0.80 or sc["center"] > 0.82) else 0.0
            yaw_rate = self._turn_bias_sign * self.explore_yaw_rate
            return v_fwd, 0.0, yaw_rate

        now = time.monotonic()
        if wing_too_close:
            # Commit turn direction briefly so pillar edges don't flip yaw left/right across frames
            if now >= self._away_until:
                self._away_sign = 1.0 if right_avg >= left_avg else -1.0
                self._away_until = now + 0.85
            elif (self._away_sign > 0 and right_min < 0.80 * left_min) or (
                self._away_sign < 0 and left_min < 0.80 * right_min
            ):
                self._away_sign = 1.0 if right_avg >= left_avg else -1.0
                self._away_until = now + 0.85
            self._smooth_yaw_rate = 0.55 * self._smooth_yaw_rate + 0.45 * (self._away_sign * 0.34)
            self._smooth_v_lat = 0.0
            return 0.0, 0.0, self._smooth_yaw_rate

        # Coordinated forward + yaw centering (no blind lateral slide in clutter)
        asym = (right_avg - left_avg) / max(right_avg + left_avg, 0.5)
        c_asym = (sc["far_left"] + 0.7 * sc["left"]) - (sc["far_right"] + 0.7 * sc["right"])
        raw_yaw = _clamp(0.60 * asym + 0.30 * c_asym, -0.34, 0.34)
        self._smooth_yaw_rate = 0.55 * self._smooth_yaw_rate + 0.45 * raw_yaw
        self._smooth_v_lat = 0.0

        v_fwd = _clamp(0.32 * (center - 0.95), 0.16, min(self.max_fwd_speed, 0.42))
        turn_scale = max(0.30, 1.0 - abs(self._smooth_yaw_rate) / 0.36)
        side_scale = _clamp((side_min - 1.15) / 0.95, 0.25, 1.0)
        v_fwd *= min(turn_scale, side_scale)
        return v_fwd, 0.0, self._smooth_yaw_rate

    def _publish_sp(
        self, vx_ned: float, vy_ned: float, vz_ned: float, yawspeed: float, yaw: Optional[float]
    ) -> None:
        if self.external_mode_ctrl:
            sp = TrajectorySetpoint()
            sp.timestamp = int(self.get_clock().now().nanoseconds // 1000)
            sp.position = [float("nan"), float("nan"), float("nan")]
            sp.acceleration = [float("nan"), float("nan"), float("nan")]
            sp.jerk = [float("nan"), float("nan"), float("nan")]
            sp.velocity = [float(vx_ned), float(vy_ned), float(vz_ned)]
            sp.yaw = float("nan") if yaw is None else float(yaw)
            sp.yawspeed = float(yawspeed)
            self.cmd_sp_pub.publish(sp)
        else:
            self.px4.publish_velocity_setpoint(
                vx_ned, vy_ned, vz_ned, yawspeed=yawspeed, yaw=yaw
            )

    def _control_tick(self) -> None:
        # Auto-save accumulated 3D map upon disarm after flight
        if self.px4.is_armed:
            self._was_armed = True
        elif self._was_armed:
            self._was_armed = False
            if len(self.voxel_map) > 50:
                try:
                    self.save_ply_now()
                except Exception:
                    pass

        if not self.engaged or self.px4.local_pos is None:
            return

        now = time.monotonic()
        if not self.external_mode_ctrl and (not self.px4.is_offboard or not self.px4.is_armed):
            if not self.px4.is_ready:
                return
            # Keep streaming valid hover setpoints before requesting OFFBOARD / arm
            cur_yaw = self.px4.yaw
            self._target_yaw = cur_yaw
            self._publish_sp(0.0, 0.0, 0.0, yawspeed=0.0, yaw=cur_yaw)
            if now - self._arm_req_ts > 1.2:
                self._arm_req_ts = now
                self.px4.set_offboard_mode()
                if not self.px4.is_armed:
                    self.px4.arm()
            return

        if self.external_mode_ctrl and not self.px4.is_armed:
            cur_yaw = self.px4.yaw
            self._target_yaw = cur_yaw
            self._publish_sp(0.0, 0.0, 0.0, yawspeed=0.0, yaw=cur_yaw)
            return

        if not self.px4.is_ready:
            # Never drop the 20 Hz setpoint stream if optical flow flickers;
            # hold level velocity=0 instead of letting PX4 trigger blind-land failsafe.
            cur_yaw = self._target_yaw if self._target_yaw is not None else self.px4.yaw
            self._publish_sp(0.0, 0.0, 0.0, yawspeed=0.0, yaw=cur_yaw)
            return

        if self._target_yaw is None:
            self._target_yaw = self.px4.yaw

        with self._pred_lock:
            pred = self._latest_pred
            pred_age = now - self._latest_pred_ts if self._latest_pred_ts > 0.0 else 999.0
            smooth_sectors = dict(self._smooth_sectors_m) if self._smooth_sectors_m is not None else None
            smooth_close = dict(self._smooth_sector_close) if self._smooth_sector_close is not None else None

        v_fwd = 0.0
        v_lat = 0.0
        yaw_rate = 0.0

        if self.submode == "MANUAL":
            if (now - self._teleop_ts) <= 0.65:
                v_fwd = self._teleop_fwd
                v_lat = self._teleop_lat
                yaw_rate = self._teleop_yaw_rate
                if abs(self._teleop_up) > 0.02:
                    self.target_alt_m = _clamp(
                        self.target_alt_m + self._teleop_up * 0.05,
                        self.min_alt_m,
                        self.max_alt_m,
                    )
                if self.manual_collision_guard:
                    if pred is None or pred_age > 1.5:
                        v_fwd = 0.0
                        v_lat = 0.0
                    else:
                        sm = pred.sectors_m
                        sc = pred.sector_closeness
                        front_min = min(sm["left"], sm["center"], sm["right"])
                        side_min = min(sm["far_left"], sm["far_right"])
                        front_close = max(sc["left"], sc["center"], sc["right"])
                        left_min = min(sm["far_left"], sm["left"])
                        right_min = min(sm["far_right"], sm["right"])
                        if v_fwd > 0.0:
                            if front_min < 1.15 or side_min < 0.95 or front_close > 0.76:
                                v_fwd = 0.0
                            elif front_min < 1.65:
                                v_fwd *= (front_min - 1.15) / 0.50
                        if v_lat < 0.0 and left_min < 1.25:
                            v_lat = 0.0
                        elif v_lat > 0.0 and right_min < 1.25:
                            v_lat = 0.0

        elif self.submode == "EXPLORE":
            if pred is not None and pred_age <= 1.5:
                v_fwd, v_lat, yaw_rate = self._compute_explore_cmd(
                    pred, smooth_sectors=smooth_sectors, smooth_close=smooth_close
                )

        elif self.submode == "GESTURE":
            if now <= self._gesture_until:
                v_fwd = self._gesture_fwd
                v_lat = self._gesture_lat
                if pred is not None:
                    sm = pred.sectors_m
                    sc = pred.sector_closeness
                    front_min = min(sm["left"], sm["center"], sm["right"])
                    front_close = max(sc["left"], sc["center"], sc["right"])
                    left_min = min(sm["far_left"], sm["left"])
                    right_min = min(sm["far_right"], sm["right"])
                    left_close = max(sc["far_left"], sc["left"])
                    right_close = max(sc["far_right"], sc["right"])
                    if v_fwd > 0.0 and (
                        front_min < 1.45
                        or min(left_min, right_min) < 1.45
                        or front_close > 0.68
                        or max(left_close, right_close) > 0.72
                    ):
                        v_fwd = 0.0
                    if v_lat < 0.0 and (left_min < 1.85 or left_close > 0.68):
                        v_lat = 0.0
                    if v_lat > 0.0 and (right_min < 1.85 or right_close > 0.68):
                        v_lat = 0.0
                if self._gesture_yaw_goal is not None:
                    err = _wrap_pi(self._gesture_yaw_goal - self._target_yaw)
                    yaw_rate = _clamp(1.2 * err, -0.50, 0.50)
            else:
                self.submode = "HOVER"
                self._gesture_action = "gesture_done->hover"

        elif self.submode == "HOVER":
            v_fwd = 0.0
            v_lat = 0.0
            yaw_rate = 0.0

        self._target_yaw = _wrap_pi(self._target_yaw + yaw_rate * 0.05)
        vx_ned, vy_ned = body_to_ned_vel(v_fwd, v_lat, self.px4.yaw)
        vz_ned = _clamp(-1.1 * (self.target_alt_m - self.px4.altitude_agl), -0.55, 0.55)
        self._publish_sp(
            vx_ned, vy_ned, vz_ned, yawspeed=yaw_rate, yaw=self._target_yaw
        )

    def _render_hud(self, bgr: np.ndarray, pred: Optional[DepthPrediction]) -> np.ndarray:
        canvas = bgr.copy()
        h, w = canvas.shape[:2]
        if pred is not None:
            depth_vis = self.estimator.colorize(pred, out_size=(200, 150))
            canvas[8:158, w - 208 : w - 8] = depth_vis
            cv2.rectangle(canvas, (w - 208, 8), (w - 8, 158), (255, 255, 255), 1)

            # Sector clearance bars across bottom
            bw = w // 5
            for i, name in enumerate(SECTOR_NAMES):
                dm = pred.sectors_m[name]
                x0, x1 = i * bw + 6, (i + 1) * bw - 6
                col = (0, 210, 60) if dm >= self.resume_dist_m else (
                    (0, 190, 255) if dm >= self.stop_dist_m else (40, 40, 240)
                )
                bar_h = int(_clamp(dm / 5.0, 0.05, 1.0) * 32)
                cv2.rectangle(canvas, (x0, h - 10 - bar_h), (x1, h - 10), col, -1)
                cv2.putText(
                    canvas,
                    f"{dm:.1f}m",
                    (x0 + 8, h - 46),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.46,
                    col,
                    1,
                )

        # Mini top-down 2D map inset from cached _cloud_tick snapshot (no heavy voxel copy at 5 Hz)
        vox_cnt = self._hud_vox_cnt
        xyz = self._hud_xyz
        traj = self._hud_traj
        mx, my, ms = w - 148, 168, 140
        cv2.rectangle(canvas, (mx, my), (mx + ms, my + ms), (25, 25, 25), -1)
        cv2.rectangle(canvas, (mx, my), (mx + ms, my + ms), (180, 180, 180), 1)
        pn, pe, _ = self.px4.pos_ned
        # Map +/-12 m around drone ENU (pe, pn)
        scale = ms / 24.0
        if len(xyz) > 0:
            dx = np.rint((xyz[:, 0] - pe) * scale + ms * 0.5).astype(np.int32)
            dy = np.rint(ms * 0.5 - (xyz[:, 1] - pn) * scale).astype(np.int32)
            ok = (dx >= 1) & (dx < ms - 1) & (dy >= 1) & (dy < ms - 1)
            canvas[my + dy[ok], mx + dx[ok]] = (90, 230, 255)
        for px_e, py_n, _ in traj[::3]:
            ix = int(round((px_e - pe) * scale + ms * 0.5))
            iy = int(round(ms * 0.5 - (py_n - pn) * scale))
            if 1 <= ix < ms - 1 and 1 <= iy < ms - 1:
                cv2.circle(canvas, (mx + ix, my + iy), 1, (0, 255, 0), -1)
        cv2.circle(canvas, (mx + ms // 2, my + ms // 2), 3, (0, 0, 255), -1)

        c_str = f"{pred.sectors_m['center']:.2f}m" if pred else "--"
        ms_str = f"{pred.inference_ms:.0f}ms" if pred else "--"
        cv2.putText(
            canvas,
            f"{self.submode} {'ON' if self.engaged else 'STBY'} alt={self.px4.altitude_agl:.2f}/{self.target_alt_m:.2f}m C={c_str} vox={vox_cnt} ({ms_str})",
            (10, 26),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.54,
            (0, 255, 180),
            2,
        )
        return canvas

    def _status_tick(self) -> None:
        if self._stop_evt.is_set() or not rclpy.ok():
            return
        with self._pred_lock:
            pred = self._latest_pred
            bgr = self._latest_pred_bgr

        status = {
            "engaged": self.engaged,
            "submode": self.submode,
            "armed": self.px4.is_armed,
            "offboard": self.px4.is_offboard,
            "is_ready": self.px4.is_ready,
            "alt_m": round(self.px4.altitude_agl, 3),
            "target_alt_m": round(self.target_alt_m, 3),
            "pos_ned": [round(v, 3) for v in self.px4.pos_ned],
            "yaw": round(self.px4.yaw, 3),
            "voxels": len(self.voxel_map),
            "turning": self._turning_obstacle,
            "gesture_action": self._gesture_action,
            "ply_saved_count": self._ply_saved_count,
            "last_saved_ply": self._last_saved_ply,
        }
        if pred is not None:
            status["sectors_m"] = {k: round(v, 3) for k, v in pred.sectors_m.items()}
            status["min_clearance_m"] = round(min(pred.sectors_m.values()), 3)
            status["inference_ms"] = round(pred.inference_ms, 1)
            status["scale_source"] = pred.scale_source
        msg = String()
        msg.data = json.dumps(status)
        try:
            self.status_pub.publish(msg)

            if bgr is not None:
                hud = self._render_hud(bgr, pred)
                hh, hw = hud.shape[:2]
                if hw > 640:
                    hud_pub = cv2.resize(
                        hud, (640, max(1, int(round(640.0 * hh / hw)))), interpolation=cv2.INTER_AREA
                    )
                else:
                    hud_pub = hud
                self.preview_pub.publish(bgr_to_imgmsg(hud_pub, frame_id="camera_link"))
                if self.save_dir is not None and (time.monotonic() - self._last_frame_save_ts) >= 2.0:
                    self._last_frame_save_ts = time.monotonic()
                    self._last_saved_idx += 1
                    cv2.imwrite(str(self.save_dir / f"depth_{self._last_saved_idx:03d}.jpg"), hud)
                if self.show_gui:
                    cv2.imshow("Depth Explorer", hud)
                    k = cv2.waitKey(1) & 0xFF
                    if k != 255:
                        self._handle_key(k)
        except Exception:
            pass

    def _handle_key(self, k: int) -> None:
        ch = chr(k).lower() if k < 128 else ""
        t = Twist()
        if ch == "w":
            t.linear.x = 0.5
        elif ch == "s":
            t.linear.x = -0.4
        elif ch == "a":
            t.angular.z = 0.45
        elif ch == "d":
            t.angular.z = -0.45
        elif ch == "q":
            t.linear.z = 0.35
        elif ch == "z":
            t.linear.z = -0.35
        elif ch == "e":
            m = String()
            m.data = json.dumps({"type": "explore", "enabled": self.submode != "EXPLORE"})
            self._on_gesture(m)
            return
        elif ch == "p":
            self.save_ply_now()
            return
        else:
            return
        self.submode = "MANUAL"
        self._on_teleop(t)

    def _cloud_tick(self) -> None:
        if self._stop_evt.is_set() or not rclpy.ok():
            return
        with self._map_lock:
            n_vox = len(self.voxel_map)
            if n_vox == 0:
                return
            xyz_snap, _ = self.voxel_map.get_points_and_colors(max_points=2500)
            traj_snap = list(self.voxel_map.trajectory_enu[-200:])
            pc2 = self.voxel_map.to_pointcloud2(self.get_clock().now().to_msg(), frame_id="map")
        self._hud_xyz = xyz_snap
        self._hud_traj = traj_snap
        self._hud_vox_cnt = n_vox
        self.cloud_pub.publish(pc2)

    def shutdown(self) -> None:
        self._stop_evt.set()
        if self._worker_thread.is_alive():
            self._worker_thread.join(timeout=1.5)
        with self._map_lock:
            has_voxels = len(self.voxel_map) > 0
        if has_voxels:
            try:
                self.save_ply_now()
            except Exception as exc:
                self.get_logger().warning(f"Failed saving PLY on shutdown: {exc}")
        if self.show_gui:
            cv2.destroyAllWindows()


def main(args=None) -> None:
    rclpy.init(args=args)
    node = DepthExplorerNode()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    try:
        executor.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        executor.shutdown()
        node.shutdown()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
