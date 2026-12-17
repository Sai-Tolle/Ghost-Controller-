"""Step 3 verification: No-GPS map gate, Zurich auto-load disable, shared overlay
inside MapView, and runtime offline tile source loading."""
from __future__ import annotations

import os
import sqlite3
import struct
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Tiny valid 1x1 PNG
_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\xf8\xff\xff?"
    b"\x00\x05\xfe\x02\xfeA\xe2%\xb2\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


def _make_mbtiles(path: Path, bounds: str | None = None, center: str | None = None) -> None:
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    con.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    if bounds:
        con.execute("INSERT INTO metadata VALUES ('bounds', ?)", (bounds,))
    if center:
        con.execute("INSERT INTO metadata VALUES ('center', ?)", (center,))
    z, x, y = 13, 6000, 3500
    tms_y = (1 << z) - 1 - y
    con.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)", (z, x, tms_y, _PNG_1X1))
    con.commit()
    con.close()


def _make_pmtiles(path: Path, bounds_e7: tuple[int, int, int, int] = (0, 0, 0, 0),
                  center_z: int = 0, center_e7: tuple[int, int] = (0, 0)) -> None:
    # Minimal flat PMTiles v3 with 1 tile
    tile_data = _PNG_1X1
    # 1 entry: tile_id=0 (varint 0), run=1, len=len(tile_data), off=1 (stored +1 in dir)
    directory = bytes([1, 0, 1, len(tile_data), 1])
    comp = zlib.compressobj(wbits=31)
    dir_gz = comp.compress(directory) + comp.flush()
    root_off = 127
    root_len = len(dir_gz)
    tile_off = root_off + root_len
    header = bytearray(127)
    header[:8] = b"PMTiles\x03"
    struct.pack_into("<QQQQQQ", header, 8, root_off, root_len, 0, 0, 0, 0)
    struct.pack_into("<Q", header, 56, tile_off)
    header[97] = 2  # gzip internal
    header[98] = 1  # uncompressed tile
    header[99] = 2  # PNG
    header[100] = 10
    header[101] = 16
    struct.pack_into("<iiii", header, 102, *bounds_e7)
    header[118] = center_z
    struct.pack_into("<ii", header, 119, *center_e7)
    path.write_bytes(bytes(header) + dir_gz + tile_data)


def test_zurich_autodetect_disabled() -> None:
    from app.map import tiles

    old_src = os.environ.pop("GH_MAP_SOURCE", None)
    old_zur = os.environ.pop("GH_ENABLE_ZURICH_MAP", None)
    try:
        src = tiles.autodetect_map_source()
        _check("osm-zurich" not in src.lower(), f"autodetect_map_source ignores osm-zurich by default ({src!r})")

        os.environ["GH_ENABLE_ZURICH_MAP"] = "1"
        src_en = tiles.autodetect_map_source()
        if (ROOT / "maps" / "osm-zurich").is_dir():
            _check("osm-zurich" in src_en.lower(), f"GH_ENABLE_ZURICH_MAP=1 re-enables osm-zurich ({src_en!r})")

        os.environ["GH_MAP_SOURCE"] = "/tmp/custom_tiles.mbtiles"
        _check(tiles.autodetect_map_source() == "/tmp/custom_tiles.mbtiles",
               "GH_MAP_SOURCE takes highest priority")
    finally:
        for k, v in (("GH_MAP_SOURCE", old_src), ("GH_ENABLE_ZURICH_MAP", old_zur)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_source_metadata_extraction() -> None:
    from app.map import tiles

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mb = tmp / "field.mbtiles"
        _make_mbtiles(mb, bounds="77.50,12.90,77.60,13.00", center="77.55,12.95,14")
        src = tiles.MbtilesSource(mb)
        _check(src.bounds == (12.90, 77.50, 13.00, 77.60), f"MBTiles bounds parsed: {src.bounds}")
        _check(src.center == (12.95, 77.55, 14), f"MBTiles center parsed: {src.center}")
        src.close()

        pm = tmp / "field.pmtiles"
        _make_pmtiles(
            pm,
            bounds_e7=(int(77.5e7), int(12.9e7), int(77.6e7), int(13.0e7)),
            center_z=15,
            center_e7=(int(77.55e7), int(12.95e7)),
        )
        psrc = tiles.PmtilesSource(pm)
        _check(psrc.bounds is not None and abs(psrc.bounds[0] - 12.9) < 1e-6, f"PMTiles bounds parsed: {psrc.bounds}")
        _check(psrc.center is not None and psrc.center[2] == 15 and abs(psrc.center[0] - 12.95) < 1e-6,
               f"PMTiles center parsed: {psrc.center}")


def test_bridge_mission_and_qml() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        os.environ["HOME"] = td
        os.environ["XDG_CONFIG_HOME"] = str(tmp / "cfg")
        os.environ["XDG_DATA_HOME"] = str(tmp / "data")
        os.environ.pop("GH_MAP_SOURCE", None)
        os.environ.pop("GH_ENABLE_ZURICH_MAP", None)

        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine

        from app.bridge.battery import BatteryController
        from app.bridge.camera import CameraController
        from app.bridge.datalake import DataLakeController
        from app.bridge.link import LinkController
        from app.bridge.mapbridge import MapController
        from app.bridge.mission import MissionController
        from app.bridge.params import ParamController
        from app.bridge.radiosystems import RadioSystems
        from app.bridge.telemetry import TelemetryController
        from app.bridge.vehicle import VehicleController
        from app.video.controller import VideoController

        app = QGuiApplication.instance() or QGuiApplication([])

        # Verify MissionController starts with no home
        mission = MissionController()
        _check(mission.hasHome is False, "MissionController starts with hasHome == False")
        _check(mission.homeSource == "none", "MissionController starts with homeSource == 'none'")
        mission.beginPlan()
        _check(len(mission.waypoints) == 0, "beginPlan does not seed Null Island waypoint when hasHome is False")

        # Verify MapController runtime offline tile source loading + persistence
        map_bridge = MapController()
        _check(map_bridge.offlineActive is False, "MapController starts with offlineActive == False (Zurich skipped)")
        _check(map_bridge.overlayActive is False, "MapController starts with overlayActive == False")

        mb = tmp / "site.mbtiles"
        _make_mbtiles(mb, bounds="77.50,12.90,77.60,13.00", center="77.55,12.95,14")
        img = tmp / "sat.png"
        img.write_bytes(_PNG_1X1)

        # Build QML engine with all context properties cleanly
        lake = DataLakeController()
        telemetry = TelemetryController()
        battery = BatteryController()
        vehicle = VehicleController(None)
        video = VideoController(data_lake=lake)
        link = LinkController(None)
        radios = RadioSystems(video, link)
        params = ParamController(None)
        camera = CameraController(None)

        engine = QQmlApplicationEngine()
        engine.addImportPath(str(ROOT / "qml"))
        ctx = engine.rootContext()
        ctx.setContextProperty("AppInfo", {"version": "test", "build": "test", "headless": True})
        ctx.setContextProperty("Telemetry", telemetry)
        ctx.setContextProperty("Vehicle", vehicle)
        ctx.setContextProperty("Battery", battery)
        ctx.setContextProperty("MapBridge", map_bridge)
        ctx.setContextProperty("Mission", mission)
        ctx.setContextProperty("Video", video)
        ctx.setContextProperty("DataLake", lake)
        ctx.setContextProperty("Link", link)
        ctx.setContextProperty("Radios", radios)
        ctx.setContextProperty("Params", params)
        ctx.setContextProperty("Camera", camera)
        engine.addImageProvider("video", video.provider())

        # Load MapScreen.qml and MissionPlanner.qml
        engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "views" / "MapScreen.qml")))
        engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "views" / "MissionPlanner.qml")))
        roots = engine.rootObjects()
        _check(len(roots) == 2, "MapScreen.qml and MissionPlanner.qml load with 0 QML errors")
        map_screen, planner = roots[0], roots[1]

        def _find_in(root_obj: QObject, name: str) -> QObject:
            obj = root_obj.findChild(QObject, name)
            _check(obj is not None, f"found {name} in {root_obj}")
            return obj

        for label, root_obj in (("MapScreen", map_screen), ("MissionPlanner", planner)):
            mv = _find_in(root_obj, "mapView")
            prompt = _find_in(root_obj, "noGpsPrompt")
            ov = _find_in(root_obj, "mapCustomOverlay")
            hm = _find_in(root_obj, "homeMarker")
            _check(mv.property("hasMapDisplay") is False, f"{label}: hasMapDisplay initially False")
            _check(prompt.property("visible") is True, f"{label}: noGpsPrompt visible initially")
            _check(ov.property("visible") is False, f"{label}: custom overlay hidden initially")
            _check(hm.property("visible") is False, f"{label}: homeMarker hidden when hasHome False")
            _check(abs(float(ov.property("z")) - 0.5) < 1e-6, f"{label}: overlay lives inside MapView at z: 0.5")

        # Load satellite image overlay at runtime
        ok = map_bridge.setOverlayImage(str(img), "12.90", "77.50", "12.92", "77.52", "Test Field")
        _check(ok is True and map_bridge.overlayActive is True, "setOverlayImage succeeds")
        app.processEvents()

        for label, root_obj in (("MapScreen", map_screen), ("MissionPlanner", planner)):
            mv = _find_in(root_obj, "mapView")
            prompt = _find_in(root_obj, "noGpsPrompt")
            ov = _find_in(root_obj, "mapCustomOverlay")
            badge = _find_in(root_obj, "noGpsOfflineBadge")
            _check(mv.property("hasMapDisplay") is True, f"{label}: hasMapDisplay True with overlay")
            _check(prompt.property("visible") is False, f"{label}: noGpsPrompt hidden with overlay")
            _check(ov.property("visible") is True, f"{label}: shared overlay visible inside MapView")
            _check(badge.property("visible") is True, f"{label}: non-blocking No GPS badge visible")
            _check(12.89 <= float(mv.property("centerLat")) <= 12.93, f"{label}: MapView centered on overlay")

        # Clear overlay, load offline .mbtiles archive at runtime
        map_bridge.setOverlayImage("", "", "", "", "", "")
        _check(map_bridge.setTileSource(mb.as_uri()) is True, "setTileSource accepts file:// URI for .mbtiles")
        _check(map_bridge.offlineActive is True, "offlineActive True after setTileSource")
        _check("site.mbtiles" in map_bridge.offlineInfo.get("name", ""), f"offlineInfo populated: {map_bridge.offlineInfo}")
        app.processEvents()

        for label, root_obj in (("MapScreen", map_screen), ("MissionPlanner", planner)):
            mv = _find_in(root_obj, "mapView")
            prompt = _find_in(root_obj, "noGpsPrompt")
            _check(mv.property("hasMapDisplay") is True, f"{label}: hasMapDisplay True with offline tiles")
            _check(prompt.property("visible") is False, f"{label}: noGpsPrompt hidden with offline tiles")

        # Verify persistence across a new MapController instance in same settings dir
        map_bridge2 = MapController()
        _check(map_bridge2.offlineActive is True and "site.mbtiles" in map_bridge2.offlineInfo.get("name", ""),
               "offline tile archive persists via QSettings")
        map_bridge2.setTileSource("")
        map_bridge.setTileSource("")
        app.processEvents()

        # Verify back to noGpsPrompt when offline cleared and no GPS
        _check(_find_in(map_screen, "noGpsPrompt").property("visible") is True,
               "noGpsPrompt returns after clearing offline source with no GPS")

        # Now simulate GPS home arriving
        mission.set_home(12.9716, 77.5946, source="gps")
        app.processEvents()
        _check(mission.hasHome is True and mission.homeSource == "gps", "GPS home marks hasHome == True")
        _check(_find_in(map_screen, "noGpsPrompt").property("visible") is False, "GPS home unlocks map display")
        _check(_find_in(map_screen, "homeMarker").property("visible") is True, "homeMarker visible once GPS home set")
        mission.clear_gps_home()
        app.processEvents()
        _check(mission.hasHome is False, "clear_gps_home resets home when waypoints empty")
        _check(_find_in(map_screen, "noGpsPrompt").property("visible") is True, "noGpsPrompt restores after disconnect/clear")

        # Also verify telemetry_worker falls back to GPS_RAW_INT when fix_type >= 3
        # even if GLOBAL_POSITION_INT reports (0, 0) or is absent while LOCAL_POSITION_NED streams.
        import threading
        import time
        from queue import Queue
        from types import SimpleNamespace

        backend_dir = str(ROOT / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)
        from mavlink.shared_state import SharedState
        from mavlink.telemetry_worker import telemetry_worker

        msg_q: Queue = Queue()
        out_q: Queue = Queue()
        state_q: Queue = Queue()
        health_q: Queue = Queue()
        noop = SimpleNamespace(handle_message=lambda _m: None)
        bus = SimpleNamespace(publish_sync=lambda _e: None)
        shared = SharedState()
        fake_conn = SimpleNamespace(
            get_autopilot=lambda: "PX4",
            is_vehicle_alive=lambda: True,
            is_vehicle_message=lambda _m: True,
        )
        threading.Thread(
            target=telemetry_worker,
            args=(msg_q, bus, state_q, health_q, shared, noop, noop, noop, noop, noop, noop),
            kwargs={"mav_conn": fake_conn, "out_queue": out_q},
            daemon=True,
        ).start()

        def _m(mtype: str, **kw):
            kw["get_type"] = lambda t=mtype: t
            return SimpleNamespace(**kw)

        msg_q.put(_m("HEARTBEAT", custom_mode=0, base_mode=0))
        msg_q.put(_m("GPS_RAW_INT", fix_type=3, satellites_visible=10, eph=90, epv=120, cog=4500, vel=0,
                     lat=129716000, lon=775946000, alt=920000))
        msg_q.put(_m("GLOBAL_POSITION_INT", lat=0, lon=0, alt=0, relative_alt=100, hdg=4500))
        msg_q.put(_m("LOCAL_POSITION_NED", x=0.1, y=0.2, z=-0.1, vx=0.0, vy=0.0, vz=0.0))
        time.sleep(0.15)
        msg_q.put(_m("HEARTBEAT", custom_mode=0, base_mode=0))

        latest_ev = None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            while not out_q.empty():
                ev = out_q.get_nowait()
                if ev.get("connected") and (ev.get("data") or {}).get("position"):
                    latest_ev = ev
            if latest_ev and (latest_ev["data"]["position"] or {}).get("lat") is not None:
                break
            time.sleep(0.05)

        pos = ((latest_ev or {}).get("data") or {}).get("position") or {}
        _check(abs(float(pos.get("lat") or 0) - 12.9716) < 1e-6 and abs(float(pos.get("lon") or 0) - 77.5946) < 1e-6,
               f"GPS_RAW_INT fallback populates lat/lon when GLOBAL_POSITION_INT=(0,0): {pos}")

        telemetry.ingest_frame({"connected": True, "lat": pos["lat"], "lon": pos["lon"], "gps_fix": 3, "sats": 10})
        app.processEvents()
        mv = _find_in(map_screen, "mapView")
        _check(mv.property("hasVehicle") is True, "hasVehicle True from raw GPS fallback")
        _check(mv.property("hasMapDisplay") is True, "hasMapDisplay True with GPS lock")
        _check(_find_in(map_screen, "noGpsPrompt").property("visible") is False,
               "noGpsPrompt hidden when vehicle has GPS lock without offline map")
        _check(abs(float(mv.property("centerLat")) - 12.9716) < 1e-4, "MapView centers on vehicle GPS lock")

        map_bridge._osm._pool.shutdown(wait=True, cancel_futures=True)
        del engine


if __name__ == "__main__":
    test_zurich_autodetect_disabled()
    test_source_metadata_extraction()
    test_bridge_mission_and_qml()
    print("\nALL STEP 3 MAP TESTS PASSED")
