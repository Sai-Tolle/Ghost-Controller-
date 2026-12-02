"""Edge / touchscreen verification: TouchController, TouchKeyboard (numeric &
QWERTY), MapView +/- zoom buttons, responsive 800x480 layout, in-app
ParamsView, and desktop ParamsWindow Enter/Escape/touch buttons."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS {msg}")


def _find_item(item, name: str):
    if item is None:
        return None
    if hasattr(item, "objectName") and item.objectName() == name:
        return item
    if hasattr(item, "childItems"):
        for ch in item.childItems():
            found = _find_item(ch, name)
            if found is not None:
                return found
    return None


def _click_item(app, win, item) -> None:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    pt = item.mapToScene(QPointF(item.width() / 2.0, item.height() / 2.0)).toPoint()
    QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, pt)
    app.processEvents()


def test_touch_controller() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication([])
    with tempfile.TemporaryDirectory() as td:
        old_env = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME", "GH_EDGE_TOUCH")}
        os.environ["HOME"] = td
        os.environ["XDG_CONFIG_HOME"] = td + "/cfg"
        try:
            from PySide6.QtGui import QInputDevice
            from app.bridge.touch import TouchController, _is_touch_only_devices

            class _Dev:
                def __init__(self, t): self._t = t
                def type(self): return self._t

            DT = QInputDevice.DeviceType
            _check(_is_touch_only_devices([_Dev(DT.TouchScreen)]) is True,
                   "Touch-only edge device triggers touchMode")
            _check(_is_touch_only_devices([_Dev(DT.TouchScreen), _Dev(DT.TouchPad)]) is False,
                   "Wayland laptop (TouchScreen + TouchPad, no Keyboard listed) stays desktop")
            _check(_is_touch_only_devices([_Dev(DT.TouchScreen), _Dev(DT.Mouse)]) is False,
                   "Desktop with TouchScreen + Mouse stays desktop")
            _check(_is_touch_only_devices([_Dev(DT.TouchScreen), _Dev(DT.Keyboard)]) is False,
                   "Device with TouchScreen + Keyboard stays desktop")

            os.environ["GH_EDGE_TOUCH"] = "1"
            t1 = TouchController(app)
            _check(t1.touchMode is True, "GH_EDGE_TOUCH=1 forces touchMode True")

            os.environ["GH_EDGE_TOUCH"] = "0"
            t2 = TouchController(app)
            _check(t2.touchMode is False, "GH_EDGE_TOUCH=0 forces touchMode False")

            os.environ.pop("GH_EDGE_TOUCH", None)
            t3 = TouchController(app)
            t3.setTouchMode(True)
            _check(t3.touchMode is True and t3.touchPreference == "true", "setTouchMode(True) updates touchMode")
            t4 = TouchController(app)
            _check(t4.touchMode is True, "touchMode persists via QSettings")
            t4.setTouchMode(False)
            t4.resetTouchMode()
            _check(t4.touchPreference == "auto", "resetTouchMode restores auto")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_edge_800x480_and_keyboard() -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["GH_EDGE_TOUCH"] = "1"
    from PySide6.QtCore import QObject, QPoint, QUrl, Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
    from PySide6.QtQuick import QQuickWindow
    from PySide6.QtTest import QTest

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

    class FakeMgr:
        def version(self): return 1
        def snapshot(self):
            return {
                "version": 1, "state": "ready", "message": "", "received": 2, "total": 2,
                "params": {
                    "1:MC_ROLL_P": {"key": "1:MC_ROLL_P", "comp": 1, "name": "MC_ROLL_P", "value": 0.15, "type": 9},
                    "1:RTL_RETURN_ALT": {"key": "1:RTL_RETURN_ALT", "comp": 1, "name": "RTL_RETURN_ALT", "value": 30.0, "type": 9},
                },
            }
        def poll_results(self): return []
        def request_all(self): pass
        def request_missing(self): pass

    class FakeRt:
        def __init__(self): self.params = FakeMgr()

    with tempfile.TemporaryDirectory() as td:
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = td
        try:
            lake = DataLakeController()
            tm = TelemetryController(data_lake=lake)
            bat = BatteryController()
            veh = VehicleController(None)
            mp = MapController()
            mis = MissionController()
            vid = VideoController(data_lake=lake)
            lnk = LinkController(None)
            rad = RadioSystems(vid, lnk)
            par = ParamController(FakeRt())
            par._poll()
            cam = CameraController(None)
            touch = TouchController(app)

            engine = QQmlApplicationEngine()
            tok_path = next((ROOT / "qml" / "theme").glob("*.qml"))
            tok_comp = QQmlComponent(engine, QUrl.fromLocalFile(str(tok_path)))
            tok = tok_comp.create()
            theme = ThemeController(tok, app)
            ctx = engine.rootContext()
            ctx.setContextProperty("AppInfo", {"version": "test", "build": "test", "headless": True})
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
            ctx.setContextProperty("Token", tok)
            ctx.setContextProperty("Theme", theme)
            ctx.setContextProperty("Touch", touch)
            engine.addImageProvider("video", vid.provider())

            engine.load(QUrl.fromLocalFile(str(ROOT / "qml" / "Main.qml")))
            root = engine.rootObjects()[0]
            _check(root.property("minimumWidth") == 800 and root.property("minimumHeight") == 480,
                   "Main window supports 800x480 edge displays")

            # Shrink Main window to Pi 5 800x480 DSI screen
            root.setWidth(800)
            root.setHeight(480)
            app.processEvents()

            # 1) Open docked in-app Params view (no separate OS window in touch mode)
            root.setView("params")
            app.processEvents()
            pv = _find_item(root.contentItem(), "paramsView")
            _check(pv is not None and pv.property("compact") is True, "In-app ParamsView opens in compact mode at 800x480")

            # Click into row editor -> TouchKeyboard should auto-open in Numeric Keypad mode
            pv.beginEdit("1:MC_ROLL_P")
            app.processEvents()
            # Give Qt.callLater a tick to focus paramEditor
            for _ in range(4):
                app.processEvents()
            kb = root.findChild(QObject, "touchKeyboard")
            _check(kb is not None, "TouchKeyboard instantiated on Overlay")
            _check(kb.property("panelVisible") is True and kb.property("numericLayout") is True,
                   "TouchKeyboard auto-opens in Numeric Keypad mode on paramEditor focus")

            # Type "0.42" + Done using TouchKeyboard methods -> stages parameter cleanly!
            kb.clearField()
            for ch in "0.42":
                kb.pressChar(ch)
            kb.acceptInput()
            app.processEvents()
            _check(pv.property("editing") == "" and par.pendingCount == 1,
                   "TouchKeyboard numeric input + Done stages param edit cleanly")

            # Focus search bar -> switches to QWERTY mode, filters params, Esc clears
            pv.focusSearch()
            app.processEvents()
            _check(kb.property("panelVisible") is True and kb.property("numericLayout") is False,
                   "TouchKeyboard switches to QWERTY layout on search TextField")
            deck = _find_item(kb, "touchKeyboardDeck")
            col = _find_item(kb, "touchKeyboardCol")
            hdr = _find_item(kb, "touchKeyboardHeader")
            _check(deck is not None and col is not None and hdr is not None,
                   "Found touchKeyboardDeck, touchKeyboardCol, touchKeyboardHeader")
            deck_w = float(deck.property("width"))
            # Verify header and every QWERTY row (normal & symbols) stay inside deck margins (10..deck_w-10)
            hdr_right = hdr.mapToItem(deck, 0, 0).x() + sum(float(c.property("width")) for c in hdr.childItems()) + 6 * (len(hdr.childItems()) - 1)
            _check(hdr_right <= deck_w - 9.5, f"Header row fits within deck ({hdr_right:.1f} <= {deck_w - 10:.1f})")
            for sym_flag in (False, True):
                kb.setProperty("symbols", sym_flag)
                app.processEvents()
                checked_rows = 0
                for sub in col.childItems():
                    for maybe_row in sub.childItems():
                        if hasattr(maybe_row, "childItems") and len(maybe_row.childItems()) >= 7:
                            p_left = maybe_row.mapToItem(deck, 0, 0).x()
                            p_right = p_left + float(maybe_row.property("width"))
                            _check(p_left >= 9.0 and p_right <= deck_w - 9.0,
                                   f"QWERTY row (sym={sym_flag}) fits inside deck margins ({p_left:.1f}..{p_right:.1f} in 10..{deck_w-10:.1f})")
                            checked_rows += 1
                _check(checked_rows == 5, f"Checked all 5 QWERTY rows (sym={sym_flag})")
            kb.setProperty("symbols", False)
            app.processEvents()
            kb.pressChar("R")
            kb.pressChar("T")
            app.processEvents()
            search_it = _find_item(pv, "paramSearch")
            _check(search_it.property("text") == "rt" or search_it.property("text") == "RT",
                   f"TouchKeyboard QWERTY typed into search ({search_it.property('text')!r})")
            kb.cancelInput()
            app.processEvents()
            _check(search_it.property("text") == "", "TouchKeyboard Esc clears search text")

            # 2) Switch to MapScreen with GPS home and verify +/- touch zoom buttons
            mis.set_home(12.9716, 77.5946, source="gps")
            root.setView("map")
            app.processEvents()
            mv = _find_item(root.contentItem(), "mapView")
            zin = _find_item(mv, "mapZoomInBtn")
            zout = _find_item(mv, "mapZoomOutBtn")
            _check(zin is not None and zout is not None and zin.property("visible") is True,
                   "MapView +/- touch zoom buttons visible when map active")
            z0 = int(mv.property("zoom"))
            _click_item(app, root, zin)
            z1 = int(mv.property("zoom"))
            _check(z1 == z0 + 1, f"Tap '+' zoomed in {z0} -> {z1}")
            _click_item(app, root, zout)
            z2 = int(mv.property("zoom"))
            _check(z2 == z0, f"Tap '-' zoomed out {z1} -> {z2}")

            # 3) Test desktop ParamsWindow Enter / numpad Enter / Escape
            pwin = root.findChild(QObject, "paramsWindow")
            pwin.show()
            pwin.requestActivate()
            app.processEvents()
            QTest.mouseClick(pwin, Qt.LeftButton, Qt.NoModifier, QPoint(460, 151))
            app.processEvents()
            QTest.keyClick(pwin, Qt.Key_Backspace)
            QTest.keyClick(pwin, Qt.Key_9)
            QTest.keyClick(pwin, Qt.Key_Return)
            app.processEvents()
            _check(pwin.property("editing") == "", "ParamsWindow Key_Return stages edit")

            QTest.mouseClick(pwin, Qt.LeftButton, Qt.NoModifier, QPoint(460, 151))
            app.processEvents()
            QTest.keyClick(pwin, Qt.Key_6)
            QTest.keyClick(pwin, Qt.Key_Enter)
            app.processEvents()
            _check(pwin.property("editing") == "", "ParamsWindow numpad Key_Enter stages edit")

            QTest.mouseClick(pwin, Qt.LeftButton, Qt.NoModifier, QPoint(460, 151))
            app.processEvents()
            QTest.keyClick(pwin, Qt.Key_Escape)
            app.processEvents()
            _check(pwin.property("editing") == "" and pwin.isVisible() is True,
                   "ParamsWindow first Escape cancels edit")
            QTest.keyClick(pwin, Qt.Key_Escape)
            app.processEvents()
            _check(pwin.isVisible() is False, "ParamsWindow second Escape closes window")

            mp._osm._pool.shutdown(wait=True, cancel_futures=True)
            del engine
        finally:
            os.environ.pop("GH_EDGE_TOUCH", None)
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home


if __name__ == "__main__":
    test_touch_controller()
    test_edge_800x480_and_keyboard()
    print("\nALL EDGE / TOUCHSCREEN TESTS PASSED")
