
from pathlib import Path
from tempfile import TemporaryDirectory

from edge.simulator import HardwareSimulator
from edge.storage import Storage
from edge.safety import SafetyController


def main():

    print("RAYYE - SAFETY DIAGNOSTICS")

    with TemporaryDirectory() as folder:

        storage = Storage(
            Path(folder) / "test.db"
        )

        sim = HardwareSimulator(seed=42)

        timer = [0.0]

        safety = SafetyController(
            sim, storage, clock=lambda: timer[0]
        )

        print("\nTest 1: Normal operation")

        assert safety.enforce()["irrigation_allowed"]

        print("PASSED")

        print("\nTest 2: Low water level")

        sim.set_sensor("water_level", {
            "WL1": 5.0,
            "WL2": 75.0
        })

        assert not safety.enforce()["irrigation_allowed"]

        sim.set_sensor("water_level", {
            "WL1": 75.0,
            "WL2": 75.0
        })

        print("PASSED")

        print("\nTest 3: Rain inhibition")

        sim.set_sensor("rain_detected", True)

        assert not safety.enforce()["irrigation_allowed"]

        sim.set_sensor("rain_detected", False)

        print("PASSED")

        print("\nTest 4: Closed valve protection")

        sim.set_actuator("distribution_pump", True)

        result = safety.enforce()

        assert result["latched"]
        assert not sim.actuators["distribution_pump"]

        assert safety.reset()

        print("PASSED")

        print("\nTest 5: No-flow protection")

        sim.set_actuator("motorized_valve", "A")
        sim.set_actuator("distribution_pump", True)
        sim.set_sensor("flow_rate", 0.0)

        assert not safety.enforce()["latched"]

        timer[0] += 6.0

        assert safety.enforce()["latched"]
        assert not sim.actuators["distribution_pump"]

        print("PASSED")

        print("\nTest 6: Persistent emergency latch")

        safety = SafetyController(
            sim, storage, clock=lambda: timer[0]
        )

        assert safety.latched
        assert not safety.enforce()["irrigation_allowed"]

        assert safety.reset()

        print("PASSED")

        print("\nTest 7: Component failure")

        sim.inject_fault("SV1", "Valve failure")

        assert safety.enforce()["latched"]

        assert not safety.reset()

        sim.clear_fault("SV1")

        assert safety.reset()

        print("PASSED")

        print("\nTest 8: Cloud connectivity failure")

        result = safety.enforce(cloud_online=False)

        assert "Cloud unavailable" in result["warnings"]

        assert not result["latched"]

        print("PASSED")

        print("\nTest 9: Manual emergency stop")

        safety.trigger_emergency_stop(
            "Manual emergency stop requested"
        )

        assert safety.latched
        assert safety.reset()

        print("PASSED")

        print("\nTest 10: Invalid sensor reading")

        sim.set_sensor("flow_rate", -5.0)

        assert safety.enforce()["latched"]

        print("PASSED")

        print("\nAll safety tests passed.")


if __name__ == "__main__":
    main()
