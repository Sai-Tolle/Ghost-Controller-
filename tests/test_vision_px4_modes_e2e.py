#!/usr/bin/env python3
"""Real PX4 v1.17 SITL + Gazebo + px4_vision_modes + GCS-Desktop E2E verification.

Verifies Phase 4 requirements end-to-end:
1. GCS-Desktop auto-starts the ROS 2 vision + px4_vision_modes stack on boot (no manual clicks).
2. 'Person Track' and 'Depth Explore' appear dynamically in Vehicle.availableModes (MAVLink AVAILABLE_MODES).
3. Switching flight mode via Vehicle.setMode('Depth Explore') activates PX4 external mode, arms GPS-free
   in DARPA simple_urban_01, flies Manual/Gesture/Explore while streaming live 3D map points & MJPEG.
4. Mid-flight mode switch via Vehicle.setMode('Person Track') transitions cleanly between external modes.
5. Switching back to HOLD + LAND cleanly deactivates vision modes and saves the 3D .ply map.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VISION_WS = Path(os.environ.get("PX4_VISION_WS", str(ROOT / "ros_ws" if (ROOT / "ros_ws").exists() else Path.home() / "px4_vision_ws")))
PX4_DIR = Path(os.environ.get("PX4_DIR", "/home/siddx/PX4-Autopilot"))
OUT_DIR = ROOT / "build" / "vision_px4_modes_e2e"


def _stop_proc(p: subprocess.Popen | None) -> None:
    if p is None or p.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(p.pid), signal.SIGINT)
        p.wait(timeout=5)
    except Exception:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except Exception:
            pass


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    map_ply = VISION_WS / "maps" / "depth_map_latest.ply"
    if map_ply.exists():
        map_ply.unlink()

    os.environ["MAVLINK_CONNECTION"] = "udpin:0.0.0.0:14540"
    os.environ["GH_VISION_AUTOSTART"] = "1"
    os.environ["GH_VISION_CAMERA"] = "gz"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    px4_bin = PX4_DIR / "build" / "px4_sitl_default" / "bin" / "px4"
    rootfs = PX4_DIR / "build" / "px4_sitl_default" / "rootfs"
    for p in rootfs.glob("parameters*.bson"):
        p.unlink(missing_ok=True)

    uxrce_log = (OUT_DIR / "uxrce.log").open("w")
    px4_log = (OUT_DIR / "px4.log").open("w")
    procs: list[subprocess.Popen] = []

    try:
        # 1. Start MicroXRCEAgent + PX4 SITL in DARPA simple_urban_01 (GPS-denied x500_vision_flow)
        uxrce = subprocess.Popen(
            ["MicroXRCEAgent", "udp4", "-p", "8888"],
            stdout=uxrce_log,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid,
        )
        procs.append(uxrce)

        env_px4 = dict(os.environ)
        env_px4["HEADLESS"] = "1"
        env_px4["PX4_GZ_SIM_GUI"] = "0"
        env_px4["GZ_IP"] = "127.0.0.1"
        env_px4["PX4_SYS_AUTOSTART"] = "4032"
        env_px4["PX4_SIM_MODEL"] = "gz_x500_vision_flow"
        env_px4["PX4_GZ_WORLD"] = "simple_urban_01"
        env_px4["PX4_GZ_MODEL_POSE"] = "-315.0,-8.0,0.25,0,0,0"
        px4_proc = subprocess.Popen(
            [str(px4_bin)],
            cwd=str(rootfs),
            env=env_px4,
            stdin=subprocess.PIPE,
            stdout=px4_log,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid,
        )
        procs.append(px4_proc)

        # 2. Boot GCS-Desktop — let it auto-start vision_modes.launch.py automatically!
        from PySide6.QtCore import QTimer
        from PySide6.QtQml import QQmlEngine
        import app.application as gcs_app

        results = {"passed": False, "error": ""}

        def driver(root, app, ctx_objs):
            ctx = QQmlEngine.contextForObject(root)
            vision = ctx.contextProperty("Vision")
            telemetry = ctx_objs["telemetry"]
            vehicle = ctx.contextProperty("Vehicle")
            video = ctx_objs["video"]

            phase = {
                "step": "wait_autostart_and_modes",
                "t0": time.monotonic(),
                "entered_ts": 0.0,
                "max_pts": 0,
                "gesture_sent": False,
                "explore_sent": False,
                "person_checked_ts": 0.0,
                "hold_checked_ts": 0.0,
                "arm_req_ts": 0.0,
            }

            def tick():
                now = time.monotonic()
                dt = now - phase["t0"]
                tm = telemetry.telemetry
                dst = vision.depthState
                mode_names = {str(m.get("id", "")) for m in (vehicle.availableModes or [])}
                mode_labels = {str(m.get("label", "")) for m in (vehicle.availableModes or [])}
                both = mode_names | mode_labels
                cur_mode = str(tm.get("mode", "") or "")
                phase["max_pts"] = max(phase["max_pts"], len(vision.mapPoints))

                try:
                    if phase["step"] == "wait_autostart_and_modes":
                        if (
                            vision.connected
                            and tm.get("connected")
                            and "Person Track" in both
                            and "Depth Explore" in both
                            and dst.get("is_ready")
                        ):
                            print(
                                f"[PASS] GCS auto-started ROS 2 + registered PX4 modes "
                                f"('Person Track', 'Depth Explore') in {dt:.1f}s",
                                flush=True,
                            )
                            vehicle.takeoff(1.5)
                            phase["step"] = "wait_takeoff_then_depth"
                            phase["t0"] = now
                        elif dt > 65.0:
                            raise TimeoutError(
                                f"Auto-start/registration timed out: vis={vision.connected} "
                                f"mav={tm.get('connected')} ready={dst.get('is_ready')} "
                                f"modes={sorted(both)}"
                            )

                    elif phase["step"] == "wait_takeoff_then_depth":
                        alt = tm.get("alt") if tm.get("alt") is not None else float(dst.get("alt_m") or 0.0)
                        if tm.get("armed") and float(alt) >= 1.15:
                            print(f"[PASS] Airborne via takeoff (alt={float(alt):.2f}m), switching -> 'Depth Explore'", flush=True)
                            vehicle.setMode("Depth Explore")
                            phase["step"] = "wait_depth_mode"
                            phase["t0"] = now
                        elif dt > 30.0:
                            raise TimeoutError(
                                f"Takeoff timed out: cur_mode={cur_mode!r} armed={tm.get('armed')} alt={alt}"
                            )

                    elif phase["step"] == "wait_depth_mode":
                        alt = tm.get("alt") if tm.get("alt") is not None else float(dst.get("alt_m") or 0.0)
                        if cur_mode == "Depth Explore" and vision.visionMode == "depth" and vision.engaged:
                            print(
                                f"[PASS] 'Depth Explore' flight mode engaged "
                                f"(alt={float(alt):.2f}m, video_seq={video.frameSeq})",
                                flush=True,
                            )
                            phase["step"] = "depth_fly_and_map"
                            phase["t0"] = now
                        elif dt > 20.0:
                            raise TimeoutError(
                                f"Depth Explore activation failed: cur_mode={cur_mode!r} "
                                f"vMode={vision.visionMode} armed={tm.get('armed')} alt={alt}"
                            )

                    elif phase["step"] == "depth_fly_and_map":
                        if not phase["gesture_sent"] and dt > 1.5:
                            vision.sendDepthTeleop(0.45, 0.0, 0.0, 0.0)
                        if not phase["gesture_sent"] and dt > 3.5:
                            vision.sendDepthTeleop(0.0, 0.0, 0.0, 0.0)
                            vision.sendDepthClickSteer(0.54, 0.48)
                            phase["gesture_sent"] = True
                        if not phase["explore_sent"] and dt > 5.0:
                            vision.sendDepthExplore(True)
                            phase["explore_sent"] = True
                        if dt > 7.5 and len(vision.mapPoints) >= 150 and int(dst.get("voxels", 0)) >= 1200:
                            alt_now = tm.get("alt") if tm.get("alt") is not None else float(dst.get("alt_m") or 0.0)
                            print(
                                f"[PASS] Depth Explore Manual+Gesture+Explore OK "
                                f"({len(vision.mapPoints)} UI pts, {dst.get('voxels')} voxels, "
                                f"alt={float(alt_now):.2f}m)",
                                flush=True,
                            )
                            vision.saveDepthMap(str(map_ply))
                            vehicle.setMode("Person Track")
                            phase["step"] = "wait_person_mode"
                            phase["t0"] = now
                        elif dt > 30.0:
                            raise TimeoutError(
                                f"Depth mapping timed out: pts={len(vision.mapPoints)} vox={dst.get('voxels')}"
                            )

                    elif phase["step"] == "wait_person_mode":
                        pst = vision.personState
                        if (
                            cur_mode == "Person Track"
                            and vision.visionMode == "person_track"
                            and vision.engaged
                            and pst.get("enabled")
                        ):
                            if phase["person_checked_ts"] == 0.0:
                                phase["person_checked_ts"] = now
                            elif (now - phase["person_checked_ts"]) >= 2.0:
                                print(
                                    f"[PASS] Switched mid-flight -> 'Person Track' active "
                                    f"(state={pst.get('state')}, infer_ms={pst.get('infer_ms')})",
                                    flush=True,
                                )
                                vehicle.hold()
                                phase["step"] = "wait_hold_deactivate"
                                phase["t0"] = now
                        elif dt > 20.0:
                            raise TimeoutError(
                                f"Switch to Person Track timed out: cur_mode={cur_mode!r} "
                                f"vMode={vision.visionMode} pst={pst}"
                            )

                    elif phase["step"] == "wait_hold_deactivate":
                        if (
                            cur_mode not in ("Person Track", "Depth Explore")
                            and vision.visionMode == "off"
                            and not vision.engaged
                        ):
                            print(
                                f"[PASS] Switched to {cur_mode} -> external mode cleanly deactivated",
                                flush=True,
                            )
                            vehicle.land()
                            if not map_ply.is_file() or map_ply.stat().st_size < 1000:
                                raise RuntimeError(f"Saved PLY missing/small: {map_ply}")
                            print(
                                f"[PASS] 3D map verified on disk ({map_ply}, "
                                f"{map_ply.stat().st_size} bytes)",
                                flush=True,
                            )
                            results["passed"] = True
                            timer.stop()
                            app.quit()
                        elif dt > 15.0:
                            raise TimeoutError(
                                f"Deactivation timeout: cur_mode={cur_mode!r} "
                                f"vMode={vision.visionMode} engaged={vision.engaged}"
                            )

                except Exception as exc:
                    results["error"] = str(exc)
                    timer.stop()
                    app.quit()

            timer = QTimer(root)
            timer.setInterval(200)
            timer.timeout.connect(tick)
            timer.start()

        rc = gcs_app.run(ROOT, smoke=False, driver=driver)
        if rc != 0 or not results["passed"]:
            print(f"FAIL: rc={rc} error={results['error']}", file=sys.stderr)
            return 1

        print("\nALL PHASE 4 PX4 ROS 2 REGISTERED MODES E2E CHECKS PASSED!", flush=True)
        return 0
    finally:
        for p in reversed(procs):
            _stop_proc(p)
        uxrce_log.close()
        px4_log.close()
        for sig_pat in ("bin/px4", "gz sim", "MicroXRCEAgent", "vision_modes_node", "gcs_bridge_node", "depth_explorer_node", "person_track_node", "gz_camera_node"):
            subprocess.run(
                ["pkill", "-9", "-f", sig_pat],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


if __name__ == "__main__":
    raise SystemExit(main())
