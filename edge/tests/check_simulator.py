
from edge.simulator import HardwareSimulator
import json


def main():

    print("RAYYE - SIMULATOR DIAGNOSTICS")

    sim = HardwareSimulator(seed=42)

    print("\nTest 1: Initial system state")

    state = sim.snapshot()

    assert state["simulated"] is True
    assert state["sensors"]["flow_rate"] == 0
    assert state["actuators"]["distribution_pump"] is False

    print("PASSED")

    print("\nTest 2: Sensor ranges")

    state = sim.update()

    assert 0 <= state["sensors"]["humidity"] <= 100

    print("PASSED")

    print("\nTest 3: Virtual water distribution")

    sim.set_actuator("motorized_valve", "both")
    sim.set_actuator("distribution_pump", True)

    state = sim.update()

    assert state["sensors"]["flow_rate"] > 0

    print("PASSED")

    print("\nTest 4: Fault injection")

    sim.inject_fault(
        "SV1",
        "Simulated valve failure"
    )

    assert sim.set_actuator("SV1", True) is False

    print("PASSED")

    print("\nTest 5: Fault recovery")

    sim.clear_fault("SV1")

    assert sim.set_actuator("SV1", True) is True

    print("PASSED")

    print("\nTest 6: Low water simulation")

    sim.set_sensor("water_level", {
        "WL1": 5.0,
        "WL2": 75.0
    })

    state = sim.snapshot()

    assert state["sensors"]["water_level"]["WL1"] == 5

    print("PASSED")

    print("\nTest 7: Virtual emergency stop")

    state = sim.emergency_stop()

    assert state["sensors"]["flow_rate"] == 0

    for name, value in state["actuators"].items():

        if name == "motorized_valve":
            assert value == "closed"
        else:
            assert value is False

    print("PASSED")

    print("\nFinal system state:")
    print(json.dumps(state, indent=4))

    print("\nAll simulator tests passed.")


if __name__ == "__main__":
    main()
