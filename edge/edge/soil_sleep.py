"""Pi side of the deep-sleeping soil node (docs/DECISIONS.md 2026-12-24). OPT-IN, NOT LIVE YET.

Nothing in edge.main or edge.service imports this module, so the running controller is unchanged.
Today only the simulation (edge/soil_sim.py) uses it. It becomes live once a real radio path for
"stay awake" exists (StayAwakeLink.send) and edge.main gets a flag for it.

The node wakes every 5 minutes, reads its 4 sensors, advertises them, listens briefly for
"stay awake" and sleeps again. The rules added on top of the normal Controller:

  * P1 (and the valves) start only after the node CONFIRMED it stays awake and sent a reading
    of this wake. Until then an automatic run waits, and a water_zone command waits at most one wake.
  * "Stay awake" is a lease (30 s) that the Pi renews while it wants the node. If the Pi dies the
    lease runs out and the node sleeps again; the node also has its own hard cap.
  * While watering (valves opening + P1 running) a soil reading AND the level of the tank in use
    count for 15 s only. A silent soil or tank node therefore stops ANY run after 15 s, also a
    commanded one (which ignores soil otherwise). Outside watering: soil 660 s, tanks 60 s as live.
  * A run starts only with a tank level at most 10 s old, else it waits like it waits for the node:
    a 40 s old level is fine when idle, but would end the run again before P1 starts.
  * check_moisture: the last reading with its age, "waiting" until a newer one arrives.
  * Every sensor's own value and time stay available (sensor_report), and the cloud records carry
    the time of the reading, not the time of the upload.

Everything else (interlocks, 3 s valve lead, tank rules, no-flow, lockout, stop order) is the
unchanged edge.main.Controller.
"""

import time
from dataclasses import dataclass, replace

from edge import ble_protocol as bp
from edge.ble_sensors import BleSensorSource, NodeCache, install, merged_reader
from edge.main import Controller

# --------------------------------------------------------------------------
# Advert format 3 (PROPOSED, not in any firmware): format 2 plus one byte, the seconds of
# stay-awake the node still has (0 = it will sleep after its listening time).
#   [0] = 3, [1] role, [2] node, [3..6] sequence, [7] seconds left, [8..15] SM1A SM1B SM2A SM2B
# Seconds and not just a yes/no bit: a node about to sleep would still say "yes".
# 16 bytes do not fit next to the 9-byte name "esp32-1" (32 > 31), so the name must be dropped or
# shortened; the Pi does not use it. The sequence must survive deep sleep (RTC memory): NodeCache
# treats an unchanged sequence as a repeat of the old reading.
# --------------------------------------------------------------------------
FORMAT_SLEEP = 3


def encode_sleep(node, seq, left_s, *channels):
    inner = bp.encode(node, "soil", seq, *channels)
    return bytes([FORMAT_SLEEP]) + inner[1:7] + bytes([min(255, max(0, int(left_s)))]) + inner[7:]


def split_sleep(payload):
    """(the same advert as format 2, seconds left) or None if the payload is not format 3."""
    if payload is None or len(payload) != bp.payload_len(bp.FORMAT_4CH) + 1 or payload[0] != FORMAT_SLEEP:
        return None
    payload = bytes(payload)
    return bytes([bp.FORMAT_4CH]) + payload[1:7] + payload[8:], payload[7]


@dataclass(frozen=True)
class SleepSettings:
    wake_s: float = 300.0            # the node's wake interval
    idle_stale_s: float = 660.0      # outside watering: one missed wake is fine, two are not
    run_stale_s: float = 15.0        # during watering, soil and tank (decided 2026-12-24, was 60)
    start_fresh_s: float = 10.0      # start: the soil and tank readings are no older than this ...
    start_left_s: float = 15.0       # ... and the node stays awake at least this much longer
    lease_s: float = 30.0            # one "stay awake" keeps the node up this long
    renew_s: float = 0.5             # how often the Pi repeats it while it wants the node
    wait_margin_s: float = 30.0      # a commanded run waits wake_s + this, then it is dropped


class StayAwakeLink:
    """What the Pi knows about the node, and the "stay awake" it sends.

    send(lease_s) is the radio: fire and forget, may be lost. The answer is
    the "seconds left" byte in the node's next adverts."""

    def __init__(self, cache, send, sleep=None):
        self.cache = cache
        self.send = send
        self.sleep = sleep or SleepSettings()
        self.awake_until = float("-inf")   # by the node's own word
        self._next_send = float("-inf")

    def feed(self, payload, rssi=None):
        """Every advert goes through here. Other formats go straight to the normal cache."""
        parts = split_sleep(payload)
        if parts is None:
            return self.cache.feed(payload, rssi)
        inner, left_s = parts
        adv = bp.decode(inner)
        node = adv and self.cache.cfg.nodes.get(adv.node_id)
        if node and node.role == adv.role == "soil":
            self.awake_until = self.cache.clock() + left_s if left_s else float("-inf")
        return self.cache.feed(inner, rssi)

    def confirmed(self, now):
        return self.awake_until - now >= self.sleep.start_left_s

    def ready(self, sensors, now):
        """Confirmed awake AND at least one of these sensors has a reading of this wake."""
        return (self.confirmed(now)
                and any(self.cache.fresh(s, self.sleep.start_fresh_s) is not None for s in sensors))

    def hold(self, now):
        if now >= self._next_send:
            self._next_send = now + self.sleep.renew_s
            self.send(self.sleep.lease_s)


class SleepySource(BleSensorSource):
    """Soil and tank % with stale limits that depend on whether water is running."""

    def __init__(self, cache, sleep, watering):
        super().__init__(cache)
        self._idle = replace(cache.cfg, soil_stale_s=sleep.idle_stale_s)
        self._run = replace(cache.cfg, soil_stale_s=sleep.run_stale_s,
                            tank_rule=replace(cache.cfg.tank_rule, stale_s=sleep.run_stale_s))
        self._watering = watering

    def _pick_limits(self):
        self.cfg = self._run if self._watering() else self._idle

    def soil(self):
        self._pick_limits()
        return super().soil()

    def tanks(self):
        self._pick_limits()
        return super().tanks()


class SleepyNodeController(Controller):

    def __init__(self, *args, node_link, wall_time=time.time, **kwargs):
        super().__init__(*args, **kwargs)
        self.node = node_link
        self.wall_time = wall_time
        self.pending = None          # commanded run waiting for the node
        self.check = None            # check_moisture request: {"asked_at", "answered_at"}
        self._want_node = False      # an automatic run wants the node (set every tick)
        self._waiting_said = False
        self._soil_sent = {}         # sensor -> time of the reading last queued for the cloud

    def watering(self):
        return self.phase in ("opening", "running")

    # ------------------------------------------------------------- run start
    def _tank_fresh(self, source):
        return self.node.cache.fresh(source or self.select_source(), self.node.sleep.start_fresh_s) is not None

    def _start_run(self, zone_name, now, source=None, manual_s=None):
        """The one door every run goes through (automatic and commanded)."""
        if (self.node.ready(self.zones[zone_name].sensors, now) and self._tank_fresh(source)
                and not self.pending):
            self._waiting_said = False
            return super()._start_run(zone_name, now, source=source, manual_s=manual_s)
        if manual_s is not None:
            self.pending = {"zone": zone_name, "source": source, "manual_s": manual_s,
                            "until": now + self.node.sleep.wake_s + self.node.sleep.wait_margin_s}
        elif not self.pending:
            self._want_node = True
            if not self._waiting_said:
                self._waiting_said = True
                self.event("info", f"Zone {zone_name}: dry ({self._moisture(self.zones[zone_name])}%) - "
                                   "asking the soil node to stay awake")

    def _pump_allowed(self):
        return super()._pump_allowed() and self.node.ready(self.zones[self.zone].sensors, self.clock.now())

    def _drop_pending(self, why, severity="warning"):
        if self.pending:
            zone, self.pending = self.pending["zone"], None
            self.event(severity, f"Zone {zone}: waiting run cancelled - {why}")

    def _decide(self, now):
        self._want_node = False
        if self.phase == "opening" and not self.node.confirmed(now):
            # P1 has not started. Without this the wait would end in the "water path" lockout.
            self._stop_run("soil node no longer confirms it is awake", soak=False)
        elif self.watering() and self._moisture(self.zones[self.zone]) is None:
            self._stop_run(f"zone {self.zone}: no soil reading for {self.node.sleep.run_stale_s:.0f} s "
                           "(node silent)")
        elif self.watering() and self.sensors.get("tank_pct", {}).get(self.source) is None:
            # The tank guard would stop it as well, but its text names the 60 s idle limit.
            self._stop_run(f"{self.source} tank: no level reading for {self.node.sleep.run_stale_s:.0f} s")
        if self.pending:
            self._try_pending(now)
        super()._decide(now)
        if self.watering() or self.pending or self._want_node:
            self.node.hold(now)
        else:
            self._waiting_said = False
        self._check_answer()

    def _try_pending(self, now):
        p = self.pending
        if now >= p["until"]:
            return self._drop_pending(f"the soil node did not confirm within "
                                      f"{self.node.sleep.wake_s + self.node.sleep.wait_margin_s:.0f} s")
        if self.phase != "idle" or not self.node.ready(self.zones[p["zone"]].sensors, now):
            return
        reason = self._inhibit(p["source"])       # the world may have changed while waiting
        if reason:
            return self._drop_pending(reason)
        if not self._tank_fresh(p["source"]):
            return                                # 10-60 s old: a new level, or the 60 s limit, decides
        self.pending = None
        self._start_run(p["zone"], now, source=p["source"], manual_s=p["manual_s"])

    # -------------------------------------------------------------- commands
    def execute_command(self, command):
        if command.get("type") == "check_moisture":
            return self._cmd_check_moisture()
        return super().execute_command(command)

    def _cmd_water_zone(self, args):
        result, detail = super()._cmd_water_zone(args)
        if result == "done" and self.pending:
            wait = self.pending["until"] - self.clock.now()
            detail = f"run accepted: zone {self.pending['zone']} waits for the soil node (up to {wait:.0f} s)"
        return result, detail

    def _cmd_busy(self):
        if self.pending:
            return f"zone {self.pending['zone']} is already waiting for the soil node; stop_all first"
        return super()._cmd_busy()

    def _cmd_set_actuator(self, args):
        if self.pending and args.get("on"):
            return "rejected", self._cmd_busy()
        return super()._cmd_set_actuator(args)

    def _cmd_stop_all(self):
        waiting = self.pending and self.pending["zone"]
        self._drop_pending("cloud stop_all", severity="info")
        result, detail = super()._cmd_stop_all()
        return result, (f"cancelled the waiting zone {waiting} run; " if waiting else "") + detail

    def set_lockout(self, reason):
        self._drop_pending(f"lockout: {reason}")
        super().set_lockout(reason)

    # -------------------------------------------------- readings with their time
    def sensor_report(self):
        """{"SM1A": {"zone", "pct", "age_s", "at", "stale"}, ...}; pct is None if never heard.
        `at` = wall time of the reading. For the zone screen."""
        limit = self.node.sleep.run_stale_s if self.watering() else self.node.sleep.idle_stale_s
        cache, now, wall = self.node.cache, self.clock.now(), self.wall_time()
        with cache._lock:
            values = dict(cache.values)
        out = {}
        for z in self.zones.values():
            for s in z.sensors:
                raw, at = values.get(s, (None, None))
                age = None if at is None else now - at
                out[s] = {"zone": z.name, "pct": cache.cfg.soil[s].pct(raw),
                          "age_s": None if age is None else round(age, 1),
                          "at": None if age is None else wall - age,
                          "stale": age is None or age > limit}
        return out

    def _cmd_check_moisture(self):
        self.check = {"asked_at": self.clock.now(), "answered_at": None}
        last = ", ".join(f"{s} {r['pct']}% ({r['age_s']:.0f} s ago)" if r["pct"] is not None
                         else f"{s} no reading yet" for s, r in self.sensor_report().items())
        return "done", f"waiting for the next wake; last reading: {last}"

    def moisture_check(self):
        """None (never asked) or {"status": "waiting" | "updated", "asked_at", "sensors"}."""
        if self.check is None:
            return None
        return {"status": "waiting" if self.check["answered_at"] is None else "updated",
                "asked_at": self.check["asked_at"], "sensors": self.sensor_report()}

    def _check_answer(self):
        if self.check is None or self.check["answered_at"] is not None:
            return
        with self.node.cache._lock:
            newest = max((at for s, (_, at) in self.node.cache.values.items()
                          if s in self.node.cache.cfg.soil), default=None)
        if newest is not None and newest > self.check["asked_at"]:
            self.check["answered_at"] = newest
            self.event("info", "Moisture check answered: " + ", ".join(
                f"{s} {r['pct']}%" for s, r in self.sensor_report().items() if r["pct"] is not None))

    def _queue_cloud_records(self):
        """As the live controller, except soil: one record per NEW reading, stamped with the time it
        was measured. (The live code stamps the upload time, which would make a 5-minute-old value
        look new every 5 s.)"""
        soil = self.sensors.pop("soil_moisture", {})
        try:
            super()._queue_cloud_records()
        finally:
            self.sensors["soil_moisture"] = soil
        for s, r in self.sensor_report().items():
            at = self.node.cache.values.get(s, (None, None))[1]
            if r["pct"] is None or at == self._soil_sent.get(s):
                continue
            self._soil_sent[s] = at
            self.storage.enqueue_record("soil_moisture", {
                "zone_id": int(r["zone"]), "node_id": f"esp32-{r['zone']}", "sensor_id": s,
                "value": r["pct"]}, r["at"])

    def snapshot(self):
        return {**super().snapshot(), "soil_sensors": self.sensor_report(),
                "waiting_run": self.pending and self.pending["zone"],
                "moisture_check": self.check and ("waiting" if self.check["answered_at"] is None else "updated")}


def build_controller(link, base_read, storage, send, cfg, clock, settings, sleep=None,
                     wall_time=time.time, **kwargs):
    """Controller + StayAwakeLink with BLE soil and tanks. base_read() supplies the rest (rain)."""
    sleep = sleep or SleepSettings()
    cache = NodeCache(cfg, clock=clock.now)
    node = StayAwakeLink(cache, send, sleep)
    controller = SleepyNodeController(link, base_read, storage, clock=clock, settings=settings,
                                      node_link=node, wall_time=wall_time, **kwargs)
    controller.read_sensors = merged_reader(base_read, SleepySource(cache, sleep, controller.watering))
    install(controller, cfg, cache=cache, replace=())           # tank-empty and refill rules, as live
    return controller
