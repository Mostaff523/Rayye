"""Simulation of tank readings on demand, in fast virtual time.

    python -m edge.tank_sim                      all cases, with the timeline and PASS / FAIL
    python -m edge.tank_sim --list               the cases
    python -m edge.tank_sim --case zone          one case (repeat --case for more)
    python -m edge.tank_sim --quiet              results only
    python -m edge.tank_sim --period 120         another idle rhythm than 300 s

Needs no ESP32, Mega, BLE or cloud. The controller, interlocks, Mega link, BLE decoding, tank rules
and the on-demand rules (edge/tank_demand.py) are the real edge code; simulated are the tanks node,
the radio, the Mega and the plant. See the README, "Tank readings on demand".

Isolation is the one of edge.soil_sim: blank cloud settings, database in memory, and lock_down()
makes Python itself refuse network connections, database files, serial and BLE.
"""

import argparse
import logging
import os
import random
import sys
import time

from edge.soil_sim import Bench as SoilBench, MemoryStorage, lock_down   # first: blanks the cloud settings
from edge import ble_protocol as bp
from edge.ble_config import BleConfig, TankCal
from edge.main import ZONES, Settings
from edge.mega_link import PUMPS, MegaLink
from edge.mega_sim import FakeClock, SimulatedMega, World
from edge.tank_demand import TankSettings, build_controller, decode_request, encode_answer, encode_request
from edge.tank_rules import RefillRule

NODE = 3
NORMAL_LOSS = 0.30       # ASSUMED share of single packets lost, both ways; not measured on the real radio
RADIO_DELAY_S = 0.3      # ASSUMED request -> node; tomorrow's radio test measures it
PERIOD_S = TankSettings.period_s


# --------------------------------------------------------------------------
# The node, as the firmware should behave
# --------------------------------------------------------------------------
class SimTankNode:
    BOOT_S = 1.5              # power on -> listening (ASSUMED)
    READ_S = 0.4              # one reading of both tanks (ASSUMED: 3 pings each; today's 5 take over 0.6 s)
    ON_AIR_S = 5.0            # an unrequested reading is repeated this long, then the node only listens

    def __init__(self, bench):
        self.b = bench
        self.s = bench.tank
        self.state = "off"            # off | booting | on | dead
        self.broken = ()              # tanks whose sensor reports "invalid"
        self.reads = 0
        self.live_s = 0.0
        self.starts = []              # start time of every reading
        self.power_on("power on")

    def power_on(self, why):
        now = self.b.clock.now()
        self.state, self.ready_at = "booting", now + self.BOOT_S
        self.seq = self.b.rng.getrandbits(16)      # random start: 0 again could look like a repeat
        self.number, self.lease_until = 0, None
        self.next_read = self.ready_at
        self.reading = None                        # (done at, start, number, mm) while measuring
        self.payload, self.air_until = None, now
        self.b.say("NODE", why)

    @property
    def live(self):
        return self.lease_until is not None

    @property
    def busy(self):
        return self.state == "booting" or (self.state == "on" and (
            self.live or self.reading is not None or self.b.clock.now() < self.air_until))

    def die(self):
        self.state = "dead"
        self.b.say("NODE", "goes silent (fault)")

    def hear(self, payload):
        number = decode_request(payload, NODE)
        if self.state != "on" or number is None:
            return
        now = self.b.clock.now()
        if not self.live:
            self.b.say("NODE", f"heard request {number} -> a reading every {self.s.live_s:g} s")
            self.live_since = now
        if not self.live or number != self.number:
            self.next_read = now                   # answer at once
        self.number, self.lease_until = number, now + self.s.lease_s

    def step(self):
        now = self.b.clock.now()
        if self.state == "booting" and now >= self.ready_at:
            self.state = "on"
        if self.state != "on":
            return
        if self.live and now >= self.lease_until:
            self.live_s += now - self.live_since
            self.lease_until, self.number = None, 0
            self.next_read = max(self.starts[-1] + self.s.period_s, now)
            self.b.say("NODE", f"no request for {self.s.lease_s:g} s -> back to one reading every "
                               f"{self.s.period_s:g} s")
        if self.reading and now >= self.reading[0]:
            _, start, number, mm = self.reading
            self.reading = None
            self.seq += 1
            self.payload, self.sample = encode_answer(NODE, self.seq, number, *mm), (start, number)
            self.air_until = now + self.ON_AIR_S
        if self.reading is None and now >= self.next_read:
            self.reading = (now + self.READ_S, now, self.number, self._measure())
            self.starts.append(now)
            self.reads += 1
            # From the planned time, not from now: keeps the average at 0.5 s despite the 0.2 s tick.
            self.next_read = max(self.next_read + self.s.live_s, now) if self.live else now + self.s.period_s
            if not self.live:
                self.b.say("NODE", "own reading: " + self.b.levels())
        if self.payload and now < self.air_until:
            self.b.uplink(self.payload, "tanks", self.sample)

    def _measure(self):
        out = []
        for tank, cal in self.b.cfg.tanks.items():
            mm = cal.empty_mm - self.b.world.tanks[tank] / 100 * (cal.empty_mm - cal.full_mm)
            out.append(None if tank in self.broken else round(mm + self.b.rng.uniform(-1, 1)))
        return out


class Bench(SoilBench):
    """Plant + Mega + tanks node + radio + Pi on one virtual clock.
    Timeline, commands and checks come from the soil simulation's bench."""

    def __init__(self, title, show=True, water=60.0, fert=60.0, moisture=50.0, litres=25.0,
                 dry_per_min=0.0, radio_seed=7):
        self.show = show
        self.clock = FakeClock()
        self.t0 = self.clock.now()
        self.rng = random.Random(7)
        self._radio = random.Random(radio_seed)
        self.tank = TankSettings(period_s=PERIOD_S)
        # Decided 2026-12-23: 0 % = 300 mm, 100 % = 60 mm, refill starts at 20 %.
        self.cfg = BleConfig(tanks={t: TankCal(300, 60) for t in ("water", "fert")},
                             refill=RefillRule(start_at_pct=20.0))
        self.lines, self._quiet, self.checks, self.pi_events = [], [], [], []
        if show:
            print(f"\n=== {title}")
        self.mega = SimulatedMega(self.clock)
        self.world = World(self.clock, self.mega, {s: z.valve for z in ZONES for s in z.sensors}, seed=1,
                           moisture={s: moisture for z in ZONES for s in z.sensors},
                           tanks={"water": water, "fert": fert},
                           tank_litres={"water": litres, "fert": litres}, dry_pct_per_min=dry_per_min)
        self.leak = 0.0                 # % of the water tank lost per minute
        self.loss = 0.0                 # chance that one request packet is lost
        self.advert_loss = 0.0          # chance that the Pi misses one advert packet
        self.deaf_until = 0.0           # the Pi hears nothing from the tanks node before this time
        self._air = []                  # (arrival time, request payload)
        self._soil_next, self._soil_seq, self._soil = self.t0, 0, None
        self.requests = []              # (time, number) of every NEW request
        self.sent = 0
        self.heard = []                 # tank readings the Pi got: (arrival, start of the reading, number)
        self.pump_runs = {p: [] for p in PUMPS}      # [on, off] times
        self._stopped = {p: self.t0 for p in PUMPS}  # last OFF (a rebooting Mega logs none: same job)
        self.start_faults = []
        self.lowest = 100.0             # lowest water level so far
        self.oldest = 0.0               # oldest tank reading while a pump ran
        self._seen = 0
        self.storage = MemoryStorage(self._pi_event)
        self.pi = None
        self.node = SimTankNode(self)
        self.start_pi()

    # ---------------------------------------------------------------- helpers
    def levels(self):
        return ", ".join(f"{t} {v:.0f}%" for t, v in self.world.tanks.items())

    def runs(self, pump):
        return self.pump_runs[pump]

    def on(self, pump):
        return self.mega.outputs[pump]

    def reads_since(self, t):
        return [s for s in self.node.starts if s >= t]

    def idle_gap(self, seconds):
        """Run on; the gaps between the starts of the node's readings meanwhile."""
        self.run(12)                    # let the fast rhythm end
        last = self.node.starts[-1]
        self.run(seconds)
        starts = self.reads_since(last)
        return [b - a for a, b in zip(starts, starts[1:])]

    # ------------------------------------------------------------------ the Pi
    def start_pi(self):
        link = MegaLink(lambda: self.mega, clock=self.clock)
        self.pi = build_controller(link, self.world.read_sensors, self.storage, self._send, self.cfg, self.clock,
                                   Settings(print_s=1e9), self.tank, wall_time=lambda: self.clock.now())
        self.pi._next_print = float("inf")     # the timeline replaces the status line

    # ------------------------------------------------------------------ radio
    def _send(self, number):
        self.sent += 1
        if not self.requests or self.requests[-1][1] != number:
            self.requests.append((self.clock.now(), number))
        if self._radio.random() >= self.loss:
            self._air.append((self.clock.now() + RADIO_DELAY_S, encode_request(NODE, number)))

    def uplink(self, payload, role, sample=None):
        """One advert packet per tick: 2-3 per reading in the fast rhythm. The real node repeats its
        advert every 100-200 ms."""
        if self.pi is None or (self.advert_loss and self._radio.random() < self.advert_loss):
            return
        if role == "tanks" and self.clock.now() < self.deaf_until:
            return
        if self.pi.tank.feed(payload) and sample:
            self.heard.append((self.clock.now(), *sample))

    def _soil_node(self):
        """As the live firmware: a new reading every 2 s."""
        now = self.clock.now()
        if now >= self._soil_next:
            self._soil_next = now + 2.0
            self._soil_seq += 1
            cal = self.cfg.soil
            self._soil = bp.encode(1, "soil", self._soil_seq, *(
                round(cal[s].dry_adc - m / 100 * (cal[s].dry_adc - cal[s].wet_adc))
                for s, m in self.world.moisture.items()))
        self.uplink(self._soil, "soil")

    # ------------------------------------------------------------------ time
    def step(self):
        before = self.clock.now()
        while self._air and self._air[0][0] <= before:
            self.node.hear(self._air.pop(0)[1])
        self.node.step()
        self._soil_node()
        if self.pi:
            self.pi.tick()
        else:
            self.mega._advance()
            self.world.step()
        for t, name, on in self.mega.transitions[self._seen:]:
            self.say("PUMP" if name in PUMPS else "VALVE", f"{name} {'ON' if on else 'OFF'}"
                     + (f" (water {self.world.tanks['water']:.0f}%)" if name == "P2" else ""))
            if name in PUMPS:
                self._pump(t, name, on)
        self._seen = len(self.mega.transitions)
        if self.pi and any(self.on(p) for p in PUMPS):
            self.oldest = max(self.oldest, self.clock.now() - self.heard[-1][0] if self.heard else 1e9)
        # Live tick (0.2 s) whenever anything happens, else 1 s steps (inside the Mega's 3 s limit).
        busy = (self.node.busy or self.mega.any_on or self.pi is None or self.pi.phase != "idle"
                or self.pi.pending or self.pi._asks or self._air)
        self.clock.sleep(0.2 if busy else 1.0)
        self.world.tanks["water"] = max(0.0, self.world.tanks["water"]
                                        - self.leak * (self.clock.now() - before) / 60)
        self.lowest = min(self.lowest, self.world.tanks["water"])

    def _pump(self, t, name, on):
        runs = self.pump_runs[name]
        if not on:
            runs[-1][1] = self._stopped[name] = t
            return
        # Judged by the bench's own log, not by the controller: a request made after this pump's last
        # stop, and a reading that STARTED after that request and is still fresh.
        asked = [r for r, _ in self.requests if self._stopped[name] <= r <= t]
        if not any(start >= min(asked, default=1e9) and arrived <= t and t - start <= self.tank.start_fresh_s + 1
                   for arrived, start, _ in self.heard):
            self.start_faults.append((name, t))
        runs.append([t, None])

    def finish(self):
        """Checks that hold in every case."""
        self.flush()
        starts = sum(len(r) for r in self.pump_runs.values())
        self.check(f"all {starts} pump starts had a fresh tank reading taken after a request", not self.start_faults)
        self.check(f"oldest tank reading while a pump ran: {self.oldest:.1f} s (limit 15 s + one tick)",
                   self.oldest <= self.tank.run_stale_s + 0.5)
        self.check("no hard interlock was ever broken", not self.world.breaches)
        self.check("no valve closed under a running pump or within 1 s of its stop", not self._valve_faults())
        self.check("no lockout", self.pi is None or not self.pi.lockout)
        return self


# --------------------------------------------------------------------------
# The cases
# --------------------------------------------------------------------------
def case_day(show=True):
    b = Bench("Normal day: 24 hours, automatic watering and refill", show, moisture=38, water=70, litres=60,
              dry_per_min=0.05)
    b.run(24 * 3600)
    p1, p2 = b.runs("P1"), b.runs("P2")
    pumped = sum(off - on for r in (p1, p2) for on, off in r if off)
    every = 24 * 3600 / b.tank.live_s
    b.check(f"watered {len(p1)} times and refilled {len(p2)} times, all automatic", p1 and p2)
    b.check(f"lowest water level all day {b.lowest:.1f} % (P1 stops below 15 %)", b.lowest > 13.5)
    b.check(f"{b.node.reads} readings instead of {every:.0f} ({b.node.reads / every:.1%}); pumps on "
            f"{pumped / 60:.0f} min, node in the fast rhythm {b.node.live_s / 60:.0f} min",
            b.node.reads < 0.2 * every)
    return b.finish()


def case_zone(show=True):
    b = Bench("Zone run requested", show, water=80)
    b.run(100)
    report = b.pi.tank_report()["water"]
    b.check(f"idle: the last level ({report['pct']:.0f}%) is {report['age_s']:.0f} s old and still shown",
            report["age_s"] > 60 and not report["stale"])
    asked = b.clock.now()
    result, detail = b.command("water_zone", zone_id=1, duration_s=60)
    b.check("accepted, waiting for a new reading, nothing opened yet",
            result == "done" and "waits for a new tank reading" in detail and not b.mega.transitions)
    b.run(20, until=lambda: b.on("P1"))
    b.check(f"P1 ON {b.runs('P1')[0][0] - asked:.1f} s after the request (3 s of it is the valve lead)",
            b.runs("P1")[0][0] - asked < 6)
    b.run(70, until=lambda: not b.on("P1"))
    on, off = b.runs("P1")[0]
    n = len([s for s in b.node.starts if on <= s < off])
    b.check(f"P1 ran its 60 s with {n} readings (one every 0.5 s = 120)", abs(off - on - 60) < 1.5 and 115 <= n <= 121)
    b.run(12)
    b.check(f"the node left the fast rhythm {b.node.starts[-1] - off:.0f} s after the pump stopped",
            not b.node.live and b.node.starts[-1] - off < 9)
    sent = b.sent
    gaps = b.idle_gap(2 * b.tank.period_s + 5)
    b.check(f"afterwards one reading every {gaps[0]:.0f} s and no requests",
            len(gaps) == 2 and all(abs(g - b.tank.period_s) <= 1.5 for g in gaps) and b.sent == sent)
    b.command("water_zone", zone_id=2, duration_s=60)
    b.command("stop_all")
    b.run(30)
    b.check("stop_all cancels a waiting run", len(b.runs("P1")) == 1 and b.pi.pending is None)
    return b.finish()


def case_refill(show=True):
    b = Bench("Refill requested (P2), and P2 as a manual output", show, water=50)
    b.run(100)
    asked = b.clock.now()
    result, detail = b.command("refill_tank", duration_s=60)
    b.check("accepted, P2 still off", result == "done" and "waits" in detail and not b.on("P2"))
    b.run(20, until=lambda: b.on("P2"))
    b.check(f"P2 ON {b.runs('P2')[0][0] - asked:.1f} s after the request", b.runs("P2")[0][0] - asked < 3)
    b.run(100, until=lambda: not b.on("P2"))
    b.check("P2 ran the 60 s asked", abs(b.runs("P2")[0][1] - b.runs("P2")[0][0] - 60) < 2)
    b.run(20)
    b.command("refill_tank", duration_s=300)
    b.run(320, until=lambda: len(b.runs("P2")) == 2 and not b.on("P2"))
    b.check(f"a long refill stops at 90 % (real level {b.world.tanks['water']:.1f} %)",
            abs(b.world.tanks["water"] - 90) < 1.5 and b.said("tank full"))
    b.run(20)
    b.command("refill_tank", duration_s=60)
    b.run(10)
    b.check("a refill of a full tank is refused by the new reading", len(b.runs("P2")) == 2 and b.said("already full"))
    b.command("set_actuator", actuator="P2", on=True, duration_s=20)
    b.check("manual P2 waits for the reading too", not b.on("P2") and b.pi.pending)
    b.run(40)
    b.check("and then runs its 20 s", len(b.runs("P2")) == 3 and abs(b.runs("P2")[2][1] - b.runs("P2")[2][0] - 20) < 1.5)
    return b.finish()


def case_auto_refill(show=True):
    b = Bench("Automatic refill from the 5-minute readings", show, water=25)
    b.leak = 0.7                        # slow use nobody asked about: crosses 20 % after about 7 min
    b.run(3600, until=lambda: b.world.tanks["water"] <= 20)
    crossed = b.clock.now()
    b.say("TANK", "water is now at 20 % (the Pi cannot know yet)")
    b.run(400, until=lambda: b.on("P2"))
    on = b.runs("P2")[0][0] if b.runs("P2") else 1e9
    b.check(f"P2 starts {on - crossed:.0f} s later, at the node's next reading", on - crossed <= b.tank.period_s + 5)
    b.leak = 0.0
    b.run(310, until=lambda: not b.on("P2"))
    b.check(f"and stops at 90 % (real level {b.world.tanks['water']:.1f} %)", abs(b.world.tanks["water"] - 90) < 1.5)
    b.run(700)
    b.check("one refill only", len(b.runs("P2")) == 1)
    return b.finish()


def case_lost(show=True):
    b = Bench("Requests get lost", show, water=80, litres=100)
    b.run(100)
    b.loss = 1.0
    b.command("water_zone", zone_id=1, duration_s=60)
    b.run(20)
    b.check("all lost: nothing opens, the run is given up after 15 s with a warning",
            not b.mega.transitions and b.said("did not answer within 15 s"))
    b.command("refill_tank", duration_s=60)
    b.run(20)
    b.check("the same for a refill", not b.mega.transitions and b.pi.pending is None)
    b.loss = 0.6
    b.command("water_zone", zone_id=1, duration_s=300)
    b.run(15, until=lambda: b.on("P1"))
    b.check("6 of 10 lost: the Pi repeats it, so the run starts", b.on("P1"))
    b.run(120)
    b.check("and goes on", b.on("P1"))
    b.loss = 1.0
    cut = b.clock.now()
    b.run(60, until=lambda: not b.on("P1"))
    b.check(f"all lost in mid-run: the node slows down, P1 stops after {b.runs('P1')[0][1] - cut:.0f} s",
            not b.on("P1") and b.runs("P1")[0][1] - cut < 25)
    b.run(5)
    return b.finish()


def case_packets(show=True, seed=7):
    b = Bench(f"Packet loss {NORMAL_LOSS:.0%}, both directions: no false stop", show, water=30, litres=30,
              radio_seed=seed)
    b.advert_loss = b.loss = NORMAL_LOSS
    b.run(20)
    b.command("refill_tank", duration_s=240)
    b.run(270, until=lambda: b.runs("P2") and not b.on("P2"))
    p2 = [off - on for on, off in b.runs("P2")]
    b.check(f"a 4-minute refill ran {p2[0]:.0f} s", len(p2) == 1 and abs(p2[0] - 240) < 2)
    b.world.tank_litres["water"] = 1e5           # a 10-minute run must not empty the tank
    b.run(20)
    b.command("water_zone", zone_id=1, duration_s=600)
    b.run(640, until=lambda: b.runs("P1") and not b.on("P1"))
    p1 = [off - on for on, off in b.runs("P1")]
    b.check(f"a 10-minute zone run ran {p1[0]:.0f} s", len(p1) == 1 and abs(p1[0] - 600) < 2)
    b.check(f"oldest tank reading meanwhile {b.oldest:.1f} s", b.oldest < 8)
    return b.finish()


def _silent(b, pump, text):
    b.run(20, until=lambda: b.on(pump))
    b.run(30)
    b.node.die()
    last = b.heard[-1][0]
    b.run(60, until=lambda: not b.on(pump))
    off = b.runs(pump)[-1][1] or 1e9
    b.check(f"{pump} OFF {off - last:.1f} s after the last reading", 15 <= off - last <= 15.5 and b.said(text))


def case_silent_p1(show=True):
    b = Bench("Node goes silent while P1 runs", show, water=80, litres=100)
    b.run(100)
    b.command("water_zone", zone_id=1, duration_s=300)
    _silent(b, "P1", "water tank: no level reading for 15 s")
    b.run(5)
    b.check("the last level stays available, with its age", b.pi.tank_report()["water"]["pct"] is not None)
    b.world.moisture.update(SM1A=25.0, SM1B=25.0)
    b.run(1200)
    b.check("zone 1 is dry, the node silent: no automatic run in 20 min", len(b.runs("P1")) == 1)
    b.check("the Pi says once that the node does not answer",
            sum("does not answer" in m for _, _, m in b.pi_events) == 1)
    b.node.power_on("comes back")
    b.run(30, until=lambda: b.on("P1"))
    b.check("the node is back: the automatic run starts", b.on("P1"))
    b.run(20)
    return b.finish()


def case_silent_p2(show=True):
    b = Bench("Node goes silent while P2 runs", show, water=30)
    b.run(100)
    b.world.tanks["water"] = 19.0
    b.run(310, until=lambda: b.on("P2"))
    _silent(b, "P2", "P2 refill OFF: no water tank level reading")
    b.node.power_on("comes back")
    b.world.tanks["water"] = 18.0
    back = b.clock.now()
    b.run(500)
    b.check("node back, tank low: the automatic refill still rests (its 300 s cap must not start over)",
            len(b.runs("P2")) == 1)
    b.run(500, until=lambda: b.on("P2"))
    b.check(f"it starts again {b.clock.now() - back:.0f} s after the stop", b.on("P2"))
    b.run(20)
    return b.finish()


def case_reboot(show=True):
    b = Bench("Node reboots (idle, during P1, during P2)", show, water=80, litres=100)
    b.run(100)
    b.node.power_on("REBOOT (power lost)")
    b.run(5)
    b.check("idle: a new level right after the reboot", b.pi.tank_report()["water"]["age_s"] < 5)
    for pump, command, args in (("P1", "water_zone", {"zone_id": 1, "duration_s": 60}),
                                ("P2", "refill_tank", {"duration_s": 60})):
        b.run(20)
        b.command(command, **args)
        b.run(20, until=lambda: b.on(pump))
        b.run(20)
        b.node.power_on("REBOOT (power lost)")
        b.run(5)
        b.check(f"{pump}: back in the fast rhythm within 5 s, the pump ran through",
                b.node.live and b.on(pump) and b.pi.tank.age("water") < 2)
        b.run(80, until=lambda: not b.on(pump))
        on, off = b.runs(pump)[0]
        b.check(f"{pump} ran its 60 s", len(b.runs(pump)) == 1 and abs(off - on - 60) < 2)
    return b.finish()


def case_pi_restart(show=True):
    b = Bench("Pi dies while a pump runs", show, water=80, litres=100)
    b.run(50)
    for pump, command, args in (("P1", "water_zone", {"zone_id": 1, "duration_s": 300}),
                                ("P2", "refill_tank", {"duration_s": 200})):
        b.command(command, **args)
        b.run(20, until=lambda: b.on(pump))
        b.run(30)
        b.kill_pi()
        died = b.clock.now()
        b.run(10, until=lambda: not b.on(pump))
        b.check(f"{pump}: the Mega stopped it {b.runs(pump)[0][1] - died:.1f} s later", b.runs(pump)[0][1] - died <= 3.5)
        b.run(10, until=lambda: not b.node.live)
        b.check(f"{pump}: the node left the fast rhythm {b.clock.now() - died:.0f} s after the Pi died",
                not b.node.live and b.clock.now() - died <= 7)
        if pump == "P1":
            gaps = b.idle_gap(b.tank.period_s + 5)
            b.check(f"without a Pi the node reads every {gaps[0]:.0f} s", abs(gaps[0] - b.tank.period_s) <= 1.5)
        b.say("PI", "started again")
        b.start_pi()
        b.run(5)
        b.check(f"{pump}: the new Pi asks at once and has a level after 5 s", b.pi.tank_report()["water"]["pct"] is not None)
        b.run(60)
        b.check(f"{pump}: a commanded job is not resumed by itself", len(b.runs(pump)) == 1)
    return b.finish()


def case_leak(show=True):
    b = Bench("Leak while idle", show, water=60)
    b.run(20)
    b.leak = 4.0
    b.say("TANK", "a leak starts: 4 % of the tank per minute")
    b.run(290)
    seen = b.pi.tank_report()["water"]
    b.check(f"seen at the next 5-minute reading: {seen['pct']:.0f}%, the real level is {b.world.tanks['water']:.0f}%",
            seen["pct"] < 45)
    b.run(250)
    seen, real = b.pi.tank_report()["water"]["pct"], b.world.tanks["water"]
    b.leak = 0.0
    b.world.tanks["water"] = 12.0
    b.say("TANK", f"now 12 % (the Pi still knows {seen:.0f}%, limit for P1 is 15 %)")
    b.command("water_zone", zone_id=1, duration_s=60)
    b.run(10)
    b.check("a zone run asked for now is refused by the new reading, nothing opens",
            seen > 15 and not b.runs("P1") and b.said("cancelled - water tank empty"))
    b.run(3, until=lambda: b.on("P2"))
    b.check("the same reading starts the refill", b.on("P2"))
    b.leak = 20.0
    b.say("TANK", "a leak larger than the refill (20 % per minute)")
    b.run(320, until=lambda: not b.on("P2"))
    ran = b.runs("P2")[0][1] - b.runs("P2")[0][0]
    b.check(f"P2 cannot win: it stops after {ran:.0f} s (cap 300 s) with a warning", ran <= 301 and b.said("max refill time"))
    b.run(500)
    b.check("and rests", len(b.runs("P2")) == 1)
    return b.finish()


CASES = {"day": case_day, "zone": case_zone, "refill": case_refill, "auto-refill": case_auto_refill,
         "lost": case_lost, "packets": case_packets, "silent-p1": case_silent_p1, "silent-p2": case_silent_p2,
         "reboot": case_reboot, "pi-restart": case_pi_restart, "leak": case_leak}


def main(argv=None):
    global PERIOD_S
    parser = argparse.ArgumentParser(description="Simulate tank readings on demand (offline, virtual time)")
    parser.add_argument("--case", action="append", choices=CASES, help="run only this case (may be repeated)")
    parser.add_argument("--list", action="store_true", help="list the cases")
    parser.add_argument("--quiet", action="store_true", help="no timeline, results only")
    parser.add_argument("--period", type=float, default=PERIOD_S, metavar="S",
                        help="idle time between readings (default %(default)g s; the cases are written for 300)")
    args = parser.parse_args(argv)
    if args.list:
        print("\n".join(CASES))
        return 0
    PERIOD_S = args.period
    logging.disable(logging.CRITICAL)       # the timeline shows the controller's events
    if hasattr(os, "nice"):
        os.nice(10)                         # on the Pi: rayye-edge always goes first
    lock_down()
    print("SIMULATION ONLY: virtual node, radio, Mega and plant. Network, database files and serial port are blocked.")
    started, virtual, results = time.perf_counter(), 0.0, []
    for name in args.case or CASES:
        b = CASES[name](not args.quiet)
        virtual += b.clock.now() - b.t0
        results.append((name, b))
    print("\n=== Result")
    for name, b in results:
        print(f"{'FAIL' if b.failed else 'PASS'}  {name:<11} {len(b.checks) - len(b.failed)}/{len(b.checks)} checks"
              + "".join(f"\n        {text}" for text in b.failed))
    print(f"{virtual / 3600:.1f} simulated hours in {time.perf_counter() - started:.0f} s")
    return 1 if any(b.failed for _, b in results) else 0


if __name__ == "__main__":
    sys.exit(main())
