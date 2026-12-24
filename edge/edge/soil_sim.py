"""Simulation of the deep-sleeping soil ESP32, in fast virtual time.

    python -m edge.soil_sim                      all cases, with the timeline and PASS / FAIL
    python -m edge.soil_sim --list               the cases
    python -m edge.soil_sim --case request       one case (repeat --case for more)
    python -m edge.soil_sim --quiet              results only

Needs no ESP32, Mega, BLE or cloud. The controller, interlocks, Mega link, BLE decoding, tank rules
and stay-awake rules are the real edge code; simulated are the node, the radio, the Mega and the
plant (edge/mega_sim.py). See the README, "Sleeping soil node".

Isolation: the cloud address and token are blanked before the edge code loads, the database lives in
memory, and lock_down() makes Python itself refuse any network connection, database file or serial port.
"""

import os
import sys

os.environ["API_BASE_URL"] = ""      # set first: edge.config's load_dotenv() never overrides
os.environ["API_TOKEN"] = ""

import argparse
import logging
import random
import sqlite3
import time
from concurrent.futures import Future
from contextlib import contextmanager

from edge.ble_config import BleConfig
from edge import ble_protocol as bp
from edge.main import ZONES, Settings
from edge.mega_link import PUMPS, MegaLink
from edge.mega_sim import FakeClock, SimulatedMega, World
from edge.soil_sleep import SleepSettings, build_controller, encode_sleep
from edge.storage import Storage

DAY_START_S = 6 * 3600        # the timeline starts at 06:00:00


def lock_down():
    """From here on this process cannot reach a network, a database file or a serial port."""
    def guard(event, args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.bind"):
            raise RuntimeError(f"simulation: network use refused ({event})")
        if event == "sqlite3.connect" and args[0] != ":memory:":
            raise RuntimeError("simulation: database file refused")
        if event == "import" and args[0] in ("serial", "bleak"):
            raise RuntimeError(f"simulation: {args[0]} refused")
    sys.addaudithook(guard)


class MemoryStorage(Storage):
    """The real Storage code on an in-memory database. Kept across a simulated Pi restart."""

    def __init__(self, on_event):
        self._db = sqlite3.connect(":memory:")
        self._db.row_factory = sqlite3.Row
        self.on_event = on_event
        self.initialize()

    @contextmanager
    def connect(self):
        yield self._db
        self._db.commit()

    def log_event(self, severity, message, **kwargs):
        super().log_event(severity, message, **kwargs)
        self.on_event(severity, message)


# --------------------------------------------------------------------------
# The node, as the firmware should behave
# --------------------------------------------------------------------------
class SimSoilNode:
    BOOT_S = 0.5              # wake -> first reading on air (assumption, to be measured)
    LISTEN_S = 3.0            # listening time per wake
    SAMPLE_S = 2.0            # live readings while awake (today's SAMPLE_PERIOD_MS)
    broken = ()               # sensors that report "invalid", e.g. {"SM1A"}
    MAX_AWAKE_S = 30 * 60     # own hard cap, whatever the Pi says

    def __init__(self, bench, drift=0.01, keep_seq=True):
        self.b = bench
        self.interval = bench.sleep.wake_s
        self.drift = drift            # the sleep timer runs slow by this fraction
        self.keep_seq = keep_seq      # False = the sequence is not in RTC memory (firmware mistake)
        self.seq = 0
        self.wakes = 0
        self.state = "asleep"         # asleep | booting | awake | dead
        self.next_wake = bench.clock.now() + 5.0
        self.since = None             # start of this wake
        self.lease_until = None
        self.unheard_wakes = 0        # the next N wakes are out of radio reach, both ways
        self.in_reach = True
        self.awake_log = []           # (from, to)
        self.wake_times = []
        self.read_at = None
        self.values = None

    @property
    def awake(self):
        return self.state in ("booting", "awake")

    @property
    def held(self):
        return self.lease_until is not None and self.b.clock.now() < self.lease_until

    def step(self):
        now = self.b.clock.now()
        if self.state == "asleep" and now >= self.next_wake:
            self._boot(now, "wake")
        if self.state == "booting" and now >= self.since + self.BOOT_S:
            self.state = "awake"
            self.listen_until = now + self.LISTEN_S
            self._read(now)
            self.b.say("NODE", f"listening {self.LISTEN_S:.0f} s for \"stay awake\"", quiet=True)
        if self.state != "awake":
            return
        if self.lease_until is not None and now >= self.read_at + self.SAMPLE_S:
            self._read(now)
        capped = now >= self.since + self.MAX_AWAKE_S
        if capped or (now >= self.listen_until and not self.held):
            return self._sleep(now, "own time limit reached" if capped else
                               "stay-awake ran out" if self.lease_until is not None else "no message")
        if self.in_reach:
            left = self.lease_until - now if self.held else 0
            self.b.uplink(encode_sleep(1, self.seq, left, *self.values), "soil")

    def _boot(self, now, why):
        self.state, self.since, self.lease_until = "booting", now, None
        self.wakes += 1
        self.wake_times.append(now)
        self.in_reach = self.unheard_wakes <= 0
        self.unheard_wakes -= 1
        if not self.keep_seq:
            self.seq = 0
        self.b.say("NODE", why + ("" if self.in_reach else " (radio not heard)"), quiet=self.in_reach)

    def _read(self, now):
        self.read_at = now
        self.seq += 1
        pct = {s: m + self.b.rng.uniform(-0.2, 0.2) for s, m in self.b.world.moisture.items()}
        cal = self.b.cfg.soil
        self.values = [None if s in self.broken else
                       round(cal[s].dry_adc - pct[s] / 100 * (cal[s].dry_adc - cal[s].wet_adc)) for s in pct]
        if self.lease_until is None or now - self.b.last_live_print >= 60:
            self.b.last_live_print = now
            self.b.say("NODE", ("live reading " if self.lease_until is not None else "reading ")
                       + " ".join(f"{s} {v:.1f}%" for s, v in pct.items()), quiet=self.lease_until is None)

    def _sleep(self, now, why):
        self.awake_log.append((self.since, now))
        # Normal wake: keep the 5-minute rhythm. After a long stay: a full interval from now.
        used = now - self.since
        pause = (self.interval - used if used < self.interval / 2 else self.interval) * (1 + self.drift)
        self.state, self.lease_until, self.next_wake = "asleep", None, now + pause
        self.b.say("NODE", f"{why} -> sleep {pause:.0f} s", quiet=why == "no message", end=True)

    def hear(self, lease_s):
        """A "stay awake" reached the antenna; it only counts while the node listens."""
        if self.state != "awake" or not self.in_reach:
            return
        if self.lease_until is None:
            self.b.last_live_print = self.b.clock.now()
            self.b.say("NODE", "got \"stay awake\" -> live readings every 2 s")
        self.lease_until = self.b.clock.now() + lease_s

    def power_cycle(self):
        """Brown-out or reset button: RTC memory is lost, so the sequence restarts."""
        if self.awake:
            self.awake_log.append((self.since, self.b.clock.now()))
        self.seq = 0
        self._boot(self.b.clock.now(), "REBOOT (power lost)")
        self.b.flush()

    def die(self):
        self.awake_log.append((self.since, self.b.clock.now()))
        self.state = "dead"
        self.b.say("NODE", "goes silent (fault)")


class Bench:
    """Plant + Mega + node + radio + Pi on one virtual clock."""

    def __init__(self, title, show=True, moisture=(50, 50), dry_per_min=0.05, keep_seq=True, drift=0.01,
                 radio_seed=7):
        self.show = show
        self.clock = FakeClock()
        self.t0 = self.clock.now()
        self.rng = random.Random(7)
        self.cfg = BleConfig()
        self.sleep = SleepSettings()
        self.lines, self._quiet = [], []
        self.last_live_print = 0.0
        self.checks = []
        if show:
            print(f"\n=== {title}")
        self.mega = SimulatedMega(self.clock)
        z1, z2 = moisture
        self.world = World(self.clock, self.mega, {s: z.valve for z in ZONES for s in z.sensors},
                           seed=1, moisture={"SM1A": z1 - 1, "SM1B": z1 + 1, "SM2A": z2 - 1, "SM2B": z2 + 1},
                           tank_litres={"water": 2000.0, "fert": 500.0}, dry_pct_per_min=dry_per_min)
        self.node = SimSoilNode(self, drift=drift, keep_seq=keep_seq)
        self.loss = 0.0               # chance that one "stay awake" is lost
        self.advert_loss = 0.0        # chance that the Pi misses one advert packet (either node)
        self.muted_until = {}         # "soil" / "tanks" -> the Pi hears nothing from it before this time
        self._radio = random.Random(radio_seed)
        self._tank_advert = None
        self._air = []                # (arrival time, lease)
        self._tank_seq, self._tank_next = 0, self.clock.now()
        self._seen = 0                # Mega transitions already handled
        self.p1 = []                  # [on, off] times
        self.p1_faults = []           # P1 starts that broke the node rule
        self.sent = 0
        self.pi_events = []
        self.storage = MemoryStorage(self._pi_event)
        self.pi = None
        self.start_pi()

    # ------------------------------------------------------------------ timeline
    def at(self):
        t = int(self.clock.now() - self.t0) + DAY_START_S
        return f"{'+1d ' if t >= 86400 else ''}{t // 3600 % 24:02d}:{t // 60 % 60:02d}:{t % 60:02d}"

    def say(self, who, text, quiet=False, end=False):
        """quiet lines are held back: a wake where nothing happened becomes one line."""
        if quiet:
            self._quiet.append((self.at(), who, text))
            if end:
                t, who, _ = self._quiet[0]
                self._line(t, who, " | ".join(x[2] for x in self._quiet))
                self._quiet = []
            return
        self.flush()
        self._line(self.at(), who, text)

    def flush(self):
        for item in self._quiet:
            self._line(*item)
        self._quiet = []

    def _line(self, t, who, text):
        self.lines.append(f"{t}  {who:<5} {text}")
        if self.show:
            print(self.lines[-1])

    def _pi_event(self, severity, message):
        self.pi_events.append((self.clock.now(), severity, message))
        self.say("PI", ("" if severity == "info" else severity.upper() + ": ") + message)

    def check(self, text, ok):
        self.checks.append((text, bool(ok)))
        if self.show:
            print(f"   {'PASS' if ok else 'FAIL'}  {text}")

    # ------------------------------------------------------------------ the Pi
    def start_pi(self):
        link = MegaLink(lambda: self.mega, clock=self.clock)
        self.pi = build_controller(link, self.world.read_sensors, self.storage, self._send, self.cfg,
                                   self.clock, Settings(print_s=1e9), self.sleep,
                                   wall_time=lambda: self.clock.now())
        self.pi._next_print = float("inf")     # the timeline replaces the status line

    def kill_pi(self):
        """Power cut / crash: no shutdown code runs."""
        self.say("PI", "KILLED (no clean shutdown)")
        self.pi = None

    def command(self, ctype, **args):
        future = Future()
        self.pi._commands.put(({"id": 1, "type": ctype, "args": args}, future))
        self.say("APP", f"{ctype} {args or ''}".rstrip())
        self.step()
        result, detail = future.result(0)
        self.say("PI", f"answer {result}: {detail}")
        return result, detail

    def moisture(self, zone="1"):
        return self.pi._moisture(self.pi.zones[zone])

    # ------------------------------------------------------------------ radio
    def _send(self, lease_s):
        self.sent += 1
        if self.rng.random() >= self.loss:
            self._air.append((self.clock.now() + 0.3, lease_s))

    def uplink(self, payload, role):
        """One advert packet. Called every tick while a node is on air, so each reading (2 s) is
        repeated about 10 times; the real nodes repeat it every 100-200 ms."""
        if self.advert_loss and self._radio.random() < self.advert_loss:
            return
        if self.pi and self.clock.now() >= self.muted_until.get(role, 0.0):
            self.pi.node.feed(payload)

    def age(self, channel):
        """Seconds since the Pi last got a NEW reading of this sensor or tank."""
        return self.clock.now() - self.pi.node.cache.values[channel][1]

    def _tanks(self):
        now = self.clock.now()
        if now >= self._tank_next:            # the tanks node never sleeps
            self._tank_next = now + 2.0
            self._tank_seq += 1
            mm = [round(c.empty_mm - self.world.tanks[t] / 100 * (c.empty_mm - c.full_mm))
                  for t, c in self.cfg.tanks.items()]
            self._tank_advert = bp.encode(3, "tanks", self._tank_seq, *mm)
        self.uplink(self._tank_advert, "tanks")

    # ------------------------------------------------------------------ time
    def step(self):
        while self._air and self._air[0][0] <= self.clock.now():
            self.node.hear(self._air.pop(0)[1])
        self.node.step()
        self._tanks()
        if self.pi:
            self.pi.tick()
        else:
            self.mega._advance()
            self.world.step()
        for t, name, on in self.mega.transitions[self._seen:]:
            self.say("PUMP" if name in PUMPS else "VALVE", f"{name} {'ON' if on else 'OFF'}")
            if name == "P1" and on:
                self.p1.append([t, None])
                fresh = self.node.read_at is not None and t - self.node.read_at <= self.sleep.start_fresh_s
                if not (self.node.state == "awake" and self.node.held and fresh):
                    self.p1_faults.append(t)
            elif name == "P1":
                self.p1[-1][1] = t
        self._seen = len(self.mega.transitions)
        # Live tick (0.2 s) whenever anything happens. With the node asleep and all outputs off the
        # loop takes 1 s steps, still inside the Mega's 3 s limit, so hours pass in seconds.
        busy = self.node.awake or self.mega.any_on or self.pi is None or self.pi.phase != "idle"
        self.clock.sleep(0.2 if busy else 1.0)

    def run(self, seconds, until=None):
        """Advance; True if `until()` came true (then it stops there)."""
        end = self.clock.now() + seconds
        while self.clock.now() < end:
            self.step()
            if until and until():
                return True
        return False

    def finish(self):
        """Checks that hold in every case."""
        self.flush()
        self.check("every P1 start had a confirmed stay-awake and a fresh reading", not self.p1_faults)
        self.check("no hard interlock was ever broken", not self.world.breaches)
        self.check("no valve closed under a running pump or within 1 s of its stop", not self._valve_faults())
        self.check("no lockout", self.pi is None or not self.pi.lockout)
        return self

    def _valve_faults(self):
        on, last_off, faults = set(), float("-inf"), []
        for t, name, state in self.mega.transitions:
            if name in PUMPS:
                (on.add if state else on.discard)(name)
                last_off = last_off if state else t
            elif not state and (on or t - last_off < 1.0 - 1e-6):
                faults.append((t, name))
        return faults

    @property
    def failed(self):
        return [text for text, ok in self.checks if not ok]

    def said(self, text):
        return any(text in m for _, _, m in self.pi_events)


# --------------------------------------------------------------------------
# The cases
# --------------------------------------------------------------------------
def case_day(show=True):
    b = Bench("Normal day: 24 hours, automatic watering", show, moisture=(42, 47))
    longest, heard = 0.0, None
    end = b.clock.now() + 24 * 3600
    while b.clock.now() < end:
        b.step()
        age = b.pi.sensor_report()["SM1A"]["age_s"] if b.node.awake else None
        if age is not None:
            if heard is not None and b.clock.now() - age > heard:
                longest = max(longest, b.clock.now() - age - heard)
            heard = b.clock.now() - age
    awake = sum(t1 - t0 for t0, t1 in b.node.awake_log)
    runs = [m for _, _, m in b.pi_events if "run finished" in m]
    wake_to_p1 = [on - max(w for w in b.node.wake_times if w <= on) for on, _ in b.p1]
    b.check(f"both zones were watered ({len(runs)} runs) and each run ended wet",
            {m[:6] for m in runs} == {"Zone 1", "Zone 2"} and all("(wet" in m for m in runs))
    b.check(f"P1 started at most 10 s after the wake (longest {max(wake_to_p1):.1f} s) "
            "unless the node was already awake for the other zone",
            all(w <= 10 or any(off and 0 <= on - off < 60 for _, off in b.p1)
                for w, (on, _) in zip(wake_to_p1, b.p1)))
    b.check(f"longest gap between readings {longest:.0f} s (limit 660 s)", 0 < longest < 660)
    b.check(f"node awake {awake / 60:.0f} min of 24 h ({awake / 864:.1f} %), {b.node.wakes} wakes", awake < 0.2 * 86400)
    return b.finish()


def case_request(show=True):
    b = Bench("Zone run requested while the node sleeps", show)
    b.run(100)
    result, detail = b.command("water_zone", zone_id=1, duration_s=60)
    asked = b.clock.now()
    b.check("the request is accepted and reported as waiting", result == "done" and "waits for the soil node" in detail)
    b.run(150)
    b.check("nothing opens while the node sleeps", not b.mega.transitions and not b.node.awake)
    b.run(200, until=lambda: b.p1)
    b.check(f"P1 started {b.p1[0][0] - asked:.0f} s after the request, within one wake" if b.p1 else "P1 started",
            b.p1 and b.p1[0][0] - asked <= 330)
    b.run(200, until=lambda: not b.node.awake)
    b.check("P1 ran for the 60 s asked", b.p1[0][1] and abs(b.p1[0][1] - b.p1[0][0] - 60) < 1.5)
    b.check("the node slept again within 35 s of the pump stopping",
            not b.node.awake and b.clock.now() - b.p1[0][1] < 35)
    _, detail = b.command("water_zone", zone_id=2, duration_s=60)
    b.check("a request right after it fell asleep waits too (no valve opens)",
            "waits for the soil node" in detail and not b.mega.any_on)
    b.command("stop_all")
    b.run(400)
    b.check("stop_all cancels a waiting run", len(b.p1) == 1 and b.pi.pending is None)
    return b.finish()


def case_missed(show=True):
    b = Bench("Missed wakes: one is tolerated, two are not", show, moisture=(31.6, 50), dry_per_min=0.1)
    b.run(20)
    b.node.unheard_wakes = 1
    b.run(570)
    b.check(f"after one missed wake the {b.pi.sensor_report()['SM1A']['age_s']:.0f} s old reading still counts",
            b.moisture() is not None)
    b.run(30)
    b.check("the next wake brings a new reading", b.pi.sensor_report()["SM1A"]["age_s"] < 60)
    b.node.unheard_wakes = 3
    b.run(500)
    b.check("really dry by now, but the Pi has not heard it: no watering", b.world.moisture["SM1A"] + b.world.moisture["SM1B"] < 60 and not b.p1)
    b.run(200)
    b.check("after two missed wakes the reading is stale", b.moisture() is None and not b.p1)
    b.run(700, until=lambda: b.p1)
    b.check("watering starts once the node is heard again", b.p1)
    return b.finish()


def case_silent(show=True):
    b = Bench("Node goes silent during watering: the pump must stop", show, moisture=(28, 50))
    b.run(60, until=lambda: b.p1)
    b.run(60)
    b.node.die()
    died = b.node.read_at
    b.run(90, until=lambda: b.p1[0][1])
    b.check(f"automatic run: P1 off {(b.p1[0][1] or 1e9) - died:.1f} s after the last reading",
            b.p1[0][1] and 15 <= b.p1[0][1] - died <= 15.5)
    b.run(1200)
    b.check("no new run without the node", len(b.p1) == 1)
    b.node.power_cycle()
    b.run(10)
    b.command("water_zone", zone_id=2, duration_s=300)
    b.run(400, until=lambda: b.pi.phase == "running" and b.pi.manual_s)
    b.run(30)
    b.node.die()
    died, last = b.node.read_at, b.p1[-1]
    b.run(90, until=lambda: last[1])
    b.check(f"commanded run: P1 off {(last[1] or 1e9) - died:.1f} s after the last reading",
            last[1] and 15 <= last[1] - died <= 15.5)
    b.run(5)
    return b.finish()


def case_tank_silent(show=True):
    b = Bench("Tank node goes silent during watering: the pump must stop", show)
    b.run(100)
    b.command("water_zone", zone_id=1, duration_s=300)
    b.run(330, until=lambda: b.p1)
    b.run(30)
    b.say("TANKS", "node goes silent (fault)")
    b.muted_until["tanks"] = float("inf")
    heard = b.clock.now() - b.age("water")
    b.run(60, until=lambda: b.p1[0][1])
    b.check(f"P1 off {(b.p1[0][1] or 1e9) - heard:.1f} s after the last tank reading",
            b.p1[0][1] and 15 <= b.p1[0][1] - heard <= 15.5 and b.said("water tank: no level reading for 15 s"))
    b.run(5)
    b.check("idle again: the same reading still counts there (60 s limit)", b.pi.tank_empty("water") is None)
    result, _ = b.command("water_zone", zone_id=1, duration_s=60)
    b.run(60)
    b.check("but a new run does not start on it, and is refused after 60 s", result == "done" and len(b.p1) == 1
            and b.pi.pending is None and b.said("waiting run cancelled - water tank: no level reading"))
    return b.finish()


NORMAL_LOSS = 0.30     # ASSUMED share of single packets lost, both ways; not measured on the real radio


def case_packets(show=True, seed=7):
    b = Bench(f"Normal packet loss ({NORMAL_LOSS:.0%} of all packets): no false stop", show, radio_seed=seed)
    b.world.tank_litres["water"] = 1e5        # two long runs must not empty the tank
    b.advert_loss = b.loss = NORMAL_LOSS
    b.run(20)
    longest = {"SM1A": 0.0, "water": 0.0}
    for zone in (1, 2):
        b.command("water_zone", zone_id=zone, duration_s=600)
        b.run(330, until=lambda: len(b.p1) == zone)
        while len(b.p1) == zone and b.p1[-1][1] is None:
            b.step()
            longest = {k: max(v, b.age(k)) for k, v in longest.items()}
        b.run(60)
    ran = [off - on for on, off in b.p1]
    b.check("two 10-minute runs ran their full time: " + ", ".join(f"{t:.0f} s" for t in ran),
            len(ran) == 2 and all(abs(t - 600) < 1.5 for t in ran))
    b.check(f"oldest reading while P1 ran: soil {longest['SM1A']:.1f} s, tank {longest['water']:.1f} s (limit 15 s)",
            0 < max(longest.values()) < 15)
    return b.finish()


def case_lost(show=True):
    b = Bench("\"Stay awake\" messages get lost", show, moisture=(50, 50))
    b.run(100)
    b.loss = 1.0
    b.command("water_zone", zone_id=1, duration_s=60)
    b.run(340)
    b.check("all lost: P1 never starts, the valves stay closed", not b.mega.transitions)
    b.check("the waiting run is given up after one wake, with a warning", b.pi.pending is None
            and b.said("did not confirm within 330 s"))
    b.world.moisture.update(SM1A=28.0, SM1B=29.0)
    b.run(300)
    b.check("automatic run, still all lost: P1 stays off and the node keeps sleeping", not b.p1 and not b.node.awake)
    b.loss = 0.6
    b.run(320, until=lambda: b.p1)
    b.check("6 of 10 lost: the Pi repeats it, so the next wake works", b.p1)
    b.run(120)
    b.check("and the node stays awake through the run", b.node.held and b.p1[0][1] is None)
    b.loss = 1.0
    b.run(150, until=lambda: b.p1[0][1])
    b.check("all lost in mid-run: the node sleeps, then the pump stops", b.p1[0][1] and not b.node.awake)
    b.run(5)
    return b.finish()


def case_reboot(show=True):
    b = Bench("Node reboots (asleep, then during watering)", show, moisture=(50, 28.5), dry_per_min=0.0)
    b.world.moisture.update(SM2A=40.0, SM2B=40.0)
    b.run(700)
    b.node.power_cycle()
    b.run(3)
    b.check("reboot while asleep: the first reading is accepted although the counter restarted",
            b.pi.sensor_report()["SM2A"]["age_s"] < 5)
    b.run(20)
    b.world.moisture.update(SM2A=28.0, SM2B=29.0)
    b.run(320, until=lambda: b.p1)
    b.run(60)
    b.node.power_cycle()
    b.run(10)
    b.check("reboot during watering: awake and confirmed again within 10 s", b.node.held and b.pi.node.confirmed(b.clock.now()))
    b.check("the pump ran through", len(b.p1) == 1 and b.p1[0][1] is None)
    b.run(700, until=lambda: b.p1[0][1])
    b.check("the run ends wet", b.said("run finished") or b.said("stopping - wet"))
    b.run(5)
    return b.finish()


def case_crossing(show=True):
    b = Bench("Soil crosses the 30 % threshold between two wakes", show, moisture=(30.8, 50), dry_per_min=0.4)
    b.run(30)
    b.check("wake 1 is above the threshold: no request to the node", not b.p1 and b.sent == 0)
    b.run(300, until=lambda: b.world.moisture["SM1A"] + b.world.moisture["SM1B"] < 60)
    crossed = b.clock.now()
    b.say("SOIL", "zone 1 is now below 30 % (the Pi cannot know yet)")
    b.run(60)
    b.check("the Pi does nothing until the next wake", not b.p1 and b.sent == 0 and not b.node.awake)
    b.run(300, until=lambda: b.p1)
    b.check("P1 starts in the very next wake" + (f", {b.p1[0][0] - crossed:.0f} s after the crossing" if b.p1 else ""),
            b.p1 and b.node.wakes == 2 and b.p1[0][0] - crossed <= 310)
    b.run(20)
    return b.finish()


def case_check(show=True):
    b = Bench("\"Check moisture\" while the node sleeps", show, moisture=(45, 38))
    b.run(130)
    old = b.pi.sensor_report()
    _, detail = b.command("check_moisture")
    now = b.pi.moisture_check()
    b.check("answers at once with the last reading, its age, and waiting",
            now["status"] == "waiting" and "s ago)" in detail and 100 < now["sensors"]["SM1A"]["age_s"] < 140)
    b.run(120)
    b.check("still waiting two minutes later, the age keeps growing",
            b.pi.moisture_check()["status"] == "waiting" and b.pi.sensor_report()["SM1A"]["age_s"] > 220)
    b.run(120, until=lambda: b.pi.moisture_check()["status"] == "updated")
    new = b.pi.sensor_report()
    b.check("the next wake brings the new reading", b.pi.moisture_check()["status"] == "updated"
            and new["SM1A"]["age_s"] < 2 and new["SM1A"]["at"] > old["SM1A"]["at"])
    b.check("all 4 sensors have their own value and time", len(new) == 4
            and all(r["pct"] is not None and r["at"] is not None for r in new.values()))
    b.check("a check waters nothing and does not hold the node awake", not b.mega.transitions and b.sent == 0)
    b.run(10)
    return b.finish()


def case_pi_restart(show=True):
    b = Bench("Pi dies during watering", show, moisture=(28, 50))
    b.run(60, until=lambda: b.p1)
    b.run(60)
    b.kill_pi()
    died = b.clock.now()
    b.run(120)
    b.check(f"the Mega stopped P1 {(b.p1[0][1] or 1e9) - died:.1f} s later", b.p1[0][1] and b.p1[0][1] - died <= 3.5)
    slept = b.node.awake_log[-1][1]
    b.check(f"the node fell asleep {slept - died:.0f} s after the Pi died", not b.node.awake and 0 < slept - died <= 31)
    b.say("PI", "started again")
    b.start_pi()
    b.run(60)
    b.check("the new Pi waits: no reading yet, no pump", len(b.p1) == 1)
    b.run(300, until=lambda: len(b.p1) == 2)
    b.check("watering resumes at the next wake (the zone is still dry)", len(b.p1) == 2)
    b.run(30)
    b.world.moisture.update(SM1A=26.0, SM1B=28.0)      # still below the start threshold
    b.kill_pi()
    b.run(12)
    b.say("PI", "started again (quick restart, node still awake)")
    b.start_pi()
    b.run(60, until=lambda: len(b.p1) == 3)
    b.check("quick restart: watering resumes in the same wake", len(b.p1) == 3)
    b.run(700, until=lambda: b.p1[-1][1])
    b.run(60)
    b.check("afterwards the node sleeps", not b.node.awake)
    return b.finish()


CASES = {"day": case_day, "request": case_request, "missed": case_missed, "silent": case_silent,
         "tank-silent": case_tank_silent, "packets": case_packets,
         "lost": case_lost, "reboot": case_reboot, "crossing": case_crossing, "check": case_check,
         "pi-restart": case_pi_restart}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Simulate the deep-sleeping soil node (offline, virtual time)")
    parser.add_argument("--case", action="append", choices=CASES, help="run only this case (may be repeated)")
    parser.add_argument("--list", action="store_true", help="list the cases")
    parser.add_argument("--quiet", action="store_true", help="no timeline, results only")
    args = parser.parse_args(argv)
    if args.list:
        print("\n".join(CASES))
        return 0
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
