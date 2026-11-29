"""Shared PX4 v1.17 uXRCE-DDS ROS 2 offboard interface."""
from __future__ import annotations

import math
from typing import Optional

from px4_msgs.msg import (
    OffboardControlMode,
    TrajectorySetpoint,
    VehicleAttitude,
    VehicleCommand,
    VehicleLocalPosition,
    VehicleStatus,
)
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy


PX4_PUB_QOS = QoSProfile(
    reliability=ReliabilityPolicy.BEST_EFFORT,
    durability=DurabilityPolicy.TRANSIENT_LOCAL,
    history=HistoryPolicy.KEEP_LAST,
    depth=1,
)

PX4_SUB_QOS = QoSProfile(
    reliability=ReliabilityPolicy.BEST_EFFORT,
    durability=DurabilityPolicy.VOLATILE,
    history=HistoryPolicy.KEEP_LAST,
    depth=1,
)

NAV_STATE_OFFBOARD = 14
ARMING_STATE_ARMED = 2


def quat_to_yaw(q: list[float]) -> float:
    """Extract heading yaw (rad, NED) from Hamilton quaternion [w, x, y, z]."""
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def body_to_ned_vel(v_fwd: float, v_right: float, yaw: float) -> tuple[float, float]:
    """Convert body forward/right horizontal velocity (m/s) into NED (vx, vy)."""
    cy = math.cos(yaw)
    sy = math.sin(yaw)
    return v_fwd * cy - v_right * sy, v_fwd * sy + v_right * cy


class Px4OffboardBridge:
    """Manages PX4 state subscriptions and 20 Hz offboard setpoint publishing."""

    def __init__(self, node: Node) -> None:
        self.node = node
        self.local_pos: Optional[VehicleLocalPosition] = None
        self.attitude: Optional[VehicleAttitude] = None
        self.status: Optional[VehicleStatus] = None
        self.last_pos_rx_ns: int = 0

        self.offboard_pub = node.create_publisher(
            OffboardControlMode, "/fmu/in/offboard_control_mode", PX4_PUB_QOS
        )
        self.sp_pub = node.create_publisher(
            TrajectorySetpoint, "/fmu/in/trajectory_setpoint", PX4_PUB_QOS
        )
        self.cmd_pub = node.create_publisher(
            VehicleCommand, "/fmu/in/vehicle_command", PX4_PUB_QOS
        )

        node.create_subscription(
            VehicleLocalPosition,
            "/fmu/out/vehicle_local_position_v1",
            self._on_local_pos,
            PX4_SUB_QOS,
        )
        node.create_subscription(
            VehicleAttitude,
            "/fmu/out/vehicle_attitude",
            self._on_attitude,
            PX4_SUB_QOS,
        )
        node.create_subscription(
            VehicleStatus,
            "/fmu/out/vehicle_status_v1",
            self._on_status,
            PX4_SUB_QOS,
        )

    def _now_us(self) -> int:
        return int(self.node.get_clock().now().nanoseconds // 1000)

    def _on_local_pos(self, msg: VehicleLocalPosition) -> None:
        self.local_pos = msg
        self.last_pos_rx_ns = self.node.get_clock().now().nanoseconds

    def _on_attitude(self, msg: VehicleAttitude) -> None:
        self.attitude = msg

    def _on_status(self, msg: VehicleStatus) -> None:
        self.status = msg

    @property
    def is_ready(self) -> bool:
        return (
            self.local_pos is not None
            and self.local_pos.xy_valid
            and self.local_pos.z_valid
            and self.status is not None
        )

    @property
    def preflight_ok(self) -> bool:
        return bool(self.is_ready and self.status is not None and self.status.pre_flight_checks_pass)

    @property
    def is_armed(self) -> bool:
        return bool(self.status and self.status.arming_state == ARMING_STATE_ARMED)

    @property
    def is_offboard(self) -> bool:
        return bool(self.status and self.status.nav_state == NAV_STATE_OFFBOARD)

    @property
    def yaw(self) -> float:
        if self.attitude is not None:
            return quat_to_yaw(self.attitude.q)
        if self.local_pos is not None and math.isfinite(self.local_pos.heading):
            return float(self.local_pos.heading)
        return 0.0

    @property
    def altitude_agl(self) -> float:
        if self.local_pos is None:
            return 0.0
        return -float(self.local_pos.z)

    @property
    def pos_ned(self) -> tuple[float, float, float]:
        if self.local_pos is None:
            return (0.0, 0.0, 0.0)
        return (float(self.local_pos.x), float(self.local_pos.y), float(self.local_pos.z))

    def send_command(
        self,
        command: int,
        param1: float = 0.0,
        param2: float = 0.0,
        param3: float = 0.0,
        param4: float = 0.0,
        param5: float = 0.0,
        param6: float = 0.0,
        param7: float = 0.0,
    ) -> None:
        msg = VehicleCommand()
        msg.timestamp = self._now_us()
        msg.command = int(command)
        msg.param1 = float(param1)
        msg.param2 = float(param2)
        msg.param3 = float(param3)
        msg.param4 = float(param4)
        msg.param5 = float(param5)
        msg.param6 = float(param6)
        msg.param7 = float(param7)
        msg.target_system = 1
        msg.target_component = 1
        msg.source_system = 1
        msg.source_component = 1
        msg.from_external = True
        self.cmd_pub.publish(msg)

    def arm(self) -> None:
        self.send_command(VehicleCommand.VEHICLE_CMD_COMPONENT_ARM_DISARM, param1=1.0)

    def disarm(self) -> None:
        self.send_command(VehicleCommand.VEHICLE_CMD_COMPONENT_ARM_DISARM, param1=0.0)

    def set_offboard_mode(self) -> None:
        self.send_command(VehicleCommand.VEHICLE_CMD_DO_SET_MODE, param1=1.0, param2=6.0, param3=0.0)

    def set_hold_mode(self) -> None:
        self.send_command(VehicleCommand.VEHICLE_CMD_DO_SET_MODE, param1=1.0, param2=4.0, param3=3.0)

    def land(self) -> None:
        self.send_command(VehicleCommand.VEHICLE_CMD_NAV_LAND)

    def publish_velocity_setpoint(
        self,
        vx_ned: float,
        vy_ned: float,
        vz_ned: float,
        yawspeed: float = 0.0,
        yaw: float = float("nan"),
    ) -> None:
        now_us = self._now_us()
        nan = float("nan")

        ocm = OffboardControlMode()
        ocm.timestamp = now_us
        ocm.position = False
        ocm.velocity = True
        ocm.acceleration = False
        ocm.attitude = False
        ocm.body_rate = False
        self.offboard_pub.publish(ocm)

        sp = TrajectorySetpoint()
        sp.timestamp = now_us
        sp.position = [nan, nan, nan]
        sp.velocity = [float(vx_ned), float(vy_ned), float(vz_ned)]
        sp.acceleration = [nan, nan, nan]
        sp.jerk = [nan, nan, nan]
        sp.yaw = float(yaw)
        sp.yawspeed = float(yawspeed)
        self.sp_pub.publish(sp)

    def publish_position_setpoint(
        self,
        x_ned: float,
        y_ned: float,
        z_ned: float,
        yaw: float = float("nan"),
    ) -> None:
        now_us = self._now_us()
        nan = float("nan")

        ocm = OffboardControlMode()
        ocm.timestamp = now_us
        ocm.position = True
        ocm.velocity = False
        ocm.acceleration = False
        ocm.attitude = False
        ocm.body_rate = False
        self.offboard_pub.publish(ocm)

        sp = TrajectorySetpoint()
        sp.timestamp = now_us
        sp.position = [float(x_ned), float(y_ned), float(z_ned)]
        sp.velocity = [nan, nan, nan]
        sp.acceleration = [nan, nan, nan]
        sp.jerk = [nan, nan, nan]
        sp.yaw = float(yaw)
        sp.yawspeed = nan
        self.sp_pub.publish(sp)
