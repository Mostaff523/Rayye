"""Rayye edge controller - the Pi is the decision-maker (docs/DECISIONS.md).

Every tick (0.2 s) the controller:
  1. keeps the Mega link alive (PING every < 1 s, STATUS every 10 s / 1 s while pumping),
  2. reads the soil (2 per zone) / tank level / rain sensors,
  3. decides: start a zone when it is dry, stop it when wet / too long / unsafe,
  4. reconciles the outputs it wants with what the Mega reports (re-sends after a
     Mega reboot or watchdog trip),
  5. logs events + telemetry to SQLite (and optionally heartbeats to the cloud).

Hydraulics (edge/interlocks.py, docs/HARDWARE.md):
    water tank -SV1-+
                    +-> P1 -> MV1 -> flow meter -+-SV3-> Zone 1
    fert. tank -SV2-+                            +-SV4-> Zone 2
One zone run:
    start: source valve (SV1 or SV2) + zone valve (SV3/SV4) ON, MV1 open  ->  P1 ON
           P1 no earlier than Settings.p1_lead_s (3 s) after the last valve ON command AND
           not before MV1 is confirmed open (whichever is later); an abort meanwhile = no P1
    stop:  P1 + P2 OFF -> 1 s -> zone + source valve OFF -> MV1 closed
           (same order as the Mega's PROTO=2 safe shutdown, which handles lockout /
           shutdown via ALLOFF; while it runs (STOPPING=1) the Pi sends no SETs)
Every SET ... 1 is checked against the hard interlocks first, and the state the Mega
reports is checked every tick (breach -> P1 OFF + lockout).

Open decisions are kept as clearly marked HOOKS in Controller:
    tank_empty()     "tank empty, stop pump" rule (ultrasonic logic TBD)
    select_source()  water vs fertigation (manual or scheduled for now; trigger TBD)
    refill_wanted()  P2 refill of the water tank: automatic (tank_rules.RefillRule, on by default)

Run in simulation (no hardware):
    python -m edge.main --duration 120 --speed 30
    python -m edge.main --scenario noflow
    python -m edge.main --source fert
Real Mega with simulated sensors + MV1:
    python -m edge.main --port COM5            # no-flow (dry-pump) check ON
    python -m edge.main --port COM5 --bench    # DRY bench test only (LEDs / no water): check OFF
Real Tuya MV1 (tinytuya; id + local key read at run time from devices.json on the Pi, never logged):
    python -m edge.main --mv1 tuya [--tuya-devices ~/rayye/devices.json] [--mv1-name "MV1"]
    (or RAYYE_MV1=tuya, RAYYE_TUYA_DEVICES, RAYYE_MV1_NAME, RAYYE_MV1_IP, RAYYE_MV1_DPS; default: simulated)
ESP32 BLE sensor nodes instead of the simulated soil / tank readings (opt-in, needs bleak):
    python -m edge.main --sensors ble [--ble soil,tanks] [--ble-config data/ble_nodes.json]
P2 auto refill (water tank <= 25 % -> 90 %, max 300 s, not during a zone run) is ON; --no-refill turns it off.
The cloud refill_tank command (duration_s <= 300) starts the same refill by hand; the same stop rules apply.
A stored lockout is cleared at start only for a simulated run (SIMULATION_MODE=true and no --port);
with a real Mega it persists across restarts until --reset-lockout / the cloud reset_lockout command.
"""

import argparse
import logging
import os
import signal
import sys
import queue
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field, replace
from pathlib import Path

from edge.cloud import CONFIG_KEY, ConfigError, check_pair
from edge.config import Config
from edge.interlocks import (MAIN_PUMP, REFILL_PUMP, SOURCE_VALVES, check_switch_on,
                             violations)
from edge.mega_link import (OUTPUTS, PUMPS, LinkDown, MegaLink, ProcessTransport,
                            ProtocolMismatch, RealClock, SerialTransport)
from edge.mv1_tuya import MV1_DRIVERS, MV1ConfigError, MV1Valve, make_mv1
from edge.storage import Storage
from edge.tank_rules import RefillLogic, RefillRule

log = logging.getLogger("rayye.main")

BASE_DIR = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------
# Plant layout (confirmed 2026-11-30, docs/HARDWARE.md). One ESP32 node per zone,
# two soil sensors per node; the zone's moisture is the mean of the sensors reporting.
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Zone:
    name: str
    valve: str
    sensors: tuple


ZONES = (
    Zone("1", "SV3", ("SM1A", "SM1B")),   # ESP32 node 1
    Zone("2", "SV4", ("SM2A", "SM2B")),   # ESP32 node 2
)
PUMP = MAIN_PUMP                          # P1, centrifugal main pump


@dataclass
class Settings:
    dry_pct: float = 30.0          # start watering below this
    wet_pct: float = 45.0          # stop at or above this
    max_run_s: float = 10 * 60     # Pi limit per run (counted from P1 ON), well below the Mega's 30 min cap
    p1_lead_s: float = 3.0         # P1 starts >= this long after the last path-valve ON command (2026-12-18)
    soak_s: float = 15 * 60        # wait after a run before the same zone again
    tank_empty_pct: float = 15.0   # PLACEHOLDER for the tank-empty hook (ultrasonic logic TBD)
    refill: RefillRule = field(default_factory=RefillRule)   # P2 auto refill (edge/tank_rules.py)
    source: str = "water"          # manual source choice: "water" (SV1) or "fert" (SV2)
    source_mode: str = "manual"    # "manual" or "schedule" (fertigation trigger TBD)
    fert_hours: tuple = ()         # schedule mode: local hours (0-23) that use fertigation
    flow_check: bool = True
    flow_grace_s: float = 8.0      # pump may run this long before flow must show
    flow_window_s: float = 5.0
    min_flow_lpm: float = 0.5
    pulses_per_litre: float = 450.0  # TBD for the real meter
    status_stopping_s: float = 0.25  # STATUS poll while the Mega runs a safe shutdown
    mv1_timeout_s: float = 30.0
    mv1_driver: str = "sim"        # "sim" (simulated, default) or "tuya" (real valve, --mv1 tuya)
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
                 settings=None, simulated=True, wallclock=time.localtime):
        self.link = link
        self.mv1 = mv1
        self.read_sensors = read_sensors
        self.storage = storage
        self.clock = clock
        self.s = settings or Settings()
        self.simulated = simulated
        self.wallclock = wallclock
        self.zones = {z.name: z for z in self.s.zones}

        self.wanted = {name: False for name in OUTPUTS}
        self.phase = "idle"            # idle | opening | running | stopping
        self.zone = None
        self.source = None             # source of the current run: "water" | "fert"
        self.phase_since = clock.now()
        self.run_started = None
        self.stop_reason = None
        self.valves_sent_at = None     # last ON command for this run's source / zone valve (P1 lead)
        self._soak_after = True
        self.last_run_end = {}         # zone -> time
        self.sensors = {}
        self.flow_lpm = 0.0
        self.refill = RefillLogic(self.s.refill)   # P2 auto refill state (refill_wanted)
        self.manual_refill = None      # refill_tank command: {"duration": s, "until": t | None}
        self._refill_stop = None       # one-shot reason to stop the running refill (stop_all)
        self._refill_hold_until = float("-inf")   # stop_all: no AUTOMATIC refill before this

        # Watering thresholds from the cloud (edge.cloud.ConfigPoller): zone -> (dry %, wet %).
        # Zones not listed use Settings.dry_pct / wet_pct. Loaded from SQLite so a restart without
        # the cloud keeps the last good config. They only move the automatic start / stop points.
        self.thresholds = {}
        self.thresholds_version = None
        self._load_thresholds()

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
        self._shut_down = False        # shutdown() ran: the link is closed on purpose
        self.started_at = clock.now()

        # Cloud commands (docs/ARCHITECTURE.md "Cloud API v0.4"): the poller thread queues them,
        # the control thread executes them in tick().
        self._commands = queue.Queue()
        self.manual = {}               # set_actuator test outputs: name -> deadline (clock time)
        self.manual_s = None           # water_zone run: commanded duration (None = automatic run)
        self._reported = {}            # last actuator states put in the cloud outbox
        self._last_pulses = None
        self.litres_total = 0.0        # since this edge process started

        if self.lockout:
            log.critical("LOCKED OUT: %s - no watering until reset (--reset-lockout)", self.lockout)

    # ------------------------------------------------------------ events/alerts
    def event(self, severity, message, alert=None):
        getattr(log, {"critical": "critical", "warning": "warning"}.get(severity, "info"))(message)
        self.storage.log_event(severity, message, alert=alert)

    def set_lockout(self, reason):
        if not self.lockout:
            self.lockout = reason
            self.storage.set_setting("controller_lockout", reason)
            self.event("critical", f"LOCKOUT: {reason}", alert="actuator_failure")
        if self.phase in ("opening", "running"):
            self._stop_run(f"lockout: {reason}")
        if self.link.ready:
            try:
                self.link.command("ALLOFF")   # Mega safe shutdown: pumps now, valves 1 s later
            except LinkDown:
                pass

    # ---------------------------------------------------- watering thresholds
    def _load_thresholds(self):
        stored = self.storage.get_setting(CONFIG_KEY, None)
        if stored is None:
            return
        try:
            zones = stored["zones"]
            clean = {}
            for name, (low, high) in zones.items():
                check_pair(name, low, high)
                if name in self.zones:
                    clean[name] = (float(low), float(high))
            self.apply_thresholds(clean, stored.get("version"))
            log.info("Watering thresholds from the stored cloud config %s: %s",
                     self.thresholds_version, self.thresholds_desc())
        except (ConfigError, AttributeError, KeyError, TypeError, ValueError) as error:
            self.event("warning", f"Stored cloud config ignored ({error}) - using the built-in thresholds")

    def apply_thresholds(self, zones, version=None):
        """zones: {"1": (low, high)} already validated. One assignment: safe to call from the
        config poller thread while the control thread reads self.thresholds."""
        self.thresholds = {name: (float(low), float(high)) for name, (low, high) in zones.items()}
        self.thresholds_version = version

    def dry_pct(self, zone):
        return self.thresholds.get(zone, (self.s.dry_pct, self.s.wet_pct))[0]

    def wet_pct(self, zone):
        return self.thresholds.get(zone, (self.s.dry_pct, self.s.wet_pct))[1]

    def thresholds_desc(self):
        return ", ".join(f"Z{z} {self.dry_pct(z):g}/{self.wet_pct(z):g}" + ("" if z in self.thresholds else " (built-in)")
                         for z in self.zones)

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
        self._run_commands()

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
        self._check_interlocks()
        self._manual_tick(self.clock.now())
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
            self._queue_cloud_records()
        self._report_actuators()
        if now >= self._next_print:
            self._next_print = now + self.s.print_s
            print(self.status_line(), flush=True)

    def shutdown(self):
        log.info("Shutting down: everything OFF")
        self.wanted = {name: False for name in OUTPUTS}
        if self.link.ready:
            try:
                self.link.command("ALLOFF")   # Mega does the safe order (pumps -> 1 s -> valves)
                if not self.link.wait_stopped(2.5):
                    log.error("Mega still STOPPING after ALLOFF")
            except LinkDown:
                pass
        self.mv1.close_blocking()             # pumps are OFF by now
        self.link.close()
        self._shut_down = True
        self.flow_lpm = 0.0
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
                   f"Mega link lost: {error} - Mega watchdog starts a safe shutdown within 3 s")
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
        busy = self.link.state.get(PUMP) or self.phase in ("opening", "running", "stopping")
        every = self.s.status_running_s if busy else self.s.status_idle_s
        if self.link.stopping:
            every = self.s.status_stopping_s   # watch the Mega's run-down closely
        self._next_status = self.clock.now() + every

    def _handle_events(self, now):
        for name, detail in self.link.take_events():
            if name in ("BOOT", "REBOOT_DETECTED"):
                severity = "warning" if detail in ("WDT", "BROWNOUT") or name == "REBOOT_DETECTED" else "info"
                self.event(severity, f"Mega rebooted ({detail}) - outputs were cut, restoring wanted state")
                self._flow_samples.clear()
                self._count_glitch(now, "Mega rebooted")
            elif name in ("WATCHDOG", "TRIPS"):
                self.event("warning", f"Mega link watchdog tripped ({detail}) - safe shutdown; "
                                      f"re-sending wanted outputs once STOPPING=0")
            elif name in ("MAXON", "MAXON_NAK"):
                self.set_lockout(f"Mega max-ON cap hit on {detail} (Pi timer should have stopped it)")
            elif name == "BUSY":
                log.info("Mega busy (safe shutdown running): SET %s 1 refused - retry after STOPPING=0",
                         detail)
            else:
                self.event("warning", f"Mega {name}: {detail}")
            self._next_status = self.clock.now()   # check STATUS after every EVT

    def _reconcile(self):
        """Make the Mega match self.wanted. OFF pumps -> OFF valves -> ON valves -> ON pumps.

        PROTO=2 rules: while the Mega runs a safe shutdown (STOPPING=1) send nothing - it
        refuses ON with NAK BUSY, and an early valve OFF would cut its pump run-down. Outside
        of that, a valve only goes OFF once every pump has been OFF for >= 1 s (section 6.9).
        """
        if self.link.stopping:
            return
        def order(item):
            name, on = item
            pump = name in PUMPS
            return (0 if not on and pump else 1 if not on else 2 if not pump else 3)
        for name, on in sorted(self.wanted.items(), key=order):
            if self.link.state[name] == on:
                continue
            if not on and name not in PUMPS and not self.link.valves_may_close():
                continue                   # pumps first, then 1 s, then valves
            if on and (self.lockout or name in self.link.latched):
                continue
            if (on and name != REFILL_PUMP and name not in self.manual
                    and self.phase not in ("opening", "running")):
                continue                   # only an active run (or a cloud set_actuator test) may switch ON
            if on and name == PUMP and not self._pump_allowed():
                continue
            if on and check_switch_on(self.link.state, self.mv1.state == "open", name):
                continue                   # hard interlock: never send it
            reply = self.link.set_output(name, on)
            if reply.ok:
                if on and name in self._path_valves():
                    self.valves_sent_at = self.clock.now()   # P1 waits p1_lead_s from here
                continue
            if reply.reason == "BUSY":
                self._next_status = self.clock.now()   # watch STOPPING, decide again after
                return
            if reply.reason != "MAXON":
                self.set_lockout(f"Mega refused SET {name} {int(on)}: {reply.reason}")
                return

    def _path_valves(self):
        """(source valve, zone valve) of the active run, or () outside a run."""
        z = self.zones.get(self.zone)
        if self.phase not in ("opening", "running") or z is None or self.source not in SOURCE_VALVES:
            return ()
        return (SOURCE_VALVES[self.source], z.valve)

    def _lead_left(self):
        """Seconds P1 must still wait after the last path-valve ON command (0 = may start)."""
        if self.valves_sent_at is None:
            return self.s.p1_lead_s
        return max(0.0, self.s.p1_lead_s - (self.clock.now() - self.valves_sent_at))

    def _pump_allowed(self):
        """P1 only for this run's path: its source + zone valve confirmed ON, MV1 confirmed
        open, and p1_lead_s since the last valve ON command (every P1 start, also a restore
        after a Mega reboot / watchdog trip that re-sent the valves).
        (check_switch_on() then enforces the hard interlocks on top.)"""
        path = self._path_valves()
        return (bool(path) and self.mv1.state == "open"
                and all(self.link.state[v] for v in path) and self._lead_left() <= 0.0)

    def _check_interlocks(self):
        """What the Mega REPORTS must satisfy the interlocks too (stuck relay, wiring
        fault, MV1 closing on its own...). Breach -> P1 OFF at once + lockout."""
        if not self.link.ready:
            return
        broken = violations(self.link.state, self.mv1.state == "open")
        if broken:
            try:
                if self.link.state[PUMP]:
                    self.link.set_output(PUMP, False)
            except LinkDown:
                pass
            self.set_lockout("interlock: " + "; ".join(broken))

    # --------------------------------------------------------- cloud commands
    def submit_command(self, command, timeout_s=15.0):
        """Called from the cloud poller thread. Hands the command to the control thread and
        waits for its (result, detail). Never executes anything itself."""
        future = Future()
        self._commands.put((command, future))
        try:
            return future.result(timeout_s)
        except FutureTimeout:
            if future.cancel():            # control loop never picked it up: it will not run later
                return "failed", "control loop busy or stopped; command not executed"
            return future.result()         # it is running right now - wait for the verdict

    def _run_commands(self):
        while True:
            try:
                command, future = self._commands.get_nowait()
            except queue.Empty:
                return
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(self.execute_command(command))
            except Exception as error:  # noqa: BLE001 - report, never crash the control loop
                log.exception("Command %s crashed", command.get("id"))
                future.set_result(("failed", f"edge error: {error}"))

    def execute_command(self, command):
        """Control thread only. Returns (result, detail). Interlocks and every safety stop
        still apply: a command can ask, it cannot override."""
        args = command.get("args") or {}
        ctype = command.get("type")
        if ctype == "stop_all":
            return self._cmd_stop_all()
        if ctype == "reset_lockout":
            if not self.lockout:
                return "done", "no lockout was set"
            old = self.lockout
            self.reset_lockout()
            return "done", f"lockout cleared (was: {old})"
        if ctype == "water_zone":
            return self._cmd_water_zone(args)
        if ctype == "set_actuator":
            return self._cmd_set_actuator(args)
        if ctype == "refill_tank":
            return self._cmd_refill_tank(args)
        return "rejected", f"unknown command type {ctype!r}"

    def _cmd_stop_all(self):
        stopped = []
        if self.phase in ("opening", "running"):
            stopped.append(f"zone {self.zone} run")
            self._stop_run("cloud stop_all", soak=False)
        if self.manual:
            stopped.append("manual outputs " + ",".join(sorted(self.manual)))
            for name in self.manual:
                self.wanted[name] = False
            self.manual.clear()
        if self.refill.running:
            stopped.append(("manual" if self.manual_refill else "automatic") + " P2 refill")
            self._refill_stop = "cloud stop_all"
        # Hold the automatic refill off for one cooldown, so P2 does not start again right
        # after a stop (a refill_tank command still may: the user asked for it).
        hold = self.refill.rule.cooldown_s
        self._refill_hold_until = self.clock.now() + hold
        if not stopped:
            return "done", "nothing was running" + (f" (phase: {self.phase})" if self.phase != "idle" else "")
        return "done", "stopping " + " and ".join(stopped) + " (safe shutdown order)"

    def _cmd_water_zone(self, args):
        zone, source = str(args.get("zone_id")), args.get("source", "water")
        duration = args.get("duration_s")
        if zone not in self.zones:
            return "rejected", f"unknown zone {zone}"
        if source not in SOURCE_VALVES:
            return "rejected", f"unknown source {source!r}"
        if not isinstance(duration, (int, float)) or duration <= 0:
            return "rejected", "duration_s missing"
        if duration > self.s.max_run_s:
            return "rejected", f"duration {duration:.0f} s exceeds the Pi run limit {self.s.max_run_s:.0f} s"
        busy = self._cmd_busy()
        if busy:
            return "rejected", busy
        reason = self._inhibit(source)
        if reason:
            return "rejected", reason
        self._start_run(zone, self.clock.now(), source=source, manual_s=float(duration))
        return "done", f"run started: zone {zone}, {source} tank, {duration:.0f} s"

    def _cmd_busy(self):
        if self.phase != "idle":
            return f"a run is already in progress (zone {self.zone}, {self.phase}); stop_all first"
        if self.manual:
            return "manual outputs are on (" + ",".join(sorted(self.manual)) + "); stop_all first"
        if self.mv1.failed:
            return f"MV1 failed: {self.mv1.failed}"
        if self.mv1.busy:
            return "MV1 is moving"
        if self.link.ready and self.link.stopping:
            return "Mega is running a safe shutdown; try again in a moment"
        return None

    def _cmd_refill_tank(self, args):
        """Manual P2 refill (app "Refill tank"). Uses the SAME RefillLogic as the automatic
        refill: once started, refill_wanted() stops it at stop_at_pct (90 %), on a missing
        level, a zone run (no overlap unless allow_during_zone_run), a lockout, or the
        max_run_s cap (300 s, then the cooldown rest) - plus the commanded duration_s.
        ACK done = P2 refill STARTED (not finished)."""
        rule, now = self.refill.rule, self.clock.now()
        duration = args.get("duration_s")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
            return "rejected", "duration_s missing"
        if duration > rule.max_run_s:
            return "rejected", f"duration {duration:.0f} s exceeds the refill cap {rule.max_run_s:.0f} s"
        if not rule.enabled:
            return "rejected", "P2 refill is turned off on the Pi (--no-refill / refill.enabled=false)"
        if self.lockout:
            return "rejected", f"lockout: {self.lockout}"
        if self.mismatch:
            return "rejected", "Mega PROTO mismatch"
        if not self.link.ready:
            return "rejected", "Mega link down"
        if self.link.stopping:
            return "rejected", "Mega is running a safe shutdown; try again in a moment"
        if REFILL_PUMP in self.link.latched:
            return "rejected", f"{REFILL_PUMP} is latched off by the Mega (max-ON cap)"
        if self.phase != "idle" and not rule.allow_during_zone_run:
            return "rejected", f"zone {self.zone} run in progress ({self.phase}); no refill during a run"
        if REFILL_PUMP in self.manual:
            return "rejected", f"{REFILL_PUMP} is on as a manual output (set_actuator); stop_all first"
        if self.refill.running:
            return "done", f"{rule.tank} tank refill already running"
        if now < self.refill.rest_until:
            return "rejected", (f"P2 resting after the {rule.max_run_s:g} s refill cap (well dry?) - "
                                f"{self.refill.rest_until - now:.0f} s left")
        pct = self.sensors.get("tank_pct", {}).get(rule.tank)
        if pct is None:
            return "rejected", f"no {rule.tank} tank level reading"
        if pct >= rule.stop_at_pct:
            return "rejected", f"{rule.tank} tank already full ({pct:.0f}% >= {rule.stop_at_pct:g}%)"
        reason = check_switch_on(self.link.state, self.mv1.state == "open", REFILL_PUMP)
        if reason:
            return "rejected", f"interlock: {reason}"
        # Start it the way RefillLogic.wanted() starts an automatic refill; from here on the
        # automatic stop rules apply unchanged (refill_wanted).
        self.refill.running_since = now
        self.refill.cap_hit = False
        self.refill.last_change = (f"P2 refill ON (manual, {rule.tank} tank {pct:.0f}%, "
                                   f"up to {duration:.0f} s)")
        self.event("info", self.refill.last_change)
        # A duration at the cap is left to the cap itself (so its cooldown applies too).
        self.manual_refill = {"duration": float(duration),
                              "until": now + duration if duration < rule.max_run_s else None}
        self._refill_stop = None
        self._schedule_status()
        return "done", f"refill started: P2 for up to {duration:.0f} s (stops at {rule.stop_at_pct:g}%)"

    MANUAL_OUTPUTS = ("SV1", "SV2", "SV3", "SV4", "P2")

    def _cmd_set_actuator(self, args):
        name, on, duration = args.get("actuator"), bool(args.get("on")), args.get("duration_s")
        if name == PUMP:
            return "rejected", "P1 only runs inside a zone run (use water_zone)"
        if name == "MV1":
            return "rejected", "MV1 is driven by zone runs only"
        if name not in self.MANUAL_OUTPUTS:
            return "rejected", f"unknown or unsupported actuator {name!r}"
        if not on:
            if name in self.manual:
                del self.manual[name]
                self.wanted[name] = False
                return "done", f"{name} off"
            if self.phase != "idle" and name != REFILL_PUMP:
                return "rejected", f"{name} belongs to the active run; use stop_all"
            self.wanted[name] = False
            return "done", f"{name} off"
        if not isinstance(duration, (int, float)) or duration <= 0:
            return "rejected", "duration_s required when on"
        if duration > self.s.max_run_s:
            return "rejected", f"duration {duration:.0f} s exceeds the Pi limit {self.s.max_run_s:.0f} s"
        if self.lockout:
            return "rejected", f"lockout: {self.lockout}"
        if not self.link.ready:
            return "rejected", "Mega link down"
        if self.phase != "idle":
            return "rejected", f"a run is in progress (zone {self.zone}); stop_all first"
        if self.link.stopping:
            return "rejected", "Mega is running a safe shutdown; try again in a moment"
        if name in self.link.latched:
            return "rejected", f"{name} is latched off by the Mega (max-ON cap)"
        reason = check_switch_on(self.link.state, self.mv1.state == "open", name)
        if reason:
            return "rejected", f"interlock: {reason}"
        self.manual[name] = self.clock.now() + float(duration)
        self.wanted[name] = True
        self._schedule_status()
        return "done", f"{name} on for {duration:.0f} s"

    def _manual_tick(self, now):
        if not self.manual:
            return
        if self.lockout or not self.link.ready:
            expired = list(self.manual)
        else:
            expired = [n for n, deadline in self.manual.items() if now >= deadline]
        for name in expired:
            del self.manual[name]
            self.wanted[name] = False
            self.event("info", f"Manual {name}: off ({'lockout / link' if self.lockout or not self.link.ready else 'time up'})")

    # ----------------------------------------------------- cloud telemetry
    def _queue_cloud_records(self):
        """Put one snapshot into the outbox (uploaded by edge.cloud.TelemetryUploader)."""
        put, now = self.storage.enqueue_record, time.time()
        pct = lambda v: min(100.0, max(0.0, float(v)))
        for z in self.zones.values():
            for sensor in z.sensors:
                value = self.sensors.get("soil_moisture", {}).get(sensor)
                if value is not None:
                    put("soil_moisture", {"zone_id": int(z.name), "node_id": f"esp32-{z.name}",
                                          "sensor_id": sensor, "value": pct(value)}, now)
        for tank, level in self.sensors.get("tank_pct", {}).items():
            if level is not None:
                put("tank_level", {"sensor_id": f"tank-{tank}", "value": pct(level)}, now)
        pulses = self.link.flow_pulses
        if self.link.ready and pulses is not None:
            if self._last_pulses is not None:
                step = pulses - self._last_pulses if pulses >= self._last_pulses else pulses   # counter reset
                self.litres_total += step / self.s.pulses_per_litre
            self._last_pulses = pulses
            put("flow", {"lpm": round(min(1000.0, max(0.0, self.flow_lpm)), 2),
                         "litres_total": round(self.litres_total, 2)}, now)

    def _report_actuators(self):
        """Queue an actuator_state record whenever an output (or MV1) changes."""
        if not self.link.ready:
            return
        states = {name: bool(self.link.state[name]) for name in OUTPUTS}
        states["MV1"] = self.mv1.state == "open"
        for name, on in states.items():
            if self._reported.get(name) != on:
                self.storage.enqueue_record("actuator_state", {"actuator": name, "on": on}, time.time())
                self._reported[name] = on

    # --------------------------------------------------------------- the rules
    # ---- HOOKS for rules that are not decided yet (docs/STATUS.md "Waiting on Mostafa")
    def tank_empty(self, source):
        """HOOK - "tank empty, stop pump" rule for the tank feeding P1.

        Tank levels come from ultrasonic sensors; their activation logic is TBD.
        PLACEHOLDER rule: level below Settings.tank_empty_pct (or no reading) = empty.
        Return a reason string to stop / block P1, or None if the tank may be used.
        """
        level = self.sensors.get("tank_pct", {}).get(source)
        if level is None:
            return f"{source} tank level missing"
        if level < self.s.tank_empty_pct:
            return f"{source} tank empty ({level:.0f}% < {self.s.tank_empty_pct:.0f}%)"
        return None

    def select_source(self):
        """HOOK - which tank feeds the next run: "water" (SV1) or "fert" (SV2).

        Fertigation trigger TBD. For now: manual (Settings.source / --source) or a
        schedule of local hours (Settings.fert_hours, --source schedule).
        """
        if self.s.source_mode == "schedule":
            return "fert" if self.wallclock().tm_hour in self.s.fert_hours else "water"
        return self.s.source

    def refill_wanted(self):
        """HOOK - should P2 (submersible, well -> water tank) run now? (P2 role: assumption)

        Automatic refill, ON by default (Settings.refill / tank_rules.RefillRule, PLACEHOLDERS):
        starts at or below 25 % water tank, stops at 90 %, hard cap 300 s per refill (the well
        has no level sensor) then 600 s rest; a missing level stops it. No overlap with a zone
        run unless refill.allow_during_zone_run: a refill does not start during a run, an
        AUTOMATIC run waits until the refill ends (so a run starting at 16 % cannot cut the
        refill short and drain the tank again), and a cloud water_zone command stops the refill.
        A cloud stop_all stops any refill and holds the AUTOMATIC one off for cooldown_s (600 s);
        a manual refill_tank is still accepted during that hold.
        Return True to have reconcile switch P2 ON.
        Hysteresis note: with BLE tanks P1 may not use a tank below 15 % until it is above 25 %
        again; starting the refill at <= 25 % lifts it back out of that 15-25 % band.
        """
        rule = self.refill.rule
        blocked = None
        if self.lockout:
            blocked = "lockout"
        elif self.phase != "idle" and not rule.allow_during_zone_run:
            blocked = f"zone {self.zone} run"
        elif self._refill_stop:
            blocked = self._refill_stop
        elif (self.manual_refill and self.manual_refill["until"] is not None
              and self.clock.now() >= self.manual_refill["until"]):
            blocked = f"manual refill time up ({self.manual_refill['duration']:.0f} s)"
        elif not self.manual_refill and self.clock.now() < self._refill_hold_until:
            blocked = f"held after cloud stop_all ({self._refill_hold_until - self.clock.now():.0f} s left)"
        before = self.refill.last_change
        on = self.refill.wanted(self.sensors.get("tank_pct", {}).get(rule.tank), self.clock.now(),
                                blocked=blocked)
        if self.refill.last_change is not before:
            self.event("warning" if self.refill.cap_hit else "info", self.refill.last_change)
        if not self.refill.running:
            self.manual_refill = None
            self._refill_stop = None
        return on

    def _inhibit(self, source=None):
        if self.lockout:
            return f"lockout: {self.lockout}"
        if self.mismatch:
            return "Mega PROTO mismatch"
        if not self.link.ready:
            return "Mega link down"
        empty = self.tank_empty(source or self.select_source())
        if empty:
            return empty
        if self.sensors.get("rain"):
            return "rain"
        return None

    def _moisture(self, zone):
        """Mean of the zone's sensors that report; None if none does."""
        readings = self.sensors.get("soil_moisture", {})
        values = [readings[s] for s in zone.sensors if readings.get(s) is not None]
        return round(sum(values) / len(values), 1) if values else None

    def _decide(self, now):
        self.wanted[REFILL_PUMP] = ((bool(self.refill_wanted()) or REFILL_PUMP in self.manual)
                                    and not self.lockout and self.phase != "stopping")
        inhibit = self._inhibit(self.source)

        if self.phase == "idle":
            if (self.mv1.state != "closed" and not self.mv1.busy and not self.mv1.failed
                    and not self.link.state[PUMP]):
                self.mv1.request("closed")
            if inhibit or self.mv1.busy or self.manual:
                return
            if self.refill.running and not self.refill.rule.allow_during_zone_run:
                return       # automatic runs wait for the refill (<= max_run_s); a command does not
            candidates = []
            for z in self.zones.values():
                m = self._moisture(z)
                if m is None:
                    continue
                if m < self.dry_pct(z.name) and now - self.last_run_end.get(z.name, float("-inf")) >= self.s.soak_s:
                    candidates.append((m, z.name))
            if candidates:
                self._start_run(min(candidates)[1], now)

        elif self.phase == "opening":
            # Valves + MV1 open, P1 waits p1_lead_s. Any stop here ends the run before P1.
            if inhibit:
                return self._stop_run(inhibit)
            if self.mv1.failed:
                return self.set_lockout(self.mv1.failed)
            z = self.zones[self.zone]
            m = self._moisture(z)
            if not self.manual_s and m is None:
                return self._stop_run(f"zone {z.name} soil sensors not reporting")
            if not self.manual_s and m >= self.wet_pct(z.name):
                return self._stop_run(f"wet ({m:.1f}% >= {self.wet_pct(z.name):g}%)")
            self.wanted[SOURCE_VALVES[self.source]] = True
            self.wanted[z.valve] = True
            if self._pump_allowed():
                self.wanted[PUMP] = True
                self.phase, self.phase_since = "running", now
                self.run_started = now     # max run time / commanded duration count from P1 ON
                self.event("info", f"Zone {z.name}: P1 ON from the {self.source} tank "
                                   f"(moisture {m}%, {now - self.valves_sent_at:.1f} s after the valves)")
                self._schedule_status()
            elif now - self.phase_since > self.s.mv1_timeout_s + 5 + self.s.p1_lead_s:
                self.set_lockout(f"Zone {z.name}: water path did not open in time")

        elif self.phase == "running":
            z = self.zones[self.zone]
            m = self._moisture(z)
            if inhibit:
                self._stop_run(inhibit)
            elif self.manual_s and now - self.run_started >= self.manual_s:
                self._stop_run(f"commanded duration reached ({self.manual_s:.0f} s)")
            elif not self.manual_s and m is None:
                self._stop_run(f"zone {z.name} soil sensors not reporting")
            elif not self.manual_s and m >= self.wet_pct(z.name):
                self._stop_run(f"wet ({m:.1f}% >= {self.wet_pct(z.name):g}%)")
            elif not self.manual_s and now - self.run_started >= self.s.max_run_s:
                self._stop_run(f"max run time {self.s.max_run_s / 60:.0f} min reached")
            elif self._no_flow(now):
                self.set_lockout(f"no flow ({self.flow_lpm:.1f} L/min) {self.s.flow_grace_s:.0f} s "
                                 f"after pump start - dry-running pump?")

        elif self.phase == "stopping":
            # Pi ends the run itself: ALL pumps OFF first; the valves go OFF only once
            # every pump has been OFF for 1 s (reconcile enforces it via valves_may_close).
            z = self.zones.get(self.zone)
            for p in PUMPS:
                self.wanted[p] = False
            pumps_off = not self.link.ready or not any(self.link.state[p] for p in PUMPS)
            if pumps_off:
                path = (z.valve, SOURCE_VALVES[self.source])
                for v in path:
                    self.wanted[v] = False
                valves_off = not self.link.ready or not any(self.link.state[v] for v in path)
                if valves_off:
                    self.mv1.request("closed")
                    if self.mv1.state == "closed" and not self.mv1.busy:
                        self.event("info", f"Zone {z.name}: run finished ({self.stop_reason})")
                        if self._soak_after:
                            self.last_run_end[z.name] = now
                        self._to_idle(now)
                    elif self.mv1.failed:
                        self.set_lockout(self.mv1.failed)
                        self._to_idle(now)

    def _to_idle(self, now):
        self.phase, self.phase_since, self.zone, self.source = "idle", now, None, None
        self.manual_s = None
        self.valves_sent_at = None

    def _start_run(self, zone_name, now, source=None, manual_s=None):
        z = self.zones[zone_name]
        self.zone = zone_name
        self.source = source or self.select_source()
        self.manual_s = manual_s
        self.phase, self.phase_since = "opening", now
        self.stop_reason = None
        self.valves_sent_at = now      # floor; the actual valve ON commands follow (reconcile)
        why = (f"cloud command, {manual_s:.0f} s" if manual_s
               else f"dry ({self._moisture(z)}% < {self.dry_pct(zone_name):g}%)")
        self.event("info", f"Zone {zone_name}: {why} - "
                           f"opening {SOURCE_VALVES[self.source]} ({self.source} tank) + MV1 + {z.valve}")
        self.mv1.request("open")
        self._schedule_status()

    def _stop_run(self, reason, soak=True):
        if self.phase not in ("opening", "running"):
            return
        self.stop_reason = reason
        self._soak_after = soak and not self.manual_s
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
            "source": self.source,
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
        moist = " ".join(f"Z{z.name} {m:4.1f}%" if (m := self._moisture(z)) is not None
                         else f"Z{z.name}   -- " for z in self.zones.values())
        tanks = " ".join(f"{k} {v:3.0f}%" for k, v in sorted(self.sensors.get("tank_pct", {}).items()))
        outs = "".join(str(int(self.link.state[n])) for n in OUTPUTS)
        phase = self.phase + (f" Z{self.zone}/{self.source}" if self.zone else "")
        extra = f" | LOCKOUT: {self.lockout}" if self.lockout else ""
        if self._shut_down:
            extra += " | STOPPED"          # normal shutdown closed the port: not a fault
        elif not self.link.ready:
            extra += " | LINK DOWN"
        elif self.link.stopping:
            extra += " | MEGA STOPPING"
        return (f"[{t:6.1f}s] {phase:<18} | {moist} | tanks {tanks} | MV1 {self.mv1.state:<6} | "
                f"SV1-4,P1,P2 {outs} | flow {self.flow_lpm:4.1f} L/min{extra}")


# --------------------------------------------------------------------------
# Simulation scenarios: one fault injected shortly after the first pump start
# --------------------------------------------------------------------------
SCENARIOS = {
    "normal":   "Zone 1 is dry: SV1 + SV3 + MV1 -> P1, water until wet, close everything",
    "noflow":   "Pipe blocked 3 s after pump start -> no-flow lockout",
    "reboot":   "Mega brown-out 5 s into the run -> link lost in bootloader, reconnect, zone restarts",
    "stall":    "Pi control loop hangs 4 s -> Mega watchdog cuts outputs, Pi restores them",
    "tankempty": "Water tank drops below the tank-empty level mid-run -> P1 stops, no restart",
    "interlock": "SV2 relay sticks ON mid-run (both sources open) -> P1 OFF + lockout",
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
        elif self.name == "tankempty":
            self.world.tanks["water"] = 10.0
        elif self.name == "interlock":
            self.mega._set("SV2", True)     # fault on the Mega side, not a Pi command
        elif self.name == "mute":
            self.mega.mute(4.0)
        elif self.name == "rain":
            self.world.rain = True


def build_simulation(clock, settings, storage, speed=30.0, mega_proto="2", mega_max_on_s=None,
                     moisture=None, tanks=None, mv1_travel_s=0.5, mv1_async=True,
                     mega_transport=None, wallclock=time.localtime, valve=None):
    """Controller wired to SimulatedMega (or another transport) + World + MV1 (simulated
    unless a real driver is passed as `valve`)."""
    from edge.mega_sim import SimulatedMega, World

    sim_mega = SimulatedMega(clock, proto=mega_proto, pulses_per_litre=settings.pulses_per_litre,
                             **({"max_on_s": mega_max_on_s} if mega_max_on_s else {}))
    valve = valve or MV1Valve(travel_s=mv1_travel_s)
    world = World(clock, sim_mega, valve,
                  sensor_valves={s: z.valve for z in settings.zones for s in z.sensors},
                  speed=speed, seed=1, tanks=tanks,
                  moisture=moisture or {"SM1A": 26.0, "SM1B": 28.0, "SM2A": 37.0, "SM2B": 39.0})
    transport = mega_transport or sim_mega
    link = MegaLink(lambda: transport, clock=clock)
    if mega_transport is not None:
        world.outputs = lambda: link.state   # water follows what the other Mega reports
    mv1 = MV1Control(valve, clock, run_async=mv1_async)
    controller = Controller(link, mv1, world.read_sensors, storage, clock=clock,
                            settings=settings, simulated=valve.simulated, wallclock=wallclock)
    return controller, sim_mega, world


def main(argv=None):
    parser = argparse.ArgumentParser(description="Rayye edge decision-maker")
    parser.add_argument("--duration", type=float, help="stop after N seconds (default: run forever)")
    parser.add_argument("--speed", type=float, default=30.0,
                        help="simulation: soil/tank change N x faster than real time (default 30)")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="normal")
    parser.add_argument("--source", choices=("water", "fert", "schedule"), default="water",
                        help="which tank feeds P1: water (SV1), fert (SV2), or schedule (--fert-hours)")
    parser.add_argument("--fert-hours", default="",
                        help="schedule mode: comma list of local hours using fertigation, e.g. 6,18")
    parser.add_argument("--port", help="drive a REAL Mega on this serial port (no-flow check ON)")
    parser.add_argument("--bench", action="store_true",
                        help="DRY bench test only (LEDs / empty pipes): turn OFF the no-flow (dry-pump) check")
    parser.add_argument("--mega-sim", help="path to the compiled C++ firmware simulator (host_test/mega_sim)")
    parser.add_argument("--db", help="SQLite file (default: data/sim.db in simulation)")
    parser.add_argument("--reset-lockout", action="store_true", help="clear a stored lockout and start")
    parser.add_argument("--cloud", action="store_true", help="talk to the cloud: heartbeats, command poller, telemetry upload (needs .env)")
    parser.add_argument("--sensors", choices=("sim", "ble"), default="sim",
                        help="sim (default): simulated soil + tanks; ble: ESP32 nodes over BLE (needs bleak)")
    parser.add_argument("--ble", default="soil,tanks",
                        help="with --sensors ble: which readings come over BLE: soil,tanks (default), soil or tanks")
    parser.add_argument("--ble-config", help="with --sensors ble: calibration / rule overrides "
                                             "(default data/ble_nodes.json if present)")
    parser.add_argument("--ble-adapter", help="with --sensors ble: BLE adapter, e.g. hci0")
    parser.add_argument("--no-refill", action="store_true",
                        help="turn off the automatic P2 refill (<= 25 %% -> 90 %%, max 300 s, not during a zone run)")
    parser.add_argument("--mv1", choices=MV1_DRIVERS, default=os.getenv("RAYYE_MV1", "sim").strip().lower() or "sim",
                        help="MV1 driver: sim (default) or tuya (real valve over local Wi-Fi, needs tinytuya)")
    parser.add_argument("--tuya-devices", default=os.getenv("RAYYE_TUYA_DEVICES", "").strip()
                        or str(BASE_DIR / "devices.json"),
                        help="with --mv1 tuya: tinytuya wizard devices.json on the Pi (id + local key; never in the repo)")
    parser.add_argument("--mv1-name", default=os.getenv("RAYYE_MV1_NAME", "").strip() or None,
                        help="with --mv1 tuya: device name in devices.json (needed if it lists more than one)")
    parser.add_argument("-v", "--verbose", action="store_true", help="log every serial line")
    args = parser.parse_args(argv)
    if args.mv1 not in MV1_DRIVERS:       # a bad RAYYE_MV1 bypasses argparse's choices
        parser.error(f"RAYYE_MV1 / --mv1 must be one of {', '.join(MV1_DRIVERS)}, not {args.mv1!r}")
    ble_setup = _ble_setup(parser, args) if args.sensors == "ble" else None

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")

    if not Config.SIMULATION_MODE:
        print("SIMULATION_MODE=false is not supported yet. Run with SIMULATION_MODE=true and pick the "
              "real parts with --port, --sensors ble and --mv1 tuya.", file=sys.stderr)
        return 2

    clock = RealClock
    settings = Settings()
    if args.source == "schedule":
        settings.source_mode = "schedule"
        settings.fert_hours = tuple(int(h) for h in args.fert_hours.split(",") if h.strip())
    else:
        settings.source = args.source
    no_flow_off = None                        # why the no-flow (dry-pump) check is off, if it is
    if args.bench:
        no_flow_off = "--bench"
    elif args.mega_sim and not args.port:
        # The C++ simulator has no idea about our simulated water: FLOW stays 0.
        no_flow_off = "--mega-sim has no flow model"
    settings.flow_check = no_flow_off is None
    settings.mv1_driver = args.mv1
    try:
        valve = None if args.mv1 == "sim" else make_mv1(
            args.mv1, devices_path=args.tuya_devices, name=args.mv1_name,
            address=os.getenv("RAYYE_MV1_IP", "").strip() or None,
            dps=os.getenv("RAYYE_MV1_DPS", "").strip() or "1")
    except MV1ConfigError as error:
        parser.error(str(error))           # exit 2: config error, systemd does not retry
    db = Path(args.db) if args.db else BASE_DIR / "data" / "sim.db"
    storage = Storage(db)

    transport = None
    if args.port:
        transport = SerialTransport(args.port)
    elif args.mega_sim:
        transport = ProcessTransport(args.mega_sim)

    if args.no_refill:
        settings.refill = replace(settings.refill, enabled=False)
    controller, sim_mega, world = build_simulation(clock, settings, storage, speed=args.speed,
                                                   mega_transport=transport, valve=valve)
    if valve is not None:
        controller.event("info", f"MV1 (tuya) state at start: {valve.read_state()} - closing it while idle")
    scanner = None
    if ble_setup:
        from edge.ble_sensors import BleakNodeScanner, install
        cfg, replace_set = ble_setup
        cache, _, _ = install(controller, cfg, replace=replace_set)
        scanner = BleakNodeScanner(cache, adapter=args.ble_adapter or cfg.adapter).start()
    startup_lockout(controller, reset_requested=args.reset_lockout,
                    simulation_mode=Config.SIMULATION_MODE, real_port=args.port)
    if no_flow_off:
        controller.event("warning", f"NO-FLOW (DRY-PUMP) CHECK IS OFF ({no_flow_off}): P1 will NOT be "
                                    "stopped if no water flows - never use this with water in the system")

    if transport is not None and args.scenario not in ("normal", "stall", "tankempty", "rain"):
        parser.error(f"scenario '{args.scenario}' needs the built-in Python Mega simulator")

    hook = ScenarioHook(args.scenario, clock, mega=sim_mega, world=world)

    mega_desc = args.port or args.mega_sim or "Python SimulatedMega"
    sensors_desc = (f"BLE {','.join(ble_setup[1])} (rest simulated x{args.speed:g})" if ble_setup
                    else f"simulated x{args.speed:g}")
    mv1_desc = "simulated" if controller.mv1.valve.simulated else f"{args.mv1} (real)"
    print(f"Rayye edge controller | SIMULATION_MODE | Mega: {mega_desc} | MV1: {mv1_desc} | "
          f"sensors: {sensors_desc} | source: {args.source} | scenario: {args.scenario} | log: {db}")
    if ble_setup:
        r = ble_setup[0].tank_rule
        print(f"BLE config: {args.ble_config or ('data/ble_nodes.json' if _BLE_CONFIG.exists() else 'defaults')} | "
              f"tank empty < {r.empty_below_pct:g}% until > {r.recover_above_pct:g}%, stale {r.stale_s:g} s")
    f = controller.refill.rule
    print("P2 auto refill: " + (f"ON at <= {f.start_at_pct:g}% -> {f.stop_at_pct:g}%, max {f.max_run_s:g} s per refill"
                                 + ("" if f.allow_during_zone_run else ", not during a zone run")
                                 if f.enabled else "OFF (--no-refill)"))
    print(f"Watering thresholds (start below / stop at, %): {controller.thresholds_desc()}"
          + (f" | cloud config {controller.thresholds_version}" if controller.thresholds_version else "")
          + (" | updated from GET /devices/{id}/config every 60 s" if args.cloud and Config.API_BASE_URL else ""))
    print("No-flow (dry-pump) check: "
          + (f"OFF ({no_flow_off})" if no_flow_off else
             f"ON (< {settings.min_flow_lpm:g} L/min, {settings.flow_grace_s:g} s after pump start -> lockout)"))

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
        if Config.API_BASE_URL:
            from edge.cloud import start_cloud_threads
            start_cloud_threads(controller)      # commands (5 s) + telemetry (10 s) + config (start, 60 s)

    try:
        controller.run(duration=args.duration, hook=hook)
    finally:
        if scanner:
            scanner.stop()
    print(controller.status_line())
    return 0


_BLE_CONFIG = BASE_DIR / "data" / "ble_nodes.json"


def startup_lockout(controller, reset_requested, simulation_mode, real_port):
    """What happens at start to a lockout stored by an earlier run. Returns "reset" | "kept" | "none".

    * --reset-lockout -> cleared (same as the cloud reset_lockout command).
    * Simulated run (SIMULATION_MODE=true and no real Mega port) -> cleared: every simulated
      run starts from a fresh simulated plant.
    * Real Mega port or SIMULATION_MODE=false -> KEPT: a crash-restart or brown-out reboot must
      not wipe a "no flow / dry pump" lockout; only reset_lockout clears it.
    """
    if not controller.lockout:
        return "none"
    if reset_requested or (simulation_mode and not real_port):
        controller.reset_lockout()
        return "reset"
    print(f"LOCKED OUT (kept from an earlier run): {controller.lockout} - no watering until "
          "--reset-lockout or the cloud reset_lockout command", file=sys.stderr, flush=True)
    return "kept"


def _ble_setup(parser, args):
    """--sensors ble: (BleConfig, sensors BLE replaces). Exits with a clear message on bad flags / no bleak."""
    from edge.ble_config import load_ble_config, parse_ble_list
    try:
        replace_set = parse_ble_list(args.ble)
        cfg = load_ble_config(args.ble_config or (_BLE_CONFIG if _BLE_CONFIG.exists() else None))
    except ValueError as error:
        parser.error(str(error))
    if args.no_refill:
        cfg = replace(cfg, refill=replace(cfg.refill, enabled=False))
    try:
        import bleak  # noqa: F401
    except ImportError:
        parser.error("--sensors ble needs the 'bleak' package: pip install -r requirements.txt")
    return cfg, replace_set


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
