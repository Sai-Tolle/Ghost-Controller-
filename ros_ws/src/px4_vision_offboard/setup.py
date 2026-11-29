from glob import glob
import os
from setuptools import find_packages, setup

package_name = "px4_vision_offboard"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
        (os.path.join("share", package_name, "launch"), glob("launch/*.launch.py")),
    ],
    install_requires=["setuptools"],
    zip_safe=True,
    maintainer="siddx",
    maintainer_email="siddx@localhost",
    description="ROS 2 offboard vision modes (person tracking + monocular depth exploration)",
    license="MIT",
    entry_points={
        "console_scripts": [
            "gz_camera_node = px4_vision_offboard.gz_camera_node:main",
            "rtp_camera_node = px4_vision_offboard.rtp_camera_node:main",
            "person_track_node = px4_vision_offboard.person_track_node:main",
            "depth_explorer_node = px4_vision_offboard.depth_explorer_node:main",
            "gcs_bridge_node = px4_vision_offboard.gcs_bridge_node:main",
        ],
    },
)
