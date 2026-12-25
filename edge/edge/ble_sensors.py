"""ESP32 BLE sensor nodes -> the controller's read_sensors() dict.

    BLE adverts --(BleakNodeScanner thread)--> NodeCache.feed()
    Controller.tick() -> read_sensors() -> BleSensorSource.read() -> calibrated %

The nodes send RAW values (soil ADC, tank distance mm); calibration is applied here
(edge/ble_config.py). A channel's value is used only while its last VALID reading is
fresh: a repeated advert with the same sequence number is not a new reading (the BLE
radio keeps advertising even if the node's loop hangs), and an invalid channel (0xFFFF)
keeps the previous valid value until it is older than the stale window.

install() plugs all of it into a Controller built by edge.main.build_simulation, behind
the edge.ble_main flags; edge/main.py itself is unchanged.
"""

import asyncio
import logging
import threading
import time

from edge import ble_protocol
from edge.ble_config import BleConfig
from edge.tank_rules import RefillLogic, TankGuard

log = logging.getLogger("rayye.ble")


class NodeCache:
    """Latest valid reading per channel, thread-safe (fed by the BLE thread)."""

    def __init__(self, cfg=None, clock=time.monotonic):
        self.cfg = cfg or BleConfig()
        self.clock = clock
        self._lock = threading.Lock()
        self.seq = {}            # node id -> last sequence number
        self.seen_at = {}        # node id -> time of the last NEW reading set
        self.values = {}         # channel name -> (raw, time of that valid reading)
        self.rssi = {}
        self.ignored = {}        # reason -> count (unknown node, role mismatch, foreign adverts)

    def _ignore(self, why):
        n = self.ignored.get(why, 0)
        self.ignored[why] = n + 1
        if n == 0:
            log.warning("BLE: ignoring adverts: %s", why)

    def feed(self, payload, rssi=None):
        """One manufacturer-data payload (bytes after company id 0xFFFF). Returns the Advert
        if it was a new reading set, else None."""
        adv = ble_protocol.decode(payload)
        if adv is None:
            return None
        node = self.cfg.nodes.get(adv.node_id)
        if node is None:
            self._ignore(f"unknown node {adv.node_id}")
            return None
        if node.role != adv.role:
            self._ignore(f"{adv.node_id} advertises role {adv.role}, config says {node.role}")
            return None
        if len(adv.channels) != len(node.channels):
            # e.g. a soil board still on the 0.1.0 firmware (2 channels): never guess the mapping.
            self._ignore(f"{adv.node_id} advertises {len(adv.channels)} channels, "
                         f"config says {len(node.channels)}")
            return None
        now = self.clock()
        with self._lock:
            self.rssi[adv.node_id] = rssi
            last = self.seq.get(adv.node_id)
            if last == adv.seq:
                return None                      # same reading repeated
            if last is not None and adv.seq < last:
                log.warning("BLE: %s sequence %d -> %d: node rebooted", adv.node_id, last, adv.seq)
            self.seq[adv.node_id] = adv.seq
            self.seen_at[adv.node_id] = now
            for name, raw in zip(node.channels, adv.channels):   # per sensor
                if raw is not None:
                    self.values[name] = (raw, now)
        return adv

    def fresh(self, name, stale_s):
        """Raw value of a channel if its last valid reading is younger than stale_s, else None."""
        with self._lock:
            item = self.values.get(name)
        if item is None or self.clock() - item[1] > stale_s:
            return None
        return item[0]


class BleSensorSource:
    """Calibrated readings in the controller's format, from a NodeCache."""

    def __init__(self, cache):
        self.cache = cache
        self.cfg = cache.cfg

    def soil(self):
        out = {}
        for node in self.cfg.nodes.values():
            if node.role == "soil":
                for s in node.channels:
                    pct = self.cfg.soil[s].pct(self.cache.fresh(s, self.cfg.soil_stale_s))
                    if pct is not None:
                        out[s] = pct
        return out

    def tanks(self):
        out = {}
        for node in self.cfg.nodes.values():
            if node.role == "tanks":
                for t in node.channels:
                    pct = self.cfg.tanks[t].pct(self.cache.fresh(t, self.cfg.tank_rule.stale_s))
                    if pct is not None:
                        out[t] = pct
        return out

    def raw(self):
        """Raw values + age per channel and node RSSI - saved in the local telemetry for calibration."""
        now = self.cache.clock()
        with self.cache._lock:
            values = {k: {"raw": raw, "age_s": round(now - at, 1)}
                      for k, (raw, at) in self.cache.values.items()}
            rssi = dict(self.cache.rssi)
        return {"channels": values, "rssi": rssi}


def merged_reader(base_read, source, replace=("soil", "tanks")):
    """read_sensors() that takes the simulated dict and swaps in the BLE soil and/or tanks."""
    replace = set(replace)

    def read():
        sensors = base_read()           # keeps the simulated plant (and rain) stepping
        if "soil" in replace:
            sensors["soil_moisture"] = source.soil()
        if "tanks" in replace:
            sensors["tank_pct"] = source.tanks()
        sensors["ble"] = source.raw()
        return sensors
    return read


def install(controller, cfg, cache=None, replace=("soil", "tanks")):
    """Plug BLE sensors + the tank rules into a Controller (no change to edge/main.py).

    * read_sensors -> simulated dict with BLE soil/tanks swapped in (per `replace`)
    * tank_empty   -> TankGuard (15/25 % hysteresis + stale = empty), for BLE or simulated tanks
    * controller.refill -> RefillLogic(cfg.refill): the controller's own refill_wanted() uses it
      (auto refill, on by default; a stale water-tank level stops it); levels set in the app win over cfg's
    Returns (cache, guard, refill).
    """
    cache = cache or NodeCache(cfg, clock=controller.clock.now)
    guard = TankGuard(cfg.tank_rule)
    refill = RefillLogic(cfg.refill)
    read = merged_reader(controller.read_sensors, BleSensorSource(cache), replace) if replace \
        else controller.read_sensors

    def read_sensors():
        sensors = read()
        guard.update(sensors.get("tank_pct", {}))
        return sensors

    controller.read_sensors = read_sensors
    controller.tank_empty = guard.reason
    controller.refill = refill
    if controller.refill_levels:
        controller.apply_refill_levels(*controller.refill_levels)
    return cache, guard, refill


class BleakNodeScanner:
    """Runs a bleak BLE scan on its own thread/event loop and feeds the cache.
    Needs `pip install bleak` (Pi: BlueZ). Restarts the scan after errors."""

    def __init__(self, cache, adapter=None, retry_s=5.0):
        self.cache = cache
        self.adapter = adapter
        self.retry_s = retry_s
        self._stop = threading.Event()
        self.thread = None

    def start(self):
        try:
            import bleak  # noqa: F401
        except ImportError as error:
            raise RuntimeError("BLE sensors need the 'bleak' package: pip install bleak") from error
        self.thread = threading.Thread(target=lambda: asyncio.run(self._main()),
                                       name="ble-scan", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _on_advert(self, device, adv):
        payload = adv.manufacturer_data.get(ble_protocol.COMPANY_ID)
        if payload is not None:
            new = self.cache.feed(payload, rssi=adv.rssi)
            if new:
                log.debug("BLE %s seq=%d channels=%s rssi=%s", new.node_id, new.seq, new.channels, adv.rssi)

    async def _main(self):
        from bleak import BleakScanner
        kwargs = {"bluez": {"adapter": self.adapter}} if self.adapter else {}   # bleak >= 1.0 (Linux)
        while not self._stop.is_set():
            try:
                async with BleakScanner(detection_callback=self._on_advert, **kwargs):
                    log.info("BLE scan running%s", f" on {self.adapter}" if self.adapter else "")
                    while not self._stop.is_set():
                        await asyncio.sleep(0.5)
            except Exception as error:  # noqa: BLE001 - adapter reset, BlueZ restart...
                log.warning("BLE scan failed: %s - retrying in %.0f s", error, self.retry_s)
                await asyncio.sleep(self.retry_s)
