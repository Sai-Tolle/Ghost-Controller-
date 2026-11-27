#!/usr/bin/env python3
"""Step 2 verification: dynamic AVAILABLE_MODES discovery + custom mode switching.

Runnable directly:
    .venv-desktop/bin/python tests/test_modes.py
"""
import os
os.environ.setdefault("GH_QSETTINGS_APP", "ghost-handler-tests")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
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


class _FakeAvailModeMsg:
    def __init__(self, idx: int, total: int, std: int, custom: int, props: int, name: str) -> None:
        self.mode_index = idx
        self.number_modes = total
        self.standard_mode = std
        self.custom_mode = custom
        self.properties = props
        self.mode_name = name.encode("ascii")

    def get_type(self) -> str:
        return "AVAILABLE_MODES"


class _FakeMonitorMsg:
    def __init__(self, seq: int) -> None:
        self.seq = seq

    def get_type(self) -> str:
        return "AVAILABLE_MODES_MONITOR"


class _FakeAck:
    def __init__(self, cmd: int, result: int = 0) -> None:
        self.command = cmd
        self.result = result

    def get_type(self) -> str:
        return "COMMAND_ACK"


class _FakeConn:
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
        self.sent.append((method, args))
        if self.on_send is not None:
            self.on_send(method, args)
        return True


def test_dynamic_px4_modes_and_custom_mode() -> None:
    import asyncio
    import threading
    from mavlink.mode_manager import ModeRegistry
    from mavlink.commands import CommandHandler
    from mavlink.event_bus import EventBus

    class _NullWS:
        active_connections = []
        async def broadcast(self, _m):
            return None

    bus = EventBus(_NullWS())
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    bus.set_loop(loop)
    events = []
    bus.subscribers.append(events.append)

    conn = _FakeConn("PX4")
    reg = ModeRegistry(conn, bus)
    cmd = CommandHandler(conn, mode_registry=reg)

    # Simulate PX4 v1.17 AVAILABLE_MODES including empty mode_name on standard_mode!=0,
    # NOT_USER_SELECTABLE slot, and a custom built-in mode (main=15, sub=0 -> 0x000f0000).
    table = [
        (1, 5, 0, 0x10000, 1, "Manual"),
        (2, 5, 4, 0x20000, 0, ""),             # Altitude (standard_mode=4, empty name)
        (3, 5, 0, 0x2030000, 1, "Position Slow"),
        (4, 5, 0, 0xa0000, 3, "Termination"),   # NOT_USER_SELECTABLE (props & 2)
        (5, 5, 0, 0x000f0000, 0, "Guided NoGPS"),
    ]
    extra_external = (6, 6, 0, 0x0b040000, 1, "Person Follow")
    phase = {"ext": False}

    def on_send(method: str, args: tuple) -> None:
        if method == "command_long_send":
            command_id = int(args[2])
            if command_id == 512 and int(args[4]) == 435:
                req_idx = int(args[5])
                src = table + ([extra_external] if phase["ext"] else [])
                total = len(src)
                for idx, _t, std, cm, props, nm in src:
                    if req_idx in (0, idx):
                        # Drop idx=3 on initial all-request to exercise missing-index retry
                        if req_idx == 0 and idx == 3 and not phase["ext"]:
                            continue
                        reg.handle_message(_FakeAvailModeMsg(idx, total, std, cm, props, nm))
            elif command_id == 176:  # MAV_CMD_DO_SET_MODE
                cmd.handle_message(_FakeAck(176, 0))

    conn.on_send = on_send
    reg.on_session("connected")
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if any(e.get("type") == "modes" for e in events):
            break
        time.sleep(0.02)

    mode_events = [e for e in events if e.get("type") == "modes"]
    check("dynamic modes event published", len(mode_events) == 1, f"got {len(mode_events)}")
    ids = [m["id"] for m in reg.ui_modes()]
    labels = {m["id"]: m["label"] for m in reg.ui_modes()}
    check("standard mode resolved canonical ID + label",
          "ALTCTL" in ids and labels["ALTCTL"] == "Altitude", f"ids={ids} labels={labels}")
    check("missing index recovered (Position Slow)",
          any(m["label"] == "Position Slow" for m in reg.ui_modes()), f"modes={reg.ui_modes()}")
    check("NOT_USER_SELECTABLE filtered from UI (Termination)",
          "Termination" not in labels.values(), f"labels={labels}")
    check("custom built-in mode discovered (Guided NoGPS)",
          "Guided NoGPS" in ids, f"ids={ids}")
    check("decode_mode decodes custom mode",
          reg.decode_mode(0x000f0000, "PX4") == "Guided NoGPS")
    check("decode_mode still decodes hidden mode (Termination)",
          reg.decode_mode(0xa0000, "PX4") == "Termination")

    res = cmd.set_mode("Guided NoGPS")
    check("set_mode commands custom PX4 mode", res.get("status") == "Mode set to Guided NoGPS", f"got {res}")
    set_calls = [a for m, a in conn.sent if m == "command_long_send" and int(a[2]) == 176]
    check("MAV_CMD_DO_SET_MODE carries custom main=15 sub=0",
          bool(set_calls) and int(set_calls[-1][5]) == 15 and int(set_calls[-1][6]) == 0,
          f"calls={set_calls}")

    # AVAILABLE_MODES_MONITOR seq increment triggers live refresh
    reg.handle_message(_FakeMonitorMsg(1))
    phase["ext"] = True
    reg.handle_message(_FakeMonitorMsg(2))
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if any(m["label"] == "Person Follow" for m in reg.ui_modes()):
            break
        time.sleep(0.02)
    check("AVAILABLE_MODES_MONITOR refresh discovers external mode",
          any(m["label"] == "Person Follow" for m in reg.ui_modes()))


def test_vehicle_controller_fallback_and_dynamic() -> None:
    from PySide6.QtCore import QCoreApplication
    from app.bridge.vehicle import VehicleController, modes_for

    app = QCoreApplication.instance() or QCoreApplication([])

    class _FakeRt:
        def __init__(self) -> None:
            self.subs = []
        def subscribe(self, cb) -> None:
            self.subs.append(cb)
        def emit(self, ev: dict) -> None:
            for cb in self.subs:
                cb(ev)

    rt = _FakeRt()
    vc = VehicleController(rt)

    ardu_ids = [m["id"] for m in modes_for("ArduPilot")]
    check("ArduPilot static fallback includes GUIDED_NOGPS", "GUIDED_NOGPS" in ardu_ids)

    rt.emit({"type": "connection", "payload": {"status": "connected", "autopilot": "PX4", "vehicle_type": "copter"}})
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        app.processEvents()
        if any(m["id"] == "OFFBOARD" for m in vc.availableModes):
            break
        time.sleep(0.02)
    check("connection populates static PX4 modes first",
          any(m["id"] == "OFFBOARD" for m in vc.availableModes))

    custom_modes = [{"id": "MANUAL", "label": "Manual", "group": "MANUAL", "color": "danger"},
                    {"id": "Guided NoGPS", "label": "Guided NoGPS", "group": "CUSTOM", "color": "info"}]
    rt.emit({"type": "modes", "modes": custom_modes})
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        app.processEvents()
        if [m["id"] for m in vc.availableModes] == ["MANUAL", "Guided NoGPS"]:
            break
        time.sleep(0.02)
    check("modes event overrides availableModes dynamically",
          [m["id"] for m in vc.availableModes] == ["MANUAL", "Guided NoGPS"],
          f"got {vc.availableModes}")


if __name__ == "__main__":
    test_dynamic_px4_modes_and_custom_mode()
    test_vehicle_controller_fallback_and_dynamic()
    print(f"\n{'ALL MODE TESTS PASSED' if not FAILURES else f'{len(FAILURES)} FAILURES'}")
    sys.exit(1 if FAILURES else 0)
