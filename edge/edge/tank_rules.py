"""Tank-empty rule with hysteresis and the automatic P2 refill rule (numbers are PLACEHOLDERS).

Both are plain state machines driven by (level %, time); levels come from whatever
read_sensors() reports, so they work with simulated or BLE tanks. A level of None means
"no valid reading within the stale window" (see ble_sensors).

    TankGuard   (--sensors ble) P1 may not draw from a tank below 15 %; once empty it stays
                empty until the level is ABOVE 25 % (15/25 % hysteresis, so a level hovering
                around 15 % cannot start/stop P1 over and over). No reading for 60 s, or none
                since start, = empty.
    RefillLogic (always, ON by default) P2 refills the water tank from the well: starts at or
                below 20 %, stops at 80 % (the app can change these two levels, see
                Controller.apply_refill_levels), hard cap 300 s per refill (the well has no level
                sensor), then a 600 s rest. No overlap with a zone run unless configured:
                it does not start during a run, automatic runs wait for it, a cloud
                water_zone command stops it (main.Controller.refill_wanted).

Hysteresis note: the refill starts at <= 20 % but an "empty" tank is usable again only above
25 %. A tank that dropped below 15 % and then reads 20-25 % (e.g. after an interrupted refill)
is blocked for P1 and starts no refill until it falls to 20 % or is filled above 25 %.
A start level of 25 % or more closes that gap.
"""

import logging
from dataclasses import dataclass

log = logging.getLogger("rayye.tanks")


@dataclass(frozen=True)
class TankRule:
    """Tank-empty rule (PLACEHOLDER): blocks / stops P1 for that tank."""
    empty_below_pct: float = 15.0    # becomes empty below this
    recover_above_pct: float = 25.0  # stays empty until above this (hysteresis)
    stale_s: float = 60.0            # no valid reading for this long = empty


@dataclass(frozen=True)
class RefillRule:
    """Automatic P2 refill (well -> water tank). The well has no level sensor, so every
    refill has a hard time cap; after hitting it P2 rests for cooldown_s."""
    enabled: bool = True
    start_at_pct: float = 20.0       # starts at or below this
    stop_at_pct: float = 80.0        # stops at or above this
    max_run_s: float = 300.0         # hard cap per refill
    cooldown_s: float = 600.0        # rest after the cap was hit
    allow_during_zone_run: bool = False   # False: no refill while a zone run is active
    tank: str = "water"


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
        self.last_change = None     # text of the latest start/stop, for the event log
        self.cap_hit = False        # latest stop was the time cap (-> warning event)

    @property
    def running(self):
        return self.running_since is not None

    def wanted(self, pct, now, blocked=None):
        """Should P2 run? pct = level of rule.tank (None = no valid reading).
        blocked = reason P2 must not run now (zone run, lockout), or None."""
        r = self.rule
        if self.running:
            if not r.enabled:
                return self._stop("auto refill disabled")
            if blocked:
                return self._stop(blocked)
            if pct is None:
                return self._stop(f"no {r.tank} tank level reading")
            if pct >= r.stop_at_pct:
                return self._stop(f"{r.tank} tank full ({pct:.0f}% >= {r.stop_at_pct:g}%)")
            if now - self.running_since >= r.max_run_s:
                self.rest_until = now + r.cooldown_s
                return self._stop(f"max refill time {r.max_run_s:g} s reached - well dry? "
                                  f"resting {r.cooldown_s:g} s", cap=True)
            return True
        if (r.enabled and not blocked and pct is not None and pct <= r.start_at_pct
                and now >= self.rest_until):
            self.running_since = now
            self.cap_hit = False
            self.last_change = f"P2 refill ON ({r.tank} tank {pct:.0f}% <= {r.start_at_pct:g}%)"
            log.info(self.last_change)
            return True
        return False

    def _stop(self, why, cap=False):
        self.running_since = None
        self.cap_hit = cap
        self.last_change = f"P2 refill OFF: {why}"
        (log.warning if cap else log.info)(self.last_change)
        return False
