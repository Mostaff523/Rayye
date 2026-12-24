"""Pi side of tank readings on demand. OPT-IN, NOT LIVE YET.

Nothing in edge.main or edge.service imports this module, so the running controller is unchanged.
Today only the simulation (edge/tank_sim.py) uses it. It becomes live once the radio path for the
request works on real hardware (firmware/esp32/tank_radio_test) and edge.main gets a flag for it.

The tanks ESP32 stays awake and listens. It reads when the Pi asks, else every 5 minutes. Rules
added on top of the normal Controller:

  * No pump (P1, P2, also P2 as a manual output) starts before a reading that ANSWERS a request made
    for that start. The node repeats the request number in its reading, so a reading taken before the
    request can never pass, however late it arrives.
  * While a pump runs (valves opening included) the Pi repeats the request every 0.5 s and the node
    reads every 0.5 s. A level older than 15 s stops the pump: the source tank for P1, water for P2.
  * No "stop" message exists. The node goes back to 5 minutes by itself 5 s after the last request
    it heard, so a dead Pi or a lost message cannot leave it in the fast rhythm.
  * With no pump running a level counts for two periods + 60 s (660 s): one missed reading is fine.
    The automatic refill is triggered by these readings, then checked by a requested one.
  * The last level and its time stay available (tank_report); cloud records carry the reading's time.

Everything else (interlocks, valve lead, tank-empty and refill rules, stop order) is the unchanged
edge.main.Controller.
"""

import random
import time
from dataclasses import dataclass, replace

from edge import ble_protocol as bp
from edge.ble_sensors import BleSensorSource, NodeCache, install, merged_reader
from edge.interlocks import REFILL_PUMP
from edge.main import Controller
from edge.mega_link import PUMPS

# --------------------------------------------------------------------------
# Radio messages (PROPOSED, only in firmware/esp32/tank_radio_test). Both are manufacturer data
# under company id 0xFFFF; these are the bytes after the company id.
#   request, Pi -> node:  [0] = 0xA1, [1] node, [2] request number 1..255
#   reading, node -> Pi:  format 1 plus one byte, the number of the newest request heard before the
#                         reading STARTED (0 = the node's own 5-minute reading):
#                         [0] = 4, [1] role, [2] node, [3..6] sequence, [7] number, [8..11] water, fert
# The live decoder ignores both (unknown format).
# --------------------------------------------------------------------------
FORMAT_ANSWER = 4
REQUEST_MAGIC = 0xA1


def encode_request(node, number):
    return bytes([REQUEST_MAGIC, node, number])


def decode_request(payload, node):
    """Request number if this is a request for `node`, else None."""
    if payload is None or len(payload) != 3 or payload[0] != REQUEST_MAGIC or payload[1] != node:
        return None
    return payload[2] or None


def encode_answer(node, seq, number, water, fert):
    inner = bp.encode(node, "tanks", seq, water, fert)
    return bytes([FORMAT_ANSWER]) + inner[1:7] + bytes([number]) + inner[7:]


def split_answer(payload):
    """(the same advert as format 1, request number) or None if the payload is not format 4."""
    if payload is None or len(payload) != bp.payload_len(bp.FORMAT_2CH) + 1 or payload[0] != FORMAT_ANSWER:
        return None
    payload = bytes(payload)
    return bytes([bp.FORMAT_2CH]) + payload[1:7] + payload[8:], payload[7]


@dataclass(frozen=True)
class TankSettings:
    period_s: float = 300.0          # the node's own rhythm without requests (same value in the node)
    live_s: float = 0.5              # node: time between readings while it hears requests
    lease_s: float = 5.0             # node: keeps that up this long after the last request it heard
    request_s: float = 0.5           # Pi: repeats the request this often
    run_stale_s: float = 15.0        # a pump runs: older = stop (decided 2026-12-24)
    start_fresh_s: float = 5.0       # a pump starts: the answering reading is no older than this
    answer_s: float = 15.0           # a commanded start waits this long for the answer, then it is dropped

    def __post_init__(self):
        if self.period_s < 10:
            raise ValueError("period_s must be at least 10 s")

    @property
    def idle_stale_s(self):
        return 2 * self.period_s + 60.0


class TankLink:
    """The requests the Pi sends, and which request each level answers.

    send(number) is the radio: fire and forget, may be lost."""

    def __init__(self, cache, send, settings, number=0, save=lambda number: None):
        self.cache = cache
        self.send = send
        self.s = settings
        self.number = number
        self.save = save
        self._issued = {}        # request number -> when this process first used it
        self._answers = {}       # tank -> when the request answered by its last level was made
        self._next_send = float("-inf")

    def feed(self, payload, rssi=None):
        """Every advert goes through here. Other formats go straight to the normal cache."""
        parts = split_answer(payload)
        if parts is None:
            return self.cache.feed(payload, rssi)
        inner, number = parts
        adv = self.cache.feed(inner, rssi)
        if adv:
            for tank, raw in zip(self.cache.cfg.nodes[adv.node_id].channels, adv.channels):
                if raw is not None:
                    self._answers[tank] = self._issued.get(number, float("-inf"))
        return adv

    def new_request(self, now):
        self.number = self.number % 255 + 1
        self.save(self.number)               # a restarted Pi must not reuse the number still on air
        self._issued[self.number] = now
        self._next_send = float("-inf")

    def hold(self, now):
        """Repeat the current request."""
        if not self._issued:
            self.new_request(now)
        if now >= self._next_send:
            self._next_send = now + self.s.request_s
            self.send(self.number)

    def age(self, tank):
        item = self.cache.values.get(tank)
        return float("inf") if item is None else self.cache.clock() - item[1]

    def answered(self, tank, since):
        """The level answers a request made at or after `since`, and is still fresh."""
        return self._answers.get(tank, float("-inf")) >= since and self.age(tank) <= self.s.start_fresh_s


class DemandSource(BleSensorSource):
    """Tank % with a stale limit that depends on whether a pump runs. Soil as live."""

    def __init__(self, cache, settings, pumping):
        super().__init__(cache)
        limit = lambda s: replace(cache.cfg, tank_rule=replace(cache.cfg.tank_rule, stale_s=s))
        self._idle, self._run = limit(settings.idle_stale_s), limit(settings.run_stale_s)
        self._pumping = pumping

    def tanks(self):
        self.cfg = self._run if self._pumping() else self._idle
        return super().tanks()


class TankDemandController(Controller):

    def __init__(self, *args, tank_link, wall_time=time.time, **kwargs):
        super().__init__(*args, **kwargs)
        self.tank = tank_link
        self.wall_time = wall_time
        self.pending = None          # commanded pump start waiting for its reading
        self._asks = {}              # what a reading is wanted for -> since when
        self._asked = set()          # ... the ones still wanted in this tick
        self._silence_said = False
        self._heard_first = False
        self._sent = {}              # tank -> time of the reading last queued for the cloud

    def pumping(self):
        return (self.phase in ("opening", "running") or self.refill.running or REFILL_PUMP in self.manual
                or any(self.link.state[p] for p in PUMPS))

    def _level(self, tank):
        return self.sensors.get("tank_pct", {}).get(tank)

    def _answered(self, what, tank):
        """Ask for a reading for this purpose (once) and say whether it has arrived."""
        self._asked.add(what)
        if what not in self._asks:
            now = self.clock.now()
            self._asks[what] = now
            self.tank.new_request(now)
        ok = self.tank.answered(tank, self._asks[what])
        if ok:
            self._silence_said = False
        return ok

    # ----------------------------------------------------------- every tick
    def _decide(self, now):
        self._asked = set()
        if not self._heard_first and now - self.started_at < self.tank.s.answer_s:
            # After a Pi start: do not wait up to 5 minutes for the first level.
            self._heard_first = any([self._answered("first reading", t) for t in self.tank.cache.cfg.tanks])
        limit = f"no level reading for {self.tank.s.run_stale_s:.0f} s"
        if self.phase in ("opening", "running") and self._level(self.source) is None:
            self._stop_run(f"{self.source} tank: {limit}")
        if REFILL_PUMP in self.manual and self._level(self.refill.rule.tank) is None:
            del self.manual[REFILL_PUMP]
            self.event("warning", f"Manual {REFILL_PUMP}: off ({self.refill.rule.tank} tank: {limit})")
        if self.pending:
            self._try_pending(now)
        super()._decide(now)
        if (self.wanted[REFILL_PUMP] and not self.link.state[REFILL_PUMP]
                and self.tank.age(self.refill.rule.tank) > self.tank.s.start_fresh_s):
            self.wanted[REFILL_PUMP] = False         # e.g. the Mega rebooted: wait for a fresh level
        self._asks = {what: since for what, since in self._asks.items() if what in self._asked}
        if self._asks and not self._silence_said and now - min(self._asks.values()) > self.tank.s.answer_s:
            self._silence_said = True
            self.event("warning", f"Tank node does not answer ({', '.join(self._asks)}) - no pump starts")
        if self._asks or self.pumping():
            self.tank.hold(now)

    def _pump_allowed(self):
        return super()._pump_allowed() and self.tank.age(self.source) <= self.tank.s.start_fresh_s

    # ------------------------------------------------------------ zone runs
    def _start_run(self, zone_name, now, source=None, manual_s=None):
        """The one door every run goes through (automatic and commanded)."""
        source = source or self.select_source()
        if self.pending:
            return                                   # a commanded start goes first
        if self._answered(f"zone run from the {source} tank", source):
            super()._start_run(zone_name, now, source=source, manual_s=manual_s)
        elif manual_s is not None:
            self._wait(f"zone {zone_name} run", lambda: self._commanded_run(zone_name, source, manual_s))

    def _commanded_run(self, zone_name, source, manual_s):
        """None = still waiting, "" = started, else the reason it is refused."""
        reason = self._inhibit(source)               # the reading may show an empty tank
        if reason:
            return reason
        if self.phase != "idle" or not self._answered(f"zone run from the {source} tank", source):
            return None
        self.pending = None
        self._start_run(zone_name, self.clock.now(), source=source, manual_s=manual_s)
        return ""

    # -------------------------------------------------- commanded starts
    def _wait(self, title, attempt):
        self.pending = {"title": title, "attempt": attempt, "until": self.clock.now() + self.tank.s.answer_s}

    def _try_pending(self, now):
        if now >= self.pending["until"]:
            return self._drop_pending(f"the tank node did not answer within {self.tank.s.answer_s:.0f} s")
        result = self.pending["attempt"]()
        if result:
            self._drop_pending(result)
        elif result == "":
            self.pending = None

    def _drop_pending(self, why, severity="warning"):
        if self.pending:
            title, self.pending = self.pending["title"], None
            self.event(severity, f"Waiting {title} cancelled - {why}")

    def _accepted(self):
        return "done", (f"accepted: {self.pending['title']} waits for a new tank reading "
                        f"(up to {self.tank.s.answer_s:.0f} s)")

    def _cmd_busy(self):
        if self.pending:
            return f"{self.pending['title']} is already waiting for a tank reading; stop_all first"
        return super()._cmd_busy()

    def _cmd_water_zone(self, args):
        result = super()._cmd_water_zone(args)
        return self._accepted() if result[0] == "done" and self.pending else result

    def _cmd_refill_tank(self, args):
        if self.pending:
            return "rejected", self._cmd_busy()
        # All of the live command's own checks, without starting: with no level it stops at the last one.
        known, tank = self.sensors, self.refill.rule.tank
        self.sensors = {**known, "tank_pct": {}}
        try:
            result = super()._cmd_refill_tank(args)
        finally:
            self.sensors = known
        if result != ("rejected", f"no {tank} tank level reading"):
            return result
        start = super()._cmd_refill_tank

        def attempt():
            if not self._answered("refill command", tank):
                return None
            verdict, detail = start(args)
            return "" if verdict == "done" else detail
        self._wait("refill", attempt)
        return self._accepted()

    def _cmd_set_actuator(self, args):
        if self.pending and args.get("on"):
            return "rejected", self._cmd_busy()
        result = super()._cmd_set_actuator(args)
        if result[0] != "done" or args.get("actuator") != REFILL_PUMP or not args.get("on"):
            return result
        del self.manual[REFILL_PUMP]                 # allowed, but not before the reading
        self.wanted[REFILL_PUMP] = False
        start = super()._cmd_set_actuator

        def attempt():
            if not self._answered("manual P2", self.refill.rule.tank):
                return None
            verdict, detail = start(args)
            return "" if verdict == "done" else detail
        self._wait(f"manual {REFILL_PUMP}", attempt)
        return self._accepted()

    def _cmd_stop_all(self):
        waiting = self.pending and self.pending["title"]
        self._drop_pending("cloud stop_all", severity="info")
        result, detail = super()._cmd_stop_all()
        return result, (f"cancelled the waiting {waiting}; " if waiting else "") + detail

    def set_lockout(self, reason):
        self._drop_pending(f"lockout: {reason}")
        super().set_lockout(reason)

    # ------------------------------------------------------ automatic refill
    def refill_wanted(self):
        """The live rule, but a start needs an answered request first. After a stop because the node
        went silent the automatic refill rests for cooldown_s: otherwise a node that comes and goes
        would restart P2 again and again, each time with a new 300 s cap (dry well)."""
        rule, now = self.refill.rule, self.clock.now()
        level = self._level(rule.tank)
        if self.refill.running:
            on = super().refill_wanted()
            if not on and level is None:
                self._refill_hold_until = max(self._refill_hold_until, now + rule.cooldown_s)
            return on
        due = (rule.enabled and not self.lockout and self.link.ready and level is not None
               and level <= rule.start_at_pct
               and (self.phase == "idle" or rule.allow_during_zone_run)
               and now >= max(self.refill.rest_until, self._refill_hold_until))
        if due and self._answered("automatic refill", rule.tank):
            return super().refill_wanted()
        self.manual_refill = self._refill_stop = None
        return False

    # -------------------------------------------------- levels with their time
    def tank_report(self):
        """{"water": {"pct", "age_s", "at", "stale"}, ...}; pct is None if never heard.
        `at` = wall time the reading arrived. The last level stays here however old it is."""
        limit = self.tank.s.run_stale_s if self.pumping() else self.tank.s.idle_stale_s
        out = {}
        for tank, cal in self.tank.cache.cfg.tanks.items():
            raw = self.tank.cache.values.get(tank, (None, None))[0]
            age = None if raw is None else self.tank.age(tank)
            out[tank] = {"pct": cal.pct(raw), "age_s": None if age is None else round(age, 1),
                         "at": None if age is None else self.wall_time() - age,
                         "stale": age is None or age > limit}
        return out

    def _queue_cloud_records(self):
        """As live, except tanks: only NEW readings, stamped with their own time. (The live code stamps
        the upload time, which would make a 5-minute-old level look new every 5 s.)"""
        known = self.sensors
        self.sensors = {**known, "tank_pct": {}}
        try:
            super()._queue_cloud_records()
        finally:
            self.sensors = known
        for tank, r in self.tank_report().items():
            at = self.tank.cache.values.get(tank, (None, None))[1]
            if r["pct"] is not None and at != self._sent.get(tank):
                self._sent[tank] = at
                self.storage.enqueue_record("tank_level", {"sensor_id": f"tank-{tank}", "value": r["pct"]}, r["at"])

    def snapshot(self):
        return {**super().snapshot(), "tank_readings": self.tank_report(),
                "waiting_start": self.pending and self.pending["title"]}


def build_controller(link, base_read, storage, send, cfg, clock, settings, tank=None,
                     wall_time=time.time, **kwargs):
    """Controller + TankLink with BLE soil and tanks. base_read() supplies the rest (rain)."""
    tank = tank or TankSettings()
    cache = NodeCache(cfg, clock=clock.now)
    number = storage.get_setting("tank_request_number", None)
    tank_link = TankLink(cache, send, tank, number=random.randint(0, 254) if number is None else number,
                         save=lambda n: storage.set_setting("tank_request_number", n))
    controller = TankDemandController(link, base_read, storage, clock=clock, settings=settings,
                                      tank_link=tank_link, wall_time=wall_time, **kwargs)
    controller.read_sensors = merged_reader(base_read, DemandSource(cache, tank, controller.pumping))
    install(controller, cfg, cache=cache, replace=())           # tank-empty and refill rules, as live
    return controller
