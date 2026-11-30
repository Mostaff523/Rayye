
import math
import time


class SafetyController:

    MIN_WATER_LEVEL = 10.0
    MIN_FLOW_RATE = 0.5
    FLOW_GRACE_PERIOD = 5.0

    def __init__(self, hardware, storage, clock=time.monotonic):

        self.hardware = hardware
        self.storage = storage
        self.clock = clock

        self.pump_started_at = None
        self.previous_faults = set()

        self.latched = bool(
            storage.get_setting(
                "emergency_stop_latched", False
            )
        )

    @staticmethod
    def valid_number(value, minimum, maximum):

        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and minimum <= value <= maximum
        )

    def evaluate(self, automatic=True, cloud_online=None):

        state = self.hardware.snapshot()

        if state.get("simulated") is not True:
            raise RuntimeError("Simulation-only safety controller")

        sensors = state["sensors"]
        actuators = state["actuators"]

        critical = []
        inhibits = []
        warnings = []

        pump_running = actuators["distribution_pump"]
        valve_position = actuators["motorized_valve"]

        levels = sensors.get("water_level")
        flow = sensors.get("flow_rate")

        # Water level validation

        if not isinstance(levels, dict) or not levels:
            critical.append("Water level readings missing")

        else:

            for sensor_id, level in levels.items():

                if not self.valid_number(level, 0, 100):

                    critical.append(
                        f"Invalid water level: {sensor_id}"
                    )

                elif level < self.MIN_WATER_LEVEL:

                    inhibits.append(
                        f"Low water level: {sensor_id}"
                    )

        # Flow sensor validation

        flow_valid = self.valid_number(
            flow, 0, float("inf")
        )

        if not flow_valid:
            critical.append("Invalid flow reading")

        # Distribution pump protection

        if pump_running:

            if self.pump_started_at is None:
                self.pump_started_at = self.clock()

            elapsed = (
                self.clock() - self.pump_started_at
            )

            if valve_position not in ("A", "B", "both"):

                critical.append(
                    "Pump running without open field valve"
                )

            if (
                flow_valid
                and elapsed >= self.FLOW_GRACE_PERIOD
                and flow < self.MIN_FLOW_RATE
            ):

                critical.append(
                    "Insufficient flow while pump running"
                )

        else:
            self.pump_started_at = None

        # Component faults

        for component, description in state["faults"].items():

            critical.append(
                f"{component}: {description}"
            )

        # Rain protection

        rain = sensors.get("rain_detected")

        if not isinstance(rain, bool):
            critical.append("Invalid rain sensor reading")

        elif automatic and rain:
            inhibits.append("Rain detected")

        # Cloud connectivity

        if cloud_online is False:
            warnings.append("Cloud unavailable")

        # Escalate unsafe running conditions

        if pump_running and inhibits:
            critical.extend(inhibits)

        return {
            "critical": critical,
            "inhibits": inhibits,
            "warnings": warnings
        }

    def trigger_emergency_stop(self, reason):

        state = self.hardware.snapshot()

        if state.get("simulated") is not True:
            raise RuntimeError("Simulation-only safety controller")

        self.hardware.emergency_stop()

        if not self.latched:

            self.latched = True

            self.storage.set_setting(
                "emergency_stop_latched", True
            )

            self.storage.log_event(
                "critical", reason
            )

    def enforce(self, automatic=True, cloud_online=None):

        result = self.evaluate(
            automatic=automatic,
            cloud_online=cloud_online
        )

        if result["critical"]:

            self.trigger_emergency_stop(
                "; ".join(result["critical"])
            )

        if self.latched:
            self.hardware.emergency_stop()

        elif result["inhibits"]:

            self.hardware.set_actuator(
                "distribution_pump", False
            )

        active_faults = {
            (severity, message)
            for severity, messages in (
                ("critical", result["critical"]),
                ("warning", result["inhibits"]),
                ("warning", result["warnings"])
            )
            for message in messages
        }

        for severity, message in sorted(
            active_faults - self.previous_faults
        ):

            self.storage.log_event(
                severity, message
            )

        for severity, message in sorted(
            self.previous_faults - active_faults
        ):

            self.storage.log_event(
                "info", f"Condition cleared: {message}"
            )

        self.previous_faults = active_faults

        result["latched"] = self.latched

        result["irrigation_allowed"] = (
            not self.latched
            and not result["critical"]
            and not result["inhibits"]
        )

        return result

    def reset(self):

        self.hardware.emergency_stop()

        result = self.evaluate()

        if result["critical"] or result["inhibits"]:
            return False

        self.latched = False

        self.storage.set_setting(
            "emergency_stop_latched", False
        )

        self.storage.log_event(
            "info", "Emergency stop manually reset"
        )

        return True
