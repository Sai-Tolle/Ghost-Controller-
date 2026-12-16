#!/usr/bin/env python3
"""Real PX4 v1.17 SITL + MuJoCo + px4_vision_modes + GCS-Desktop E2E verification.

Replaces Gazebo Harmonic with lightweight MuJoCo (`tools/mujoco_px4_sitl.py`)
connected to PX4 `simulator_mavlink` (TCP 4560, airframe 10016_none_iris).
Captures both system resource metrics (CPU%, RSS MB, RTF) and Depth Explore
vision/control diagnostics (inference latency, affine floor calibration,
sector clearances vs MuJoCo ground truth, obstacle avoidance, 3D PLY map).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VISION_WS = Path(
    os.environ.get(
        "PX4_VISION_WS",
        str(ROOT / "ros_ws" if (ROOT / "ros_ws").exists() else Path.home() / "px4_vision_ws"),
    )
)
PX4_DIR = Path(os.environ.get("PX4_DIR", "/home/siddx/PX4-Autopilot"))
OUT_DIR = ROOT / "build" / "vision_mujoco_e2e"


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


def _sample_proc_resources() -> list[dict]:
    """Snapshot CPU% and RSS (MB) for SITL, MuJoCo, ROS 2 vision, and GCS processes."""
    try:
        out = subprocess.check_output(
            ["ps", "-eo", "pid,pcpu,rss,args", "--no-headers"],
            text=True,
            timeout=2.0,
        )
    except Exception:
        return []
    keys = (
        "bin/px4",
        "mujoco_px4_sitl",
        "depth_explorer_node",
        "person_track_node",
        "vision_modes_node",
        "gcs_bridge_node",
        "MicroXRCEAgent",
        "test_vision_mujoco_e2e",
    )
    rows: list[dict] = []
    for ln in out.splitlines():
        parts = ln.strip().split(None, 3)
        if len(parts) < 4:
            continue
        pid, cpu, rss_kb, cmd = parts
        matched = next((k for k in keys if k in cmd), None)
        if matched is None:
            continue
        rows.append({
            "name": matched,
            "pid": int(pid),
            "cpu_pct": float(cpu),
            "rss_mb": round(float(rss_kb) / 1024.0, 1),
        })
    return rows


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    map_ply = OUT_DIR / "mujoco_depth_map.ply"
    mj_stats_path = OUT_DIR / "mujoco_stats.json"
    diag_path = OUT_DIR / "diagnostics.json"
    for p in (map_ply, mj_stats_path, diag_path):
        p.unlink(missing_ok=True)

    # Clean up any stale processes from earlier runs (safe patterns only)
    for sig_pat in ("bin/px4", "MicroXRCEAgent", "vision_modes_node", "gcs_bridge_node", "depth_explorer_node", "person_track_node"):
        subprocess.run(["pkill", "-9", "-f", sig_pat], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.8)

    os.environ["MAVLINK_CONNECTION"] = "udpin:0.0.0.0:14540"
    os.environ["GH_VISION_AUTOSTART"] = "1"
    os.environ["GH_VISION_CAMERA"] = "none"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    px4_bin = PX4_DIR / "build" / "px4_sitl_default" / "bin" / "px4"
    rootfs = PX4_DIR / "build" / "px4_sitl_default" / "rootfs"
    for p in rootfs.glob("parameters*.bson"):
        p.unlink(missing_ok=True)

    mj_log = (OUT_DIR / "mujoco.log").open("w")
    uxrce_log = (OUT_DIR / "uxrce.log").open("w")
    px4_log = (OUT_DIR / "px4.log").open("w")
    procs: list[subprocess.Popen] = []

    try:
        # 1. Start MuJoCo bridge (TCP 4560 server + ROS 2 /camera/image_raw & /camera/profile)
        mj_cmd = (
            f"source /opt/ros/humble/setup.bash && "
            f"exec /usr/bin/python3 {ROOT}/tools/mujoco_px4_sitl.py "
            f"--port 4560 --cam-hz 15 --rtf 1.0 --stats-json {mj_stats_path}"
        )
        mj_proc = subprocess.Popen(
            ["bash", "-lc", mj_cmd],
            stdout=mj_log,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid,
        )
        procs.append(mj_proc)
        time.sleep(1.5)

        # 2. Start MicroXRCEAgent + PX4 SITL (10016_none_iris via simulator_mavlink, NO Gazebo)
        uxrce = subprocess.Popen(
            ["MicroXRCEAgent", "udp4", "-p", "8888"],
            stdout=uxrce_log,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid,
        )
        procs.append(uxrce)

        env_px4 = dict(os.environ)
        env_px4["PX4_SYS_AUTOSTART"] = "10016"
        env_px4["PX4_SIMULATOR"] = "mavlinksim"
        env_px4["PX4_PARAM_NAV_RCL_ACT"] = "0"
        env_px4["PX4_PARAM_COM_RCL_EXCEPT"] = "4"
        env_px4["PX4_PARAM_NAV_DLL_ACT"] = "0"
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

        # 3. Boot GCS-Desktop — auto-starts vision_modes.launch.py with camera_source:=none
        from PySide6.QtCore import QTimer
        from PySide6.QtQml import QQmlEngine
        import app.application as gcs_app

        results: dict = {
            "passed": False,
            "error": "",
            "depth_samples": [],
            "resource_samples": [],
        }

        def driver(root, app, ctx_objs):
            ctx = QQmlEngine.contextForObject(root)
            vision = ctx.contextProperty("Vision")
            telemetry = ctx_objs["telemetry"]
            vehicle = ctx.contextProperty("Vehicle")
            video = ctx_objs["video"]

            phase = {
                "step": "wait_autostart_and_modes",
                "t0": time.monotonic(),
                "last_diag_ts": 0.0,
                "last_res_ts": 0.0,
                "gesture_sent": False,
                "explore_sent": False,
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

                if dst and (now - phase["last_diag_ts"]) >= 0.5 and vision.engaged:
                    phase["last_diag_ts"] = now
                    results["depth_samples"].append({
                        "t": round(now, 2),
                        "step": phase["step"],
                        "submode": dst.get("submode"),
                        "alt_m": dst.get("alt_m"),
                        "pos_ned": dst.get("pos_ned"),
                        "yaw": dst.get("yaw"),
                        "inference_ms": dst.get("inference_ms"),
                        "scale_source": dst.get("scale_source"),
                        "sectors_m": dst.get("sectors_m"),
                        "voxels": dst.get("voxels"),
                        "turning": dst.get("turning"),
                        "ui_pts": len(vision.mapPoints),
                    })

                if (now - phase["last_res_ts"]) >= 3.0:
                    phase["last_res_ts"] = now
                    results["resource_samples"].append({
                        "t": round(now, 2),
                        "step": phase["step"],
                        "procs": _sample_proc_resources(),
                    })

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
                                f"[PASS] GCS auto-started ROS 2 + PX4 modes registered in {dt:.1f}s "
                                f"(ready={dst.get('is_ready')})",
                                flush=True,
                            )
                            vehicle.takeoff(1.5)
                            phase["step"] = "wait_takeoff_then_depth"
                            phase["t0"] = now
                        elif dt > 60.0:
                            raise TimeoutError(
                                f"Auto-start/registration timed out: vis={vision.connected} "
                                f"mav={tm.get('connected')} ready={dst.get('is_ready')} modes={sorted(both)}"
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
                                f"[PASS] 'Depth Explore' engaged (alt={float(alt):.2f}m, "
                                f"inf_ms={dst.get('inference_ms')}, scale={dst.get('scale_source')}, "
                                f"video_seq={video.frameSeq})",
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
                        if not phase["gesture_sent"] and dt < 2.0:
                            vision.sendDepthTeleop(0.45, 0.0, 0.0, 0.0)
                        elif not phase["gesture_sent"] and dt >= 2.0:
                            vision.sendDepthTeleop(0.0, 0.0, 0.0, 0.0)
                            vision.sendDepthClickSteer(0.55, 0.48)
                            phase["gesture_sent"] = True
                        if not phase["explore_sent"] and dt >= 4.0:
                            vision.sendDepthExplore(True)
                            phase["explore_sent"] = True
                        if dt >= 12.0 and len(vision.mapPoints) >= 150 and int(dst.get("voxels", 0)) >= 1000:
                            alt_now = tm.get("alt") if tm.get("alt") is not None else float(dst.get("alt_m") or 0.0)
                            print(
                                f"[PASS] Depth Explore Manual+Gesture+Explore OK "
                                f"({len(vision.mapPoints)} UI pts, {dst.get('voxels')} voxels, "
                                f"alt={float(alt_now):.2f}m, inf={dst.get('inference_ms')}ms, "
                                f"sectors={dst.get('sectors_m')})",
                                flush=True,
                            )
                            vision.saveDepthMap(str(map_ply))
                            vehicle.hold()
                            phase["step"] = "wait_hold_deactivate"
                            phase["t0"] = now
                        elif dt > 30.0:
                            raise TimeoutError(
                                f"Depth mapping timed out: pts={len(vision.mapPoints)} "
                                f"vox={dst.get('voxels')} sectors={dst.get('sectors_m')}"
                            )

                    elif phase["step"] == "wait_hold_deactivate":
                        if cur_mode != "Depth Explore" and vision.visionMode == "off" and not vision.engaged:
                            print(f"[PASS] Switched to {cur_mode} -> Depth Explore deactivated cleanly", flush=True)
                            vehicle.land()
                            if not map_ply.is_file() or map_ply.stat().st_size < 1000:
                                raise RuntimeError(f"Saved PLY missing/small: {map_ply}")
                            print(
                                f"[PASS] 3D map saved ({map_ply.name}, {map_ply.stat().st_size} bytes)",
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

        # Stop MuJoCo cleanly so it flushes mujoco_stats.json
        for p in reversed(procs):
            _stop_proc(p)
        procs.clear()

        if mj_stats_path.is_file():
            results["mujoco_stats"] = json.loads(mj_stats_path.read_text(encoding="utf-8"))
        diag_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

        if rc != 0 or not results["passed"]:
            print(f"FAIL: rc={rc} error={results['error']}", file=sys.stderr)
            return 1

        print("\nALL MUJOCO + PX4 SITL DEPTH EXPLORE E2E CHECKS PASSED!", flush=True)
        return 0
    finally:
        for p in reversed(procs):
            _stop_proc(p)
        mj_log.close()
        uxrce_log.close()
        px4_log.close()
        for sig_pat in ("bin/px4", "MicroXRCEAgent", "vision_modes_node", "gcs_bridge_node", "depth_explorer_node", "person_track_node"):
            subprocess.run(["pkill", "-9", "-f", sig_pat], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    raise SystemExit(main())
