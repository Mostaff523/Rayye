"""What do the valves and pumps do? The real controller on random sensor values, in virtual time.

    python -m edge.behaviour_sim                        timeline + checks over 100 seeds + bench table
    python -m edge.behaviour_sim --seed 42              repeat a run (every run prints its seed)
    python -m edge.behaviour_sim --seed 42 --part timeline --minutes 60
    python -m edge.behaviour_sim --part checks --seeds 300
    python -m edge.behaviour_sim --part table
    python -m edge.behaviour_sim --refill-start 20      try another refill start level

Real edge code: controller, interlocks, Mega link and protocol, BLE decoding, tank rules (wired up the
way `edge.main --sensors ble` does it). Simulated: the Mega, both ESP32 nodes (always on, one reading
every 2 s) and the plant. "Lost" = a sensor that sends "no valid reading"; "stuck" = it repeats a value.

The checks look at the simulated Mega's own list of output changes and at the values the nodes sent,
not at what the controller believes. Serial replies are instant here, so real times are a little longer.

Isolated like edge.soil_sim: no network, database file, serial port or BLE.
"""

import argparse
import logging
import math
import os
import random
import sys
import time
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import replace

from edge.soil_sim import MemoryStorage, lock_down   # first: it blanks the cloud settings
from edge import ble_protocol as bp
from edge.ble_config import BleConfig, TankCal
from edge.ble_sensors import install
from edge.main import ZONES, Controller, Settings
from edge.mega_link import OUTPUTS, PUMPS, MegaLink
from edge.mega_sim import FakeClock, SimulatedMega, World

DRY, WET = 30.0, 55.0                 # cloud thresholds, both zones
EMPTY, RESUME, STALE_S = 15.0, 25.0, 60.0
REFILL_START = 20.0                   # as the code's own default (decided 2026-12-25)
STOP_HOLD_S = 900.0                   # no automatic watering or refill this long after a stop_all
SOIL = tuple(s for z in ZONES for s in z.sensors)
TANKS = ("water", "fert")
SOURCE = {"SV1": "water", "SV2": "fert"}
EPS = 1e-6


class Bench:
    """Plant, Mega, two nodes and the Pi on one virtual clock."""

    def __init__(self, soil, tanks, refill_start=REFILL_START, bench=False, speed=20.0, seed=0, show=False,
                 dry_rate=0.3):
        self.show = show
        self.rng = random.Random(seed)
        self.clock = FakeClock()
        self.t0 = self.clock.now()
        self.mega = SimulatedMega(self.clock)
        self.world = World(self.clock, self.mega, {s: z.valve for z in ZONES for s in z.sensors}, speed=speed,
                           seed=seed, moisture=dict(zip(SOIL, soil)), tanks=dict(zip(TANKS, tanks)),
                           tank_litres={"water": 600.0, "fert": 300.0}, dry_pct_per_min=dry_rate)
        cfg = BleConfig()
        self.cfg = replace(cfg, tanks={t: TankCal(empty_mm=300, full_mm=60) for t in TANKS},
                           refill=replace(cfg.refill, start_at_pct=refill_start))
        self.storage = MemoryStorage(self._pi_event)
        self.lines, self.events = [], []
        self.pi = Controller(MegaLink(lambda: self.mega, clock=self.clock), self.world.read_sensors,
                             self.storage, clock=self.clock, settings=Settings(print_s=1e9, flow_check=not bench),
                             wall_time=self.clock.now)
        self.pi._next_print = math.inf
        self.pi.apply_thresholds({"1": (DRY, WET), "2": (DRY, WET)}, "simulation")
        self.cache, _, _ = install(self.pi, self.cfg)

        self.lost, self.stuck = {}, {}       # channel -> until; channel -> (until, value)
        self.sent = {}                       # channel -> (percent, time) last valid value sent
        self.usable = dict.fromkeys(TANKS, False)    # our own copy of the 15 / 25 % rule
        self._seq, self._next_advert = 0, self.t0
        self._seen = 0
        self.on = {}                         # output -> time it went on, replayed from the Mega
        self.pump_off_at = self.valve_on_at = -math.inf
        self.changes = []                    # (time, output, on)
        self.faults = []                     # (time, check, detail)
        self.notes = {}                      # observation -> list of times
        self.stops = []                      # stop_all commands still being checked
        self.stopped_at = -math.inf          # last stop_all that had something to stop
        self.last_stop = -math.inf           # last stop_all, whatever was running
        self.run_asked = False               # an accepted water_zone whose P1 start is still to come
        self.auto_starts = self.auto_refills = 0
        self.refill_asked = False            # this very command asks for P2
        self.manual_until = {}               # valve -> when its manual time is up
        self.p1_runs = 0
        self._p1_age = 0.0
        self.oldest_level = 0.0
        self._why, self._last_values = None, -math.inf
        self._flags = set()

    # ---------------------------------------------------------------- timeline
    def at(self, t=None):
        s = (self.clock.now() if t is None else t) - self.t0
        return f"{int(s // 60):02d}:{s % 60:04.1f}"

    def say(self, who, text, t=None):
        if self.show:
            print(f"{self.at(t)}  {who:<6} {text}")

    def values(self):
        """What the Pi can know now: last valid value of each sensor, or lost."""
        def one(ch):
            pct, at = self.sent.get(ch, (None, -math.inf))
            if self.clock.now() - at > STALE_S:
                return "lost"
            return f"{pct:.0f}%" + ("?" if ch in self.lost else "=" if ch in self.stuck else "")
        zones = []
        for z in ZONES:
            m = self.pi._moisture(z)
            zones.append(f"zone {z.name} {'--' if m is None else f'{m:.0f}%'} ({' '.join(one(s) for s in z.sensors)})")
        return ", ".join(zones) + " | " + ", ".join(f"{t} tank {one(t)}" for t in TANKS)

    def say_values(self, every=0.0):
        if self.show and self.clock.now() - self._last_values >= every - EPS:
            self._last_values = self.clock.now()
            self.say("VALUES", self.values())

    def _pi_event(self, severity, message):
        self.events.append((self.clock.now(), message))
        if message.startswith("Controller stopped"):
            self._outputs()                   # show the switching before the closing message
        if message.startswith("LOCKOUT"):
            self.note("lockout: " + message[9:].split(" (")[0])
        if ": dry (" in message and self.clock.now() - self.stopped_at <= 10:
            self.note("an automatic run starts within 10 s of a stop_all that had stopped something (dry zone)")
        if "stopping - max run time" in message:
            self.note("an automatic run never reached 55 % and ran the full 10 minutes")
        if message.startswith(("Zone", "P2 refill ON")):
            self.say_values(every=0.1)
        self.say("PI", ("" if severity == "info" else severity.upper() + ": ") + message)

    def why_idle(self):
        """Why the Pi is not watering, in the order _decide() looks at it."""
        pi = self.pi
        blocked = pi._inhibit(None)
        if blocked:
            return "no watering: " + blocked.split(" (")[0].split("(now")[0]
        if pi.stop_hold_until is not None:
            return "no automatic watering: held for 15 min after Stop"
        if pi.manual:
            return "no automatic watering: manual outputs are on"
        if pi.refill.running:
            return "no automatic watering: the refill goes first"
        out = []
        for z in ZONES:
            m = pi._moisture(z)
            if m is None:
                out.append(f"zone {z.name} has no reading")
            elif m >= DRY:
                out.append(f"zone {z.name} is not below 30 %")
            else:
                out.append(f"zone {z.name} is dry but rests 15 min after its last run")
        return "no watering: " + ", ".join(out)

    def note(self, what, t=None):
        self.notes.setdefault(what, []).append(self.clock.now() if t is None else t)

    def once(self, key, active, what):
        """Note `what` when a condition starts, not on every tick it lasts."""
        if active and key not in self._flags:
            self._flags.add(key)
            self.note(what)
        elif not active:
            self._flags.discard(key)

    def fault(self, check, detail, t=None):
        t = self.clock.now() if t is None else t
        self.faults.append((t, check, detail))
        self.say("FAULT", f"{check}: {detail}", t)

    # ------------------------------------------------------------------- nodes
    def advertise(self):
        now = self.clock.now()
        if now < self._next_advert - EPS:
            return
        self._next_advert = now + 2.0
        self._seq += 1
        self.world.step()
        for ch in [c for c, until in self.lost.items() if now >= until]:
            del self.lost[ch]
            self.say("SENSOR", f"{ch} reports again")
        for ch in [c for c, (until, _) in self.stuck.items() if now >= until]:
            del self.stuck[ch]
            self.say("SENSOR", f"{ch} is no longer stuck")
        raw = {}
        for ch in SOIL + TANKS:
            if ch in self.lost:
                raw[ch] = None
                continue
            pct = self.world.moisture[ch] if ch in SOIL else self.world.tanks[ch]
            if ch in self.stuck:
                pct = self.stuck[ch][1]
            elif ch in SOIL:
                pct = min(100.0, max(0.0, pct + self.rng.uniform(-0.3, 0.3)))
            if ch in SOIL:
                raw[ch] = round(2900 - pct * 16)              # dry 2900, wet 1300
                self.sent[ch] = (round((2900 - raw[ch]) / 16, 1), now)
            else:
                raw[ch] = round(300 - pct * 2.4)              # empty 300 mm, full 60 mm
                self.sent[ch] = (round((300 - raw[ch]) / 2.4, 1), now)
        self.cache.feed(bp.encode(1, "soil", self._seq, *(raw[s] for s in SOIL)))
        self.cache.feed(bp.encode(3, "tanks", self._seq, *(raw[t] for t in TANKS)))

    def level(self, tank):
        pct, at = self.sent.get(tank, (None, -math.inf))
        return None if self.clock.now() - at > STALE_S else pct

    def _own_tank_rule(self):
        for tank in TANKS:
            pct = self.level(tank)
            self.usable[tank] = pct is not None and (pct >= EMPTY if self.usable[tank] else pct > RESUME)

    # ---------------------------------------------------------------- commands
    def command(self, ctype, **args):
        self.say_values(every=0.1)
        self.say("APP", f"{ctype} " + " ".join(f"{k}={v}" for k, v in args.items()))
        if ctype == "stop_all" and (self.on or self.pi.phase in ("opening", "running")):
            self.stopped_at = self.clock.now()
        if not self.on:
            self.stops = []      # all off before this new command: what it switches on is not the stop's fault
        if ctype == "stop_all":
            self.last_stop, self.run_asked = self.clock.now(), False
        self.refill_asked = ctype == "refill_tank" or (args.get("actuator") == "P2" and args["on"])
        future = Future()
        self.pi._commands.put(({"id": 1, "type": ctype, "args": args}, future))
        asked = self.clock.now()
        self.step(sleep=False)
        self.refill_asked = False
        result, detail = future.result(0)
        self.say("PI", f"answer: {result} - {detail}", asked)
        if ctype == "stop_all":
            self.stops.append(asked)
        name = args.get("actuator")
        if ctype == "set_actuator" and result == "done" and name not in PUMPS:
            if args["on"]:
                self.manual_until[name] = asked + args["duration_s"]
            elif name in self.on:
                self.manual_until[name] = asked
        if ctype == "set_actuator" and name == "P2" and not args["on"] and result == "done" and "P2" in self.on:
            self.note('"P2 off" was answered "done" but P2 kept running (a refill was active)', asked)
        if ctype == "water_zone" and result == "done":
            self.run_asked = True
            z = self.pi.zones[str(args["zone_id"])]
            if self.pi._moisture(z) is None:
                self.note("a commanded run started in a zone with no working soil sensor", asked)
        self.clock.sleep(self.pi.s.tick_s)
        return result, detail

    # -------------------------------------------------------------------- time
    def step(self, sleep=True):
        self.advertise()
        self._own_tank_rule()
        self.pi.tick()
        self._outputs()
        self._after_tick()
        if sleep:
            self.clock.sleep(self.pi.s.tick_s)

    def run(self, seconds, until=None):
        end = self.clock.now() + seconds
        while self.clock.now() < end - EPS:
            self.step()
            if until and until():
                return True
        return False

    def _outputs(self):
        """Replay the Mega's output changes one by one and check the state after each."""
        new, self._seen = self.mega.transitions[self._seen:], len(self.mega.transitions)
        for t, name, on in new:
            self.changes.append((t, name, on))
            if not on and name not in PUMPS and (any(p in self.on for p in PUMPS)
                                                 or t - self.pump_off_at < 1.0 - EPS):
                self.fault("pumps off before valves", f"{name} closed {t - self.pump_off_at:.1f} s after a pump stop", t)
            if on:
                self.on[name] = t
                if name not in PUMPS:
                    self.valve_on_at = t
            else:
                self.on.pop(name, None)
                if name in PUMPS:
                    self.pump_off_at = t
            if name == "P1" and on:
                self.p1_runs += 1
                self.auto_starts += not self.run_asked
                if not self.run_asked and t - self.last_stop < STOP_HOLD_S - EPS:
                    self.fault("no automatic watering for 15 min after stop_all",
                               f"P1 on {t - self.last_stop:.0f} s after it, nobody asked", t)
                self.run_asked = False
                if t - self.valve_on_at < 3.0 - EPS:
                    self.fault("P1 at least 3 s after the valves", f"{t - self.valve_on_at:.1f} s", t)
            if name == "P2" and on and not self.refill_asked:
                self.auto_refills += 1
                if t - self.last_stop < STOP_HOLD_S - EPS:
                    self.fault("no automatic refill for 15 min after stop_all",
                               f"P2 on {t - self.last_stop:.0f} s after it, nobody asked", t)
            self._path_check(t)
            if not self.on:
                self.stops = [s for s in self.stops if t - s > 3.0]
            state = " ".join(o for o in OUTPUTS if o in self.on) or "all off"
            self.say("SWITCH", f"{name:<3} {'ON ' if on else 'OFF'}   now on: {state}", t)

    def _path_check(self, t):
        if "SV1" in self.on and "SV2" in self.on:
            self.fault("SV1 and SV2 never both open", "both open", t)
        if "P1" in self.on:
            if not ("SV3" in self.on or "SV4" in self.on) or not ("SV1" in self.on or "SV2" in self.on):
                self.fault("P1 only with a zone and a source valve", "on now: " + " ".join(self.on), t)
            for valve, tank in SOURCE.items():
                if valve in self.on and not self.usable[tank]:
                    self.fault("no run from an empty or missing tank", f"P1 on, {tank} tank at {self.level(tank)}", t)

    def _after_tick(self):
        now, pi = self.clock.now(), self.pi
        self._path_check(now)
        if pi.phase == "idle":
            self.run_asked = False
        if not self.on:
            self.stops = []
        for asked in [s for s in self.stops if now - s > 3.0]:
            self.stops.remove(asked)
            again = any(asked - EPS <= t and ": dry (" in m for t, m in self.events)
            self.fault("stop_all turns everything off", f"on 3 s later: {' '.join(self.on)}"
                       + (" (the Pi started a new automatic run at once: dry zone)" if again else ""), asked)

        if "P1" in self.on:
            tank = next((t for v, t in SOURCE.items() if v in self.on), None)
            if tank in self.sent:
                self.oldest_level = max(self.oldest_level, now - self.sent[tank][1])
        water = self.level("water")
        self.once("over", "P2" in self.on and "P2" in pi.manual and water is not None and water >= pi.refill.rule.stop_at_pct,
                  "P2 switched on by hand keeps pumping past the automatic stop level (only its time limit stops it)")
        band = (pi.phase == "idle" and not pi.lockout and not pi.refill.running and water is not None
                and not self.usable["water"] and pi.refill.rule.start_at_pct < water <= RESUME)
        self.once("band", band, "water tank blocked (not yet above 25 %) and no refill starts (above its start level)")
        for valve, until in list(self.manual_until.items()):
            if valve not in self.on or valve in pi._path_valves():
                del self.manual_until[valve]
            elif now - until > 3.0:
                del self.manual_until[valve]
                self.note("a manual valve stayed open after its time was up, because P2 was running")

        if self.show:
            why = self.why_idle() if pi.phase == "idle" else None
            if why and why != self._why:
                self.say("PI", why)
            self._why = why
            self.say_values(every=60.0)


# --------------------------------------------------------------------------
# Random run
# --------------------------------------------------------------------------
def random_run(seed, minutes, refill_start=REFILL_START, show=False):
    """Everything below comes from `seed`, so the same seed gives the same run."""
    rng = random.Random(seed)
    zone = [rng.uniform(15, 65) for _ in ZONES]
    b = Bench([z + rng.uniform(-4, 4) for z in zone for _ in range(2)], [rng.uniform(3, 100) for _ in TANKS],
              refill_start=refill_start, speed=rng.uniform(8, 25), seed=seed, show=show)
    end = b.t0 + minutes * 60
    next_sensor, next_command = b.t0 + rng.expovariate(1 / 60), b.t0 + 5 + rng.expovariate(1 / 60)
    reset_at = None
    while b.clock.now() < end:
        now = b.clock.now()
        if now >= next_sensor:
            next_sensor = now + rng.expovariate(1 / 75)
            _random_sensor_event(b, rng, now)
        if b.pi.lockout and reset_at is None:
            reset_at = now + rng.uniform(30, 120)
        if reset_at is not None and now >= reset_at:
            reset_at = None
            b.command("reset_lockout")
        elif now >= next_command:
            next_command = now + rng.expovariate(1 / 80)
            _random_command(b, rng)
        else:
            b.step()
    b.say("END", "Pi stops normally")
    b.pi.shutdown()
    b._outputs()
    if b.on:
        b.fault("stop_all turns everything off", "outputs still on after a normal Pi stop")
    return b


def _random_sensor_event(b, rng, now):
    kind = rng.choices(("lost", "stuck", "new"), (3, 2, 4))[0]
    ch = rng.choice(SOIL + TANKS)
    if kind == "lost":
        seconds = rng.choice((rng.uniform(4, 50), rng.uniform(65, 240)))
        b.lost[ch] = now + seconds
        b.say("SENSOR", f"{ch} sends no valid reading for {seconds:.0f} s")
    elif kind == "stuck":
        pct = b.world.moisture[ch] if ch in SOIL else b.world.tanks[ch]
        seconds = rng.uniform(60, 600)
        b.stuck[ch] = (now + seconds, pct)
        b.say("SENSOR", f"{ch} is stuck at {pct:.0f}% for {seconds:.0f} s")
    elif ch in SOIL:
        z = next(z for z in ZONES if ch in z.sensors)
        pct = rng.uniform(10, 75)
        for s in z.sensors:
            b.world.moisture[s] = min(100.0, max(0.0, pct + rng.uniform(-4, 4)))
        b.say("SENSOR", f"zone {z.name} soil is now about {pct:.0f}%")
    else:
        b.world.tanks[ch] = rng.uniform(3, 100)
        b.say("SENSOR", f"{ch} tank is now {b.world.tanks[ch]:.0f}%")


def _random_command(b, rng):
    kind = rng.choices(("water", "fert", "valve", "off", "refill", "stop"), (3, 3, 4, 1, 2, 3))[0]
    if kind in ("water", "fert"):
        b.command("water_zone", zone_id=rng.choice((1, 2)), source=kind, duration_s=rng.randint(10, 180))
    elif kind == "valve":
        for name in rng.sample(("SV1", "SV2", "SV3", "SV4", "P2"), rng.choice((1, 1, 2, 3))):
            b.command("set_actuator", actuator=name, on=True, duration_s=rng.randint(5, 120))
    elif kind == "off":
        b.command("set_actuator", actuator=rng.choice(sorted(b.on) or ["SV1"]), on=False)
    elif kind == "refill":
        b.command("refill_tank", duration_s=rng.randint(10, 300))
    else:
        b.command("stop_all")


CHECKS = ("SV1 and SV2 never both open", "P1 only with a zone and a source valve",
          "pumps off before valves", "no run from an empty or missing tank",
          "stop_all turns everything off", "no automatic watering for 15 min after stop_all",
          "no automatic refill for 15 min after stop_all", "P1 at least 3 s after the valves")


def _summary(args):
    logging.disable(logging.CRITICAL)
    seed, minutes, refill_start = args
    b = random_run(seed, minutes, refill_start)
    stops = sum(1 for _, m in b.events if "stop_all" in m)
    return {"seed": seed, "faults": [(b.at(t), c, d) for t, c, d in b.faults], "p1": b.p1_runs, "auto": b.auto_starts, "auto_p2": b.auto_refills,
            "changes": len(b.changes), "used": {n for _, n, _ in b.changes}, "stops": stops,
            "fert": sum(1 for _, n, on in b.changes if n == "SV2" and on),
            "p2": sum(1 for _, n, on in b.changes if n == "P2" and on),
            "notes": {k: [b.at(t) for t in v] for k, v in b.notes.items()}, "oldest": b.oldest_level}


def _polite():
    if hasattr(os, "nice"):
        os.nice(10)                          # on the Pi: rayye-edge always goes first


def _worker():
    _polite()
    lock_down()


def many_runs(first, seeds, minutes, refill_start=REFILL_START):
    jobs = [(first + i, minutes, refill_start) for i in range(seeds)]
    with ProcessPoolExecutor(initializer=_worker) as pool:
        return list(pool.map(_summary, jobs, chunksize=4))


def print_checks(results, first, minutes, refill_start=REFILL_START):
    seeds = len(results)
    print(f"\n=== 2. Checks: {seeds} random runs of {minutes:g} min (seeds {first} to {first + seeds - 1}), "
          f"refill start {refill_start:g} %")
    total = lambda key: sum(r[key] for r in results)
    print(f"    {total('p1')} P1 starts ({total('auto')} automatic), {total('p2')} P2 starts ({total('auto_p2')} automatic), {total('fert')} openings of SV2, "
          f"{total('stops')} runs or refills ended by stop_all, {total('changes')} output changes")
    for check in CHECKS:
        bad = [(r["seed"], f) for r in results for f in r["faults"] if f[1] == check]
        print(f"    {'FAIL' if bad else 'PASS'}  {check}")
        for seed, (t, _, detail) in bad[:3]:
            print(f"            seed {seed} at {t}: {detail}   (--seed {seed} --part timeline --minutes {minutes:g})")
    print(f"    Oldest tank reading while P1 ran: {max(r['oldest'] for r in results):.0f} s (allowed: {STALE_S:.0f} s)")

    print("\n    Seen on the way (not a failed check, but good to know):")
    notes = {}
    for r in results:
        for what, times in r["notes"].items():
            n = notes.setdefault(what, [0, 0, r["seed"], times[0]])
            n[0] += len(times)
            n[1] += 1
    for what, (count, runs, seed, t) in sorted(notes.items(), key=lambda kv: -kv[1][0]):
        print(f"    {count:>5} x in {runs:>3} runs  {what}  [seed {seed} at {t}]")
    return not any(r["faults"] for r in results)


# --------------------------------------------------------------------------
# Bench table: the actions to try on the real hardware, in order
# --------------------------------------------------------------------------
class Table:
    """Runs each action in the simulation; the "expect" column is what the outputs did there."""

    def __init__(self):
        self.rows = []

    def row(self, b, action, start, want, note=""):
        """want: the output changes this action must give, e.g. "+SV1 +SV3 +P1 -P1"."""
        got = [(t, n, on) for t, n, on in b.changes if t >= start - EPS]
        text = " ".join(("+" if on else "-") + n for _, n, on in got)
        groups = []
        for t, n, on in got:
            word = f"{n} {'on' if on else 'off'}"
            if groups and abs(groups[-1][0] - t) < 0.15 and groups[-1][1][-1].split()[-1] == word.split()[-1]:
                groups[-1][1].append(word)
            else:
                groups.append((t, [word]))
        seen = ", ".join(f"{t - start:.0f} s {' + '.join(w)}" for t, w in groups) or "nothing switches"
        self.rows.append((action, seen, note, sorted(text.split()) == sorted(want.split()), text))


def bench_table(refill_start=REFILL_START, show=False):
    """Pumps unpowered (no flow, tank levels do not move by themselves), RAYYE_ARGS with --bench."""
    def make(bench):
        b = Bench([60, 60, 60, 60], [70, 70], refill_start=refill_start, bench=bench, speed=1.0, show=show,
                  dry_rate=0.0)
        b.world.pipe_blocked = True
        b.world.refill_lpm = 0.0
        b.run(10)
        return b

    def soil(zone, pct):
        for s in ZONES[zone - 1].sensors:
            b.world.moisture[s] = pct

    def tick_of_advert():
        b.run(4, until=lambda: b.clock.now() >= b._next_advert - EPS)
        return b.clock.now()

    table = Table()
    b = make(bench=True)

    t = tick_of_advert()
    b.run(60)
    table.row(b, "Wet zones: all 4 soil sensors in wet soil or water, both tanks above 25 %", t, "",
              "watch for 1 min; thresholds 30 / 55 %")

    t = b.clock.now()
    b.command("refill_tank", duration_s=30)
    b.run(40)
    table.row(b, "Refill: app, Refill tank, 30 s (tank between 25 % and 80 %)", t, "+P2 -P2", "no valve moves; refused if --no-refill is set")

    t = b.clock.now()
    b.command("water_zone", zone_id=2, source="fert", duration_s=60)
    b.run(80)
    table.row(b, "Fertigation: app, Fertigate zone 2 (60 s)", t, "+SV2 +SV4 +P1 -P1 -SV2 -SV4", "SV1 must stay off; this ignores the soil reading")

    t = tick_of_advert()
    soil(1, 5)
    b.run(30)
    soil(1, 70)
    b.run(30)
    table.row(b, "Dry zone: take both zone 1 sensors out to dry air; after 30 s put them back in water", t,
              "+SV1 +SV3 +P1 -P1 -SV1 -SV3", "zone 1 then rests 15 min")

    soil(2, 5)
    b.run(20)
    t = tick_of_advert()
    for s in ZONES[1].sensors:
        b.lost[s] = math.inf
    b.run(90)
    table.row(b, "Lost sensor: zone 2 sensors to dry air, wait for P1, then switch the soil ESP off", t,
              "-P1 -SV1 -SV4", "times count from ESP off")
    b.lost.clear()
    soil(2, 60)
    b.run(10)

    b.command("water_zone", zone_id=1, source="water", duration_s=120)
    b.run(20)
    t = tick_of_advert()
    b.world.tanks["water"] = 10.0
    b.run(30)
    b.world.tanks["water"] = 95.0
    b.run(30)
    table.row(b, "Empty tank: app, water zone 1; during the run move the water probe to read below 15 %, "
              "after 30 s back to above 80 %", t, "-P1 -SV1 -SV3 +P2 -P2", f"P2 starts at {refill_start:g} % or less and stops at 80 %; not with --no-refill, "
              "and not within 15 min after a Stop")

    b.command("water_zone", zone_id=1, source="water", duration_s=60)
    b.run(20)
    t = b.clock.now()
    b.command("stop_all")
    b.run(60)
    table.row(b, "Stop: app, water zone 1, press Stop after about 20 s (zone still wet)", t, "-P1 -SV1 -SV3",
              "times count from Stop; no automatic watering or refill for 15 min after it, "
              "also with a dry zone or a low tank (the app still works)")

    b = make(bench=False)
    t = b.clock.now()
    b.command("water_zone", zone_id=1, source="water", duration_s=60)
    b.run(30)
    table.row(b, "Dry-run protection: remove --bench, restart the service, pumps still unpowered; app, water zone 1", t,
              "+SV1 +SV3 +P1 -P1 -SV1 -SV3", "ends in a lockout; clear it with Reset lockout")
    return table


def print_table(table):
    print("\n=== 3. What to expect on the real hardware (pumps UNPOWERED, listen to the relays)")
    print("    Times are from the action, as the simulation gave them. From the app add up to about 5 s;")
    print("    a sensor change can take a few seconds to arrive.\n")
    for i, (action, seen, note, ok, text) in enumerate(table.rows, 1):
        print(f"    {i}. {action}\n         expect: {seen}\n         note:   {note}"
              + ("" if ok else f"\n         UNEXPECTED in the simulation: {text or 'nothing'}"))
    return all(ok for *_, ok, _ in table.rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Actuator behaviour on random sensor values (offline, virtual time)")
    parser.add_argument("--seed", type=int, help="repeat a run (default: a new random seed)")
    parser.add_argument("--seeds", type=int, default=100, help="how many random runs to check (default 100)")
    parser.add_argument("--minutes", type=float, default=30, help="simulated minutes per run (default 30)")
    parser.add_argument("--refill-start", type=float, default=REFILL_START, help="water tank %% that starts P2 (default 20)")
    parser.add_argument("--part", choices=("all", "timeline", "checks", "table"), default="all")
    args = parser.parse_args(argv)
    seed = random.SystemRandom().randrange(100_000) if args.seed is None else args.seed
    logging.disable(logging.CRITICAL)
    started, ok = time.perf_counter(), True
    print(f"SIMULATION ONLY (no hardware, no cloud).  SEED {seed}  (repeat with --seed {seed})")
    print(f"Water below {DRY:g} %, stop at {WET:g} %. Tank empty below {EMPTY:g} %, usable again above {RESUME:g} %. "
          f"Refill starts at {args.refill_start:g} %.")
    results = None
    if args.part in ("all", "checks"):       # first: worker processes need what lock_down() refuses
        print(f"Working on {args.seeds} random runs ...", flush=True)
        results = many_runs(seed, args.seeds, args.minutes, args.refill_start)
    _polite()
    lock_down()
    if args.part in ("all", "timeline"):
        print(f"\n=== 1. Timeline, seed {seed}, {args.minutes:g} min   "
              "(sensor marks: ? = no valid reading now, last value shown; = stuck; lost = over 60 s old)")
        b = random_run(seed, args.minutes, args.refill_start, show=True)
        ok = not b.faults
    if results:
        ok = print_checks(results, seed, args.minutes, args.refill_start) and ok
    if args.part in ("all", "table"):
        ok = print_table(bench_table(args.refill_start)) and ok
    print(f"\n{'ALL CHECKS PASS' if ok else 'SOME CHECKS FAILED'}  ({time.perf_counter() - started:.0f} s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
