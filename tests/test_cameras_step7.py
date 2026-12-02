"""Step 7 verification: Multi-camera & multi-stream MAVLink discovery,
thermal palettes + isotherm, IR/night-vision modes, dual-stream PiP, and QML UI."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


def _find_obj(root, name: str):
    if hasattr(root, "objectName") and root.objectName() == name:
        return root
    for child in root.children() if hasattr(root, "children") else []:
        res = _find_obj(child, name)
        if res is not None:
            return res
    if hasattr(root, "childItems"):
        for child in root.childItems():
            res = _find_obj(child, name)
            if res is not None:
                return res
    return None


def test_thermal_and_ir_processing() -> None:
    import numpy as np
    from app.video import thermal

    frame = np.zeros((32, 64, 3), dtype=np.uint8)
    frame[:, :32] = 20
    frame[:, 32:] = 230

    _check(len(thermal.PALETTES) == 7, "7 thermal palettes registered")
    grad = thermal.palette_gradient("ironbow", steps=8)
    _check(len(grad) == 8 and grad[0] == "#000000", f"ironbow gradient ok: {grad}")

    colored = thermal.colorize(frame, "ironbow", isotherm=220)
    _check(tuple(colored[0, 40]) == tuple(thermal.ISOTHERM_BGR),
           f"isotherm paints hot pixels vivid red: {tuple(colored[0, 40])}")
    _check(tuple(colored[0, 5]) != (20, 20, 20), "ironbow LUT maps dark pixels to LUT stop")

    low_light = np.full((24, 24, 3), 25, dtype=np.uint8)
    low_light[:12, :] = 60
    boost = thermal.enhance_ir(low_light, "ir_boost")
    _check(int(boost[0, 0, 1]) > 180 and int(boost[20, 0, 1]) < 40,
           f"IR Boost stretches low-light dynamic range: hi={boost[0,0,1]}, lo={boost[20,0,1]}")

    nv = thermal.enhance_ir(low_light, "nv_green")
    _check(int(nv[0, 0, 1]) > int(nv[0, 0, 2]) and int(nv[0, 0, 1]) > int(nv[0, 0, 0]),
           f"NV Green emphasizes phosphor green channel: BGR={tuple(int(x) for x in nv[0,0])}")


def test_multi_camera_mavlink() -> None:
    sys.path.insert(0, str(ROOT / "backend"))
    from mavlink.camera import (
        CAP_CAPTURE_IMAGE, CAP_CAPTURE_VIDEO, CAP_HAS_BASIC_ZOOM, CAP_HAS_VIDEO_STREAM,
        CameraManager, VIDEO_STREAM_FLAG_THERMAL,
    )

    class _Msg:
        def __init__(self, mtype: str, comp: int, **fields):
            self._mtype = mtype
            self._comp = comp
            for k, v in fields.items():
                setattr(self, k, v)

        def get_type(self) -> str:
            return self._mtype

        def get_srcComponent(self) -> int:
            return self._comp

    class _Conn:
        def __init__(self):
            self.sent = []
            self._master = SimpleNamespace(target_system=1)

        def get_master(self):
            return self._master

        def send_mavlink(self, method, *args):
            self.sent.append((method, args))
            return True

    conn = _Conn()
    mgr = CameraManager(conn)
    _check(not mgr.snapshot()["available"], "starts unavailable")

    # Comp 100 = EO zoom camera, Comp 101 = Thermal camera
    mgr.handle_message(_Msg(
        "CAMERA_INFORMATION", 100,
        vendor_name=b"SIYI", model_name=b"ZR10",
        flags=CAP_CAPTURE_IMAGE | CAP_CAPTURE_VIDEO | CAP_HAS_BASIC_ZOOM | CAP_HAS_VIDEO_STREAM,
    ))
    mgr.handle_message(_Msg(
        "CAMERA_INFORMATION", 101,
        vendor_name=b"FLIR", model_name=b"Boson",
        flags=CAP_CAPTURE_IMAGE | CAP_HAS_VIDEO_STREAM,
    ))
    mgr.handle_message(_Msg(
        "VIDEO_STREAM_INFORMATION", 100,
        stream_id=1, name=b"EO Main", uri=b"rtsp://192.168.144.25:8554/eo",
        type=0, flags=0, resolution_h=1920, resolution_v=1080, framerate=30.0,
    ))
    mgr.handle_message(_Msg(
        "VIDEO_STREAM_INFORMATION", 101,
        stream_id=1, name=b"IR Core", uri=b"rtsp://192.168.144.25:8554/ir",
        type=0, flags=VIDEO_STREAM_FLAG_THERMAL, resolution_h=640, resolution_v=512, framerate=30.0,
    ))
    mgr.handle_message(_Msg(
        "CAMERA_THERMAL_RANGE", 101,
        min=21.5, max=68.4, min_point_x=0.2, min_point_y=0.3, max_point_x=0.75, max_point_y=0.45,
    ))

    snap = mgr.snapshot()
    _check(snap["available"] and snap["component"] == 100 and snap["name"] == "SIYI ZR10",
           f"active camera is first EO camera (comp 100): {snap['name']}")
    _check(len(snap["cameras"]) == 2, f"tracks 2 separate camera components ({len(snap['cameras'])})")
    _check(len(snap["streams"]) == 2 and snap["streams"][1]["thermal"] is True,
           f"tracks 2 streams with URIs: {snap['streams']}")

    # Commands route to active component 100
    mgr.set_zoom(40.0)
    _check(conn.sent[-1][1][1] == 100 and conn.sent[-1][1][2] == 531,
           f"zoom sent to comp 100: {conn.sent[-1]}")

    # Switch to thermal camera 101
    res = mgr.select_camera(101)
    _check("error" not in res, f"switched active camera: {res}")
    snap2 = mgr.snapshot()
    _check(snap2["component"] == 101 and snap2["thermal"]["max"] == 68.4,
           f"comp 101 active with thermal range: {snap2['thermal']}")
    mgr.take_photo()
    _check(conn.sent[-1][1][1] == 101 and conn.sent[-1][1][2] == 2000,
           f"photo routed to thermal comp 101: {conn.sent[-1]}")

    # select_stream returns stream URI and emits MAV_CMD_SET_CAMERA_SOURCE (534)
    sres = mgr.select_stream(100, 1)
    _check(sres.get("uri") == "rtsp://192.168.144.25:8554/eo" and conn.sent[-1][1][2] == 534,
           f"select_stream switched & sent 534: {sres}")


def test_controller_pip_and_qml() -> None:
    with tempfile.TemporaryDirectory() as td:
        os.environ["HOME"] = td
        os.environ["XDG_CONFIG_HOME"] = str(Path(td) / "cfg")
        os.environ["XDG_DATA_HOME"] = str(Path(td) / "data")

        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent

        from app.bridge.battery import BatteryController
        from app.bridge.camera import CameraController
        from app.bridge.datalake import DataLakeController
        from app.bridge.link import LinkController
        from app.bridge.mapbridge import MapController
        from app.bridge.mission import MissionController
        from app.bridge.params import ParamController
        from app.bridge.radiosystems import RadioSystems
        from app.bridge.telemetry import TelemetryController
        from app.bridge.theme import ThemeController
        from app.bridge.touch import TouchController
        from app.bridge.vehicle import VehicleController
        from app.video.controller import VideoController

        app = QGuiApplication.instance() or QGuiApplication([])
        lake = DataLakeController()
        vid = VideoController(data_lake=lake)

        try:
            # 1) Primary + PiP dual synthetic streams + thermal & IR processing
            vid.setMode("test")
            vid.setThermalPalette("ironbow")
            vid.setIsotherm(180)
            vid.setIrMode("nv_green")
            vid.setPipSource("test", "")
            t0 = time.monotonic()
            while (not vid.hasFrame or not vid.pipHasFrame) and time.monotonic() - t0 < 5.0:
                app.processEvents()
                time.sleep(0.03)
            _check(vid.hasFrame and vid.pipHasFrame, "Primary & PiP streams both deliver live frames")
            _check(not vid.pipProvider().requestImage("0", None, None).isNull(),
                   "video_pip QQuickImageProvider returns non-null QImage")

            vid.swapStreams()
            app.processEvents()
            _check(vid.pipEnabled and vid.pipMode == "test", "swapStreams preserves dual active modes")

            # Fake runtime exposing CameraManager
            sys.path.insert(0, str(ROOT / "backend"))
            from mavlink.camera import CAP_CAPTURE_IMAGE, CAP_CAPTURE_VIDEO, CAP_HAS_BASIC_ZOOM, CameraManager

            class _Conn:
                connected = True
                def get_master(self): return SimpleNamespace(target_system=1)
                def send_mavlink(self, *args): return True

            cam_mgr = CameraManager(_Conn())
            rt = SimpleNamespace(camera=cam_mgr, mav_conn=cam_mgr.mav_conn, _publish_result=lambda *_: None)
            cam = CameraController(rt)

            tm = TelemetryController()
            tm.ingest_frame({"connected": True, "armed": False, "gps_fix": 0, "local_pos_ok": True, "local_x": 0.0, "local_y": 0.0, "altitude": 2.0})
            veh = VehicleController(None)
            bat = BatteryController()
            mp = MapController()
            mis = MissionController(None)
            lnk = LinkController(None)
            rad = RadioSystems(vid, lnk)
            par = ParamController(None)
            touch = TouchController(app)

            engine = QQmlApplicationEngine()
            engine.addImportPath(str(ROOT / "qml"))
            tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(next((ROOT / "qml" / "theme").glob("*.qml")))))
            tok = tok_comp.create()
            theme = ThemeController(tok, app)
            ctx = engine.rootContext()
            ctx.setContextProperty("AppInfo", {"version": "test", "build": "test", "headless": True})
            ctx.setContextProperty("Theme", theme)
            ctx.setContextProperty("Token", tok)
            ctx.setContextProperty("Telemetry", tm)
            ctx.setContextProperty("Vehicle", veh)
            ctx.setContextProperty("Battery", bat)
            ctx.setContextProperty("MapBridge", mp)
            ctx.setContextProperty("Mission", mis)
            ctx.setContextProperty("Video", vid)
            ctx.setContextProperty("DataLake", lake)
            ctx.setContextProperty("Link", lnk)
            ctx.setContextProperty("Radios", rad)
            ctx.setContextProperty("Params", par)
            ctx.setContextProperty("Camera", cam)
            ctx.setContextProperty("Touch", touch)
            engine.addImageProvider("video", vid.provider())
            engine.addImageProvider("video_pip", vid.pipProvider())

            engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "Main.qml")))
            _check(bool(engine.rootObjects()), "Main.qml loads cleanly with Step 7 UI")
            qroot = engine.rootObjects()[0]
            app.processEvents()

            qroot.setProperty("videoOpen", True)
            for _ in range(15):
                app.processEvents()
                time.sleep(0.02)

            cam_hud = _find_obj(qroot, "cameraHud")
            scale_bar = _find_obj(qroot, "thermalScaleBar")
            pip_card = _find_obj(qroot, "videoPipCard")
            radio_overlay = _find_obj(qroot, "radiometricOverlay")
            vision_sec = _find_obj(qroot, "visionSection")
            _check(all(x is not None for x in (cam_hud, scale_bar, pip_card, radio_overlay, vision_sec)),
                   "Found cameraHud, thermalScaleBar, videoPipCard, radiometricOverlay, visionSection")
            _check(not cam_hud.property("visible"), "cameraHud hidden when no MAVLink camera answered")
            _check(not vision_sec.property("visible"), "visionSection hidden when no thermal camera detected")
            _check(scale_bar.property("visible") is True, "thermalScaleBar visible when thermal palette active")
            _check(pip_card.property("visible") is True, "videoPipCard visible when PiP stream enabled")
            vid.setPipSource("mjpeg", "http://127.0.0.1:14662/depth.mjpeg")
            app.processEvents()
            pip_pill = _find_obj(pip_card, "pipLabelPill")
            pip_close = _find_obj(pip_card, "pipCloseBtn")
            _check(pip_pill is not None and pip_close is not None, "Found pipLabelPill and pipCloseBtn")
            pill_right = float(pip_pill.property("x")) + float(pip_pill.property("width"))
            close_left = float(pip_close.property("x"))
            _check(pill_right <= close_left - 4.0,
                   f"PiP label pill does not overlap close button ({pill_right:.1f} <= {close_left - 4.0:.1f})")

            # Now inject MAVLink camera + thermal range -> cameraHud + radiometricOverlay turn on!
            class _M:
                def __init__(self, t, c, **kw):
                    self._t, self._c = t, c
                    for k, v in kw.items():
                        setattr(self, k, v)
                def get_type(self): return self._t
                def get_srcComponent(self): return self._c

            cam_mgr.handle_message(_M(
                "CAMERA_INFORMATION", 100, vendor_name=b"Workswell", model_name=b"WIRIS",
                flags=CAP_CAPTURE_IMAGE | CAP_CAPTURE_VIDEO | CAP_HAS_BASIC_ZOOM,
            ))
            cam_mgr.handle_message(_M(
                "CAMERA_THERMAL_RANGE", 100,
                min=18.2, max=74.6, min_point_x=0.25, min_point_y=0.3, max_point_x=0.65, max_point_y=0.7,
            ))
            cam._tick()
            app.processEvents()
            _check(cam_hud.property("visible") is True, "cameraHud visible once MAVLink camera answers")
            _check(radio_overlay.property("visible") is True, "radiometricOverlay visible on CAMERA_THERMAL_RANGE")
            _check(vision_sec.property("visible") is True, "visionSection visible when thermal/radiometric stream detected")
        finally:
            vid.shutdown()


if __name__ == "__main__":
    test_thermal_and_ir_processing()
    test_multi_camera_mavlink()
    test_controller_pip_and_qml()
    print("\nALL STEP 7 CAMERA & THERMAL/IR TESTS PASSED")
