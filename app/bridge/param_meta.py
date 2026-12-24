"""Rich metadata catalogue for PX4 & ArduPilot parameters.

Maps parameter names to plain-English explanations, units, bounds, defaults,
reboot flags, and structured options (enums, bitmasks, boolean toggles, ranges)
so the Parameters Studio displays meaningful choices rather than raw numbers.
"""
from __future__ import annotations

from typing import Any

GROUP_LABELS: dict[str, str] = {
    "EKF2": "State Estimator",
    "EK3": "EKF3 Estimator",
    "GPS": "GNSS Receivers",
    "COM": "Commander & Failsafe",
    "MPC": "Multicopter Position",
    "MC": "Rate & Attitude",
    "BAT": "Battery & Power",
    "BATT": "Battery Monitor",
    "SYS": "System & Airframe",
    "CBRK": "Circuit Breakers",
    "RTL": "Return to Launch",
    "MIS": "Mission Planner",
    "NAV": "Navigation",
    "RC": "RC Transmitter",
    "SENS": "Sensors & Cal",
    "MAV": "MAVLink Telemetry",
    "SER": "Serial Ports",
    "PWM": "Actuator Outputs",
    "DSHOT": "DShot ESC",
    "SDLOG": "Flight Logging",
    "FENCE": "Geofence",
    "ARMING": "Arming Checks",
    "WPNAV": "Waypoint Nav",
    "PILOT": "Pilot Control",
}

PARAM_META: dict[str, dict[str, Any]] = {
    "COM_RC_IN_MODE": {
        "summary": "Manual control input source (RC transmitter vs MAVLink joystick)",
        "description": "Selects which controller can steer the vehicle. Set to 0 (RC Transmitter Only) whenever flying with a physical RC radio so incoming GCS MAVLink MANUAL_CONTROL packets can never override sticks.",
        "control": "enum",
        "unit": "Enum",
        "default": 0,
        "reboot": False,
        "options": [
            {"value": 0, "label": "RC Transmitter Only (Protected)", "desc": "Accepts only physical RC receiver channels; MAVLink MANUAL_CONTROL ignored."},
            {"value": 1, "label": "MAVLink / Joystick Only", "desc": "Accepts only MAVLink/USB joystick input; no physical RC transmitter required."},
            {"value": 2, "label": "Auto (RC Primary, Joystick Fallback)", "desc": "Prefers physical RC; falls back to joystick only if RC transmitter is lost."},
            {"value": 3, "label": "Auto (Joystick First / Hybrid)", "desc": "Allows GCS MAVLink MANUAL_CONTROL packets to override physical RC sticks."},
            {"value": 4, "label": "Disable Manual Control Checks", "desc": "Allows autonomous-only / companion control without manual transmitter."},
        ],
    },
    "COM_ARM_WO_GPS": {
        "summary": "Allow arming without a valid GNSS fix",
        "description": "Controls whether PX4 allows arming before GPS/GNSS achieves a valid 3D position lock.",
        "control": "bool",
        "unit": "Toggle",
        "default": 1,
        "options": [
            {"value": 0, "label": "Require GPS Before Arming", "desc": "Blocks arming indoors or until GNSS acquires a valid fix."},
            {"value": 1, "label": "Allow Arm Without GPS", "desc": "Permits Altitude/Stabilized/Flow/Vision arming when GPS is unavailable."},
        ],
    },
    "COM_OBL_RC_ACT": {
        "summary": "Action on RC link loss in Offboard / companion mode",
        "description": "Defines failsafe behavior if RC link drops while Offboard vision/ROS2 mode is active.",
        "control": "enum",
        "unit": "Enum",
        "default": 0,
        "options": [
            {"value": 0, "label": "Position Mode", "desc": "Switch to Position Hold if GPS/local position is valid."},
            {"value": 1, "label": "Altitude Mode", "desc": "Switch to manual Altitude Hold."},
            {"value": 2, "label": "Stabilized", "desc": "Switch to Stabilized attitude control."},
            {"value": 3, "label": "Return Mode (RTL)", "desc": "Immediately trigger Return to Launch."},
            {"value": 4, "label": "Land Mode", "desc": "Immediately land vertically at current position."},
            {"value": 5, "label": "Hold / Loiter", "desc": "Hover at current 3D position."},
        ],
    },
    "COM_LOW_BAT_ACT": {
        "summary": "Low battery failsafe action",
        "description": "Action automatically executed when battery level drops below critical threshold.",
        "control": "enum",
        "unit": "Enum",
        "default": 0,
        "options": [
            {"value": 0, "label": "Warning Only", "desc": "Warn operator via GCS alerts without overriding flight mode."},
            {"value": 1, "label": "Return (RTL)", "desc": "Automatically return to home/launch point on critical battery."},
            {"value": 2, "label": "Land Now", "desc": "Descend and land at current location immediately."},
            {"value": 3, "label": "Return on Low, Land on Critical", "desc": "Trigger RTL at low threshold, emergency Land at critical threshold."},
        ],
    },
    "EKF2_GPS_CTRL": {
        "summary": "GPS/GNSS measurement fusion bitmask (Pos, Alt, Vel, Heading)",
        "description": "Selects which GNSS/GPS measurements EKF2 is allowed to fuse into state estimation.",
        "control": "bitmask",
        "unit": "Bitmask",
        "default": 7,
        "bits": [
            {"bit": 0, "mask": 1, "label": "Horizontal Position (Lon / Lat)", "desc": "Fuse 2D GNSS coordinates for Position Hold, Mission, and RTL."},
            {"bit": 1, "mask": 2, "label": "Vertical Position (GNSS Altitude)", "desc": "Fuse GPS MSL height alongside barometer/rangefinder."},
            {"bit": 2, "mask": 4, "label": "3D Velocity Fusion (N / E / Down)", "desc": "Fuse Doppler velocity to suppress EKF position drift spikes."},
            {"bit": 3, "mask": 8, "label": "Dual-Antenna GNSS Heading", "desc": "Requires dual moving-baseline RTK receivers."},
        ],
    },
    "EKF2_GPS_CHECK": {
        "summary": "Pre-flight & in-flight GNSS quality acceptance checks",
        "description": "Bitmask of GNSS sanity gates required before EKF2 accepts or continues fusing GPS.",
        "control": "bitmask",
        "unit": "Bitmask",
        "default": 245,
        "bits": [
            {"bit": 0, "mask": 1, "label": "Minimum Satellites Check", "desc": "Require at least EKF2_GPS_NSAT satellites."},
            {"bit": 1, "mask": 2, "label": "GDOP / PDOP Threshold", "desc": "Reject poor satellite constellation geometry."},
            {"bit": 2, "mask": 4, "label": "Horizontal Accuracy (ePH)", "desc": "Check reported GNSS horizontal error bound."},
            {"bit": 3, "mask": 8, "label": "Vertical Accuracy (ePV)", "desc": "Check reported GNSS vertical error bound."},
            {"bit": 4, "mask": 16, "label": "Speed Accuracy Gate", "desc": "Require clean GNSS velocity accuracy."},
            {"bit": 5, "mask": 32, "label": "Horizontal Position Drift Gate", "desc": "Reject GPS jumps while stationary before arming."},
            {"bit": 6, "mask": 64, "label": "Vertical Position Drift Gate", "desc": "Reject vertical GPS jumps before arming."},
            {"bit": 7, "mask": 128, "label": "Horizontal Speed Drift Gate", "desc": "Reject spurious ground velocity before arming."},
        ],
    },
    "EKF2_HGT_REF": {
        "summary": "Primary vertical altitude reference source",
        "description": "Selects which height sensor acts as the primary vertical altitude datum in EKF2.",
        "control": "enum",
        "unit": "Enum",
        "default": 1,
        "options": [
            {"value": 0, "label": "Barometric Pressure", "desc": "Classic baro altitude reference (best when LiDAR/GPS absent)."},
            {"value": 1, "label": "GNSS Altitude", "desc": "Use GPS altitude as primary reference outdoors."},
            {"value": 2, "label": "Range Sensor / LiDAR", "desc": "Lock AGL height to downward rangefinder when in range."},
            {"value": 3, "label": "Vision / External Odometry", "desc": "Use ROS2 VIO / MoCap external vision height."},
        ],
    },
    "EKF2_RNG_CTRL": {
        "summary": "Downward LiDAR / rangefinder fusion mode",
        "description": "Controls when downward rangefinder AGL readings are fused into EKF2 altitude.",
        "control": "enum",
        "unit": "Enum",
        "default": 1,
        "options": [
            {"value": 0, "label": "Disabled", "desc": "Ignore rangefinder in EKF2 height estimate."},
            {"value": 1, "label": "Conditional (Low & Slow)", "desc": "Fuse rangefinder only near ground and at low speed (safest outdoor default)."},
            {"value": 2, "label": "Enabled Always (Terrain Hold)", "desc": "Fuse rangefinder continuously across terrain when reading is in bounds."},
        ],
    },
    "EKF2_OF_CTRL": {
        "summary": "Optical flow sensor fusion enable",
        "description": "Enables downward optical flow camera velocity aiding for GPS-denied indoor hover.",
        "control": "bool",
        "unit": "Toggle",
        "default": 0,
        "options": [
            {"value": 0, "label": "Disabled", "desc": "Optical flow readings are ignored by EKF2."},
            {"value": 1, "label": "Enabled", "desc": "Fuse optical flow velocity alongside rangefinder height."},
        ],
    },
    "EKF2_EV_CTRL": {
        "summary": "External vision / ROS2 odometry fusion flags",
        "description": "Bitmask enabling ROS2/VIO horizontal position, vertical height, velocity, and yaw fusion.",
        "control": "bitmask",
        "unit": "Bitmask",
        "default": 0,
        "bits": [
            {"bit": 0, "mask": 1, "label": "Horizontal Position (Vision XY)", "desc": "Fuse external vision N/E position."},
            {"bit": 1, "mask": 2, "label": "Vertical Position (Vision Z)", "desc": "Fuse external vision altitude."},
            {"bit": 2, "mask": 4, "label": "Velocity (Vision Vxyz)", "desc": "Fuse external vision linear velocity."},
            {"bit": 3, "mask": 8, "label": "Heading / Yaw (Vision Yaw)", "desc": "Fuse external vision heading instead of mag."},
        ],
    },
    "EKF2_GPS_V_NOISE": {
        "summary": "GPS velocity measurement noise floor",
        "description": "Minimum expected GPS velocity noise standard deviation. Raise slightly (0.4–0.6 m/s) if noisy multipath GNSS causes false EKF GPS rejections.",
        "control": "range",
        "unit": "m/s",
        "min": 0.05, "max": 5.0, "step": 0.05, "default": 0.30,
    },
    "EKF2_GPS_P_NOISE": {
        "summary": "GPS horizontal position measurement noise floor",
        "description": "Lower bound on GPS horizontal position noise assumed by EKF2.",
        "control": "range",
        "unit": "m",
        "min": 0.1, "max": 10.0, "step": 0.1, "default": 0.5,
    },
    "EKF2_BARO_GATE": {
        "summary": "Barometer innovation consistency gate",
        "description": "Number of standard deviations before EKF2 rejects a barometer reading spike.",
        "control": "range",
        "unit": "SD",
        "min": 1.0, "max": 15.0, "step": 0.5, "default": 5.0,
    },
    "GPS_1_PROTOCOL": {
        "summary": "Primary GNSS receiver protocol driver",
        "description": "Communication protocol used on the primary GPS serial port.",
        "control": "enum",
        "unit": "Enum",
        "default": 1,
        "reboot": True,
        "options": [
            {"value": 0, "label": "Auto-Detect Protocol", "desc": "Probes UBX/NMEA/MTK automatically on startup."},
            {"value": 1, "label": "u-blox (UBX)", "desc": "High-rate binary protocol for M8/M9/F9P GNSS receivers."},
            {"value": 2, "label": "MTK", "desc": "MediaTek GPS receivers."},
            {"value": 3, "label": "Ashtech / Trimble", "desc": "Ashtech NMEA/binary survey receivers."},
            {"value": 4, "label": "Emlid Reach", "desc": "Emlid RTK ERB binary protocol."},
            {"value": 5, "label": "Femtomes", "desc": "Femtomes dual-antenna RTK."},
            {"value": 6, "label": "NMEA Generic", "desc": "Standard ASCII NMEA sentences (slower rate)."},
        ],
    },
    "MPC_XY_VEL_MAX": {
        "summary": "Maximum horizontal cruise speed in Position/Mission",
        "description": "Caps maximum horizontal groundspeed in autonomous and Position flight modes.",
        "control": "range",
        "unit": "m/s",
        "min": 2.0, "max": 25.0, "step": 0.5, "default": 12.0,
    },
    "MPC_Z_VEL_MAX_UP": {
        "summary": "Maximum vertical climb speed",
        "description": "Upper limit for manual and autonomous climb rate.",
        "control": "range",
        "unit": "m/s",
        "min": 0.5, "max": 8.0, "step": 0.25, "default": 3.0,
    },
    "MPC_Z_VEL_MAX_DN": {
        "summary": "Maximum controlled descent speed",
        "description": "Maximum vertical descent rate during stick-down, RTL, or mission descent.",
        "control": "range",
        "unit": "m/s",
        "min": 0.5, "max": 5.0, "step": 0.25, "default": 1.5,
    },
    "RTL_RETURN_ALT": {
        "summary": "Minimum climb altitude for Return to Launch",
        "description": "Vehicle climbs to at least this height above home before flying back during RTL.",
        "control": "range",
        "unit": "m",
        "min": 2.0, "max": 120.0, "step": 1.0, "default": 30.0,
    },
    "RTL_DESCEND_ALT": {
        "summary": "Hover pause altitude above home before final touchdown",
        "description": "Height above launch point where RTL descends slowly to land.",
        "control": "range",
        "unit": "m",
        "min": 2.0, "max": 50.0, "step": 1.0, "default": 10.0,
    },
    "SYS_AUTOSTART": {
        "summary": "Airframe configuration ID",
        "description": "Selects the airframe mixer, geometry, and base PID tuning loaded on boot.",
        "control": "enum",
        "unit": "ID",
        "reboot": True,
        "options": [
            {"value": 0, "label": "Manual / Unconfigured", "desc": "Requires manual mixer and geometry parameters."},
            {"value": 4001, "label": "Generic Quadrotor X", "desc": "Standard X-frame 4-motor quadcopter airframe."},
            {"value": 4014, "label": "Holybro X500 / 500mm Quad", "desc": "Tuned defaults for 500mm carbon X quadcopter."},
            {"value": 6001, "label": "Generic Hexarotor X", "desc": "Standard 6-rotor X hexacopter airframe."},
        ],
    },
    "CBRK_USB_CHK": {
        "summary": "Allow arming while USB cable is plugged in",
        "description": "Circuit breaker bypassing USB connection pre-arm safety block. Keep 0 in flight; set 197848 only on tether/bench tests.",
        "control": "enum",
        "unit": "Code",
        "default": 0,
        "options": [
            {"value": 0, "label": "Protected (Block arm on USB)", "desc": "Normal flight safety check enabled."},
            {"value": 197848, "label": "Bypassed (Allow arm over USB)", "desc": "Circuit breaker magic key active — use on test bench only."},
        ],
    },
    "ARMING_CHECK": {
        "summary": "ArduPilot pre-arm safety checks bitmask",
        "description": "Selects which pre-flight health checks ArduPilot verifies before allowing motors to arm.",
        "control": "bitmask",
        "unit": "Bitmask",
        "default": 1,
        "bits": [
            {"bit": 0, "mask": 1, "label": "All Checks Enabled", "desc": "Run all hardware, sensor, GPS, RC, and voltage checks."},
            {"bit": 1, "mask": 2, "label": "Barometer Check", "desc": "Verify healthy barometer pressure readout."},
            {"bit": 2, "mask": 4, "label": "Compass Calibration & Offset", "desc": "Verify magnetometer calibration & interference."},
            {"bit": 3, "mask": 8, "label": "GPS Lock & HDOP", "desc": "Require valid 3D fix for GPS modes."},
            {"bit": 4, "mask": 16, "label": "INS (Gyro / Accel) Health", "desc": "Verify IMU consistency and calibration."},
            {"bit": 6, "mask": 64, "label": "RC Channels Calibration", "desc": "Verify valid RC receiver range."},
        ],
    },
    "FENCE_ACTION": {
        "summary": "Geofence breach failsafe action",
        "description": "Automatic action taken if the vehicle exits the configured geofence boundary or altitude ceiling.",
        "control": "enum",
        "unit": "Enum",
        "default": 1,
        "options": [
            {"value": 0, "label": "Report Only", "desc": "Log & alert GCS without taking control."},
            {"value": 1, "label": "RTL or Land", "desc": "Return toward launch; land if RTL fails."},
            {"value": 2, "label": "Always Land", "desc": "Descend straight down immediately on breach."},
            {"value": 4, "label": "Brake / Hold Position", "desc": "Stop and hover at fence edge."},
        ],
    },
}


def _infer_meta(name: str, ptype: str, is_int: bool) -> dict[str, Any]:
    """Generate helpful structured fallback metadata for uncatalogued parameters."""
    u = name.upper()
    prefix = u.split("_", 1)[0]
    grp_desc = GROUP_LABELS.get(prefix, f"{prefix} subsystem")

    if u.endswith(("_EN", "_ENABLE", "_ENABLED")) or u.startswith("CBRK_"):
        return {
            "summary": f"{grp_desc} feature switch ({name})",
            "description": f"Controls enable/disable behavior for {name} in the {grp_desc} module.",
            "control": "bool",
            "unit": "Toggle",
            "reboot": False,
            "options": [
                {"value": 0, "label": "Disabled (0)", "desc": "Feature inactive / default off."},
                {"value": 1, "label": "Enabled (1)", "desc": "Feature active."},
            ],
        }
    if u.endswith("_BAUD") or u.startswith("SER_") and "BAUD" in u:
        return {
            "summary": f"Serial UART baud rate ({name})",
            "description": f"Baud rate for serial telemetry / peripheral port ({name}).",
            "control": "enum",
            "unit": "bps",
            "reboot": True,
            "options": [
                {"value": 0, "label": "Disabled / Unused", "desc": "Port disabled."},
                {"value": 57600, "label": "57600 bps (SiK Radio)", "desc": "Standard 433/915 MHz telemetry radio speed."},
                {"value": 115200, "label": "115200 bps", "desc": "Standard companion / GNSS speed."},
                {"value": 460800, "label": "460800 bps", "desc": "High-rate telemetry."},
                {"value": 921600, "label": "921600 bps (Companion / ROS2)", "desc": "Recommended for Micro-XRCE-DDS / companion link."},
            ],
        }
    unit = ""
    if "VEL" in u or "SPD" in u or "SPEED" in u:
        unit = "m/s"
    elif "ALT" in u or "DIST" in u or "RAD" in u or "HEIGHT" in u:
        unit = "m"
    elif "ANGLE" in u or "ROLL" in u or "PITCH" in u or "YAW" in u or "TILT" in u:
        unit = "deg"
    elif "_PCT" in u or "PERC" in u:
        unit = "%"
    elif "_VOLT" in u or "_V_" in u or u.endswith("_V"):
        unit = "V"
    elif "_MS" in u:
        unit = "ms"
    elif "_T" in u or "TIME" in u or "TIMEOUT" in u or "DELAY" in u:
        unit = "s"
    elif "_HZ" in u or "RATE" in u:
        unit = "Hz"

    return {
        "summary": f"{grp_desc} tuning parameter ({name})",
        "description": (
            f"Part of {grp_desc} ({ptype}). Adjust value below and review staged diff before writing to vehicle."
        ),
        "control": "number",
        "unit": unit or ptype,
        "reboot": prefix in ("SYS", "SER", "MAV", "PWM"),
    }


def get_param_meta(name: str, ptype: str = "FLOAT", is_int: bool = False) -> dict[str, Any]:
    meta = PARAM_META.get(name.upper())
    if meta is not None:
        return dict(meta)
    return _infer_meta(name, ptype, is_int)


def _decode_bitmask(val: float, bits: list[dict[str, Any]]) -> str:
    try:
        ival = int(round(float(val)))
    except (TypeError, ValueError):
        return str(val)
    active = []
    for b in bits:
        mask = int(b["mask"])
        if (ival & mask) == mask:
            # short label before '('
            short = str(b["label"]).split("(", 1)[0].strip()
            active.append(short)
    if not active:
        return f"{ival}  →  None"
    joined = " + ".join(active[:3])
    if len(active) > 3:
        joined += f" (+{len(active) - 3})"
    return f"{ival}  →  {joined}"


def decode_value(name: str, raw_val: Any, formatted: str, ptype: str = "FLOAT", is_int: bool = False) -> str:
    meta = get_param_meta(name, ptype, is_int)
    ctrl = meta.get("control", "number")
    if ctrl in ("enum", "bool"):
        try:
            num = int(round(float(raw_val)))
        except (TypeError, ValueError):
            return formatted
        for opt in meta.get("options", []):
            if int(opt["value"]) == num:
                return f"{formatted}  →  {opt['label']}"
        return formatted
    if ctrl == "bitmask":
        return _decode_bitmask(raw_val, meta.get("bits", []))
    unit = meta.get("unit", "")
    if unit and unit not in ("FLOAT", "INT32", "INT16", "INT8", "UINT32", "UINT16", "UINT8", "Toggle", "Enum", "Bitmask"):
        return f"{formatted} {unit}"
    return formatted


def group_display_label(group_name: str) -> str:
    sub = GROUP_LABELS.get(group_name.upper())
    return f"{group_name} · {sub}" if sub else group_name
