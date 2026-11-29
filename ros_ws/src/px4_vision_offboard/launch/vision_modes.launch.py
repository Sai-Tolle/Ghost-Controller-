"""Launch all PX4 ROS 2 registered vision flight modes (Person Track + Depth Explore) and GCS bridge."""
import os
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration, PythonExpression
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description() -> LaunchDescription:
    camera_source = LaunchConfiguration("camera_source")
    target_alt_m = LaunchConfiguration("target_alt_m")
    save_map_path = LaunchConfiguration("save_map_path")
    default_map = os.path.join(
        os.path.expanduser("~"), ".local", "share", "GhostHandler", "maps", "depth_map_latest.ply"
    )

    return LaunchDescription([
        DeclareLaunchArgument("camera_source", default_value="gz"),
        DeclareLaunchArgument("target_alt_m", default_value="1.5"),
        DeclareLaunchArgument("save_map_path", default_value=default_map),

        Node(
            package="px4_vision_offboard",
            executable="gz_camera_node",
            name="gz_camera_node",
            condition=IfCondition(PythonExpression(["'", camera_source, "' == 'gz'"])),
            output="screen",
        ),
        Node(
            package="px4_vision_offboard",
            executable="rtp_camera_node",
            name="rtp_camera_node",
            condition=IfCondition(PythonExpression(["'", camera_source, "' == 'rtp'"])),
            output="screen",
        ),
        Node(
            package="px4_vision_offboard",
            executable="person_track_node",
            name="person_track_node",
            parameters=[{
                "auto_engage": False,
                "external_mode_ctrl": True,
                "target_alt_m": ParameterValue(target_alt_m, value_type=float),
            }],
            output="screen",
        ),
        Node(
            package="px4_vision_offboard",
            executable="depth_explorer_node",
            name="depth_explorer_node",
            parameters=[{
                "auto_engage": False,
                "external_mode_ctrl": True,
                "target_alt_m": ParameterValue(target_alt_m, value_type=float),
                "save_map_path": save_map_path,
            }],
            output="screen",
        ),
        Node(
            package="px4_vision_modes",
            executable="vision_modes_node",
            output="screen",
        ),
        Node(
            package="px4_vision_offboard",
            executable="gcs_bridge_node",
            name="gcs_vision_bridge",
            output="screen",
        ),
    ])
