#!/usr/bin/env python3
"""Record a shareable side-by-side (Gazebo 3D View | GCS-Desktop) MP4 demo
covering Takeoff, Depth Explore (+ Live 3D Map), and Person Tracking.

Output: build/vision_demo/gcs_px4_vision_demo.mp4
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import cv2
import numpy as np

try:
    import gz.msgs10.image_pb2 as gz_image_pb2
    import gz.transport13 as gz_transport
except ImportError:
    sys.path.append("/usr/lib/python3/dist-packages")
    import gz.msgs10.image_pb2 as gz_image_pb2
    import gz.transport13 as gz_transport

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VISION_WS = Path(os.environ.get("PX4_VISION_WS", str(ROOT / "ros_ws" if (ROOT / "ros_ws").exists() else Path.home() / "px4_vision_ws")))
PX4_DIR = Path(os.environ.get("PX4_DIR", "/home/siddx/PX4-Autopilot"))
OUT_DIR = ROOT / "build" / "vision_demo"

PANEL_W = 800
PANEL_H = 540
HEADER_H = 44
FOOTER_H = 38
FPS = 10


def _stop_proc(p: subprocess.Popen | None) -> None:
    if p is None or p.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(p.pid), signal.SIGINT)
        p.wait(timeout=4)
    except Exception:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except Exception:
            pass


def _cleanup_all() -> None:
    for proc_name in ("px4", "ruby", "MicroXRCEAgent"):
        subprocess.run(["pkill", "-9", "-x", proc_name], check=False)
    for pat in ("vision_modes_node", "gcs_bridge_node", "depth_explorer_node", "person_track_node", "gz_camera_node"):
        subprocess.run(["pkill", "-9", "-f", pat], check=False)
    time.sleep(1.5)


def _spawn_observer_cam(world_name: str, pose_str: str) -> bool:
    sdf = f"""<?xml version="1.0" ?>
<sdf version="1.9">
  <model name="demo_observer_cam">
    <static>true</static>
    <pose>{pose_str}</pose>
    <link name="link">
      <sensor name="observer_camera" type="camera">
        <always_on>true</always_on>
        <update_rate>15</update_rate>
        <visualize>false</visualize>
        <topic>/demo_observer/image</topic>
        <camera>
          <horizontal_fov>1.25</horizontal_fov>
          <image><width>800</width><height>540</height><format>R8G8B8</format></image>
          <clip><near>0.1</near><far>120.0</far></clip>
        </camera>
      </sensor>
    </link>
  </model>
</sdf>"""
    req = f'sdf: "{sdf.replace(chr(10), " ").replace(chr(34), chr(92)+chr(34))}"'
    res = subprocess.run(
        [
            "gz", "service", "-s", f"/world/{world_name}/create",
            "--reqtype", "gz.msgs.EntityFactory",
            "--reptype", "gz.msgs.Boolean",
            "--timeout", "4000",
            "--req", req,
        ],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and "true" in res.stdout.lower()


class ObserverGrabber:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bgr: np.ndarray | None = None
        self._node = gz_transport.Node()

    def start(self, world_name: str, pose_str: str) -> None:
        for _ in range(15):
            if _spawn_observer_cam(world_name, pose_str):
                break
            time.sleep(1.0)
        self._node.subscribe(gz_image_pb2.Image, "/demo_observer/image", self._on_img)

    def _on_img(self, msg: gz_image_pb2.Image) -> None:
        w, h = int(msg.width), int(msg.height)
        if w <= 0 or h <= 0 or not msg.data:
            return
        arr = np.frombuffer(msg.data, dtype=np.uint8)
        if arr.size == h * w * 3:
            bgr = cv2.cvtColor(arr.reshape((h, w, 3)), cv2.COLOR_RGB2BGR)
            with self._lock:
                self._bgr = bgr

    def latest(self) -> np.ndarray:
        with self._lock:
            if self._bgr is not None:
                return cv2.resize(self._bgr, (PANEL_W, PANEL_H))
        blank = np.zeros((PANEL_H, PANEL_W, 3), dtype=np.uint8)
        cv2.putText(blank, "Connecting Gazebo 3D View...", (210, PANEL_H // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (180, 190, 205), 2)
        return blank


def _qimage_to_bgr(qimg) -> np.ndarray:
    from PySide6.QtGui import QImage
    img = qimg.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    ptr = img.bits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=w * h * 4).reshape((h, w, 4))
    bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    return cv2.resize(bgr, (PANEL_W, PANEL_H), interpolation=cv2.INTER_AREA)


def _compose_frame(gz_bgr: np.ndarray, gcs_bgr: np.ndarray, title: str, caption: str) -> np.ndarray:
    total_w = PANEL_W * 2
    total_h = HEADER_H + PANEL_H + FOOTER_H
    canvas = np.full((total_h, total_w, 3), (18, 22, 28), dtype=np.uint8)

    # Header bar
    cv2.putText(canvas, f"GAZEBO 3D SIMULATION  |  {title}", (18, 29),
                cv2.FONT_HERSHEY_SIMPLEX, 0.65, (235, 240, 248), 2, cv2.LINE_AA)
    cv2.putText(canvas, "GHOST HANDLER GCS-DESKTOP", (PANEL_W + 18, 29),
                cv2.FONT_HERSHEY_SIMPLEX, 0.65, (212, 255, 0), 2, cv2.LINE_AA)
    cv2.line(canvas, (PANEL_W, 0), (PANEL_W, total_h - FOOTER_H), (55, 65, 80), 2)

    canvas[HEADER_H:HEADER_H + PANEL_H, 0:PANEL_W] = gz_bgr
    canvas[HEADER_H:HEADER_H + PANEL_H, PANEL_W:total_w] = gcs_bgr

    # Footer caption bar
    y_bot = HEADER_H + PANEL_H
    cv2.rectangle(canvas, (0, y_bot), (total_w, total_h), (12, 15, 20), -1)
    cv2.putText(canvas, caption, (18, y_bot + 25),
                cv2.FONT_HERSHEY_SIMPLEX, 0.62, (226, 232, 240), 1, cv2.LINE_AA)
    return canvas


def _record_scene_depth(writer: cv2.VideoWriter) -> None:
    _cleanup_all()
    os.environ["MAVLINK_CONNECTION"] = "udpin:0.0.0.0:14540"
    os.environ["GH_VISION_AUTOSTART"] = "1"
    os.environ["GH_VISION_CAMERA"] = "gz"
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

    px4_bin = PX4_DIR / "build" / "px4_sitl_default" / "bin" / "px4"
    rootfs = PX4_DIR / "build" / "px4_sitl_default" / "rootfs"
    for p in rootfs.glob("parameters*.bson"):
        p.unlink(missing_ok=True)

    uxrce_log = (OUT_DIR / "depth_uxrce.log").open("w")
    px4_log = (OUT_DIR / "depth_px4.log").open("w")
    procs: list[subprocess.Popen] = []

    try:
        procs.append(subprocess.Popen(
            ["MicroXRCEAgent", "udp4", "-p", "8888"],
            stdout=uxrce_log, stderr=subprocess.STDOUT, preexec_fn=os.setsid,
        ))
        env_px4 = dict(os.environ)
        env_px4.update({
            "HEADLESS": "1", "PX4_GZ_SIM_GUI": "0", "GZ_IP": "127.0.0.1",
            "PX4_SYS_AUTOSTART": "4032", "PX4_SIM_MODEL": "gz_x500_vision_flow",
            "PX4_GZ_WORLD": "simple_urban_01",
            "PX4_GZ_MODEL_POSE": "-315.0,-8.0,0.25,0,0,0",
        })
        procs.append(subprocess.Popen(
            [str(px4_bin)], cwd=str(rootfs), env=env_px4,
            stdin=subprocess.PIPE, stdout=px4_log, stderr=subprocess.STDOUT, preexec_fn=os.setsid,
        ))

        grabber = ObserverGrabber()
        cam_started = {"done": False}

        from PySide6.QtCore import QObject, QTimer
        from PySide6.QtQml import QQmlEngine
        from PySide6.QtQuick import QQuickWindow
        import app.application as gcs_app

        state = {"caption": "1. Booting GCS-Desktop & auto-registering PX4 ROS 2 vision modes..."}

        def driver(root, app, ctx_objs):
            ctx = QQmlEngine.contextForObject(root)
            vision = ctx.contextProperty("Vision")
            telemetry = ctx_objs["telemetry"]
            vehicle = ctx.contextProperty("Vehicle")
            win = root if isinstance(root, QQuickWindow) else root.findChild(QQuickWindow)
            pop = root.findChild(QObject, "takeoffPopover")

            phase = {"step": "wait_ready", "t0": time.monotonic(), "ts": time.monotonic(), "last_retry": time.monotonic()}

            def tick():
                now = time.monotonic()
                dt = now - phase["ts"]
                tm = telemetry.telemetry
                dst = vision.depthState
                alt = float(dst.get("alt_m", 0.0) or 0.0)
                modes = vehicle.availableModes or []
                both = {str(m.get("id", "")) for m in modes} | {str(m.get("label", "")) for m in modes}

                if tm.get("connected") and not cam_started["done"]:
                    cam_started["done"] = True
                    threading.Thread(
                        target=grabber.start,
                        args=("simple_urban_01", "-319.5 -10.5 2.4 0 0.25 0.42"),
                        daemon=True,
                    ).start()

                if phase["step"] == "wait_ready":
                    if tm.get("connected") and vision.connected and "Depth Explore" in both and dst.get("is_ready"):
                        print("[DEMO-1] Ready -> Opening TakeoffPopover & commanding takeoff(1.5m)", flush=True)
                        if pop is not None:
                            pop.setAlt(2)
                            pop.open()
                        state["caption"] = "2. Takeoff Altitude selector opened -> Takeoff to 1.5 m (GPS-denied Flow+Range)"
                        vehicle.takeoff(1.5)
                        phase["step"] = "taking_off"
                        phase["ts"] = now
                    elif now - phase["t0"] > 80.0:
                        print(f"[DEMO-1] TIMEOUT wait_ready: mav={tm.get('connected')} vis={vision.connected} ready={dst.get('is_ready')}", flush=True)
                        app.quit()

                elif phase["step"] == "taking_off":
                    if dt >= 2.0 and pop is not None and pop.property("opened"):
                        pop.close()
                    if tm.get("armed") and alt >= 1.1:
                        vision.setVisionMode("depth")
                        vision.connectVisionVideo(withDepthPip=True)
                        vehicle.setMode("Depth Explore")
                        state["caption"] = "3. Switched to 'Depth Explore' mode -> live depth estimation + 3D voxel mapping"
                        phase["step"] = "depth_teleop"
                        phase["ts"] = now

                elif phase["step"] == "depth_teleop":
                    vision.sendDepthTeleop(0.45, 0.0, 0.0, 0.0)
                    if dt >= 4.5:
                        vision.sendDepthTeleop(0.0, 0.0, 0.0, 0.0)
                        vision.sendDepthExplore(True)
                        state["caption"] = "4. Auto Explore ON -> drone avoids tunnel obstacles while mapping in 3D"
                        phase["step"] = "explore"
                        phase["ts"] = now

                elif phase["step"] == "explore":
                    if dt >= 4.0 and dt < 8.5:
                        root.setProperty("viewMode", "map")
                        state["caption"] = "5. Live 3D Point Cloud view in GCS-Desktop (ENU voxels + drone trajectory)"
                    elif dt >= 8.5:
                        root.setProperty("viewMode", "flight")
                        vision.saveDepthMap(str(OUT_DIR / "demo_tunnel_map.ply"))
                        vehicle.hold()
                        vehicle.land()
                        state["caption"] = "6. Hold & Land -> 3D .ply map saved to disk"
                        phase["step"] = "landing"
                        phase["ts"] = now

                elif phase["step"] == "landing":
                    if dt >= 4.5 or alt < 0.25:
                        app.quit()

                if win is not None:
                    gcs_bgr = _qimage_to_bgr(win.grabWindow())
                    gz_bgr = grabber.latest()
                    frame = _compose_frame(gz_bgr, gcs_bgr, "DEPTH EXPLORE (DARPA TUNNEL)", state["caption"])
                    writer.write(frame)

            timer = QTimer(root)
            timer.setInterval(int(1000 / FPS))
            timer.timeout.connect(tick)
            timer.start()

        gcs_app.run(ROOT, smoke=False, driver=driver)
    finally:
        for p in reversed(procs):
            _stop_proc(p)
        _cleanup_all()
        uxrce_log.close()
        px4_log.close()


def _record_scene_person(writer: cv2.VideoWriter) -> None:
    _cleanup_all()
    subprocess.run(["/usr/bin/python3", str(VISION_WS / "sitl" / "setup_sitl.py")], check=True)

    os.environ["MAVLINK_CONNECTION"] = "udpin:0.0.0.0:14540"
    os.environ["GH_VISION_AUTOSTART"] = "1"
    os.environ["GH_VISION_CAMERA"] = "gz"
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

    px4_bin = PX4_DIR / "build" / "px4_sitl_default" / "bin" / "px4"
    rootfs = PX4_DIR / "build" / "px4_sitl_default" / "rootfs"
    for p in rootfs.glob("parameters*.bson"):
        p.unlink(missing_ok=True)

    uxrce_log = (OUT_DIR / "person_uxrce.log").open("w")
    px4_log = (OUT_DIR / "person_px4.log").open("w")
    procs: list[subprocess.Popen] = []

    try:
        procs.append(subprocess.Popen(
            ["MicroXRCEAgent", "udp4", "-p", "8888"],
            stdout=uxrce_log, stderr=subprocess.STDOUT, preexec_fn=os.setsid,
        ))
        env_px4 = dict(os.environ)
        env_px4.update({
            "HEADLESS": "1", "PX4_GZ_SIM_GUI": "0", "GZ_IP": "127.0.0.1",
            "PX4_SYS_AUTOSTART": "4031", "PX4_SIM_MODEL": "gz_x500_vision_fwd",
            "PX4_GZ_WORLD": "vehicle_test",
            # Spawn 7.5 m away facing the walking pedestrian at (-20, 8, 1.0)
            "PX4_GZ_MODEL_POSE": "-12.5,8.0,0.25,0,0,3.14159",
        })
        procs.append(subprocess.Popen(
            [str(px4_bin)], cwd=str(rootfs), env=env_px4,
            stdin=subprocess.PIPE, stdout=px4_log, stderr=subprocess.STDOUT, preexec_fn=os.setsid,
        ))

        grabber = ObserverGrabber()
        cam_started = {"done": False}

        from PySide6.QtCore import QTimer
        from PySide6.QtQml import QQmlEngine
        from PySide6.QtQuick import QQuickWindow
        import app.application as gcs_app

        state = {"caption": "7. Person Track Scene -> Booting & registering 'Person Track' mode..."}

        def driver(root, app, ctx_objs):
            ctx = QQmlEngine.contextForObject(root)
            vision = ctx.contextProperty("Vision")
            telemetry = ctx_objs["telemetry"]
            vehicle = ctx.contextProperty("Vehicle")
            win = root if isinstance(root, QQuickWindow) else root.findChild(QQuickWindow)

            phase = {"step": "wait_ready", "t0": time.monotonic(), "ts": time.monotonic(), "last_retry": time.monotonic()}

            def tick():
                now = time.monotonic()
                dt = now - phase["ts"]
                tm = telemetry.telemetry
                pst = vision.personState
                modes = vehicle.availableModes or []
                both = {str(m.get("id", "")) for m in modes} | {str(m.get("label", "")) for m in modes}

                if tm.get("connected") and not cam_started["done"]:
                    cam_started["done"] = True
                    threading.Thread(
                        target=grabber.start,
                        args=("vehicle_test", "-10.0 3.5 3.2 0 0.28 2.45"),
                        daemon=True,
                    ).start()

                if phase["step"] == "wait_ready":
                    if tm.get("connected") and vision.connected and "Person Track" in both:
                        print("[DEMO-2] Ready -> Commanding takeoff(2.0m)", flush=True)
                        state["caption"] = "8. Takeoff to 2.0 m in vehicle_test world"
                        vehicle.takeoff(2.0)
                        phase["step"] = "taking_off"
                        phase["ts"] = now
                    elif now - phase["t0"] > 80.0:
                        print(f"[DEMO-2] TIMEOUT wait_ready: mav={tm.get('connected')} vis={vision.connected}", flush=True)
                        app.quit()

                elif phase["step"] == "taking_off":
                    if not tm.get("armed") and (now - phase["last_retry"]) >= 3.0:
                        phase["last_retry"] = now
                        print("[DEMO-2] Retrying takeoff(2.0m)...", flush=True)
                        vehicle.takeoff(2.0)
                    if tm.get("armed") and float(tm.get("altitude", 0.0) or 0.0) >= 1.75:
                        vision.setVisionMode("person_track")
                        vision.connectVisionVideo(withDepthPip=False)
                        vehicle.setMode("Person Track")
                        state["caption"] = "9. Switched to 'Person Track' mode -> YOLO11n detecting person"
                        phase["step"] = "tracking"
                        phase["ts"] = now

                elif phase["step"] == "tracking":
                    if not pst.get("locked_manual"):
                        cands = pst.get("candidates") or []
                        if cands:
                            b = cands[0]["bbox"]
                            vision.sendPersonClick(0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3]))
                            state["caption"] = "10. Clicked walking person -> Target Locked, Drone Tracking & Chasing!"
                    elif pst.get("track_active"):
                        state["caption"] = f"10. Active TRACKING (conf={int(float(pst.get('track_conf', 0))*100)}%, fwd={pst.get('cmd_fwd', 0):+.2f}m/s)"
                    if dt >= 20.0:
                        vehicle.hold()
                        vehicle.land()
                        state["caption"] = "11. Switched to Hold & Land -> Person Track demo complete"
                        phase["step"] = "landing"
                        phase["ts"] = now

                elif phase["step"] == "landing":
                    if dt >= 4.0:
                        app.quit()

                if win is not None:
                    gcs_bgr = _qimage_to_bgr(win.grabWindow())
                    gz_bgr = grabber.latest()
                    frame = _compose_frame(gz_bgr, gcs_bgr, "PERSON TRACK (VEHICLE_TEST)", state["caption"])
                    writer.write(frame)

            timer = QTimer(root)
            timer.setInterval(int(1000 / FPS))
            timer.timeout.connect(tick)
            timer.start()

        gcs_app.run(ROOT, smoke=False, driver=driver)
    finally:
        for p in reversed(procs):
            _stop_proc(p)
        _cleanup_all()
        uxrce_log.close()
        px4_log.close()


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    scene = sys.argv[1] if len(sys.argv) > 1 else "all"

    total_w = PANEL_W * 2
    total_h = HEADER_H + PANEL_H + FOOTER_H
    fourcc = cv2.VideoWriter_fourcc(*"MJPG")

    if scene == "depth":
        avi = OUT_DIR / "part1_depth.avi"
        writer = cv2.VideoWriter(str(avi), fourcc, float(FPS), (total_w, total_h))
        assert writer.isOpened(), "Failed to open VideoWriter"
        try:
            _record_scene_depth(writer)
        finally:
            writer.release()
        return 0

    if scene == "person":
        avi = OUT_DIR / "part2_person.avi"
        writer = cv2.VideoWriter(str(avi), fourcc, float(FPS), (total_w, total_h))
        assert writer.isOpened(), "Failed to open VideoWriter"
        try:
            _record_scene_person(writer)
        finally:
            writer.release()
        return 0

    print("=== Recording Part 1: Depth Explore + Live 3D Map ===", flush=True)
    subprocess.run([sys.executable, __file__, "depth"], check=True)
    print("=== Recording Part 2: Person Track ===", flush=True)
    subprocess.run([sys.executable, __file__, "person"], check=True)

    out_mp4 = OUT_DIR / "gcs_px4_vision_demo.mp4"
    concat_txt = OUT_DIR / "concat.txt"
    concat_txt.write_text(
        f"file '{(OUT_DIR / 'part1_depth.avi').resolve()}'\n"
        f"file '{(OUT_DIR / 'part2_person.avi').resolve()}'\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out_mp4),
        ],
        check=True,
    )
    for f in (OUT_DIR / "part1_depth.avi", OUT_DIR / "part2_person.avi", concat_txt):
        f.unlink(missing_ok=True)
    print(f"DEMO READY: {out_mp4} ({out_mp4.stat().st_size} bytes)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
