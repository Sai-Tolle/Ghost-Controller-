import os
import threading
import time
from typing import Any

os.environ.setdefault("MAVLINK20", "1")
from pymavlink import mavutil

mavutil.set_dialect("all")
from serial.tools import list_ports

HEARTBEAT_TIMEOUT = 5.0

# AUTO mode listens here when no serial link answers. 0.0.0.0 (like QGC) so a
# Wi-Fi bridge / companion sending to this machine's LAN address is heard, not
# only SITL on loopback.
DEFAULT_FALLBACK = "udpin:0.0.0.0:14550"
# AUTO tries the configured baud first, then these: SiK/RFD telemetry radios
# ship at 57600, USB/UART flight controllers use 115200, high-rate companion links 921600.
AUTO_BAUDS = (57600, 115200, 921600)
AUTO_SERIAL_PROBE_TIMEOUT = 3.5
PI_UART = "/dev/serial0"


def _pi_uart_is_console() -> bool:
    """True when the kernel console owns the Pi's GPIO UART (raspi-config
    'login shell over serial' left on): never open it then — the console
    corrupts MAVLink and our heartbeats would land in a login prompt."""
    try:
        with open("/proc/cmdline") as _f:
            cmdline = _f.read()
    except OSError:
        return False
    real = os.path.basename(os.path.realpath(PI_UART))
    return any(f"console={dev}" in cmdline for dev in ("serial0", "serial1", real))


# PORT AUTO-DETECTION
def detect_hardware_ports() -> list:
    """USB serial devices first, then the Raspberry Pi GPIO UART
    (/dev/serial0) when it is enabled and not the system console."""
    found = []
    for port in list_ports.comports():
        # Linux: ttyUSB/ttyACM; macOS: cu.usbmodem/cu.usbserial; Windows: COMx
        if any(x in port.device for x in ("ttyUSB", "ttyACM", "usbmodem", "usbserial")) \
                or port.device.upper().startswith("COM"):
            found.append(port.device)
    if os.path.exists(PI_UART) and not _pi_uart_is_console():
        found.append(PI_UART)
    return found


def detect_hardware_port() -> str | None:
    ports = detect_hardware_ports()
    return ports[0] if ports else None


def explain_link_error(exc: Exception, target: str | None) -> str:
    """Turn transport errors into something a field operator can act on."""
    text = str(exc)
    where = target or "the port"
    if isinstance(exc, PermissionError) or "Errno 13" in text or "Permission denied" in text:
        return (f"Permission denied on {where}. Add your user to the dialout group: "
                "sudo usermod -aG dialout $USER  (type it exactly — $USER is filled in "
                "by the shell), then log out and back in or reboot.")
    if "Errno 16" in text or "busy" in text.lower():
        return (f"{where} is in use by another program (another GCS, MAVProxy, "
                "ModemManager or brltty). Close it, or remove that package.")
    if "Errno 2" in text or "No such file" in text:
        return f"{where} not found — is the radio/flight controller plugged in?"
    if "Errno 98" in text or "Address already in use" in text:
        return (f"{where}: UDP port already in use — another GCS (QGroundControl, "
                "MAVProxy) is listening on it. Close it or pick another port.")
    if isinstance(exc, TimeoutError) and target and not target.startswith(("udp", "tcp")):
        return (f"No vehicle heartbeat on {where}. Check wiring (TX↔RX), that the "
                "flight controller's port runs MAVLink, and the baud rate "
                "(telemetry radios 57600, USB 115200).")
    return text


class MAVLinkConnection:
    def __init__(
        self,
        connection_string: str | None = None,
        baud: int = 115200,
        event_bus=None
    ):
        self.connection_string = (connection_string
                                  or os.getenv("MAVLINK_CONNECTION")
                                  or None)
        # An explicitly EMPTY MAVLINK_CONNECTION (gcs.env shipped with
        # "MAVLINK_CONNECTION=") means "not configured" — do NOT wrap an
        # empty string around to truthiness and fall through to serial
        # autodetect, which then silently beats the UDP fallback whenever a
        # USB serial device is plugged in.
        self.baud = int(os.getenv("MAVLINK_BAUD", baud))
        self.event_bus = event_bus

        self.master: Any | None = None
        self.conn_type: str | None = None
        
        # Vehicle type detection
        self.autopilot: str | None = None  # "PX4", "ArduCopter", "ArduPlane", etc.
        self.vehicle_type: str | None = None  # "copter", "plane", "rover"

        # Monotonic time avoids false timeouts if the system clock changes.
        self.last_heartbeat: float = 0.0
        self.connected: bool = False
        self.last_error: str | None = None

        # All reads and writes use the same lock.  MAVLink frames written by
        # the command worker and GCS heartbeat must not interleave on serial.
        self._io_lock = threading.RLock()
        self._connect_lock = threading.Lock()

        # Runtime link control (desktop CONNECTION settings).
        #   _enabled    False = operator pressed DISCONNECT / auto-connect off:
        #               connect() returns at once instead of retrying forever.
        #   _generation bumped on every reconfigure/enable change; a connect
        #               loop started under an older generation aborts, so a new
        #               link string takes effect within ~0.5 s instead of after
        #               the current 10 s heartbeat wait.
        #   _wake       interrupts the 2 s back-off between attempts.
        auto = os.getenv("MAVLINK_AUTOCONNECT", "1").strip().lower()
        self._enabled = auto not in ("0", "false", "no", "off")
        self._generation = 0
        self._wake = threading.Event()
        self.attempts = 0
        self.active_target: str | None = None   # what the transport is opened on
        self._last_probe_timeout: float = 10.0
        self._fast_cycle: bool = False
        # Called SYNCHRONOUSLY when a link session starts or ends (before the
        # link reads as alive / right after it drops), for per-vehicle caches
        # such as parameters. Event-bus delivery is async and raced requests
        # made right after connecting.
        self.session_listeners: list = []

    # RUNTIME LINK CONTROL
    def configure(self, connection_string: str | None, baud: int | None = None) -> None:
        """Switch the link target at runtime. Empty/None = AUTO (serial
        autodetect, then MAVLINK_FALLBACK UDP). Drops the current transport;
        the reader reconnects on the new target if the link is enabled."""
        conn = (connection_string or "").strip() or None
        with self._io_lock:
            self.connection_string = conn
            if baud:
                self.baud = int(baud)
            self._generation += 1
        self._wake.set()
        self._handle_disconnect("link reconfigured")

    def set_enabled(self, enabled: bool) -> None:
        """Operator CONNECT / DISCONNECT. While disabled nothing reconnects."""
        with self._io_lock:
            changed = self._enabled != bool(enabled)
            self._enabled = bool(enabled)
            self._generation += 1
            if enabled:
                self.last_error = None       # a fresh attempt: drop "disconnected by operator"
                self.attempts = 0
        self._wake.set()
        if not enabled:
            self._handle_disconnect("disconnected by operator")
            if changed:
                self._publish_connection("disabled")

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _aborted(self, generation: int) -> bool:
        return (not self._enabled) or generation != self._generation

    def describe_target(self) -> str:
        """Human-readable target for the UI."""
        if self.connection_string:
            conn = self.connection_string
            return conn if conn.startswith(("udp", "tcp", "mcast")) else f"{conn} @ {self.baud}"
        return "auto (serial → " + os.getenv("MAVLINK_FALLBACK", DEFAULT_FALLBACK) + ")"

    # CONNECTION CREATION
    def _create_connection(self) -> Any:
        if self.connection_string:
            conn = self.connection_string.strip()

            if conn.startswith(("udp", "tcp", "mcast")):
                self.conn_type = "network"
                self.active_target = conn
                self._last_probe_timeout = 10.0
                self._fast_cycle = False
                return mavutil.mavlink_connection(conn, dialect="all")
            else:
                self.conn_type = "hardware"
                self.active_target = f"{conn} @ {self.baud}"
                self._last_probe_timeout = 8.0
                self._fast_cycle = False
                return mavutil.mavlink_connection(conn, baud=self.baud, dialect="all")

        # AUTO: rotate through every (serial port × baud) candidate, then the
        # UDP fallback, one per attempt. Configured baud goes first so operators
        # with a custom rate don't wait through full baud discovery.
        ports = detect_hardware_ports()
        require = os.getenv("MAVLINK_REQUIRE_CONNECTION", "0") == "1"
        if require and not ports:
            raise RuntimeError("No MAVLink serial device found")
        bauds = [self.baud] + [b for b in AUTO_BAUDS if b != self.baud]
        candidates = [(port, baud) for port in ports for baud in bauds]
        if not require:
            candidates.append((os.getenv("MAVLINK_FALLBACK", DEFAULT_FALLBACK), None))
        idx = max(0, self.attempts - 1) % len(candidates)
        port, baud = candidates[idx]
        multi = len(candidates) > 1
        self._fast_cycle = multi and (idx + 1 < len(candidates))

        if baud is None:
            print(f"[MAV] Auto: listening on {port}")
            self.conn_type = "network"
            self.active_target = port
            self._last_probe_timeout = 5.0 if multi else 10.0
            return mavutil.mavlink_connection(port, dialect="all")
        print(f"[MAV] Auto: trying {port} at {baud} baud")
        self.conn_type = "hardware"
        self.active_target = f"{port} @ {baud}"
        self._last_probe_timeout = AUTO_SERIAL_PROBE_TIMEOUT if multi else 8.0
        return mavutil.mavlink_connection(port, baud=baud, dialect="all")

    def _wait_vehicle_heartbeat(self, candidate, generation: int, timeout: float = 10.0):
        """Like wait_heartbeat(), but (a) skips heartbeats from other GCSs,
        gimbals and companions, which wait_heartbeat() accepted, and (b)
        aborts within 0.5 s when the operator changes or disables the link."""
        deadline = time.monotonic() + timeout
        next_hello = 0.0
        while time.monotonic() < deadline:
            if self._aborted(generation):
                return None
            # A UDP client must speak first: the far end (a radio's ground
            # unit, say) has no address to send telemetry to until it hears us.
            if getattr(candidate, "udp_server", True) is False and time.monotonic() >= next_hello:
                next_hello = time.monotonic() + 1.0
                try:
                    candidate.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_GCS,
                                                 mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)
                except OSError:
                    pass  # unreachable right now; keep listening until the timeout
            hb = candidate.recv_match(type="HEARTBEAT", blocking=True, timeout=0.5)
            if hb is None:
                continue
            if candidate.probably_vehicle_heartbeat(hb):
                return hb
        return None

    # CONNECT LOOP
    def connect(self):
        """Keep trying until a real vehicle heartbeat is received.

        Returns False (without retrying) when the link is disabled or was
        reconfigured meanwhile; the reader calls connect() again, which then
        uses the new target."""
        if not self._enabled:
            return False
        with self._connect_lock:
            if self.is_vehicle_alive():
                return True
            generation = self._generation
            if self._aborted(generation):
                return False

            # A stale transport must be closed before replacing it.  This is
            # important for USB serial devices and prevents old readers/writers
            # from surviving into the next reconnect attempt.
            if self.master:
                self._handle_disconnect("heartbeat timeout")

            while True:
                if self._aborted(generation):
                    return False
                candidate = None
                self._wake.clear()
                self.attempts += 1
                try:
                    candidate = self._create_connection()
                    if candidate is None:
                        raise RuntimeError("Failed to create MAVLink connection")

                    with self._io_lock:
                        if self._aborted(generation):
                            raise InterruptedError("link reconfigured")
                        self.master = candidate
                    self._publish_connection("connecting", target=self.active_target)

                    print("[MAV] Waiting for vehicle heartbeat...")
                    probe_timeout = getattr(self, "_last_probe_timeout", 10.0)
                    heartbeat = self._wait_vehicle_heartbeat(candidate, generation, timeout=probe_timeout)
                    if heartbeat is None:
                        if self._aborted(generation):
                            raise InterruptedError("link reconfigured")
                        raise TimeoutError(f"No vehicle heartbeat within {probe_timeout:.1f} seconds")
                    candidate.target_system = heartbeat.get_srcSystem()
                    candidate.target_component = heartbeat.get_srcComponent()

                    self._detect_autopilot(heartbeat)
                    self._setup_streams()

                    self._notify_session("connected")
                    with self._io_lock:
                        if self._aborted(generation) or self.master is not candidate:
                            raise InterruptedError("link reconfigured")
                        self.last_heartbeat = time.monotonic()
                        self.connected = True
                        self.last_error = None
                        self.attempts = 0

                    print(
                        f"[MAV] Connected ({self.conn_type}) "
                        f"system={candidate.target_system} "
                        f"component={candidate.target_component}"
                    )
                    self._publish_connection(
                        "connected",
                        autopilot=self.autopilot,
                        vehicle_type=self.vehicle_type,
                        system=candidate.target_system,
                        component=candidate.target_component,
                    )
                    return True

                except Exception as exc:  # noqa: BLE001 — pymavlink/serial backends raise varied transport errors
                    self._close_candidate(candidate)
                    if self._aborted(generation):
                        return False
                    self.last_error = explain_link_error(exc, self.active_target)
                    print(f"[MAV] Connection attempt failed: {exc}")
                    self._publish_connection("disconnected", error=self.last_error)
                    self._wake.wait(0.15 if self._fast_cycle else 2.0)      # quick scan across candidates

    def _close_candidate(self, candidate=None):
        with self._io_lock:
            current = self.master
            if candidate is None or current is candidate:
                self.master = None
                self.connected = False
                self.last_heartbeat = 0.0

            target = candidate or current
            try:
                if target:
                    target.close()
            except OSError as exc:
                print(f"[MAV] close error (ignored): {exc}")

    def _notify_session(self, status: str) -> None:
        for cb in tuple(self.session_listeners):
            try:
                cb(status)
            except Exception as exc:  # noqa: BLE001 — isolate session listener failures
                print(f"[MAV] session listener error: {exc}")

    def _publish_connection(self, status: str, **details):
        if not self.event_bus:
            return
        self.event_bus.publish_sync({
            "type": "connection",
            "payload": {"status": status, **details},
        })
    
    # DETECT AUTOPILOT TYPE
    def _detect_autopilot(self, heartbeat=None):
        if heartbeat is None:
            with self._io_lock:
                heartbeat = self.master.messages.get("HEARTBEAT") if self.master else None
        if not heartbeat:
            raise RuntimeError("Heartbeat received but could not be decoded")
        
        autopilot_id = heartbeat.autopilot
        vehicle_type = heartbeat.type
        
        # Detect autopilot firmware
        if autopilot_id == mavutil.mavlink.MAV_AUTOPILOT_PX4:
            self.autopilot = "PX4"
        elif autopilot_id == mavutil.mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA:
            self.autopilot = "ArduPilot"
        else:
            self.autopilot = "UNKNOWN"
        
        # Detect vehicle type
        if vehicle_type == mavutil.mavlink.MAV_TYPE_QUADROTOR:
            self.vehicle_type = "copter"
        elif vehicle_type == mavutil.mavlink.MAV_TYPE_FIXED_WING:
            self.vehicle_type = "plane"
        elif vehicle_type == mavutil.mavlink.MAV_TYPE_GROUND_ROVER:
            self.vehicle_type = "rover"
        else:
            self.vehicle_type = "unknown"
        
        print(f"[MAV] Detected: {self.autopilot} {self.vehicle_type}")


    # STREAM SETUP
    def _request_message(self, msg_id, frequency_hz):
        if not self.master:
            return

        interval_us = int(1e6 / frequency_hz)

        self._send_mavlink_locked(
            "command_long_send",
            self.master.target_system,
            self.master.target_component,
            mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL,
            0,
            msg_id,
            interval_us,
            0, 0, 0, 0, 0
        )

    def _setup_streams(self):
        with self._io_lock:
            if not self.master:
                return

            print("[MAV] Requesting telemetry streams...")
            # Keep rates radio-friendly while covering every message consumed
            # by telemetry_worker and the frontend.
            streams = (
                (mavutil.mavlink.MAVLINK_MSG_ID_HEARTBEAT, 1),
                (mavutil.mavlink.MAVLINK_MSG_ID_ATTITUDE, 5),
                (mavutil.mavlink.MAVLINK_MSG_ID_GLOBAL_POSITION_INT, 5),
                (mavutil.mavlink.MAVLINK_MSG_ID_SYS_STATUS, 1),
                (mavutil.mavlink.MAVLINK_MSG_ID_BATTERY_STATUS, 1),
                (mavutil.mavlink.MAVLINK_MSG_ID_GPS_RAW_INT, 2),
                (mavutil.mavlink.MAVLINK_MSG_ID_LOCAL_POSITION_NED, 5),
                (mavutil.mavlink.MAVLINK_MSG_ID_DISTANCE_SENSOR, 5),
                (mavutil.mavlink.MAVLINK_MSG_ID_OPTICAL_FLOW_RAD, 2),
                (mavutil.mavlink.MAVLINK_MSG_ID_OPTICAL_FLOW, 2),
                (mavutil.mavlink.MAVLINK_MSG_ID_ESTIMATOR_STATUS, 2),
                (mavutil.mavlink.MAVLINK_MSG_ID_VFR_HUD, 2),
                (mavutil.mavlink.MAVLINK_MSG_ID_RC_CHANNELS, 8),
                (mavutil.mavlink.MAVLINK_MSG_ID_RADIO_STATUS, 1),
                (mavutil.mavlink.MAVLINK_MSG_ID_STATUSTEXT, 1),
            )
            for msg_id, frequency in streams:
                try:
                    self._request_message(msg_id, frequency)
                except Exception as exc:  # noqa: BLE001 — firmware may reject individual stream requests
                    # Older firmware may reject individual requests without
                    # invalidating an otherwise healthy heartbeat link.
                    print(f"[MAV] Stream request failed for {msg_id}: {exc}")

    # THREAD-SAFE OUTBOUND MAVLINK
    def _send_mavlink_locked(self, method: str, *args, **kwargs) -> bool:
        if not self.master:
            return False
        getattr(self.master.mav, method)(*args, **kwargs)
        return True

    def send_mavlink(self, method: str, *args, **kwargs) -> bool:
        """Send one MAVLink packet while holding the transport write lock."""
        with self._io_lock:
            if not self.master or not self.connected:
                return False
            try:
                return self._send_mavlink_locked(method, *args, **kwargs)
            except Exception as exc:  # noqa: BLE001 — transport write failure triggers disconnect
                print(f"[MAV] Send failed: {exc}")
                self._handle_disconnect(f"send failed: {exc}")
                return False

    # RECEIVE MESSAGE
    def recv_msg(self):
        if not self.master or not self.is_vehicle_alive():
            self.connect()

        with self._io_lock:
            if not self.master:
                return None

            try:
                msg = self.master.recv_match(blocking=False)

                if msg and msg.get_type() == "HEARTBEAT" and self.is_vehicle_message(msg):
                    self.last_heartbeat = time.monotonic()
                    self.connected = True

                if self.last_heartbeat and time.monotonic() - self.last_heartbeat > HEARTBEAT_TIMEOUT:
                    raise TimeoutError("Heartbeat timeout")

                return msg

            except Exception as exc:  # noqa: BLE001 — transport/heartbeat failure triggers disconnect
                print(f"[MAV] Connection lost: {exc}")
                self._handle_disconnect(str(exc))
                return None

    # SOURCE FILTER
    _NON_VEHICLE_TYPES = None

    def is_vehicle_message(self, msg) -> bool:
        """True when `msg` came from the vehicle we are connected to.

        pymavlink hands us every packet on the link. A second GCS, a gimbal, a
        companion computer or an ADS-B receiver all send HEARTBEATs too; the old
        code decoded their custom_mode/base_mode as the vehicle's mode and armed
        state. We accept only the connected system, and for HEARTBEAT only the
        autopilot component."""
        master = self.master
        if master is None:
            return True
        try:
            sysid = int(getattr(master, "target_system", 0) or 0)
            if sysid and msg.get_srcSystem() != sysid:
                return False
            if msg.get_type() == "HEARTBEAT":
                mav = mavutil.mavlink
                if msg.type in (mav.MAV_TYPE_GCS, mav.MAV_TYPE_ONBOARD_CONTROLLER,
                                mav.MAV_TYPE_GIMBAL, mav.MAV_TYPE_ADSB,
                                mav.MAV_TYPE_CAMERA):
                    return False
                if msg.autopilot == mav.MAV_AUTOPILOT_INVALID:
                    return False
                comp = int(getattr(master, "target_component", 0) or 0)
                if comp and msg.get_srcComponent() != comp:
                    return False
        except Exception:  # noqa: BLE001 — never let a malformed packet kill the reader
            return True
        return True

    # SEND MESSAGE
    def send(self, msg):
        return self.send_mavlink("send", msg)

    # DISCONNECT HANDLER
    def _handle_disconnect(self, reason: str = "connection lost"):
        with self._io_lock:
            master = self.master
            self.master = None
            was_connected = self.connected
            self.connected = False
            self.last_heartbeat = 0.0
            self.last_error = reason
            try:
                if master:
                    master.close()
            except OSError as exc:
                print(f"[MAV] close error on disconnect (ignored): {exc}")

        if was_connected:
            self._notify_session("lost")
            self._publish_connection("lost", error=reason)

    # ACCESSOR
    def get_master(self) -> Any | None:
        with self._io_lock:
            # Do not expose a half-handshaken transport to command workers.
            return self.master if self.connected else None
    
    def get_autopilot(self) -> str | None:
        return self.autopilot
    
    def get_vehicle_type(self) -> str | None:
        return self.vehicle_type

    def heartbeat_age(self) -> float:
        with self._io_lock:
            if not self.last_heartbeat:
                return float("inf")
            return time.monotonic() - self.last_heartbeat

    def is_vehicle_alive(self) -> bool:
        return self.connected and self.heartbeat_age() <= HEARTBEAT_TIMEOUT
