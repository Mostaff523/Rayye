"""SIMULATION_MODE stand-ins: a Python Mega and a tiny plant-bed model.

SimulatedMega behaves like firmware 0.4.0 (PROTO=2, rayye_mega.ino): boot OFF,
EVT BOOT after the port opens, link watchdog (3 s), MAXON cap + latch, master
relay, FLOW pulse counter, STATUS/VERSION replies, and the safe shutdown used by
ALLOFF / watchdog / max-ON (pumps OFF -> 1 s after the last pump stop -> valves
OFF -> master OFF; STOPPING=1 and NAK BUSY meanwhile), and the zone interlock (P1 only
with SV3 or SV4 on: NAK NOZONE / EVT NOZONE P1). It is a *transport* for
MegaLink, so edge code cannot tell it from the USB port. `transitions` logs every
output change so the checks can prove no valve closed under a running pump.

World is the plant: water + fertigation tanks, P2 refill, soil moisture (2 sensors
per zone), rain, and flow (P1 on + one source valve + a zone valve open -> water
flows). It feeds the Mega's FLOW counter, stands in for the ESP32 soil nodes
and the ultrasonic tank sensors, and records any interlock breach.

Both run on a clock (now()/sleep()), so the checks can use FakeClock and run
an hour of simulated time in a second.
"""

import random

from edge.interlocks import MAIN_PUMP, REFILL_PUMP, SOURCE_VALVES, ZONE_VALVES, violations
from edge.mega_link import OUTPUTS, PUMPS

FW = "0.4.0"
LINK_TIMEOUT_S = 3.0
MAX_ON_S = 30 * 60
BOOT_DELAY_S = 1.5        # bootloader time after the DTR reset
MAX_LINE_LEN = 64
PUMP_RUNDOWN_S = 1.0      # config.h PUMP_RUNDOWN_MS
PULSES_PER_LITRE = 450.0  # TBD for the real meter (HARDWARE.md); typical YF-S201


class FakeClock:
    """Virtual time: sleep() just moves the clock forward."""

    def __init__(self, start=1000.0):
        self.t = float(start)

    def now(self):
        return self.t

    def sleep(self, seconds):
        if seconds > 0:
            self.t += seconds


class SimulatedMega:

    def __init__(self, clock, max_on_s=MAX_ON_S, boot_delay_s=BOOT_DELAY_S,
                 proto="2", pulses_per_litre=PULSES_PER_LITRE):
        self.clock = clock
        self.max_on_s = max_on_s
        self.boot_delay_s = boot_delay_s
        self.proto = proto
        self.pulses_per_litre = pulses_per_litre
        self.flow_lpm = lambda: 0.0     # World replaces this

        self.received = []              # (time, line) - for the checks
        self.transitions = []           # (time, output, on) - for the checks
        self.sent = []                  # (time, line) the Mega emitted - for the checks
        self.connected = False
        self.muted_until = float("-inf")
        self._first_power = True
        self._out = []
        self._last_advance = clock.now()
        self._power_on("POWERON")

    # ---------------------------------------------------------------- transport
    def open(self):
        # Opening the port pulses DTR, which resets the Mega.
        self.connected = True
        self._out = []
        if not self._first_power:
            self._power_on("RESET")
        self._first_power = False

    def close(self):
        # The Mega keeps running (and its watchdog will trip); the bytes go nowhere.
        self.connected = False
        self._out = []

    def write_line(self, line):
        self._advance()
        if not self.connected:
            raise OSError("port closed")
        if self.clock.now() < self.muted_until or not self.booted:
            return                      # cable dead / bootloader still running
        self.received.append((self.clock.now(), line))
        if len(line) > MAX_LINE_LEN:
            self._send("NAK - TOOLONG")
            return
        self._handle(line)

    def read_line(self, timeout):
        deadline = self.clock.now() + timeout
        while True:
            self._advance()
            if self._out:
                return self._out.pop(0)
            remaining = deadline - self.clock.now()
            if remaining <= 0:
                return None
            self.clock.sleep(min(remaining, 0.01))

    # ------------------------------------------------------------ fault hooks
    def reboot(self, reason="BROWNOUT"):
        """Power glitch: everything OFF, BOOT event after the bootloader."""
        self._power_on(reason)

    def mute(self, seconds):
        """Cable 'unplugged': nothing in, nothing out."""
        self.muted_until = self.clock.now() + seconds

    @property
    def any_on(self):
        return any(self.outputs.values())

    # ---------------------------------------------------------------- firmware
    def _power_on(self, reason):
        self.outputs = {name: False for name in OUTPUTS}
        self.on_since = {name: 0.0 for name in OUTPUTS}
        self.latched = {name: False for name in OUTPUTS}
        self.master = False
        self.stopping = False
        self.pump_stop_seen = False
        self.last_pump_off = 0.0
        self.link_ok = False
        self.trips = 0
        self.pulses = 0.0
        self.booted = False
        self.boot_reason = reason
        self.boot_at = self.clock.now() + self.boot_delay_s
        self.boot_time = self.boot_at
        self.last_cmd = self.boot_at

    def _send(self, line):
        self.sent.append((self.clock.now(), line))
        if self.connected and self.clock.now() >= self.muted_until:
            self._out.append(line)

    def _advance(self):
        now = self.clock.now()
        dt = max(0.0, now - self._last_advance)
        self._last_advance = now

        if not self.booted:
            if now < self.boot_at:
                return
            self.booted = True
            self._send(f"EVT BOOT {self.boot_reason} FW={FW} PROTO={self.proto}")

        self.pulses += self.flow_lpm() * self.pulses_per_litre / 60.0 * dt

        # loop(): checkLinkWatchdog -> checkMaxOnTime -> serviceShutdown
        if self.link_ok and now - self.last_cmd > LINK_TIMEOUT_S:
            self._start_safe_shutdown()
            self.link_ok = False
            self.trips += 1
            self._send("EVT WATCHDOG ALLOFF")

        if not self.stopping:
            capped = False
            for name in OUTPUTS:
                if (self.outputs[name] and not self.latched[name]
                        and now - self.on_since[name] >= self.max_on_s):
                    self.latched[name] = True
                    self._send(f"EVT MAXON {name}")
                    capped = True
            if capped:
                self._start_safe_shutdown()

        self._service_shutdown()

    def _set(self, name, on):
        if on:
            if self.outputs[name]:
                return                  # idempotent: keep the original start time
            self.master = True
            self.outputs[name] = True
            self.on_since[name] = self.clock.now()
            self.transitions.append((self.clock.now(), name, True))
        else:
            if self.outputs[name]:
                if name in PUMPS:       # start of the pump run-down
                    self.last_pump_off = self.clock.now()
                    self.pump_stop_seen = True
                self.transitions.append((self.clock.now(), name, False))
            self.outputs[name] = False
            if not self.any_on:
                self.master = False

    def _zone_open(self, but=None):
        """Is any zone valve ON, other than `but`?"""
        return any(self.outputs[v] for v in ZONE_VALVES if v != but)

    def _stop_pump_before_last_zone(self, name):
        """A SET is about to close zone valve `name`. If it is the last one open, P1 goes OFF
        first (no 1 s run-down). Safe shutdowns do not come through here."""
        if name in ZONE_VALVES and not self._zone_open(but=name) and self.outputs[MAIN_PUMP]:
            self._set(MAIN_PUMP, False)
            self._send(f"EVT NOZONE {MAIN_PUMP}")

    def _start_safe_shutdown(self):
        """Step 1: pumps OFF now; valves follow in _service_shutdown()."""
        for name in PUMPS:
            self._set(name, False)
        self.stopping = True
        self._service_shutdown()

    def _service_shutdown(self):
        """Step 2: once every pump has been OFF for 1 s, close the valves (master follows)."""
        if not self.stopping:
            return
        if self.any_on:
            if self.pump_stop_seen and self.clock.now() - self.last_pump_off < PUMP_RUNDOWN_S:
                return
            for name in OUTPUTS:
                self._set(name, False)
        self.stopping = False

    def _feed(self):
        self.last_cmd = self.clock.now()
        self.link_ok = True

    def _handle(self, line):
        parts = line.split()
        if not parts:
            return
        cmd = parts[0].upper()
        cid = parts[1] if len(parts) > 1 else None
        args = parts[2:]
        if not cid or len(cid) > 16 or not all(c.isalnum() or c in "-_" for c in cid):
            self._send("NAK - BADID")
            return

        if cmd == "PING":
            if args:
                return self._send(f"NAK {cid} BADARGS")
            self._feed()
            self._send(f"ACK {cid} PONG")

        elif cmd == "SET":
            if len(args) != 2:
                return self._send(f"NAK {cid} BADARGS")
            name = args[0].upper()
            if name not in self.outputs:
                return self._send(f"NAK {cid} BADOUT")
            if args[1] not in ("0", "1"):
                return self._send(f"NAK {cid} BADVAL")
            self._feed()
            on = args[1] == "1"
            if on and self.latched[name]:
                return self._send(f"NAK {cid} MAXON")
            if on and self.stopping:
                return self._send(f"NAK {cid} BUSY")
            if on and name == MAIN_PUMP and not self._zone_open():
                return self._send(f"NAK {cid} NOZONE")
            if not on:
                self.latched[name] = False
                self._stop_pump_before_last_zone(name)
            self._set(name, on)
            self._send(f"ACK {cid} {name}={args[1]}")

        elif cmd == "ALLOFF":
            if args:
                return self._send(f"NAK {cid} BADARGS")
            self._feed()
            self._start_safe_shutdown()  # ACK now; valves may close up to 1 s later
            self.latched = {name: False for name in OUTPUTS}
            self._send(f"ACK {cid} ALLOFF")

        elif cmd == "STATUS":
            if args:
                return self._send(f"NAK {cid} BADARGS")
            self._feed()
            fields = " ".join(f"{n}={int(self.outputs[n])}" for n in OUTPUTS)
            latched = ",".join(n for n in OUTPUTS if self.latched[n]) or "-"
            up = int((self.clock.now() - self.boot_time) * 1000) & 0xFFFFFFFF
            self._send(f"ACK {cid} {fields} MASTER={int(self.master)} TRIPS={self.trips} "
                       f"MAXON={latched} STOPPING={int(self.stopping)} "
                       f"FLOW={int(self.pulses) & 0xFFFFFFFF} UP={up}")

        elif cmd == "VERSION":
            if args:
                return self._send(f"NAK {cid} BADARGS")
            self._feed()
            self._send(f"ACK {cid} FW={FW} PROTO={self.proto} RELAY6=ACTIVE_LOW "
                       f"MASTER=ACTIVE_LOW OUTPUTS={','.join(OUTPUTS)}")
        else:
            self._send(f"NAK {cid} BADCMD")


class World:
    """The plant (docs/HARDWARE.md):

        water tank -SV1-+
                        +-> P1 -> flow meter -+-SV3-> Zone 1 (SM1A, SM1B)
        fert. tank -SV2-+                     +-SV4-> Zone 2 (SM2A, SM2B)
        well -> P2 -> water tank (refill)

    speed > 1 makes soil and tanks change faster (protocol timing stays real).
    `breaches` records every moment the real outputs broke an interlock - the
    checks assert it stays empty, independently of what the controller thinks.
    """

    def __init__(self, clock, mega, sensor_valves, speed=1.0, seed=None,
                 moisture=None, tanks=None, tank_litres=None, nominal_lpm=6.0,
                 refill_lpm=4.0, dry_pct_per_min=0.3, wet_pct_per_min=2.0):
        self.clock = clock
        self.mega = mega
        self.sensor_valves = dict(sensor_valves)   # {"SM1A": "SV3", ...}
        self.speed = speed
        self.rng = random.Random(seed)
        self.moisture = dict(moisture or {s: 40.0 for s in self.sensor_valves})
        self.tanks = dict(tanks or {"water": 80.0, "fert": 60.0})          # % full
        self.tank_litres = dict(tank_litres or {"water": 200.0, "fert": 50.0})
        self.nominal_lpm = nominal_lpm
        self.refill_lpm = refill_lpm
        self.dry_rate = dry_pct_per_min
        self.wet_rate = wet_pct_per_min
        self.rain = False
        self.pipe_blocked = False                 # fault: pump runs, nothing flows
        self.sensors_offline = set()              # fault: a soil sensor stops reporting
        self.breaches = []                        # (time, [interlock violations])
        self.litres_used = {"water": 0.0, "fert": 0.0}
        self._last = clock.now()
        self.outputs = lambda: self.mega.outputs  # main.py swaps this for link.state with another Mega
        mega.flow_lpm = self.flow_lpm

    def _sources(self, out):
        return [name for name, valve in SOURCE_VALVES.items() if out.get(valve)]

    def flow_lpm(self):
        out = self.outputs()
        sources = self._sources(out)
        if (self.pipe_blocked or not out.get(MAIN_PUMP)
                or not any(out.get(v) for v in ZONE_VALVES) or not sources
                or any(self.tanks[s] <= 0 for s in sources)):
            return 0.0
        return self.nominal_lpm

    def step(self):
        now = self.clock.now()
        minutes = max(0.0, now - self._last) / 60.0 * self.speed
        self._last = now
        out = self.outputs()

        broken = violations(out)
        if broken and (not self.breaches or self.breaches[-1][1] != broken):
            self.breaches.append((now, broken))

        flow = self.flow_lpm()
        for sensor, valve in self.sensor_valves.items():
            m = self.moisture[sensor] - self.dry_rate * minutes
            if flow > 0 and out.get(valve):
                m += self.wet_rate * minutes
            if self.rain:
                m += 1.0 * minutes
            self.moisture[sensor] = min(100.0, max(0.0, m))

        sources = self._sources(out)
        for source in sources:
            litres = flow * minutes / len(sources)
            self.litres_used[source] += litres
            self.tanks[source] = max(0.0, self.tanks[source] - 100.0 * litres / self.tank_litres[source])
        if out.get(REFILL_PUMP):
            self.tanks["water"] = min(100.0, self.tanks["water"]
                                      + 100.0 * self.refill_lpm * minutes / self.tank_litres["water"])

    def read_sensors(self):
        """What the 2 ESP32 nodes + the ultrasonic tank sensors would report right now."""
        self.step()
        noise = lambda: self.rng.uniform(-0.2, 0.2)
        return {
            "soil_moisture": {s: round(v + noise(), 1) for s, v in self.moisture.items()
                              if s not in self.sensors_offline},
            "tank_pct": {k: round(v, 1) for k, v in self.tanks.items()},
            "rain": self.rain,
        }
