"""MV1 – Tuya smart motorised valve, controlled by the Pi.

PLACEHOLDER (2026-11-30): runs in simulated mode only. The real driver will use
tinytuya with the local key from devices.json (see docs/STATUS.md). The public
interface below is final, so edge/main.py does not change when the real driver lands.

Interface:
    valve = MV1Valve()
    valve.open()  -> bool      # True if the valve reports OPEN
    valve.close() -> bool      # True if the valve reports CLOSED
    valve.state   -> "open" | "closed" | "unknown"
    valve.simulated -> bool    # True while this is a placeholder
"""

import logging
import time

log = logging.getLogger("rayye.mv1")

# Simulated travel time of a motorised ball valve (real ones take ~3-10 s).
SIM_TRAVEL_S = 0.5


class MV1Valve:
    def __init__(self, travel_s: float = SIM_TRAVEL_S):
        self.simulated = True
        self._travel_s = travel_s
        self.state = "closed"  # safe default: assume closed at start-up
        log.warning("MV1 running in SIMULATED mode (Tuya driver not installed yet)")

    def open(self) -> bool:
        return self._move("open")

    def close(self) -> bool:
        return self._move("closed")

    def _move(self, target: str) -> bool:
        if self.state == target:
            return True
        log.info("MV1 [SIMULATED] %s -> %s", self.state, target)
        time.sleep(self._travel_s)
        self.state = target
        return True

    def status(self) -> dict:
        return {"id": "MV1", "state": self.state, "simulated": self.simulated}
