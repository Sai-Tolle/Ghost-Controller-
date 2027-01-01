#!/usr/bin/env python3
"""Security regression checks for Desktop GCS & Vision bridges."""
from __future__ import annotations

import os

os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("GH_VISION_AUTOSTART", "0")

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

FAILURES: list[str] = []


def _check(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILURES.append(msg)


def test_vision_private_logs_and_quoting() -> None:
    from PySide6.QtGui import QGuiApplication

    from app.bridge.vision import _ROS2_LOG, _UXRCE_LOG, VisionController, _open_private_log

    _ = QGuiApplication.instance() or QGuiApplication([])

    _check(not str(_UXRCE_LOG).startswith("/tmp/"), f"_UXRCE_LOG moved out of /tmp: {_UXRCE_LOG}")
    _check(not str(_ROS2_LOG).startswith("/tmp/"), f"_ROS2_LOG moved out of /tmp: {_ROS2_LOG}")

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        priv_log = td_p / "logs" / "test.log"
        with _open_private_log(priv_log) as fh:
            fh.write("ok")
        _check((priv_log.parent.stat().st_mode & 0o777) == 0o700, "Private log dir mode is 0700")
        _check((priv_log.stat().st_mode & 0o777) == 0o600, "Private log file mode is 0600")

        sym_target = td_p / "victim.txt"
        sym_target.write_text("do-not-overwrite")
        sym_log = td_p / "logs" / "sym.log"
        sym_log.symlink_to(sym_target)
        refused = False
        try:
            with _open_private_log(sym_log) as fh:
                fh.write("pwned")
        except OSError:
            refused = True
        _check(refused and sym_target.read_text() == "do-not-overwrite",
               "_open_private_log refuses symlinks via O_NOFOLLOW")

        ws = td_p / "ws with spaces $(id)"
        (ws / "install").mkdir(parents=True)
        (ws / "install" / "local_setup.bash").write_text("# test\n")
        snippet = VisionController._resolve_ros_activation(ws)
        if snippet is not None:
            _check("'" + str(ws / "install" / "local_setup.bash") + "'" in snippet,
                   f"ROS activation shell-quotes workspace path: {snippet}")
        else:
            _check(True, "ROS activation skipped (no /opt/ros/humble or managed env)")

        vis = VisionController()
        ply_sym = td_p / "map.ply"
        ply_sym.symlink_to(sym_target)
        vis.saveDepthMap(str(ply_sym))
        _check(vis.lastSavedPly != str(ply_sym), "saveDepthMap refuses symlink .ply target")
        vis.shutdown()


def test_params_and_mission_file_guards() -> None:
    from PySide6.QtGui import QGuiApplication

    from app.bridge.mission import MissionController
    from app.bridge.params import ParamController

    _ = QGuiApplication.instance() or QGuiApplication([])

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        victim = td_p / "victim.txt"
        victim.write_text("keep")

        # MissionController symlink export refusal
        mc = MissionController()
        sym_json = td_p / "plan.json"
        sym_json.symlink_to(victim)
        _check(mc.exportToFile(str(sym_json)) is False and victim.read_text() == "keep",
               "MissionController.exportToFile refuses symlink overwrite")

        # ParamController importFrom directory / oversized / symlink export refusal
        fake_mgr = SimpleNamespace(
            version=lambda: 1,
            snapshot=lambda: {
                "version": 1,
                "state": "ready",
                "message": "1 parameter",
                "received": 1,
                "total": 1,
                "params": {"1:TEST_PARAM": {"name": "TEST_PARAM", "comp": 1, "value": 1, "type": 6}},
            },
            _master=lambda: None,
        )
        pc = ParamController(SimpleNamespace(params=fake_mgr))
        pc._poll()

        res_dir = pc.importFrom(str(td_p))
        _check(res_dir["ok"] is False and "regular file" in res_dir["error"].lower(),
               f"ParamController.importFrom rejects directory: {res_dir}")

        big_file = td_p / "big.params"
        with open(big_file, "wb") as fh:
            fh.seek(5 * 1024 * 1024)
            fh.write(b"\n")
        res_big = pc.importFrom(str(big_file))
        _check(res_big["ok"] is False and "too large" in res_big["error"].lower(),
               f"ParamController.importFrom rejects >4 MB file: {res_big}")

        sym_params = td_p / "out.params"
        sym_params.symlink_to(victim)
        res_exp = pc.exportTo(str(sym_params))
        _check(res_exp["ok"] is False and victim.read_text() == "keep",
               f"ParamController.exportTo refuses symlink overwrite: {res_exp}")


def test_video_mjpeg_redirect_and_password_redaction() -> None:
    from app.video.worker import FrameHub, VideoWorker, _redact_error

    class _RedirectHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "ftp://127.0.0.1/secret")
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    hub = FrameHub()
    worker = VideoWorker(hub)
    worker.detail = f"http://127.0.0.1:{port}/cam.mjpeg"
    worker.start({"kind": "mjpeg", "url": worker.detail})
    wt = threading.Thread(target=worker._loop, daemon=True)
    wt.start()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not hub.last_error:
        time.sleep(0.05)

    worker.stop()
    wt.join(timeout=2.0)
    srv.shutdown()
    srv.server_close()

    err = hub.last_error or ""
    _check("non-HTTP redirect" in err or "refused" in err.lower(),
           f"MJPEG worker refuses non-HTTP redirect: {err}")

    secret_url = f"http://pilot:s3cr3tPass@127.0.0.1:{port}/cam.mjpeg"
    redacted_msg = _redact_error(RuntimeError(f"failed host pilot:s3cr3tPass@127.0.0.1:{port}"), secret_url)
    _check("s3cr3tPass" not in redacted_msg and "pilot:***@127.0.0.1" in redacted_msg,
           f"_redact_error strips embedded password from netloc errors: {redacted_msg}")


if __name__ == "__main__":
    test_vision_private_logs_and_quoting()
    test_params_and_mission_file_guards()
    test_video_mjpeg_redirect_and_password_redaction()
    print(f"\n{'ALL SECURITY HARDENING TESTS PASSED' if not FAILURES else f'{len(FAILURES)} FAILURES'}")
    sys.exit(1 if FAILURES else 0)
