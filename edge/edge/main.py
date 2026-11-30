"""Rayye edge controller - the Pi is the decision-maker (docs/DECISIONS.md).

Every tick (0.2 s) the controller:
  1. keeps the Mega link alive (PING every < 1 s, STATUS every 10 s / 1 s while pumping),
  2. reads the soil / reservoir / rain sensors,
  3. decides: start a zone when it is dry, stop it when wet / too long / unsafe,
  4. reconciles the outputs it wants with what the Mega reports (re-sends after a
     Mega reboot or watchdog trip),
  5. logs events + telemetry to SQLite (and optionally heartbeats to the cloud).

Water path for one zone run (start order; stop is the reverse):
    MV1 open (Tuya, Wi-Fi)  ->  zone valve SVx ON  ->  pump P1 ON
    pump OFF -> 2 s -> SVx OFF -> MV1 closed

Run in simulation (no hardware):
    python -m edge.main --duration 120 --speed 30
    python -m edge.main --scenario noflow
Real Mega (LED bench) with simulated sensors + MV1:
    python -m edge.main --port COM5
"""

import argparse
import logging
import signal
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from edge.config import Config
from edge.mega_link import (OUTPUTS, PUMPS, LinkDown, MegaLink, ProcessTransport,
                            ProtocolMismatch, RealClock, SerialTransport)
from edge.mv1_tuya import MV1Valve
from edge.storage import Storage

log = logging.getLogger("rayye.main")

BASE_DIR = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------
# Plant layout. PROPOSED - confirm when wired (HARDWARE.md, STATUS "Waiting on").
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Zone:
    name: str
    valves: tuple
    sensor: str


ZONES = (
    Zone("A", ("SV1",), "SM1"),   # Field A
    Zone("B", ("SV2",), "SM2"),   # Field B
)
PUMP = "P1"                       # distribution pump (TBD which physical pump is P1)


@dataclass
class Settings:
    dry_pct: float = 30.0          # start watering below this
    wet_pct: float = 45.0          # stop at or above this
    max_run_s: float = 10 * 60     # Pi limit per run, well below the Mega's 30 min cap
    soak_s: float = 15 * 60        # wait after a run before the same zone again
    min_reservoir_pct: float = 15.0
    flow_check: bool = True
    flow_grace_s: float = 8.0      # pump may run this long before flow must show
    flow_window_s: float = 5.0
    min_flow_lpm: float = 0.5
    pulses_per_litre: float = 450.0  # TBD for the real meter
    pump_off_settle_s: float = 2.0   # pump off -> wait -> close valves
    mv1_timeout_s: float = 30.0
    status_idle_s: float = 10.0
    status_running_s: float = 1.0
    reconnect_s: float = 5.0
    mismatch_retry_s: float = 60.0
    reboot_limit: int = 3          # Mega reboots within reboot_window_s -> lockout
    reboot_window_s: float = 600.0
    telemetry_s: float = 30.0
    tick_s: float = 0.2
    print_s: float = 2.0
    zones: tuple = field(default=ZONES)


# --------------------------------------------------------------------------
# MV1 runs in a worker thread: a real motorised valve takes 3-10 s to travel,
# and the control loop must keep pinging the Mega meanwhile.
# --------------------------------------------------------------------------
class MV1Control:

    def __init__(self, valve, clock, run_async=True):
        self.valve = valve
        self.clock = clock
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="mv1") if run_async else None
        self.target = None
        self.failed = None
        self._future = None
        self._pending = None
        self._since = None

    @property
    def state(self):
        return self.valve.state

    @property
    def busy(self):
        return self._future is not None

    def request(self, target):
        if self.busy:
            if target != self.target:
                self._pending = target
            return
        self._pending = None
        if self.valve.state == target and self.failed is None:
            self.target = target
            return
        self.target = target
        self.failed = None
        self._since = self.clock.now()
        fn = self.valve.open if target == "open" else self.valve.close
        if self._pool is not None:
            self._future = self._pool.submit(fn)
        else:
            self._future = Future()
            try:
                self._future.set_result(fn())
            except Exception as error:  # noqa: BLE001 - driver errors become a failure
                self._future.set_exception(error)

    def poll(self, timeout_s):
        if self._future is None:
            return
        if not self._future.done():
            if self.clock.now() - self._since > timeout_s:
                self.failed = f"MV1 did not reach '{self.target}' within {timeout_s:.0f} s"
            return
        try:
            ok = self._future.result()
            error = None
        except Exception as exc:  # noqa: BLE001
            ok, error = False, exc
        self._future = None
        if not ok:
            self.failed = f"MV1 did not reach '{self.target}'" + (f": {error}" if error else "")
        if self._pending:
            self.request(self._pending)

    def close_blocking(self):
        if self._future is not None:
            try:
                self._future.result(timeout=30)
            except Exception:  # noqa: BLE001
                pass
            self._future = None
        try:
            self.valve.close()
        except Exception as error:  # noqa: BLE001
            log.error("MV1 close on shutdown failed: %s", error)
        if self._pool is not None:
            self._pool.shutdown(wait=False)


# --------------------------------------------------------------------------
# The decision-maker
# --------------------------------------------------------------------------
class Controller:

    def __init__(self, link, mv1, read_sensors, storage, clock=RealClock,
                 settings=None, simulated=True):
        self.link = link
        self.mv1 = mv1
        self.read_sensors = read_sensors
        self.storage = storage
        self.clock = clock
        self.s = settings or Settings()
        self.simulated = simulated
        self.zones = {z.name: z for z in self.s.zones}

        self.wanted = {name: False for name in OUTPUTS}
        self.phase = "idle"            # idle | opening | running | stopping
        self.zone = None
        self.phase_since = clock.now()
        self.run_started = None
        self.stop_reason = None
        self._soak_after = True
        self.last_run_end = {}         # zone -> time
        self.sensors = {}
        self.flow_lpm = 0.0

        self.mismatch = None
        self.lockout = storage.get_setting("controller_lockout", None)
        self._next_connect = clock.now()
        self._next_status = clock.now()
        self._next_telemetry = clock.now()
        self._next_print = clock.now()
        self._flow_samples = []        # (time, pulses)
        self._pump_on_since = None
        self._reboots = []
        self._stop = threading.Event()
        self.started_at = clock.now()

        if self.lockout:
            log.critical("LOCKED OUT: %s - no watering until reset (--reset-lockout)", self.lockout)

    # ------------------------------------------------------------ events/alerts
    def event(self, severity, message):
        getattr(log, {"critical": "critical", "warning": "warning"}.get(severity, "info"))(message)
        self.storage.log_event(severity, message)

    def set_lockout(self, reason):
        if not self.lockout:
            self.lockout = reason
            self.storage.set_setting("controller_lockout", reason)
            self.event("critical", f"LOCKOUT: {reason}")
        if self.phase in ("opening", "running"):
            self._stop_run(f"lockout: {reason}")
        if self.link.ready:
            try:
                self.link.set_output(PUMP, False)
                self.link.command("ALLOFF")
            except LinkDown:
                pass

    def reset_lockout(self):
        if self.lockout:
            self.event("info", f"Lockout reset (was: {self.lockout})")
        self.lockout = None
        self.storage.set_setting("controller_lockout", None)

    # -------------------------------------------------------------- main loop
    def run(self, duration=None, hook=None):
        """Loop until stop() / Ctrl+C / duration (seconds) is reached."""
        end = None if duration is None else self.clock.now() + duration
        try:
            while not self._stop.is_set() and (end is None or self.clock.now() < end):
                self.tick()
                if hook:
                    hook(self)
                self.clock.sleep(self.s.tick_s)
        except KeyboardInterrupt:
            log.info("Ctrl+C")
        finally:
            self.shutdown()

    def stop(self):
        self._stop.set()

    def tick(self):
        now = self.clock.now()

        if not self.link.ready:
            if self.phase in ("opening", "running"):
                self._stop_run("Mega link down")
            self._connect(now)

        try:
            if self.link.ready or self.link.needs_handshake:
                self.link.poll()
                self._handle_events(now)
                if self.link.needs_handshake:
                    log.info("Re-handshake after Mega reboot")
                    self.link.handshake()
                    self._flow_samples.clear()
                if self.clock.now() >= self._next_status:
                    self.link.status()
                    self._schedule_status()
                    self._handle_events(now)
        except (LinkDown, ProtocolMismatch) as error:
            self._link_lost(error)

        self.sensors = self.read_sensors()
        self.mv1.poll(self.s.mv1_timeout_s)
        self._track_flow(self.clock.now())
        self._decide(self.clock.now())

        try:
            if self.link.ready:
                self._reconcile()
                self._handle_events(now)
                self.link.keepalive()
        except LinkDown as error:
            self._link_lost(error)

        now = self.clock.now()
        if now >= self._next_telemetry:
            self._next_telemetry = now + self.s.telemetry_s
            self.storage.save_telemetry(Config.DEVICE_ID, self.snapshot(), simulated=self.simulated)
        if now >= self._next_print:
            self._next_print = now + self.s.print_s
            print(self.status_line(), flush=True)

    def shutdown(self):
        log.info("Shutting down: everything OFF")
        self.wanted = {name: False for name in OUTPUTS}
        if self.link.ready:
            try:
                self.link.set_output(PUMP, False)
                self.link.command("ALLOFF")
            except LinkDown:
                pass
        self.mv1.close_blocking()
        self.link.close()
        self.event("info", "Controller stopped (outputs OFF, MV1 closed)")

    # ---------------------------------------------------------------- the link
    def _connect(self, now):
        if now < self._next_connect:
            return
        try:
            self.link.connect()
            self.mismatch = None
            self.event("info", f"Mega link up (FW={self.link.version.get('FW')} "
                               f"PROTO={self.link.version.get('PROTO')})")
            self.link.take_events()        # BOOT from our own port open: expected
            self._schedule_status()
        except ProtocolMismatch as error:
            if self.mismatch != str(error):
                self.event("critical", f"{error} - refusing to drive outputs")
            self.mismatch = str(error)
            self.link.close()
            self._next_connect = now + self.s.mismatch_retry_s
        except LinkDown as error:
            self.event("warning", f"Mega connect failed: {error}")
            self.link.close()
            self._next_connect = now + self.s.reconnect_s

    def _link_lost(self, error):
        self.event("critical" if isinstance(error, ProtocolMismatch) else "warning",
                   f"Mega link lost: {error} - Mega watchdog cuts outputs within 3 s")
        self.link.close()
        self._next_connect = self.clock.now()
        if self.phase in ("opening", "running"):
            # No soak: if the zone is still dry it starts again once the link is back.
            self._stop_run("Mega link down", soak=False)
        self._count_glitch(self.clock.now(), "Mega link lost")

    def _count_glitch(self, now, what):
        """Mega reboots / link losses. Too many = power or cable problem (e.g. pump inrush
        browning out the Mega): stop trying to water and wait for a human."""
        self._reboots = [t for t in self._reboots if now - t < self.s.reboot_window_s] + [now]
        if len(self._reboots) >= self.s.reboot_limit:
            self.set_lockout(f"{what}: {len(self._reboots)} Mega reboots/link losses in "
                             f"{self.s.reboot_window_s / 60:.0f} min (power supply? cable?)")

    def _schedule_status(self):
        busy = self.link.state.get(PUMP) or self.phase in ("opening", "running")
        every = self.s.status_running_s if busy else self.s.status_idle_s
        self._next_status = self.clock.now() + every

    def _handle_events(self, now):
        for name, detail in self.link.take_events():
            if name in ("BOOT", "REBOOT_DETECTED"):
                severity = "warning" if detail in ("WDT", "BROWNOUT") or name == "REBOOT_DETECTED" else "info"
                self.event(severity, f"Mega rebooted ({detail}) - outputs were cut, restoring wanted state")
                self._flow_samples.clear()
                self._count_glitch(now, "Mega rebooted")
            elif name in ("WATCHDOG", "TRIPS"):
                self.event("warning", f"Mega link watchdog tripped ({detail}) - re-sending wanted outputs")
            elif name in ("MAXON", "MAXON_NAK"):
                self.set_lockout(f"Mega max-ON cap hit on {detail} (Pi timer should have stopped it)")
            else:
                self.event("warning", f"Mega {name}: {detail}")
            self._next_status = self.clock.now()   # check STATUS after every EVT

    def _reconcile(self):
        """Make the Mega match self.wanted. OFF pumps -> OFF valves -> ON valves -> ON pumps."""
        def order(item):
            name, on = item
            pump = name in PUMPS
            return (0 if not on and pump else 1 if not on else 2 if not pump else 3)
        for name, on in sorted(self.wanted.items(), key=order):
            if self.link.state[name] == on:
                continue
            if on and (self.lockout or name in self.link.latched
                       or self.phase not in ("opening", "running")):
                continue                   # only an active run may switch anything ON
            if on and name == PUMP and not self._pump_allowed():
                continue
            reply = self.link.set_output(name, on)
            if not reply.ok and reply.reason != "MAXON":
                self.set_lockout(f"Mega refused SET {name} {int(on)}: {reply.reason}")
                return

    def _pump_allowed(self):
        """Interlock: the pump only runs into an open water path."""
        z = self.zones.get(self.zone)
        return (z is not None and self.mv1.state == "open"
                and all(self.link.state[v] for v in z.valves))

    # --------------------------------------------------------------- the rules
    def _inhibit(self):
        if self.lockout:
            return f"lockout: {self.lockout}"
        if self.mismatch:
            return "Mega PROTO mismatch"
        if not self.link.ready:
            return "Mega link down"
        level = self.sensors.get("reservoir_pct")
        if level is None:
            return "reservoir level missing"
        if level < self.s.min_reservoir_pct:
            return f"reservoir low ({level:.0f}% < {self.s.min_reservoir_pct:.0f}%)"
        if self.sensors.get("rain"):
            return "rain"
        return None

    def _moisture(self, zone):
        return self.sensors.get("soil_moisture", {}).get(zone.sensor)

    def _decide(self, now):
        inhibit = self._inhibit()

        if self.phase == "idle":
            if self.mv1.state != "closed" and not self.mv1.busy and not self.mv1.failed:
                self.mv1.request("closed")
            if inhibit or self.mv1.busy:
                return
            candidates = []
            for z in self.zones.values():
                m = self._moisture(z)
                if m is None:
                    continue
                if m < self.s.dry_pct and now - self.last_run_end.get(z.name, float("-inf")) >= self.s.soak_s:
                    candidates.append((m, z.name))
            if candidates:
                self._start_run(min(candidates)[1], now)

        elif self.phase == "opening":
            if inhibit:
                return self._stop_run(inhibit)
            if self.mv1.failed:
                return self.set_lockout(self.mv1.failed)
            z = self.zones[self.zone]
            for v in z.valves:
                self.wanted[v] = True
            if self.mv1.state == "open" and all(self.link.state[v] for v in z.valves):
                self.wanted[PUMP] = True
                self.phase, self.phase_since = "running", now
                self.run_started = now
                self.event("info", f"Zone {z.name}: pump ON (moisture {self._moisture(z)}%)")
                self._schedule_status()
            elif now - self.phase_since > self.s.mv1_timeout_s + 5:
                self.set_lockout(f"Zone {z.name}: water path did not open in time")

        elif self.phase == "running":
            z = self.zones[self.zone]
            m = self._moisture(z)
            if inhibit:
                self._stop_run(inhibit)
            elif m is None:
                self._stop_run(f"sensor {z.sensor} not reporting")
            elif m >= self.s.wet_pct:
                self._stop_run(f"wet ({m:.1f}% >= {self.s.wet_pct:.0f}%)")
            elif now - self.run_started >= self.s.max_run_s:
                self._stop_run(f"max run time {self.s.max_run_s / 60:.0f} min reached")
            elif self.mv1.state != "open":
                self.set_lockout("MV1 not open while pumping")
            elif self._no_flow(now):
                self.set_lockout(f"no flow ({self.flow_lpm:.1f} L/min) {self.s.flow_grace_s:.0f} s "
                                 f"after pump start - dry-running pump?")

        elif self.phase == "stopping":
            z = self.zones.get(self.zone)
            self.wanted[PUMP] = False
            pump_off = not self.link.ready or not self.link.state[PUMP]
            if pump_off and now - self.phase_since >= self.s.pump_off_settle_s:
                for v in (z.valves if z else ()):
                    self.wanted[v] = False
                valves_off = not self.link.ready or not any(self.link.state[v] for v in z.valves)
                if valves_off:
                    self.mv1.request("closed")
                    if self.mv1.state == "closed" and not self.mv1.busy:
                        self.event("info", f"Zone {z.name}: run finished ({self.stop_reason})")
                        if self._soak_after:
                            self.last_run_end[z.name] = now
                        self.phase, self.phase_since, self.zone = "idle", now, None
                    elif self.mv1.failed:
                        self.set_lockout(self.mv1.failed)
                        self.phase, self.phase_since, self.zone = "idle", now, None

    def _start_run(self, zone_name, now):
        z = self.zones[zone_name]
        self.zone = zone_name
        self.phase, self.phase_since = "opening", now
        self.stop_reason = None
        self.event("info", f"Zone {zone_name}: dry ({self._moisture(z)}% < {self.s.dry_pct:.0f}%) - "
                           f"opening MV1 + {'/'.join(z.valves)}")
        self.mv1.request("open")
        self._schedule_status()

    def _stop_run(self, reason, soak=True):
        if self.phase not in ("opening", "running"):
            return
        self.stop_reason = reason
        self._soak_after = soak
        self.event("info", f"Zone {self.zone}: stopping - {reason}")
        self.wanted[PUMP] = False
        self.phase, self.phase_since = "stopping", self.clock.now()
        self.run_started = None

    # ------------------------------------------------------------------- flow
    def _track_flow(self, now):
        pump_on = self.link.ready and self.link.state[PUMP]
        if pump_on and self._pump_on_since is None:
            self._pump_on_since = now
            self._flow_samples.clear()
        elif not pump_on:
            self._pump_on_since = None

        pulses = self.link.flow_pulses
        at = self.link.last_status_at
        if pulses is None or at is None:
            return
        if self._flow_samples and self._flow_samples[-1][0] == at:
            return
        if self._flow_samples and pulses < self._flow_samples[-1][1]:
            self._flow_samples.clear()     # counter reset (Mega reboot)
        self._flow_samples.append((at, pulses))
        self._flow_samples = [(t, p) for t, p in self._flow_samples if at - t <= self.s.flow_window_s]
        if len(self._flow_samples) >= 2:
            (t0, p0), (t1, p1) = self._flow_samples[0], self._flow_samples[-1]
            if t1 > t0:
                self.flow_lpm = (p1 - p0) / self.s.pulses_per_litre / (t1 - t0) * 60.0
        if not pump_on:
            self.flow_lpm = 0.0            # nothing pushes water with the pump off

    def _no_flow(self, now):
        if not self.s.flow_check or self._pump_on_since is None:
            return False
        if now - self._pump_on_since < self.s.flow_grace_s:
            return False
        window_full = (len(self._flow_samples) >= 2 and
                       self._flow_samples[-1][0] - self._flow_samples[0][0] >= self.s.flow_window_s * 0.6)
        return window_full and self.flow_lpm < self.s.min_flow_lpm

    # ---------------------------------------------------------------- reports
    def snapshot(self):
        return {
            "phase": self.phase,
            "zone": self.zone,
            "lockout": self.lockout,
            "sensors": self.sensors,
            "outputs": dict(self.link.state),
            "wanted": dict(self.wanted),
            "mv1": self.mv1.state,
            "flow_lpm": round(self.flow_lpm, 2),
            "link": "up" if self.link.ready else "down",
            "mega_trips": self.link.trips,
        }

    def status_line(self):
        t = self.clock.now() - self.started_at
        moist = " ".join(f"{k} {v:4.1f}%" for k, v in sorted(self.sensors.get("soil_moisture", {}).items()))
        outs = " ".join(f"{n} {int(self.link.state[n])}" for n in ("SV1", "SV2", PUMP))
        phase = self.phase + (f" {self.zone}" if self.zone else "")
        extra = f" | LOCKOUT: {self.lockout}" if self.lockout else ""
        if not self.link.ready:
            extra += " | LINK DOWN"
        return (f"[{t:6.1f}s] {phase:<10} | {moist} | tank {self.sensors.get('reservoir_pct', 0):4.1f}% | "
                f"MV1 {self.mv1.state:<6} | {outs} | flow {self.flow_lpm:4.1f} L/min{extra}")


# --------------------------------------------------------------------------
# Simulation scenarios: one fault injected shortly after the first pump start
# --------------------------------------------------------------------------
SCENARIOS = {
    "normal":   "Zone A is dry: MV1 -> SV1 -> P1, water until wet, close everything",
    "noflow":   "Pipe blocked 3 s after pump start -> no-flow lockout",
    "reboot":   "Mega brown-out 5 s into the run -> link lost in bootloader, reconnect, zone restarts",
    "stall":    "Pi control loop hangs 4 s -> Mega watchdog cuts outputs, Pi restores them",
    "lowwater": "Reservoir drops below the minimum mid-run -> run stops, no restart",
    "mute":     "Serial cable dead for 4 s -> link down, outputs cut, reconnect",
    "rain":     "Rain starts mid-run -> run stops",
}


class ScenarioHook:

    def __init__(self, name, clock, mega=None, world=None, delay_s=5.0):
        self.name = name
        self.clock = clock
        self.mega = mega
        self.world = world
        self.delay_s = 3.0 if name == "noflow" else delay_s
        self.fired = False
        self._pump_seen = None

    def __call__(self, controller):
        if self.fired or self.name == "normal":
            return
        now = self.clock.now()
        if self._pump_seen is None:
            if controller.phase == "running":
                self._pump_seen = now
            return
        if now - self._pump_seen < self.delay_s:
            return
        self.fired = True
        log.warning(">>> SCENARIO '%s': %s", self.name, SCENARIOS[self.name])
        if self.name == "noflow":
            self.world.pipe_blocked = True
        elif self.name == "reboot":
            self.mega.reboot("BROWNOUT")
        elif self.name == "stall":
            self.clock.sleep(4.0)           # the Pi stops talking
        elif self.name == "lowwater":
            self.world.reservoir_pct = 10.0
        elif self.name == "mute":
            self.mega.mute(4.0)
        elif self.name == "rain":
            self.world.rain = True


def build_simulation(clock, settings, storage, speed=30.0, mega_proto="1", mega_max_on_s=None,
                     moisture=None, mv1_travel_s=0.5, mv1_async=True, mega_transport=None):
    """Controller wired to SimulatedMega (or another transport) + World + simulated MV1."""
    from edge.mega_sim import SimulatedMega, World

    sim_mega = SimulatedMega(clock, proto=mega_proto, pulses_per_litre=settings.pulses_per_litre,
                             **({"max_on_s": mega_max_on_s} if mega_max_on_s else {}))
    valve = MV1Valve(travel_s=mv1_travel_s)
    world = World(clock, sim_mega, valve,
                  sensor_valves={z.sensor: z.valves for z in settings.zones},
                  pump=PUMP, speed=speed, seed=1,
                  moisture=moisture or {"SM1": 27.0, "SM2": 38.0})
    transport = mega_transport or sim_mega
    link = MegaLink(lambda: transport, clock=clock)
    if mega_transport is not None:
        world.outputs = lambda: link.state   # water follows what the other Mega reports
    mv1 = MV1Control(valve, clock, run_async=mv1_async)
    controller = Controller(link, mv1, world.read_sensors, storage, clock=clock,
                            settings=settings, simulated=True)
    return controller, sim_mega, world


def main(argv=None):
    parser = argparse.ArgumentParser(description="Rayye edge decision-maker")
    parser.add_argument("--duration", type=float, help="stop after N seconds (default: run forever)")
    parser.add_argument("--speed", type=float, default=30.0,
                        help="simulation: soil/tank change N x faster than real time (default 30)")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="normal")
    parser.add_argument("--port", help="drive a REAL Mega on this serial port (bench test)")
    parser.add_argument("--mega-sim", help="path to the compiled C++ firmware simulator (host_test/mega_sim)")
    parser.add_argument("--db", help="SQLite file (default: data/sim.db in simulation)")
    parser.add_argument("--reset-lockout", action="store_true", help="clear a stored lockout and start")
    parser.add_argument("--cloud", action="store_true", help="also send cloud heartbeats (needs .env)")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every serial line")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")

    if not Config.SIMULATION_MODE:
        print("SIMULATION_MODE=false, but real sensor input (ESP32 over BLE) and the real MV1 "
              "driver are not written yet. Run with SIMULATION_MODE=true.", file=sys.stderr)
        return 2

    clock = RealClock
    settings = Settings()
    if args.port or args.mega_sim:
        # The C++ simulator / real board have no idea about our simulated water: FLOW stays 0.
        settings.flow_check = False
    db = Path(args.db) if args.db else BASE_DIR / "data" / "sim.db"
    storage = Storage(db)

    transport = None
    if args.port:
        transport = SerialTransport(args.port)
    elif args.mega_sim:
        transport = ProcessTransport(args.mega_sim)

    controller, sim_mega, world = build_simulation(clock, settings, storage, speed=args.speed,
                                                   mega_transport=transport)
    # Each simulated run is a fresh world, so a lockout from an earlier sim run is cleared.
    if args.reset_lockout or controller.lockout:
        controller.reset_lockout()

    if transport is not None and args.scenario not in ("normal", "stall", "lowwater", "rain"):
        parser.error(f"scenario '{args.scenario}' needs the built-in Python Mega simulator")

    hook = ScenarioHook(args.scenario, clock, mega=sim_mega, world=world)

    mega_desc = args.port or args.mega_sim or "Python SimulatedMega"
    print(f"Rayye edge controller | SIMULATION_MODE | Mega: {mega_desc} | MV1: simulated | "
          f"sensors: simulated x{args.speed:g} | scenario: {args.scenario} | log: {db}")

    def on_signal(*_):
        controller.stop()
    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                signal.signal(sig, on_signal)
            except (ValueError, OSError):
                pass

    if args.cloud:
        _start_heartbeat_thread(controller)

    controller.run(duration=args.duration, hook=hook)
    print(controller.status_line())
    return 0


def _start_heartbeat_thread(controller):
    """Cloud heartbeat on its own thread: a slow HTTP call must never delay the Mega keep-alive."""
    if not Config.API_BASE_URL:
        log.warning("--cloud given but API_BASE_URL is empty (.env) - no heartbeats")
        return
    from edge.heartbeat import HeartbeatManager
    manager = HeartbeatManager()

    def loop():
        while not controller._stop.wait(manager.interval):
            try:
                result = manager.check()
                log.info("Cloud heartbeat: %s", "ONLINE" if result["online"] else "UNAVAILABLE")
            except Exception as error:  # noqa: BLE001 - never kill the thread
                log.warning("Heartbeat failed: %s", error)
    threading.Thread(target=loop, name="heartbeat", daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
