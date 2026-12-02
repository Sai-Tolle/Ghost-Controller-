#!/usr/bin/env python3
"""Integration test for Vision Offboard bridge (Person Track + Depth + 3D PointCloud + MJPEG) in GCS-Desktop."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")
os.environ.setdefault("GH_VISION_AUTOSTART", "0")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2
import numpy as np
from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent

from app.bridge.vision import VisionController
from app.video.controller import VideoController
from app.bridge.datalake import DataLakeController


def main() -> int:
    received_cmds: list[dict] = []
    cmd_lock = threading.Lock()
    stop_evt = threading.Event()

    # Fake ROS 2 gcs_bridge_node endpoints on localhost
    cmd_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    cmd_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    cmd_sock.bind(("127.0.0.1", 14660))
    cmd_sock.settimeout(0.1)

    def _cmd_rx() -> None:
        while not stop_evt.is_set():
            try:
                raw, _ = cmd_sock.recvfrom(8192)
                with cmd_lock:
                    received_cmds.append(json.loads(raw.decode("utf-8")))
            except socket.timeout:
                continue
            except OSError:
                break

    threading.Thread(target=_cmd_rx, daemon=True).start()

    # Tiny HTTP MJPEG server (raw.mjpeg)
    frame_img = np.zeros((480, 640, 3), dtype=np.uint8)
    frame_img[:, :] = (40, 60, 80)
    cv2.putText(frame_img, "GCS VISION TEST", (160, 240), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 180), 2)
    _, jpg_bytes = cv2.imencode(".jpg", frame_img)
    jpg_data = jpg_bytes.tobytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for _ in range(30):
                    if stop_evt.is_set():
                        break
                    self.wfile.write(
                        b"--frame\r\nContent-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(jpg_data)}\r\n\r\n".encode("ascii")
                        + jpg_data
                        + b"\r\n"
                    )
                    time.sleep(0.05)
            except OSError:
                pass

    class Srv(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    httpd = Srv(("127.0.0.1", 14662), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def _tm_tx() -> None:
        while not stop_evt.is_set():
            pkt = {
                "type": "vision_status",
                "ts": time.time(),
                "person": {
                    "enabled": True,
                    "state": "TRACKING",
                    "track_active": True,
                    "track_conf": 0.87,
                    "detections": 1,
                    "target_bbox": [0.42, 0.30, 0.58, 0.72],
                    "candidates": [{"bbox": [0.42, 0.30, 0.58, 0.72], "conf": 0.87}],
                },
                "depth": {
                    "engaged": True,
                    "submode": "MANUAL",
                    "alt_m": 1.5,
                    "target_alt_m": 1.5,
                    "pos_ned": [1.2, 0.4, -1.5],
                    "yaw": 0.2,
                    "voxels": 320,
                    "sectors_m": {"far_left": 2.4, "left": 3.2, "center": 6.5, "right": 3.4, "far_right": 2.5},
                    "min_clearance_m": 2.4,
                    "inference_ms": 140.0,
                },
                "map_points": [[float(i % 10) * 0.4, float(i // 10) * 0.4, 0.5 + (i % 3) * 0.4, 200, 180, 120] for i in range(80)],
            }
            tx_sock.sendto(json.dumps(pkt).encode("utf-8"), ("127.0.0.1", 14661))
            time.sleep(0.08)

    threading.Thread(target=_tm_tx, daemon=True).start()

    app = QGuiApplication(sys.argv)
    engine = QQmlApplicationEngine()
    tok_comp = QQmlComponent(engine, str((ROOT / "qml" / "theme" / "Token.qml").resolve()))
    tok_obj = tok_comp.create()
    tok_obj.setParent(engine)
    engine.rootContext().setContextProperty("Token", tok_obj)

    lake = DataLakeController()
    video = VideoController(data_lake=lake)
    video.setMode("test")
    vision = VisionController(video=video)
    engine.rootContext().setContextProperty("Video", video)
    engine.rootContext().setContextProperty("Vision", vision)

    # Load VisionOverlay & PointCloudCanvas directly in QML test root
    ov_comp = QQmlComponent(engine, str((ROOT / "qml" / "components" / "VisionOverlay.qml").resolve()))
    assert not ov_comp.isError(), f"VisionOverlay QML errors: {ov_comp.errors()}"
    ov_obj = ov_comp.create()
    assert ov_obj is not None
    ov_obj.setProperty("width", 1280)
    ov_obj.setProperty("height", 720)

    pc_comp = QQmlComponent(engine, str((ROOT / "qml" / "components" / "PointCloudCanvas.qml").resolve()))
    assert not pc_comp.isError(), f"PointCloudCanvas QML errors: {pc_comp.errors()}"
    pc_obj = pc_comp.create()
    assert pc_obj is not None

    results = {"done": False, "err": ""}

    def _drive() -> None:
        try:
            deadline = time.monotonic() + 3.0
            while not video.hasFrame and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.02)
            assert video.hasFrame and video.sourceLabel == "test", f"Expected live test feed, got {video.sourceLabel}"
            assert vision.connected, "VisionController did not receive UDP telemetry"
            assert len(vision.mapPoints) == 80, f"Expected 80 map points, got {len(vision.mapPoints)}"

            vision.setVisionMode("person_track")
            assert video.sourceLabel == "test", f"person_track unexpectedly replaced live feed: {video.sourceLabel}"
            app.processEvents()
            st_lbl = ov_obj.findChild(QObject, "personStateText")
            un_btn = ov_obj.findChild(QObject, "personUnlockBtn")
            assert st_lbl is not None and un_btn is not None, "Missing personStateText / personUnlockBtn"
            st_lbl.setProperty("text", "State: NO_VIDEO_HOVER · Dets: 0")
            app.processEvents()
            assert float(st_lbl.property("x")) + float(st_lbl.property("width")) <= float(un_btn.property("x")) + 0.5, (
                f"personStateText overlaps Unlock button: {st_lbl.property('x')}+{st_lbl.property('width')} > {un_btn.property('x')}"
            )
            vision.setEngaged(True)
            vision.sendPersonClick(0.5, 0.5)
            vision.sendPersonBox(0.35, 0.25, 0.65, 0.75)
            vision.sendPersonUnlock()

            vision.setVisionMode("depth")
            assert video.sourceLabel == "test", f"depth unexpectedly replaced live feed: {video.sourceLabel}"
            assert video.pipMode == "mjpeg" and video.pipUrl == vision.depthPreviewUrl, (
                f"Expected depth PiP, got {video.pipMode} {video.pipUrl}"
            )
            vision.setEngaged(True)
            vision.sendDepthTeleop(0.55, 0.0, 0.0, 0.0)
            vision.sendDepthClickSteer(0.62, 0.45)
            vision.sendDepthDrag(0.20, -0.30)
            vision.sendDepthBrake()
            vision.sendDepthExplore(True)
            vision.saveDepthMap("/tmp/test_gcs_ui_map.ply")
            vision.connectVisionVideo(withDepthPip=False)
            assert video.sourceLabel.startswith("mjpeg:"), f"Expected explicit connectVisionVideo -> mjpeg, got {video.sourceLabel}"
            assert video.pipMode == "off", f"Expected depth PiP cleared, got {video.pipMode}"
            results["done"] = True
        except Exception as exc:
            results["err"] = repr(exc)
        finally:
            app.quit()

    QTimer.singleShot(450, _drive)
    app.exec()

    stop_evt.set()
    del ov_obj, pc_obj, engine
    vision.shutdown()
    video.shutdown()
    httpd.shutdown()
    httpd.server_close()
    cmd_sock.close()
    tx_sock.close()

    assert results["done"], f"Test failed: {results['err']}"
    with cmd_lock:
        cmd_types = [c.get("cmd") for c in received_cmds]
    print("PASS VisionController + QML components loaded with 0 errors")
    print("PASS Dispatched UDP commands:", cmd_types)
    for req in ("person_enable", "person_gesture", "depth_enable", "depth_teleop", "depth_gesture"):
        assert req in cmd_types, f"Missing {req} in {cmd_types}"
    print("ALL VISION INTEGRATION TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
