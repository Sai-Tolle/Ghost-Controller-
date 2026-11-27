#!/usr/bin/env python3
"""Step 1 verification: MAVLink 2 'all' dialect + multi-component ParamManager/ParamController.

Runnable directly:
    .venv-desktop/bin/python tests/test_params.py
"""
import os
os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

FAILURES = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


def test_mavlink2_all_dialect() -> None:
    from mavlink.connection import MAVLinkConnection  # noqa: F401
    from pymavlink import mavutil

    m = mavutil.mavlink
    for sym in (
        "MAVLINK_MSG_ID_AVAILABLE_MODES",
        "MAVLINK_MSG_ID_CURRENT_MODE",
        "MAVLINK_MSG_ID_AVAILABLE_MODES_MONITOR",
        "MAV_CMD_DO_SET_STANDARD_MODE",
    ):
        check(f"dialect all has {sym}", hasattr(m, sym))


class _FakeConn:
    """Minimal MAVLinkConnection double for deterministic ParamManager tests."""

    def __init__(self, autopilot: str = "PX4") -> None:
        self._autopilot = autopilot
        self.target_system = 1
        self.target_component = 1
        self.sent: list[tuple] = []
        self.on_send = None

    def get_autopilot(self) -> str:
        return self._autopilot

    def get_master(self):
        return self

    def send_mavlink(self, method: str, *args, **kwargs) -> bool:
        self.sent.append((method, args, kwargs))
        if self.on_send is not None:
            self.on_send(method, args)
        return True


class _FakeMsg:
    def __init__(self, comp: int, name: str, value: float, ptype: int, idx: int, count: int) -> None:
        self._comp = comp
        self.param_id = name.encode("ascii")
        self.param_value = float(value)
        self.param_type = int(ptype)
        self.param_index = int(idx)
        self.param_count = int(count)

    def get_type(self) -> str:
        return "PARAM_VALUE"

    def get_srcComponent(self) -> int:  # noqa: N802
        return self._comp


def test_multicomp_lossy_download_and_write() -> None:
    from mavlink.params import ParamManager, encode_value, M

    conn = _FakeConn("PX4")
    mgr = ParamManager(conn)
    mgr.INITIAL_STALL_S = 0.2
    mgr.STALL_S = 0.15
    mgr.BATCH_GAP_S = 0.001

    # 160 autopilot params (comp 1), including 1 unindexed (65535) and shared name SHARED_ID
    comp1 = []
    for i in range(159):
        name = "SHARED_ID" if i == 0 else f"PX_P_{i:03d}"
        ptype = M.MAV_PARAM_TYPE_INT32 if i % 2 == 0 else M.MAV_PARAM_TYPE_REAL32
        val = (i + 10) if i % 2 == 0 else (i + 0.5)
        comp1.append((name, val, ptype, i, 160))
    comp1.append(("PX_UNINDEXED", 42, M.MAV_PARAM_TYPE_INT32, 65535, 160))

    # 12 camera params (comp 100), sharing SHARED_ID
    comp100 = []
    for i in range(12):
        name = "SHARED_ID" if i == 0 else f"CAM_P_{i:02d}"
        comp100.append((name, 100 + i, M.MAV_PARAM_TYPE_INT32, i, 12))

    # Drop every 3rd packet on the initial list burst (> 50 dropped from comp 1)
    # so recovery MUST span multiple rounds.
    def on_send(method: str, args: tuple) -> None:
        if method == "param_request_list_send":
            comp = int(args[1])

            def emit_burst() -> None:
                if comp in (0, 1):
                    for idx, (n, v, pt, pidx, cnt) in enumerate(comp1):
                        if pidx != 65535 and idx % 3 == 0:
                            continue  # simulated radio drop
                        mgr.handle_message(_FakeMsg(1, n, encode_value(v, pt, True), pt, pidx, cnt))
                if comp in (0, 100):
                    for idx, (n, v, pt, pidx, cnt) in enumerate(comp100):
                        if idx % 4 == 0:
                            continue
                        mgr.handle_message(_FakeMsg(100, n, encode_value(v, pt, True), pt, pidx, cnt))

            threading.Thread(target=emit_burst, daemon=True).start()

        elif method == "param_request_read_send":
            comp = int(args[1])
            idx = int(args[3])
            pool = comp1 if comp == 1 else (comp100 if comp == 100 else [])
            for n, v, pt, pidx, cnt in pool:
                if pidx == idx:
                    mgr.handle_message(_FakeMsg(comp, n, encode_value(v, pt, True), pt, pidx, cnt))
                    break

        elif method == "param_set_send":
            comp = int(args[1])
            pname = args[2].decode("ascii", "ignore").rstrip("\x00")
            wire = args[3]
            ptype = int(args[4])
            mgr.handle_message(_FakeMsg(comp, pname, wire, ptype, 0, 160 if comp == 1 else 12))

    conn.on_send = on_send
    check("request_all starts", mgr.request_all())
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        snap = mgr.snapshot()
        if snap["state"] in ("ready", "partial", "error"):
            break
        time.sleep(0.05)

    snap = mgr.snapshot()
    check("multicomp lossy load state == ready", snap["state"] == "ready", f"got {snap['state']}: {snap['message']}")
    check("all 172 params loaded (160 + 12)", len(snap["params"]) == 172, f"got {len(snap['params'])}")
    check("both components present in snapshot",
          set(snap["components"].keys()) == {1, 100}, f"got {snap['components']}")
    check("bytewise PX4 int decoded accurately",
          snap["params"]["1:PX_P_002"]["value"] == 12, f"got {snap['params'].get('1:PX_P_002')}")
    check("same name across comps preserved separately",
          snap["params"]["1:SHARED_ID"]["value"] == 10 and snap["params"]["100:SHARED_ID"]["value"] == 100)

    # Verify set_param targets exact component
    r1 = mgr.set_param("100:SHARED_ID", 222)
    check("set_param on comp 100 succeeds", r1["ok"] and r1["value"] == 222, f"got {r1}")
    snap2 = mgr.snapshot()
    check("comp 1 SHARED_ID untouched when comp 100 written",
          snap2["params"]["1:SHARED_ID"]["value"] == 10 and snap2["params"]["100:SHARED_ID"]["value"] == 222)

    # Verify fetch() backward compatibility (battery.py caller pattern)
    conn.on_send = lambda m, a: (
        mgr.handle_message(_FakeMsg(1, "PX_P_002", encode_value(12, M.MAV_PARAM_TYPE_INT32, True),
                                    M.MAV_PARAM_TYPE_INT32, 2, 160))
        if m == "param_request_read_send" else None
    )
    fetched = mgr.fetch(["PX_P_002"], timeout=0.5)
    check("fetch() returns {name: {value, type}}",
          fetched.get("PX_P_002", {}).get("value") == 12, f"got {fetched}")


def test_partial_then_retry_missing_and_controller() -> None:
    from PySide6.QtCore import QCoreApplication
    from mavlink.params import ParamManager, encode_value, M
    from app.bridge.params import ParamController

    app = QCoreApplication.instance() or QCoreApplication([])
    conn = _FakeConn("ArduPilot")
    mgr = ParamManager(conn)
    mgr.INITIAL_STALL_S = 0.15
    mgr.STALL_S = 0.1
    mgr.BATCH_GAP_S = 0.001
    mgr.MAX_IDLE_ROUNDS = 2

    class _Rt:
        params = mgr

    ctl = ParamController(_Rt())

    items = [(f"AP_P_{i}", float(i * 2), M.MAV_PARAM_TYPE_REAL32, i, 10) for i in range(10)]
    allow_missing = False

    def on_send(method: str, args: tuple) -> None:
        if method == "param_request_list_send" and int(args[1]) in (0, 1):
            for n, v, pt, idx, cnt in items:
                if idx >= 7:
                    continue  # drop indices 7, 8, 9 initially
                mgr.handle_message(_FakeMsg(1, n, encode_value(v, pt, False), pt, idx, cnt))
        elif method == "param_request_read_send" and allow_missing:
            idx = int(args[3])
            for n, v, pt, pidx, cnt in items:
                if pidx == idx:
                    mgr.handle_message(_FakeMsg(1, n, encode_value(v, pt, False), pt, pidx, cnt))

    conn.on_send = on_send
    ctl.refresh()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        app.processEvents()
        if ctl.state == "partial":
            break
        time.sleep(0.03)

    check("stops at partial when missing params don't answer", ctl.state == "partial" and ctl.count == 7,
          f"state={ctl.state} count={ctl.count}")

    allow_missing = True
    ctl.ensureLoaded()   # reopening in partial state should auto-resume missing only!
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        app.processEvents()
        if ctl.state == "ready":
            break
        time.sleep(0.03)

    check("ensureLoaded resumes partial -> ready", ctl.state == "ready" and ctl.count == 10,
          f"state={ctl.state} count={ctl.count}")

    # Export / import round-trip
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "test.params"
        res_exp = ctl.exportTo(out.as_uri())
        check("exportTo succeeds", res_exp["ok"] and res_exp["count"] == 10, f"got {res_exp}")
        out.write_text("1\t1\tAP_P_0\t99.0\t9\n")
        res_imp = ctl.importFrom(out.as_uri())
        check("importFrom stages 1 param", res_imp["ok"] and res_imp["staged"] == 1, f"got {res_imp}")
        check("pendingCount == 1", ctl.pendingCount == 1)


if __name__ == "__main__":
    test_mavlink2_all_dialect()
    test_multicomp_lossy_download_and_write()
    test_partial_then_retry_missing_and_controller()
    print(f"\n{'ALL PARAM TESTS PASSED' if not FAILURES else f'{len(FAILURES)} FAILURES'}")
    sys.exit(1 if FAILURES else 0)
