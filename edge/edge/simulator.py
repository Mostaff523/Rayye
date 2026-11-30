
import random
from copy import deepcopy
from datetime import datetime, timezone


class HardwareSimulator:

    def __init__(
        self,
        moisture_count=2,
        level_count=2,
        seed=None
    ):

        if moisture_count < 1 or level_count < 1:
            raise ValueError("Invalid sensor count")

        self.rng = random.Random(seed)

        self.sensors = {
            "temperature": 25.0,
            "humidity": 60.0,
            "rain_detected": False,
            "flow_rate": 0.0,

            "soil_moisture": {
                f"SM{i}": 40.0
                for i in range(1, moisture_count + 1)
            },

            "water_level": {
                f"WL{i}": 75.0
                for i in range(1, level_count + 1)
            }
        }

        self.actuators = {
            "distribution_pump": False,
            "submersible_pump": False,
            "motorized_valve": "closed",
            "SV1": False,
            "SV2": False,
            "SV3": False,
            "SV4": False
        }

        self.faults = {}

    @staticmethod
    def clamp(value, minimum, maximum):
        return max(minimum, min(maximum, value))

    def set_actuator(self, name, value):

        if name not in self.actuators:
            raise ValueError(f"Unknown actuator: {name}")

        if name == "motorized_valve":

            if value not in (
                "closed", "A", "B", "both"
            ):
                raise ValueError("Invalid valve position")

        elif not isinstance(value, bool):
            raise ValueError("Expected boolean state")

        if name in self.faults:
            return False

        self.actuators[name] = value

        return True

    def set_sensor(self, name, value):

        if name not in self.sensors:
            raise ValueError(f"Unknown sensor: {name}")

        self.sensors[name] = deepcopy(value)

    def inject_fault(self, component, description):
        self.faults[component] = description

    def clear_fault(self, component):
        self.faults.pop(component, None)

    def update(self):

        self.sensors["temperature"] = round(
            self.clamp(
                self.sensors["temperature"]
                + self.rng.uniform(-0.3, 0.3),
                -10, 60
            ), 2
        )

        self.sensors["humidity"] = round(
            self.clamp(
                self.sensors["humidity"]
                + self.rng.uniform(-1, 1),
                0, 100
            ), 2
        )

        pump_running = (
            self.actuators["distribution_pump"]
        )

        valve_open = (
            self.actuators["motorized_valve"]
            != "closed"
        )

        if pump_running and valve_open:

            self.sensors["flow_rate"] = round(
                self.rng.uniform(5.0, 10.0), 2
            )

        else:
            self.sensors["flow_rate"] = 0.0

        return self.snapshot()

    def snapshot(self):

        return {
            "timestamp": datetime.now(
                timezone.utc
            ).isoformat(),
            "simulated": True,
            "sensors": deepcopy(self.sensors),
            "actuators": deepcopy(self.actuators),
            "faults": deepcopy(self.faults)
        }

    def emergency_stop(self):

        for name in self.actuators:

            if name == "motorized_valve":
                self.actuators[name] = "closed"
            else:
                self.actuators[name] = False

        self.sensors["flow_rate"] = 0.0

        return self.snapshot()
