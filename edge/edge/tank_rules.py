"""Tank-empty rule with hysteresis and the opt-in P2 refill rule (PLACEHOLDERS).

Both are plain state machines driven by (level %, time); levels come from
whatever read_sensors() reports, so they work with simulated or BLE tanks.
A level of None means "no valid reading within the stale window" (see ble_sensors).

    TankGuard   empty below 15 %, stays empty until above 25 %, no reading = empty
                (unknown at start = empty) -> blocks / stops P1 for that tank.
    RefillLogic P2 on below 30 %, off at 90 %, hard cap 300 s per refill (the well has
                no level sensor), then a cooldown. Disabled unless refill.enabled.
"""

import logging

from edge.ble_config import RefillRule, TankRule

log = logging.getLogger("rayye.tanks")


class TankGuard:

    def __init__(self, rule=None):
        self.rule = rule or TankRule()
        self.empty = {}       # tank -> bool (missing key = never seen = empty)
        self.level = {}       # tank -> last level or None

    def update(self, levels, tanks=("water", "fert")):
        """levels: {"water": pct | None, ...}. Tanks not in `levels` count as no reading."""
        for tank in set(tanks) | set(levels):
            pct = levels.get(tank)
            was = self.empty.get(tank, True)
            if pct is None:
                now_empty = True
            elif was:
                now_empty = not pct > self.rule.recover_above_pct
            else:
                now_empty = pct < self.rule.empty_below_pct
            if now_empty != was and tank in self.empty:
                log.info("%s tank %s (%s)", tank, "EMPTY" if now_empty else "usable again",
                         "no reading" if pct is None else f"{pct:.0f}%")
            self.empty[tank] = now_empty
            self.level[tank] = pct

    def reason(self, tank):
        """Reason string if P1 must not draw from `tank`, else None (drop-in for tank_empty())."""
        if not self.empty.get(tank, True):
            return None
        pct = self.level.get(tank)
        r = self.rule
        if pct is None:
            return f"{tank} tank: no level reading for {r.stale_s:.0f} s"
        if pct < r.empty_below_pct:
            return f"{tank} tank empty ({pct:.1f}% < {r.empty_below_pct:g}%)"
        return f"{tank} tank empty until above {r.recover_above_pct:g}% (now {pct:.1f}%)"


class RefillLogic:

    def __init__(self, rule=None):
        self.rule = rule or RefillRule()
        self.running_since = None
        self.rest_until = float("-inf")
        self.last_change = None     # (reason) of the latest start/stop, for the event log

    def wanted(self, pct, now):
        """Should P2 run? pct = level of rule.tank (None = no valid reading)."""
        r = self.rule
        if not r.enabled:
            return False
        if self.running_since is not None:
            if pct is None:
                return self._stop("no water tank level reading")
            if pct >= r.stop_at_pct:
                return self._stop(f"water tank full ({pct:.0f}% >= {r.stop_at_pct:.0f}%)")
            if now - self.running_since >= r.max_run_s:
                self.rest_until = now + r.cooldown_s
                return self._stop(f"max refill time {r.max_run_s:.0f} s reached - well dry? "
                                  f"resting {r.cooldown_s:.0f} s", warn=True)
            return True
        if pct is not None and pct < r.start_below_pct and now >= self.rest_until:
            self.running_since = now
            self.last_change = f"P2 refill ON (water tank {pct:.0f}% < {r.start_below_pct:.0f}%)"
            log.info(self.last_change)
            return True
        return False

    def _stop(self, why, warn=False):
        self.running_since = None
        self.last_change = f"P2 refill OFF: {why}"
        (log.warning if warn else log.info)(self.last_change)
        return False
