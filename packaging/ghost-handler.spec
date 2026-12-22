# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Ghost Handler Desktop (Linux first, then Windows).
#
#   pyinstaller packaging/ghost-handler.spec
#
# The backend is VENDORED inside this repository (backend/mavlink), so the
# bundle ships it like any other package — no external checkout needed.
# On Linux, if ros_ws/install + ros_ws/models are built, bundle them too so
# offboard vision modes work out of the box on ROS 2 Humble machines.
import shutil
import sys
from pathlib import Path

APP_ROOT = Path(SPECPATH).parent
WINDOWS = sys.platform == "win32"

# backend/gcs.env is a LOCAL, untracked config file (it can hold API keys and
# camera URLs with passwords). Ship the backend without it and without caches.
def _backend_datas():
    out = []
    for path in (APP_ROOT / "backend").rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.name == "gcs.env" or path.suffix == ".pyc":
            continue
        out.append((str(path), str(path.parent.relative_to(APP_ROOT))))
    return out


def _ros_ws_datas():
    if WINDOWS:
        return []
    out = []
    skip_base = {"__pycache__", ".git"}
    for sub in ("src", "install", "models"):
        root = APP_ROOT / "ros_ws" / sub
        if not root.exists():
            continue
        ignored = skip_base | ({"build", "install", "log"} if sub == "src" else set())
        for path in root.rglob("*"):
            if not path.is_file() or any(p in path.relative_to(root).parts for p in ignored):
                continue
            if path.suffix == ".pyc":
                continue
            out.append((str(path), str(path.parent.relative_to(APP_ROOT))))
    setup_sh = APP_ROOT / "tools" / "setup_vision_env.sh"
    if setup_sh.is_file():
        out.append((str(setup_sh), "tools"))
    return out


def _ros_ws_binaries():
    if WINDOWS:
        return []
    bins = []
    agent = shutil.which("MicroXRCEAgent")
    if agent:
        bins.append((agent, "."))
    return bins


a = Analysis(
    [str(APP_ROOT / "main.py")],
    pathex=[str(APP_ROOT)],
    binaries=_ros_ws_binaries(),
    datas=_backend_datas() + _ros_ws_datas() + [
        (str(APP_ROOT / "qml"), "qml"),
        (str(APP_ROOT / "design"), "design"),
        (str(APP_ROOT / "assets"), "assets"),
        # AppInfo reads the version shown in the UI from here.
        (str(APP_ROOT / "pyproject.toml"), "."),
    ],
    # pymavlink bundling: the vendored backend imports `from pymavlink import
    # mavutil` and uses `mavutil.mavlink` (a MAVLink dialect) + the DFReader /
    # mavextra / mavparm helpers. PyInstaller's static analysis does NOT see the
    # dynamic `importlib.import_module("pymavlink.dialects.vX0.<dialect>")` that
    # mavutil performs inside set_dialect(), so we must name every module the
    # backend (and mavutil's auto-dialect loading) can reach.
    #
    # Core pymavlink modules the backend touches directly:
    hiddenimports=[
        "pymavlink",
        "pymavlink.mavutil",        # from pymavlink import mavutil  (used everywhere)
        "pymavlink.DFReader",        # DF reading (mavlink log / telemetry)
        "pymavlink.mavextra",        # mavlink helpers the backend uses
        "pymavlink.mavparm",         # parameter file parsing
        "pymavlink.quaternion",
        "pymavlink.rotmat",
        "pymavlink.CSVReader",
        "pymavlink.fgFDM",
        # MAVLink dialects — comprehensive v1.0 + v2.0 "all" builds so the
        # backend has every MAV_CMD / MAV_RESULT / MAV_* constant for both PX4
        # (common) and ArduPilot (ardupilotmega) regardless of the dialect
        # pymavlink auto-selects at import time (default: v10.ardupilotmega).
        "pymavlink.dialects.v10.all",
        "pymavlink.dialects.v20.all",
        # serial / dotenv (backend gcs.env loader + MAVLink serial transport)
        "serial",
        "serial.tools",
        "dotenv",
    ],
    excludes=[
        # Desktop build ships NO AI / vision stack.
        "torch", "torchvision", "ultralytics", "openai",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ghost-handler",
    debug=False,
    strip=False,
    upx=False,
    # Linux keeps stdout/stderr visible for field diagnostics; on Windows a
    # console build would open a black terminal window next to the app.
    console=not WINDOWS,
    icon=str(APP_ROOT / "build" / "ghost-controller.ico") if WINDOWS else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ghost-handler",
)
