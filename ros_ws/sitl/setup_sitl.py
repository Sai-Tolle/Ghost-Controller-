#!/usr/bin/env python3
"""Install or clean up px4_vision_ws Gazebo models and PX4 SITL airframes."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

WS_DIR = Path(__file__).resolve().parents[1]
PX4_DIR = Path(os.environ.get("PX4_DIR", str(Path.home() / "PX4-Autopilot")))

AIRFRAMES = {
    "x500_vision_fwd": (
        "4031_gz_x500_vision_fwd",
        "#!/bin/sh\n"
        "# @name Gazebo x500_vision_fwd (forward mono cam, GPS enabled)\n"
        "# @type Quadrotor\n"
        "PX4_SIM_MODEL=${PX4_SIM_MODEL:=x500_vision_fwd}\n"
        ". ${R}etc/init.d-posix/airframes/4001_gz_x500\n"
        "param set-default NAV_RCL_ACT 0\n"
        "param set-default COM_RCL_EXCEPT 4\n",
    ),
    "x500_vision_flow": (
        "4032_gz_x500_vision_flow",
        "#!/bin/sh\n"
        "# @name Gazebo x500_vision_flow (forward mono cam + spotlight + optical flow + VIO + downward lidar, GPS-denied)\n"
        "# @type Quadrotor\n"
        "PX4_SIM_MODEL=${PX4_SIM_MODEL:=x500_vision_flow}\n"
        ". ${R}etc/init.d-posix/airframes/4021_gz_x500_flow\n"
        "param set-default EKF2_EV_CTRL 15\n"
        "param set-default EKF2_HGT_REF 3\n",
    ),
}


def install_or_cleanup(cleanup: bool) -> None:
    models_dir = PX4_DIR / "Tools" / "simulation" / "gz" / "models"
    worlds_dir = PX4_DIR / "Tools" / "simulation" / "gz" / "worlds"
    af_dirs = (
        PX4_DIR / "ROMFS" / "px4fmu_common" / "init.d-posix" / "airframes",
        PX4_DIR / "build" / "px4_sitl_default" / "etc" / "init.d-posix" / "airframes",
    )
    for model_name, (af_name, af_body) in AIRFRAMES.items():
        dst_model = models_dir / model_name
        src_model = WS_DIR / "sitl" / "models" / model_name
        if cleanup:
            if dst_model.is_symlink() or dst_model.exists():
                dst_model.unlink()
            for d in af_dirs:
                p = d / af_name
                if p.exists() or p.is_symlink():
                    p.unlink()
            continue

        if dst_model.is_symlink() or dst_model.exists():
            dst_model.unlink()
        dst_model.symlink_to(src_model)
        for d in af_dirs:
            d.mkdir(parents=True, exist_ok=True)
            (d / af_name).write_text(af_body)

    world_src = WS_DIR / "sitl" / "worlds" / "simple_urban_01.sdf"
    world_dst = worlds_dir / "simple_urban_01.sdf"
    if cleanup:
        if world_dst.is_symlink() or world_dst.exists():
            world_dst.unlink()
    elif world_src.exists():
        if world_dst.is_symlink() or world_dst.exists():
            world_dst.unlink()
        world_dst.symlink_to(world_src)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cleanup", action="store_true")
    args = ap.parse_args()
    install_or_cleanup(args.cleanup)
    print("Cleanup complete" if args.cleanup else "SITL vision models installed")


if __name__ == "__main__":
    main()
