import time

from mavlink.battery_policy import battery_policy
from pymavlink import mavutil


class HealthWorker:
    def __init__(self, health_queue, event_bus):
        self.queue = health_queue
        self.event_bus = event_bus

        self.last_publish_time = 0
        self.publish_interval = 0.5

        self.failsafe_timeout = 5.0
        self.last_failsafe_time = 0

        self.health = {
            "sensors": {"gyro": False, "accel": False, "mag": False, "gps": False},
            "nav_sensors": {"optical_flow": False, "rangefinder": False, "prearm": False},
            "system_status": "UNKNOWN",
            "failsafe": None,
            "last_message": None,
            "battery": {},
            "ekf": {"ok": True, "flags": {}}
        }

    def _trigger_failsafe(self, message, now):
        self.health["failsafe"] = message
        self.last_failsafe_time = now

        self.event_bus.publish_sync({
            "type": "alert",
            "timestamp": now,
            "level": "critical",
            "message": message
        })

    def run(self):
        print("Health Worker started (V2)")

        while True:
            msg = self.queue.get()
            msg_type = msg.get_type()
            now = time.time()

            # clear stale failsafe
            if self.health["failsafe"] and (now - self.last_failsafe_time > self.failsafe_timeout):
                self.health["failsafe"] = None

            # SYS_STATUS
            if msg_type == "SYS_STATUS":
                bits = int(getattr(msg, "onboard_control_sensors_health", 0) or 0)
                s_present = int(getattr(msg, "onboard_control_sensors_present", 0) or 0)
                s_enabled = int(getattr(msg, "onboard_control_sensors_enabled", 0) or 0)
                s_active = (s_present & s_enabled) if (s_present and s_enabled) else (s_enabled or s_present)
                rf_bit = getattr(mavutil.mavlink, "MAV_SYS_STATUS_SENSOR_LASER_POSITION", 256)
                prearm_bit = getattr(mavutil.mavlink, "MAV_SYS_STATUS_PREARM_CHECK", 268435456)

                self.health["sensors"] = {
                    "gyro": bool(bits & mavutil.mavlink.MAV_SYS_STATUS_SENSOR_3D_GYRO),
                    "accel": bool(bits & mavutil.mavlink.MAV_SYS_STATUS_SENSOR_3D_ACCEL),
                    "mag": bool(bits & mavutil.mavlink.MAV_SYS_STATUS_SENSOR_3D_MAG),
                    "gps": bool(bits & mavutil.mavlink.MAV_SYS_STATUS_SENSOR_GPS)
                }
                self.health["nav_sensors"] = {
                    "optical_flow": bool(bits & getattr(mavutil.mavlink, "MAV_SYS_STATUS_SENSOR_OPTICAL_FLOW", 128)),
                    "rangefinder": (bool(bits & rf_bit) if (not s_active or (s_active & rf_bit)) else None),
                    "prearm": (bool(bits & prearm_bit) if (not s_active or (s_active & prearm_bit)) else None),
                }

                # 65535 mV is MAVLink for "unknown", not 65.5 V
                voltage = msg.voltage_battery / 1000.0 if 0 < msg.voltage_battery < 65535 else 0.0
                remaining = msg.battery_remaining

                self.health["battery"] = {
                    "voltage": voltage,
                    "remaining": remaining
                }

                effective = battery_policy.remaining(remaining, voltage)
                self.health["battery"]["remaining"] = effective if effective is not None else -1
                if effective is not None and effective < battery_policy.crit_pct:
                    self._trigger_failsafe(f"LOW BATTERY ({effective:.0f}%)", now)

            # HEARTBEAT
            elif msg_type == "HEARTBEAT":
                status_map = {
                    getattr(mavutil.mavlink, "MAV_STATE_BOOT", 1): "BOOT",
                    getattr(mavutil.mavlink, "MAV_STATE_CALIBRATING", 2): "CALIBRATING",
                    mavutil.mavlink.MAV_STATE_STANDBY: "STANDBY",
                    mavutil.mavlink.MAV_STATE_ACTIVE: "ACTIVE",
                    mavutil.mavlink.MAV_STATE_CRITICAL: "CRITICAL",
                    getattr(mavutil.mavlink, "MAV_STATE_EMERGENCY", 6): "EMERGENCY",
                    getattr(mavutil.mavlink, "MAV_STATE_POWEROFF", 7): "POWEROFF",
                }

                self.health["system_status"] = status_map.get(msg.system_status, "UNKNOWN")

            # ESTIMATOR_STATUS
            elif msg_type == "ESTIMATOR_STATUS":
                flags = int(getattr(msg, "flags", 0) or 0)
                self.health["ekf"] = {
                    "ok": bool(flags & 1) and (bool(flags & 8) or bool(flags & 16)),
                    "flags": {
                        "attitude": bool(flags & 1),
                        "vel_horiz": bool(flags & 2),
                        "vel_vert": bool(flags & 4),
                        "pos_horiz_rel": bool(flags & 8),
                        "pos_horiz_abs": bool(flags & 16),
                        "pos_vert_abs": bool(flags & 32),
                        "pos_vert_agl": bool(flags & 64),
                    },
                }

            # STATUSTEXT
            elif msg_type == "STATUSTEXT":
                text = msg.text.strip("\x00").strip()
                if text:
                    self.health["last_message"] = text

                    # Only serious statustext counts as a failsafe (severity
                    # 0-4). Info lines such as "Failsafe disabled" and
                    # pre-arm "Preflight Fail:" warnings must not latch an
                    # active failsafe that blocks takeoff after arming.
                    # Note: telemetry_worker already emits the UI "alert" event
                    # for STATUSTEXT, so we only update health["failsafe"] here
                    # to avoid duplicate mixed-case / UPPERCASE alerts.
                    low = text.lower()
                    is_recovery = (
                        ("failsafe" in low and any(w in low for w in ("disabled", "cleared", "off", "recovered", "normal")))
                        or "ready for takeoff" in low
                        or "preflight checks passed" in low
                        or "prearm checks passed" in low
                    )
                    if is_recovery:
                        self.health["failsafe"] = None
                    else:
                        is_failsafe = (
                            "failsafe" in low
                            and not any(w in low for w in ("disabled", "cleared", "off", "recovered", "normal"))
                        )
                        is_critical_fail = msg.severity <= 2 and "fail" in low
                        if msg.severity <= 4 and (is_failsafe or is_critical_fail):
                            self.health["failsafe"] = text.upper()
                            self.last_failsafe_time = now

            # PUBLISH
            if now - self.last_publish_time > self.publish_interval:
                self.last_publish_time = now

                self.event_bus.publish_sync({
                    "type": "health",
                    "timestamp": now,
                    "data": self.health
                })

    def get_health(self):
        # Hand out a snapshot: consumers (guard, preflight) run on other
        # threads while this worker keeps replacing sub-dicts.
        return dict(self.health)