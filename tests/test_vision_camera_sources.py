#!/usr/bin/env python3
"""Unit + ROS 2 integration tests for Gazebo multi-sensor discovery and real-hardware GCS video fallback."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")
os.environ.setdefault("GH_VISION_AUTOSTART", "0")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ros_ws" / "src" / "px4_vision_offboard"))

import cv2
import numpy as np
from PySide6.QtGui import QGuiApplication

from app.bridge.vision import VisionController, build_uxrce_candidates, detect_uxrce_serial_ports, encode_cam_frame
from app.video.controller import VideoController
from px4_vision_offboard.gz_camera_node import gz_image_to_bgr, select_camera_topic


def test_gz_topic_selection() -> None:
    # OakD-Lite (x500_depth) in forest world
    t = select_camera_topic([
        "/world/forest/model/x500_depth_0/link/camera_link/sensor/StereoOV7251/depth_camera",
        "/world/forest/model/x500_depth_0/link/camera_link/sensor/IMX214/image",
    ])
    assert t == "/world/forest/model/x500_depth_0/link/camera_link/sensor/IMX214/image", f"Got {t}"

    # x500_mono_cam + optical flow present -> prefer forward imager over downward flow_camera
    t = select_camera_topic([
        "/world/forest/model/x500_0/link/flow_link/sensor/flow_camera/image",
        "/world/forest/model/x500_0/link/camera_link/sensor/imager/image",
    ])
    assert t == "/world/forest/model/x500_0/link/camera_link/sensor/imager/image", f"Got {t}"

    # Gimbal camera
    t = select_camera_topic([
        "/world/forest/model/x500_gimbal_0/link/camera_link/sensor/camera/image",
    ])
    assert t == "/world/forest/model/x500_gimbal_0/link/camera_link/sensor/camera/image", f"Got {t}"

    # Reject depth-only image topics
    t = select_camera_topic([
        "/world/forest/model/x500_depth_0/link/camera_link/sensor/depth_camera/image",
    ])
    assert t == "", f"Expected empty for depth-only topic, got {t}"

    # Explicit topic wins
    t = select_camera_topic(["/world/a/imager/image"], explicit_topic="/custom/cam/image")
    assert t == "/custom/cam/image", f"Got {t}"
    print("PASS gz_camera_node select_camera_topic")


def test_gz_pixel_formats() -> None:
    rgb = np.zeros((4, 6, 3), dtype=np.uint8)
    rgb[:, :] = (10, 20, 200)  # R=10, G=20, B=200
    bgr = gz_image_to_bgr(rgb.tobytes(), 6, 4, pixel_format_type=3)  # RGB_INT8
    assert bgr is not None and tuple(bgr[0, 0]) == (200, 20, 10)

    rgba = np.zeros((4, 6, 4), dtype=np.uint8)
    rgba[:, :] = (10, 20, 200, 255)
    bgr2 = gz_image_to_bgr(rgba.tobytes(), 6, 4, pixel_format_type=4)  # RGBA_INT8
    assert bgr2 is not None and tuple(bgr2[0, 0]) == (200, 20, 10)

    # Reject R_FLOAT32 depth (pixel_format_type=13) even though byte length is h*w*4
    flt = np.ones((4, 6), dtype=np.float32)
    assert gz_image_to_bgr(flt.tobytes(), 6, 4, pixel_format_type=13) is None
    print("PASS gz_camera_node gz_image_to_bgr")


def test_encode_cam_frame() -> None:
    big = np.random.randint(0, 255, (1080, 1920, 3), dtype=np.uint8)
    jpg = encode_cam_frame(big)
    assert jpg is not None and len(jpg) <= 58000, f"Unexpected JPEG len={len(jpg) if jpg else None}"
    dec = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert dec is not None and max(dec.shape[:2]) == 640
    print(f"PASS encode_cam_frame (1080p -> {dec.shape[1]}x{dec.shape[0]}, {len(jpg)} bytes)")


def test_uxrce_autodetect() -> None:
    # SITL mode stays on udp4:8888 without touching hardware serial ports
    cands, auto = build_uxrce_candidates(mav_target="udpin:0.0.0.0:14550", sitl_running=True, ports=["/dev/ttyACM0"], env={})
    assert auto is True and cands == [["udp4", "-p", "8888"]], f"Got {cands}"

    # Real hardware auto mode probes UDP 8888 first, then free serial ports at 921600 & 115200
    cands, auto = build_uxrce_candidates(
        mav_target="/dev/ttyUSB0",
        sitl_running=False,
        ports=["/dev/ttyACM0", "/dev/ttyUSB1"],
        env={},
    )
    assert auto is True
    assert cands == [
        ["udp4", "-p", "8888"],
        ["serial", "-D", "/dev/ttyACM0", "-b", "921600"],
        ["serial", "-D", "/dev/ttyACM0", "-b", "115200"],
        ["serial", "-D", "/dev/ttyUSB1", "-b", "921600"],
        ["serial", "-D", "/dev/ttyUSB1", "-b", "115200"],
    ], f"Got {cands}"

    # Explicit overrides disable cycling
    cands, auto = build_uxrce_candidates(env={"GH_UXRCE_DEV": "/dev/ttyACM2", "GH_UXRCE_BAUD": "115200"})
    assert auto is False and cands == [["serial", "-D", "/dev/ttyACM2", "-b", "115200"]]
    cands, auto = build_uxrce_candidates(env={"GH_UXRCE_PORT": "9999"})
    assert auto is False and cands == [["udp4", "-p", "9999"]]

    # Active MAVLink serial port is excluded from serial detection (including 'dev @ baud' active_target format)
    ports = detect_uxrce_serial_ports(exclude_targets=("/dev/ttyUSB0",))
    assert "/dev/ttyUSB0" not in ports
    ports = detect_uxrce_serial_ports(exclude_targets=("/dev/ttyUSB0 @ 57600",))
    assert "/dev/ttyUSB0" not in ports

    cands, auto = build_uxrce_candidates(
        mav_target="/dev/ttyUSB0 @ 57600",
        sitl_running=False,
        ports=["/dev/ttyUSB0"],
        env={},
    )
    assert auto is True and cands == [["udp4", "-p", "8888"]], f"Got {cands}"

    cands, auto = build_uxrce_candidates(
        mav_target="/dev/ttyUSB0 @ 57600",
        sitl_running=False,
        ports=["/dev/ttyUSB0", "/dev/ttyACM0"],
        env={},
    )
    assert auto is True and cands == [
        ["udp4", "-p", "8888"],
        ["serial", "-D", "/dev/ttyACM0", "-b", "921600"],
        ["serial", "-D", "/dev/ttyACM0", "-b", "115200"],
    ], f"Got {cands}"
    print("PASS uXRCE-DDS transport auto-detection")


def test_uxrce_mav_conflict_detection() -> None:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    del app

    class _DummyMav:
        active_target = "/dev/ttyUSB0 @ 57600"
        connection_string = "/dev/ttyUSB0"
        enabled = True
        attempts = 1

        def is_vehicle_alive(self) -> bool:
            return True

    class _DummyRt:
        mav_conn = _DummyMav()

    class _DummyExt:
        _runtime = _DummyRt()

    class _DummyTelemetry:
        _external = _DummyExt()
        telemetry = {}
        telemetryChanged = type("Sig", (), {"connect": lambda self, fn: None})()

    vc = VisionController(telemetry=_DummyTelemetry())
    try:
        assert vc._active_mav_targets() == ("/dev/ttyUSB0 @ 57600", "/dev/ttyUSB0")
        assert vc._is_mav_auto_probing() is False
        vc._uxrce_transport = "serial -D /dev/ttyUSB0 -b 921600"
        assert vc._uxrce_conflicts_with_mav() is True
        vc._uxrce_transport = "serial -D /dev/ttyACM0 -b 921600"
        assert vc._uxrce_conflicts_with_mav() is False
        vc._uxrce_transport = "udp4 -p 8888"
        assert vc._uxrce_conflicts_with_mav() is False

        # AUTO mode before connection: defer serial probing during initial scan
        _DummyMav.connection_string = None
        _DummyMav.active_target = "udpin:0.0.0.0:14550"
        _DummyMav.is_vehicle_alive = lambda self: False
        assert vc._is_mav_auto_probing() is True
        cands, auto = vc._uxrce_candidates_for_runtime()
        assert auto is True and cands == [["udp4", "-p", "8888"]], f"Got {cands}"
    finally:
        vc.shutdown()
    print("PASS uXRCE-DDS MAVLink conflict detection")


def test_real_hardware_gcs_fallback_e2e() -> None:
    """Verify VideoController -> UDP -> gcs_bridge_node -> depth_explorer_node -> /depth.mjpeg + sectors_m."""
    ros_ws = ROOT / "ros_ws"
    if not (ros_ws / "install" / "local_setup.bash").exists():
        print("SKIP ROS 2 E2E (ros_ws/install missing)")
        return

    clean_env = {
        "HOME": os.environ.get("HOME", ""),
        "USER": os.environ.get("USER", ""),
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "ROS_DOMAIN_ID": os.environ.get("ROS_DOMAIN_ID", "0"),
        "PX4_VISION_WS": str(ros_ws),
    }
    cmd = (
        f"source /opt/ros/humble/setup.bash && "
        f"source {ros_ws}/install/local_setup.bash; "
        f"{ros_ws}/install/px4_vision_offboard/lib/px4_vision_offboard/gcs_bridge_node & "
        f"P1=$!; "
        f"{ros_ws}/install/px4_vision_offboard/lib/px4_vision_offboard/depth_explorer_node & "
        f"P2=$!; "
        f"trap 'kill $P1 $P2 2>/dev/null || true' EXIT; "
        f"wait"
    )
    proc = subprocess.Popen(
        ["bash", "-c", cmd],
        env=clean_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid,
    )

    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    video = VideoController()
    video.setMode("test")
    vision = VisionController(video=video)

    try:
        vision.setVisionMode("depth")
        deadline = time.monotonic() + 20.0
        got_sectors = False
        got_mjpeg = False
        while time.monotonic() < deadline:
            app.processEvents()
            dst = vision.depthState
            if vision.connected and isinstance(dst.get("sectors_m"), dict) and len(dst["sectors_m"]) == 5:
                got_sectors = True
            if got_sectors and not got_mjpeg:
                try:
                    with urllib.request.urlopen(vision.depthPreviewUrl, timeout=2.0) as resp:
                        chunk = resp.read(4096)
                        if b"--frame" in chunk and b"image/jpeg" in chunk:
                            got_mjpeg = True
                            break
                except Exception:
                    pass
            time.sleep(0.05)

        assert vision.connected, f"gcs_bridge_node did not connect (out={proc.stdout.read() if proc.poll() is not None else 'running'})"
        assert got_sectors, f"Expected 5-sector depth output from GCS video fallback, got {vision.depthState}"
        assert got_mjpeg, "Expected live JPEG frames on /depth.mjpeg from GCS video fallback"
        print(f"PASS real-hardware/GCS fallback E2E (sectors={vision.depthState.get('sectors_m')})")
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGINT)
            out, _ = proc.communicate(timeout=4)
            print("ROS2 OUTPUT:\n", out.decode("utf-8", errors="replace"), flush=True)
        except Exception:
            pass
        raise
    finally:
        vision.shutdown()
        video.shutdown()
        del vision, video
        app.processEvents()
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGINT)
            proc.wait(timeout=4)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                pass


def main() -> int:
    test_gz_topic_selection()
    test_gz_pixel_formats()
    test_encode_cam_frame()
    test_uxrce_autodetect()
    test_uxrce_mav_conflict_detection()
    test_real_hardware_gcs_fallback_e2e()
    print("ALL VISION CAMERA SOURCE TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
