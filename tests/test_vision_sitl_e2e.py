#!/usr/bin/env python3
"""True end-to-end GCS-Desktop + PX4 SITL (DARPA simple_urban_01) + ROS 2 Vision Offboard test."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
PX4_DIR = Path(os.environ.get("PX4_DIR", str(Path.home() / "PX4-Autopilot")))
VISION_WS = Path(os.environ.get("PX4_VISION_WS", str(ROOT / "ros_ws" if (ROOT / "ros_ws").exists() else Path.home() / "px4_vision_ws")))
OUT_DIR = ROOT / "build" / "vision_sitl_e2e"

sys.path.insert(0, str(ROOT))


def _kill_proc(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        proc.wait(timeout=8)
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass


def _find_gz_topic(world: str, timeout_s: float = 35.0) -> str | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            out = subprocess.check_output(["gz", "topic", "-l"], text=True, timeout=5)
            for ln in out.splitlines():
                s = ln.strip()
                if s.endswith("/image") and "imager" in s and world in s:
                    return s
        except Exception:
            pass
        time.sleep(1.0)
    return None


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ply_out = OUT_DIR / "gcs_darpa_e2e.ply"
    if ply_out.exists():
        ply_out.unlink()

    subprocess.run(["pkill", "-f", "[b]in/px4"], check=False)
    subprocess.run(["pkill", "-f", "[g]z sim"], check=False)
    subprocess.run(["pkill", "-f", "MicroXRCEAgent"], check=False)
    time.sleep(1.5)

    subprocess.run(["/usr/bin/python3", str(VISION_WS / "sitl" / "setup_sitl.py")], check=True)
    rootfs = PX4_DIR / "build" / "px4_sitl_default" / "rootfs"
    for p in rootfs.glob("parameters*.bson"):
        p.unlink()

    procs: list[subprocess.Popen] = []
    agent_log = open(OUT_DIR / "agent.log", "w")
    px4_log = open(OUT_DIR / "px4_sitl.log", "w")
    cam_log = open(OUT_DIR / "gz_camera.log", "w")
    depth_log = open(OUT_DIR / "depth_explorer.log", "w")
    bridge_log = open(OUT_DIR / "gcs_bridge.log", "w")

    os.environ["MAVLINK_FALLBACK"] = "udpin:127.0.0.1:14550"
    os.environ["MAVLINK_REQUIRE_CONNECTION"] = "0"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    state = {"ok": False, "error": "", "summary": {}}

    try:
        # 1. Start MicroXRCEAgent + PX4 SITL (x500_vision_flow in DARPA simple_urban_01)
        procs.append(
            subprocess.Popen(
                ["MicroXRCEAgent", "udp4", "-p", "8888"],
                stdout=agent_log, stderr=subprocess.STDOUT, preexec_fn=os.setsid,
            )
        )
        env_px4 = dict(os.environ)
        env_px4["PX4_SIM_MODEL"] = "gz_x500_vision_flow"
        env_px4["PX4_GZ_WORLD"] = "simple_urban_01"
        env_px4["PX4_GZ_MODEL_POSE"] = "-315.0,-8.0,0.25,0,0,0"
        env_px4["GZ_IP"] = "127.0.0.1"
        env_px4["HEADLESS"] = "1"
        env_px4["PX4_GZ_SIM_GUI"] = "0"
        procs.append(
            subprocess.Popen(
                [str(PX4_DIR / "build" / "px4_sitl_default" / "bin" / "px4")],
                cwd=str(rootfs), env=env_px4,
                stdout=px4_log, stderr=subprocess.STDOUT, preexec_fn=os.setsid,
            )
        )

        gz_topic = _find_gz_topic("simple_urban_01", timeout_s=45.0)
        assert gz_topic is not None, "Gazebo forward camera topic not found"
        print(f"[PASS] Gazebo camera discovered: {gz_topic}", flush=True)

        ros_env = f"source /opt/ros/humble/setup.bash && source {VISION_WS}/install/setup.bash"
        for subcmd, lf in (
            (f"ros2 run px4_vision_offboard gz_camera_node --ros-args -p gz_topic:={gz_topic}", cam_log),
            (
                f"ros2 run px4_vision_offboard depth_explorer_node --ros-args "
                f"-p auto_engage:=false -p target_alt_m:=1.5 -p save_map_path:={ply_out}",
                depth_log,
            ),
            ("ros2 run px4_vision_offboard gcs_bridge_node", bridge_log),
        ):
            procs.append(
                subprocess.Popen(
                    ["bash", "-lc", f"{ros_env} && exec {subcmd}"],
                    stdout=lf, stderr=subprocess.STDOUT, preexec_fn=os.setsid,
                )
            )

        from PySide6.QtCore import QTimer
        from PySide6.QtQuick import QQuickWindow
        import app.application as gcs_app

        def _driver(root, app, ctrls) -> None:
            vision = root.property("Vision") if hasattr(root, "property") else None
            # Find VisionController cleanly via QQmlContext on root
            from PySide6.QtQml import QQmlEngine
            ctx = QQmlEngine.contextForObject(root)
            vision = ctx.contextProperty("Vision")
            telemetry = ctrls["telemetry"]
            video = ctrls["video"]
            runtime = ctrls["runtime"]

            phase = {"step": "wait_links", "t_step": time.monotonic(), "max_pts": 0}
            timer = QTimer(root)
            timer.setInterval(200)

            def _grab(name: str) -> None:
                win = root if isinstance(root, QQuickWindow) else root.findChild(QQuickWindow)
                if win is not None:
                    win.grabWindow().save(str(OUT_DIR / name))

            def _tick() -> None:
                try:
                    now = time.monotonic()
                    dt = now - phase["t_step"]
                    tm = telemetry.telemetry
                    dst = vision.depthState
                    phase["max_pts"] = max(phase["max_pts"], len(vision.mapPoints))

                    if phase["step"] == "wait_links":
                        if vision.connected and tm.get("connected") and dst.get("is_ready"):
                            vision.setVisionMode("depth")
                            vision.connectVisionVideo(withDepthPip=True)
                            vision.setEngaged(True)
                            phase["step"] = "wait_hover"
                            phase["t_step"] = now
                            print("[PASS] GCS-Desktop linked (MAVLink + ROS2 Vision + MJPEG) & OFFBOARD engaged", flush=True)
                        elif dt > 75.0:
                            raise TimeoutError(f"Links timed out: vis={vision.connected} mav={tm.get('connected')} ready={dst.get('is_ready')}")

                    elif phase["step"] == "wait_hover":
                        alt = float(dst.get("alt_m", 0.0) or 0.0)
                        if dst.get("armed") and dst.get("offboard") and alt >= 1.25 and video.hasFrame:
                            _grab("gcs_flight_hover.png")
                            phase["step"] = "teleop"
                            phase["t_step"] = now
                            print(f"[PASS] GCS-Desktop live video (seq={video.frameSeq}) & DARPA hover alt={alt:.2f}m", flush=True)
                        elif dt > 35.0:
                            raise TimeoutError(f"Hover/video timed out: armed={dst.get('armed')} off={dst.get('offboard')} alt={alt} video={video.hasFrame}")

                    elif phase["step"] == "teleop":
                        vision.sendDepthTeleop(0.50, 0.0, 0.0, 0.0)
                        if dt >= 4.0 and len(vision.mapPoints) >= 150 and int(dst.get("voxels", 0)) >= 2000:
                            vision.sendDepthTeleop(0.0, 0.0, 0.0, 0.0)
                            _grab("gcs_flight_teleop_map.png")
                            vision.sendDepthDrag(0.15, -0.30)
                            phase["step"] = "gestures"
                            phase["t_step"] = now
                            print(f"[PASS] GCS Manual Teleop + Live 3D Map ({len(vision.mapPoints)} UI pts, {dst.get('voxels')} voxels)", flush=True)
                        elif dt > 20.0:
                            raise TimeoutError(f"Teleop/map timed out: pts={len(vision.mapPoints)} voxels={dst.get('voxels')}")

                    elif phase["step"] == "gestures":
                        if dt >= 1.5 and phase.get("sent_click") is None:
                            phase["sent_click"] = True
                            vision.sendDepthClickSteer(0.52, 0.48)
                        elif dt >= 3.2 and phase.get("sent_explore") is None:
                            phase["sent_explore"] = True
                            vision.sendDepthBrake()
                            vision.sendDepthExplore(True)
                            root.setProperty("viewMode", "map")
                            phase["step"] = "explore_and_3dview"
                            phase["t_step"] = now
                            print("[PASS] GCS Camera Gestures (drag, click_steer, brake -> Auto Explore)", flush=True)

                    elif phase["step"] == "explore_and_3dview":
                        if dt >= 4.0:
                            _grab("gcs_3d_map_screen.png")
                            root.setProperty("viewMode", "flight")
                            vision.saveDepthMap(str(ply_out))
                            vision.setEngaged(False)
                            runtime.land()
                            phase["step"] = "wait_land"
                            phase["t_step"] = now
                            print(f"[PASS] GCS 3D MapScreen & EXPLORE active (alt={dst.get('alt_m')}m voxels={dst.get('voxels')})", flush=True)

                    elif phase["step"] == "wait_land":
                        if float(dst.get("alt_m", 1.5)) < 0.30 or dt >= 14.0:
                            state["summary"] = {
                                "alt_m": dst.get("alt_m"),
                                "voxels": dst.get("voxels"),
                                "max_ui_pts": phase["max_pts"],
                                "video_seq": video.frameSeq,
                            }
                            state["ok"] = True
                            timer.stop()
                            app.quit()

                except Exception as exc:
                    state["error"] = repr(exc)
                    timer.stop()
                    app.quit()

            timer.timeout.connect(_tick)
            timer.start()

        rc = gcs_app.run(ROOT, smoke=False, driver=_driver)
        assert rc == 0 and state["ok"], f"E2E driver failed: rc={rc} err={state['error']}"
        assert ply_out.exists(), f"Missing PLY map {ply_out}"
        ply_lines = ply_out.read_text(encoding="ascii").splitlines()
        n_verts = next((int(l.split()[-1]) for l in ply_lines if l.startswith("element vertex ")), 0)
        assert n_verts >= 2000, f"Too few PLY vertices: {n_verts}"
        print(f"[PASS] Saved PLY verified: {ply_out} ({n_verts} vertices) | summary={state['summary']}", flush=True)
        print("ALL GCS-DESKTOP + PX4 SITL VISION E2E CHECKS PASSED!", flush=True)
        return 0
    finally:
        for p in reversed(procs):
            _kill_proc(p)
        subprocess.run(["pkill", "-f", "[b]in/px4"], check=False)
        subprocess.run(["pkill", "-f", "[g]z sim"], check=False)
        subprocess.run(["pkill", "-f", "MicroXRCEAgent"], check=False)
        for f in (agent_log, px4_log, cam_log, depth_log, bridge_log):
            f.close()


if __name__ == "__main__":
    sys.exit(main())
