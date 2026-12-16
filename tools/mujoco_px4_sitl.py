#!/usr/bin/env python3
"""Lightweight MuJoCo <-> PX4 SITL (simulator_mavlink) + ROS 2 Camera Bridge.

Replaces Gazebo Harmonic with MuJoCo 3.x for low-overhead SITL testing of
PX4 offboard vision nodes (`depth_explorer_node`, `person_track_node`,
`px4_vision_modes`) and `GCS-Desktop`.

Architecture:
  - Listens on TCP port 4560 for PX4 `simulator_mavlink` (airframe 10016_none_iris).
  - Runs 250 Hz lockstep physics in MuJoCo (`HIL_SENSOR` + `HIL_GPS` -> PX4,
    `HIL_ACTUATOR_CONTROLS` <- PX4).
  - Renders a forward-facing RGB camera (640x480, 90 deg HFOV, 10.3 deg down pitch)
    at 15 Hz via `mujoco.Renderer` and publishes `/camera/image_raw` + `/camera/profile`
    in the exact format expected by `depth_explorer_node` and `person_track_node`.
  - Optionally computes ground-truth raycast sector clearances (`mj_ray`) matching
    `depth_estimator.py`'s forward horizon ROI for quantitative depth validation.
"""
from __future__ import annotations

import argparse
import array
import json
import math
import os
from pathlib import Path
import resource
import signal
import socket
import sys
import threading
import time
from typing import Optional

import cv2
import mujoco
import numpy as np
from pymavlink import mavutil
from pymavlink.dialects.v20 import common as mavlink2

try:
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
    from sensor_msgs.msg import Image
    from std_msgs.msg import String
except ImportError:
    rclpy = None
    Node = object
    Image = None
    String = None

# Coordinate transforms: MuJoCo World=ENU, Body=FLU <-> PX4 World=NED, Body=FRD
_P_NED_ENU = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0]], dtype=np.float64)
_P_FRD_FLU = np.array([[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]], dtype=np.float64)

# Home reference (Zurich, matching PX4 SITL default)
_HOME_LAT = 47.397742
_HOME_LON = 8.545594
_HOME_ALT_M = 488.0

# Earth magnetic field in NED (Gauss)
_MAG_NED = np.array([0.215, 0.011, 0.431], dtype=np.float64)

# Motor parameters matching 10016_none_iris (mass=1.5 kg, hover throttle=0.50)
_DRONE_MASS_KG = 1.50
_GRAVITY = 9.80665
_HOVER_THROTTLE = 0.50
_MAX_MOTOR_THRUST_N = (_DRONE_MASS_KG * _GRAVITY) / (4.0 * _HOVER_THROTTLE)  # 7.355 N

# Camera extrinsics/intrinsics matching x500_vision_flow
_CAM_W = 640
_CAM_H = 480
_CAM_HFOV_RAD = 1.5707963  # 90 deg
_CAM_PITCH_RAD = 0.18      # ~10.3 deg downward
_CAM_OFFSET_FRD = (0.16, 0.0, -0.04)
_CAM_VFOV_DEG = math.degrees(2.0 * math.atan(math.tan(0.5 * _CAM_HFOV_RAD) * (_CAM_H / _CAM_W)))

_SECTOR_NAMES = ("far_left", "left", "center", "right", "far_right")


def build_corridor_mjcf() -> str:
    """Build a textured MuJoCo corridor & obstacle arena with an Iris quadrotor."""
    sin_p = math.sin(_CAM_PITCH_RAD)
    cos_p = math.cos(_CAM_PITCH_RAD)
    # Camera axes in FLU body frame: +X=right (-Y_flu), +Y=up (sin_p, 0, cos_p), -Z=forward (cos_p, 0, -sin_p)
    cam_xyaxes = f"0 -1 0 {sin_p:.6f} 0 {cos_p:.6f}"
    cam_pos = f"{_CAM_OFFSET_FRD[0]:.3f} {-_CAM_OFFSET_FRD[1]:.3f} {-_CAM_OFFSET_FRD[2]:.3f}"

    # Rotor specs from 10016_none_iris in FRD (px, py, km) -> FLU (px, -py, 0)
    rotors = [
        ("m0", 0.1515, -0.2450, 0.05),   # Front-Right (CW in FRD -> -km in FLU)
        ("m1", -0.1515, 0.1875, 0.05),   # Back-Left (CW)
        ("m2", 0.1515, 0.2450, -0.05),   # Front-Left (CCW)
        ("m3", -0.1515, -0.1875, -0.05), # Back-Right (CCW)
    ]
    rotor_sites = "\n".join(
        f'      <site name="{name}" pos="{px:.4f} {py_flu:.4f} 0.0" size="0.02"/>'
        for name, px, py_flu, _ in rotors
    )
    rotor_vis = "\n".join(
        f'      <geom name="arm_{name}" type="capsule" fromto="0 0 0 {px:.4f} {py_flu:.4f} 0" size="0.015" rgba="0.2 0.2 0.25 1"/>\n'
        f'      <geom name="prop_{name}" type="cylinder" pos="{px:.4f} {py_flu:.4f} 0.02" size="0.11 0.005" rgba="0.1 0.1 0.1 0.7" contype="0" conaffinity="0"/>'
        for name, px, py_flu, _ in rotors
    )
    motor_acts = "\n".join(
        f'    <motor name="{name}" site="{name}" gear="0 0 {_MAX_MOTOR_THRUST_N:.4f} 0 0 {-km * _MAX_MOTOR_THRUST_N:.5f}" ctrlrange="0 1" ctrllimited="true"/>'
        for name, _, _, km in rotors
    )

    return f"""<mujoco model="px4_vision_corridor">
  <compiler angle="radian" coordinate="local"/>
  <option timestep="0.002" gravity="0 0 -{_GRAVITY:.5f}" integrator="RK4"/>

  <visual>
    <global offwidth="{_CAM_W}" offheight="{_CAM_H}"/>
    <headlight ambient="0.45 0.45 0.48" diffuse="0.7 0.7 0.7" specular="0.2 0.2 0.2"/>
    <map znear="0.05" zfar="80"/>
  </visual>

  <asset>
    <texture name="sky" type="skybox" builtin="gradient" rgb1="0.35 0.55 0.78" rgb2="0.12 0.16 0.22" width="256" height="256"/>
    <texture name="tex_floor" type="2d" builtin="checker" rgb1="0.26 0.28 0.30" rgb2="0.42 0.44 0.46" width="512" height="512" mark="edge" markrgb="0.18 0.20 0.22"/>
    <texture name="tex_wall" type="2d" builtin="checker" rgb1="0.68 0.62 0.54" rgb2="0.52 0.47 0.41" width="512" height="512" mark="cross" markrgb="0.35 0.32 0.28"/>
    <texture name="tex_pillar" type="2d" builtin="checker" rgb1="0.72 0.28 0.20" rgb2="0.54 0.20 0.14" width="256" height="256"/>
    <texture name="tex_crate" type="2d" builtin="checker" rgb1="0.22 0.50 0.68" rgb2="0.16 0.36 0.50" width="256" height="256"/>
    <texture name="tex_green" type="2d" builtin="checker" rgb1="0.24 0.58 0.34" rgb2="0.18 0.44 0.26" width="256" height="256"/>

    <material name="mat_floor" texture="tex_floor" texrepeat="24 24" texuniform="true" reflectance="0.0"/>
    <material name="mat_wall" texture="tex_wall" texrepeat="6 2" texuniform="true"/>
    <material name="mat_pillar" texture="tex_pillar" texrepeat="2 4" texuniform="true"/>
    <material name="mat_crate" texture="tex_crate" texrepeat="2 2" texuniform="true"/>
    <material name="mat_green" texture="tex_green" texrepeat="2 3" texuniform="true"/>
  </asset>

  <worldbody>
    <light name="sun" pos="0 6 12" dir="0.2 0.1 -1" diffuse="0.85 0.85 0.82" castshadow="true"/>
    <light name="corridor_1" pos="0 4 3.4" dir="0 0 -1" diffuse="0.6 0.6 0.6" castshadow="false"/>
    <light name="corridor_2" pos="0 12 3.4" dir="0 0 -1" diffuse="0.6 0.6 0.6" castshadow="false"/>

    <!-- Textured ground plane -->
    <geom name="floor" type="plane" pos="0 0 0" size="40 40 0.1" material="mat_floor"/>

    <!-- Corridor outer walls (North corridor from y=-4 to y=+17, width 7.6m: x=-3.8..+3.8) -->
    <geom name="wall_west" type="box" pos="-3.8 6.5 1.8" size="0.2 10.5 1.8" material="mat_wall"/>
    <geom name="wall_east_near" type="box" pos="3.8 1.5 1.8" size="0.2 5.5 1.8" material="mat_wall"/>
    <geom name="wall_east_far" type="box" pos="3.8 14.5 1.8" size="0.2 2.5 1.8" material="mat_wall"/>
    <geom name="wall_south" type="box" pos="0.0 -4.0 1.8" size="4.0 0.2 1.8" material="mat_wall"/>
    <geom name="wall_north" type="box" pos="0.0 17.0 1.8" size="4.0 0.2 1.8" material="mat_wall"/>

    <!-- East wing opening at y=7..12 so drone can also explore right -->
    <geom name="wing_north" type="box" pos="8.0 12.2 1.8" size="4.2 0.2 1.8" material="mat_wall"/>
    <geom name="wing_south" type="box" pos="8.0 6.8 1.8" size="4.2 0.2 1.8" material="mat_wall"/>
    <geom name="wing_end" type="box" pos="12.2 9.5 1.8" size="0.2 2.9 1.8" material="mat_wall"/>

    <!-- Staggered obstacles / pillars along the corridor for Depth Explore avoidance & 3D mapping -->
    <geom name="pillar_left_1" type="box" pos="-1.25 4.2 1.4" size="0.45 0.45 1.4" material="mat_pillar"/>
    <geom name="crate_right_1" type="box" pos="1.55 6.4 0.9" size="0.65 0.55 0.9" material="mat_crate"/>
    <geom name="pillar_center" type="box" pos="-0.20 9.6 1.5" size="0.50 0.50 1.5" material="mat_green"/>
    <geom name="crate_left_2" type="box" pos="-1.85 12.8 1.1" size="0.60 0.60 1.1" material="mat_crate"/>
    <geom name="pillar_right_2" type="box" pos="1.75 13.6 1.4" size="0.45 0.45 1.4" material="mat_pillar"/>
    <geom name="wing_pillar" type="box" pos="7.8 9.5 1.4" size="0.50 0.50 1.4" material="mat_green"/>

    <!-- Quadrotor (Body frame FLU; spawned at (0,0,0.08) facing North +Y_ENU -> yaw=0 in PX4 NED) -->
    <body name="drone" pos="0.0 0.0 0.08" quat="0.70710678 0 0 0.70710678">
      <freejoint name="root"/>
      <inertial pos="0 0 0" mass="{_DRONE_MASS_KG:.3f}" diaginertia="0.025 0.025 0.045"/>
      <geom name="chassis" type="box" pos="0 0 0" size="0.14 0.14 0.05" rgba="0.15 0.15 0.18 1"/>
      <geom name="nose_marker" type="box" pos="0.13 0 0.02" size="0.03 0.05 0.02" rgba="0.9 0.25 0.1 1" contype="0" conaffinity="0"/>
      <site name="imu" pos="0 0 0" size="0.01"/>
      <camera name="front_cam" pos="{cam_pos}" xyaxes="{cam_xyaxes}" fovy="{_CAM_VFOV_DEG:.4f}"/>
{rotor_sites}
{rotor_vis}
    </body>
  </worldbody>

  <sensor>
    <accelerometer name="acc" site="imu"/>
    <gyro name="gyro" site="imu"/>
  </sensor>

  <actuator>
{motor_acts}
  </actuator>
</mujoco>
"""


def _rotmat_to_quat_wxyz(R: np.ndarray) -> np.ndarray:
    """Convert 3x3 rotation matrix to Hamilton quaternion [w, x, y, z]."""
    tr = float(R[0, 0] + R[1, 1] + R[2, 2])
    if tr > 0.0:
        s = 2.0 * math.sqrt(tr + 1.0)
        w = 0.25 * s
        x = (R[2, 1] - R[1, 2]) / s
        y = (R[0, 2] - R[2, 0]) / s
        z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = 2.0 * math.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2])
        w = (R[2, 1] - R[1, 2]) / s
        x = 0.25 * s
        y = (R[0, 1] + R[1, 0]) / s
        z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = 2.0 * math.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2])
        w = (R[0, 2] - R[2, 0]) / s
        x = (R[0, 1] + R[1, 0]) / s
        y = 0.25 * s
        z = (R[1, 2] + R[2, 1]) / s
    else:
        s = 2.0 * math.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1])
        w = (R[1, 0] - R[0, 1]) / s
        x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s
        z = 0.25 * s
    q = np.array([w, x, y, z], dtype=np.float64)
    return q / max(1e-12, float(np.linalg.norm(q)))


def _bgr_to_imgmsg(bgr: np.ndarray, stamp, frame_id: str = "camera_link") -> Image:
    if not bgr.flags["C_CONTIGUOUS"]:
        bgr = np.ascontiguousarray(bgr)
    msg = Image()
    msg.header.stamp = stamp
    msg.header.frame_id = frame_id
    msg.height, msg.width = bgr.shape[:2]
    msg.encoding = "bgr8"
    msg.is_bigendian = 0
    msg.step = msg.width * 3
    buf = array.array("B")
    buf.frombytes(bgr.tobytes())
    msg.data = buf
    return msg


class MujocoPx4Bridge:
    """Runs MuJoCo lockstep physics with PX4 simulator_mavlink and ROS 2 camera publishing."""

    def __init__(
        self,
        tcp_port: int = 4560,
        cam_hz: float = 15.0,
        rtf_target: float = 1.0,
        live_view: bool = False,
        stats_path: Optional[Path] = None,
    ) -> None:
        self.tcp_port = int(tcp_port)
        self.cam_hz = float(cam_hz)
        self.rtf_target = max(0.2, float(rtf_target))
        self.live_view = bool(live_view)
        self.stats_path = stats_path

        self.model = mujoco.MjModel.from_xml_string(build_corridor_mjcf())
        self.data = mujoco.MjData(self.model)
        self.renderer = mujoco.Renderer(self.model, height=_CAM_H, width=_CAM_W)
        self.drone_body_id = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_BODY, "drone")
        self.cam_id = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_CAMERA, "front_cam")

        # Settle initial pose
        mujoco.mj_forward(self.model, self.data)

        self._stop = threading.Event()
        self._u_cmd = np.zeros(4, dtype=np.float64)
        self._u_motor = np.zeros(4, dtype=np.float64)
        self._armed = False
        self._sim_time_us = 0
        self._lock = threading.Lock()

        # Performance & ground-truth tracking
        self._step_times_ms: list[float] = []
        self._render_times_ms: list[float] = []
        self._pub_times_ms: list[float] = []
        self._gt_times_ms: list[float] = []
        self._gt_samples: list[dict] = []
        self._frames_published = 0
        self._rng = np.random.default_rng(42)

        # ROS 2 camera publisher
        self._ros_node: Optional[Node] = None
        self._img_pub = None
        self._prof_pub = None
        if rclpy is not None:
            if not rclpy.ok():
                rclpy.init()
            self._ros_node = rclpy.create_node("mujoco_camera_node")
            cam_qos = QoSProfile(
                reliability=ReliabilityPolicy.BEST_EFFORT,
                history=HistoryPolicy.KEEP_LAST,
                depth=1,
            )
            prof_qos = QoSProfile(
                reliability=ReliabilityPolicy.RELIABLE,
                durability=DurabilityPolicy.TRANSIENT_LOCAL,
                history=HistoryPolicy.KEEP_LAST,
                depth=1,
            )
            self._img_pub = self._ros_node.create_publisher(Image, "/camera/image_raw", cam_qos)
            self._prof_pub = self._ros_node.create_publisher(String, "/camera/profile", prof_qos)
            prof = {
                "gz_topic": "mujoco://x500_vision/front_cam",
                "width": _CAM_W,
                "height": _CAM_H,
                "aspect_ratio": round(_CAM_H / float(_CAM_W), 6),
                "hfov_rad": round(_CAM_HFOV_RAD, 6),
                "pitch_rad": round(_CAM_PITCH_RAD, 6),
                "offset_frd": list(_CAM_OFFSET_FRD),
            }
            pmsg = String()
            pmsg.data = json.dumps(prof)
            self._prof_pub.publish(pmsg)

    def ground_truth_sectors(self) -> dict[str, float]:
        """Cast MuJoCo rays in the forward horizon ROI to measure true 5-sector clearances."""
        cam_pos = self.data.cam_xpos[self.cam_id].copy()
        # cam_xmat columns: [right, up, -forward]
        R_cam = self.data.cam_xmat[self.cam_id].reshape(3, 3)
        right_vec = R_cam[:, 0]
        up_vec = R_cam[:, 1]
        fwd_vec = -R_cam[:, 2]

        # Match depth_estimator.py forward horizon ROI [-0.18, +0.32] rad around horizon
        half_w = math.tan(0.5 * _CAM_HFOV_RAD)
        # Body yaw pitch-free forward/up for ray angles
        geomgroup = np.ones(6, dtype=np.uint8)
        geomid = np.zeros(1, dtype=np.int32)
        sectors: dict[str, float] = {}
        pitch_offsets = np.linspace(-0.08, 0.14, 3)
        for s_idx, s_name in enumerate(_SECTOR_NAMES):
            u0 = -1.0 + 0.4 * s_idx
            u1 = u0 + 0.4
            u_vals = np.linspace(u0 + 0.05, u1 - 0.05, 5)
            dists: list[float] = []
            for u in u_vals:
                for dp in pitch_offsets:
                    d_vec = fwd_vec + (u * half_w) * right_vec - math.tan(dp) * up_vec
                    d_vec = d_vec / np.linalg.norm(d_vec)
                    r = float(
                        mujoco.mj_ray(
                            self.model,
                            self.data,
                            cam_pos,
                            d_vec,
                            geomgroup,
                            1,
                            self.drone_body_id,
                            geomid,
                        )
                    )
                    if r > 0.0:
                        dists.append(min(r, 12.0))
                    else:
                        dists.append(12.0)
            sectors[s_name] = round(float(np.percentile(dists, 6)), 3)
        return sectors

    def _send_hil_sensor(
        self,
        mav: mavlink2.MAVLink,
        conn: socket.socket,
        t_us: int,
        send_mag_baro: bool = True,
    ) -> None:
        acc_flu = self.data.sensor("acc").data
        gyro_flu = self.data.sensor("gyro").data
        # FLU -> FRD + realistic tiny sensor noise (prevents PX4 stuck-sensor detection)
        xacc = float(acc_flu[0] + self._rng.normal(0.0, 0.008))
        yacc = float(-acc_flu[1] + self._rng.normal(0.0, 0.008))
        zacc = float(-acc_flu[2] + self._rng.normal(0.0, 0.008))
        xgyro = float(gyro_flu[0] + self._rng.normal(0.0, 0.0008))
        ygyro = float(-gyro_flu[1] + self._rng.normal(0.0, 0.0008))
        zgyro = float(-gyro_flu[2] + self._rng.normal(0.0, 0.0008))

        fields = 0x003F  # ACCEL | GYRO
        xmag = ymag = zmag = 0.0
        abs_press_hpa = 0.0
        alt_msl = 0.0
        if send_mag_baro:
            R_enu_flu = self.data.xmat[self.drone_body_id].reshape(3, 3)
            R_ned_frd = _P_NED_ENU @ R_enu_flu @ _P_FRD_FLU
            mag_frd = (R_ned_frd.T @ _MAG_NED) + self._rng.normal(0.0, 0.001, size=3)
            xmag, ymag, zmag = float(mag_frd[0]), float(mag_frd[1]), float(mag_frd[2])

            alt_msl = _HOME_ALT_M + float(self.data.qpos[2])
            abs_press_hpa = (
                1013.25 * ((1.0 - 2.25577e-5 * alt_msl) ** 5.25588)
                + float(self._rng.normal(0.0, 0.005))
            )
            fields = 0x1BFF  # ACCEL | GYRO | MAG | BARO

        msg = mav.hil_sensor_encode(
            time_usec=t_us,
            xacc=xacc,
            yacc=yacc,
            zacc=zacc,
            xgyro=xgyro,
            ygyro=ygyro,
            zgyro=zgyro,
            xmag=xmag,
            ymag=ymag,
            zmag=zmag,
            abs_pressure=float(abs_press_hpa),
            diff_pressure=0.0,
            pressure_alt=float(alt_msl),
            temperature=20.0,
            fields_updated=fields,
            id=0,
        )
        conn.sendall(msg.pack(mav))

    def _send_hil_gps(self, mav: mavlink2.MAVLink, conn: socket.socket, t_us: int) -> None:
        pos_enu = self.data.qpos[0:3]
        vel_enu = self.data.qvel[0:3]
        east, north, up = float(pos_enu[0]), float(pos_enu[1]), float(pos_enu[2])
        ve, vn, vu = float(vel_enu[0]), float(vel_enu[1]), float(vel_enu[2])
        lat = int(round((_HOME_LAT + north / 111319.5) * 1e7))
        lon = int(round((_HOME_LON + east / (111319.5 * math.cos(math.radians(_HOME_LAT)))) * 1e7))
        alt = int(round((_HOME_ALT_M + up) * 1e3))
        vn_cms = int(round(vn * 100.0))
        ve_cms = int(round(ve * 100.0))
        vd_cms = int(round(-vu * 100.0))
        vel_cms = int(round(math.hypot(vn, ve) * 100.0))
        cog = 65535
        if vel_cms > 20:
            cog = int(round(math.degrees(math.atan2(ve, vn)) % 360.0 * 100.0))

        msg = mav.hil_gps_encode(
            time_usec=t_us,
            fix_type=3,
            lat=lat,
            lon=lon,
            alt=alt,
            eph=100,
            epv=150,
            vel=vel_cms,
            vn=vn_cms,
            ve=ve_cms,
            vd=vd_cms,
            cog=cog,
            satellites_visible=10,
            id=0,
            yaw=0,
        )
        conn.sendall(msg.pack(mav))

    def _publish_camera(self) -> None:
        t0 = time.perf_counter()
        self.renderer.update_scene(self.data, camera="front_cam")
        rgb = self.renderer.render()
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        render_ms = (time.perf_counter() - t0) * 1000.0
        self._render_times_ms.append(render_ms)

        if self._ros_node is not None and self._img_pub is not None and rclpy.ok():
            tp0 = time.perf_counter()
            stamp = self._ros_node.get_clock().now().to_msg()
            self._img_pub.publish(_bgr_to_imgmsg(bgr, stamp, frame_id="camera_link"))
            self._frames_published += 1
            rclpy.spin_once(self._ros_node, timeout_sec=0.0)
            self._pub_times_ms.append((time.perf_counter() - tp0) * 1000.0)

        if self.live_view:
            cv2.imshow("MuJoCo Front Camera", bgr)
            cv2.waitKey(1)

    def run(self) -> int:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.tcp_port))
        srv.listen(1)
        srv.settimeout(1.0)
        print(f"[mujoco] Listening for PX4 simulator_mavlink on TCP :{self.tcp_port}...", flush=True)

        conn: Optional[socket.socket] = None
        while not self._stop.is_set():
            try:
                conn, addr = srv.accept()
                break
            except socket.timeout:
                continue

        if conn is None:
            srv.close()
            return 0

        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(0.015)
        print(f"[mujoco] PX4 connected from {addr}", flush=True)

        mav = mavlink2.MAVLink(None)
        mav.srcSystem = 1
        mav.srcComponent = 1
        mav_rx = mavlink2.MAVLink(None)

        dt_px4_s = 0.004  # 250 Hz PX4 lockstep
        dt_px4_us = 4000
        substeps = 2      # 2 x 2ms MuJoCo RK4
        cam_every_steps = max(1, int(round((1.0 / self.cam_hz) / dt_px4_s)))
        gps_every_steps = 25  # 10 Hz
        gt_every_steps = 125  # 2 Hz ground-truth logging

        # Wait briefly for PX4 initial heartbeat
        t_wait0 = time.monotonic()
        got_hb = False
        while not self._stop.is_set() and (time.monotonic() - t_wait0) < 5.0 and not got_hb:
            try:
                chunk = conn.recv(4096)
                for b in chunk:
                    m = mav_rx.parse_char(bytes([b]))
                    if m is not None and m.get_msgId() == mavlink2.MAVLINK_MSG_ID_HEARTBEAT:
                        got_hb = True
            except socket.timeout:
                pass

        wall_t0 = time.monotonic()
        sim_step = 0
        self._sim_time_us = 1_000_000  # start at 1.0s

        try:
            while not self._stop.is_set():
                step_t0 = time.perf_counter()

                # 1. Motor lag + aerodynamic damping + MuJoCo substeps
                tau = 0.020
                alpha = dt_px4_s / (tau + dt_px4_s)
                self._u_motor += alpha * (self._u_cmd - self._u_motor)
                self.data.ctrl[:4] = self._u_motor
                # Gentle linear air drag on body for realistic damping
                vel_lin = self.data.qvel[0:3]
                vel_ang = self.data.qvel[3:6]
                self.data.xfrc_applied[self.drone_body_id, 0:3] = -0.25 * vel_lin
                self.data.xfrc_applied[self.drone_body_id, 3:6] = -0.008 * vel_ang

                for _ in range(substeps):
                    mujoco.mj_step(self.model, self.data)

                self._sim_time_us += dt_px4_us
                sim_step += 1

                # 2. Send HIL_SENSOR (drives PX4 lockstep) and periodic HIL_GPS
                self._send_hil_sensor(mav, conn, self._sim_time_us, send_mag_baro=(sim_step % 5 == 0))
                if sim_step % gps_every_steps == 0:
                    self._send_hil_gps(mav, conn, self._sim_time_us)

                # 3. Wait for PX4 HIL_ACTUATOR_CONTROLS response (lockstep)
                got_act = False
                rx_deadline = time.perf_counter() + 0.015
                while not got_act and time.perf_counter() < rx_deadline and not self._stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                        if not chunk:
                            print("[mujoco] PX4 disconnected.", flush=True)
                            self._stop.set()
                            break
                        for b in chunk:
                            msg = mav_rx.parse_char(bytes([b]))
                            if msg is None:
                                continue
                            if msg.get_msgId() == mavlink2.MAVLINK_MSG_ID_HIL_ACTUATOR_CONTROLS:
                                armed = bool(msg.mode & 128)
                                self._armed = armed
                                if armed:
                                    self._u_cmd = np.clip(np.array(msg.controls[:4], dtype=np.float64), 0.0, 1.0)
                                else:
                                    self._u_cmd.fill(0.0)
                                got_act = True
                    except socket.timeout:
                        break
                    except OSError:
                        self._stop.set()
                        break

                self._step_times_ms.append((time.perf_counter() - step_t0) * 1000.0)

                # 4. Render & publish camera at 15 Hz
                if sim_step % cam_every_steps == 0:
                    self._publish_camera()

                # 5. Record ground-truth pose & raycast clearances at 2 Hz
                if sim_step % gt_every_steps == 0:
                    tg0 = time.perf_counter()
                    pos = self.data.qpos[0:3]
                    R_enu_flu = self.data.xmat[self.drone_body_id].reshape(3, 3)
                    yaw_enu = math.atan2(R_enu_flu[1, 0], R_enu_flu[0, 0])
                    yaw_ned = (math.pi * 0.5 - yaw_enu + math.pi) % (2.0 * math.pi) - math.pi
                    self._gt_samples.append({
                        "t_sim_s": round(sim_step * dt_px4_s, 2),
                        "t_wall_s": round(time.monotonic() - wall_t0, 2),
                        "pos_enu": [round(float(pos[0]), 3), round(float(pos[1]), 3), round(float(pos[2]), 3)],
                        "yaw_ned": round(yaw_ned, 3),
                        "armed": self._armed,
                        "gt_sectors_m": self.ground_truth_sectors(),
                    })
                    self._gt_times_ms.append((time.perf_counter() - tg0) * 1000.0)

                # 6. Pace to target real-time factor
                target_wall = wall_t0 + (sim_step * dt_px4_s) / self.rtf_target
                sleep_s = target_wall - time.monotonic()
                if sleep_s > 0.0005:
                    time.sleep(sleep_s)

        finally:
            wall_elapsed = max(1e-6, time.monotonic() - wall_t0)
            sim_elapsed = sim_step * dt_px4_s
            ru = resource.getrusage(resource.RUSAGE_SELF)
            summary = {
                "sim_elapsed_s": round(sim_elapsed, 2),
                "wall_elapsed_s": round(wall_elapsed, 2),
                "real_time_factor": round(sim_elapsed / wall_elapsed, 3),
                "steps": sim_step,
                "frames_published": self._frames_published,
                "step_ms_mean": round(float(np.mean(self._step_times_ms)), 3) if self._step_times_ms else 0.0,
                "step_ms_p95": round(float(np.percentile(self._step_times_ms, 95)), 3) if self._step_times_ms else 0.0,
                "step_ms_max": round(float(np.max(self._step_times_ms)), 3) if self._step_times_ms else 0.0,
                "render_ms_mean": round(float(np.mean(self._render_times_ms)), 3) if self._render_times_ms else 0.0,
                "render_ms_p95": round(float(np.percentile(self._render_times_ms, 95)), 3) if self._render_times_ms else 0.0,
                "pub_ms_mean": round(float(np.mean(self._pub_times_ms)), 3) if self._pub_times_ms else 0.0,
                "gt_ms_mean": round(float(np.mean(self._gt_times_ms)), 3) if self._gt_times_ms else 0.0,
                "max_rss_mb": round(ru.ru_maxrss / 1024.0, 1),
                "gt_samples": self._gt_samples,
            }
            if self.stats_path is not None:
                self.stats_path.parent.mkdir(parents=True, exist_ok=True)
                self.stats_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
            print(
                f"[mujoco] Summary: sim={sim_elapsed:.1f}s wall={wall_elapsed:.1f}s "
                f"RTF={summary['real_time_factor']:.2f}x step={summary['step_ms_mean']:.2f}ms "
                f"render={summary['render_ms_mean']:.2f}ms frames={self._frames_published} "
                f"RSS={summary['max_rss_mb']}MB",
                flush=True,
            )
            try:
                conn.close()
            except OSError:
                pass
            try:
                srv.close()
            except OSError:
                pass
            if self.live_view:
                cv2.destroyAllWindows()
            if self._ros_node is not None:
                self._ros_node.destroy_node()
            if rclpy is not None and rclpy.ok():
                rclpy.shutdown()
        return 0

    def stop(self) -> None:
        self._stop.set()


def main() -> int:
    ap = argparse.ArgumentParser(description="MuJoCo <-> PX4 SITL MAVLink + ROS 2 Camera Bridge")
    ap.add_argument("--port", type=int, default=4560, help="PX4 simulator_mavlink TCP port")
    ap.add_argument("--cam-hz", type=float, default=15.0, help="Camera publish rate (Hz)")
    ap.add_argument("--rtf", type=float, default=1.0, help="Target real-time factor")
    ap.add_argument("--live-view", action="store_true", help="Show OpenCV camera preview window")
    ap.add_argument("--stats-json", type=str, default="", help="Write performance & ground-truth JSON")
    args = ap.parse_args()

    stats_path = Path(args.stats_json) if args.stats_json else None
    bridge = MujocoPx4Bridge(
        tcp_port=args.port,
        cam_hz=args.cam_hz,
        rtf_target=args.rtf,
        live_view=args.live_view,
        stats_path=stats_path,
    )

    def _sig(_signum, _frame):
        bridge.stop()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    return bridge.run()


if __name__ == "__main__":
    raise SystemExit(main())
