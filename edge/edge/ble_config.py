"""Configuration for the ESP32 BLE sensor nodes, calibration and the tank rules.

Tank-empty and refill rules: edge/tank_rules.py (TankRule, RefillRule).
All numbers here are PLACEHOLDERS until calibrated on the real hardware
(docs/STATUS.md "Waiting on Mostafa"). Override any of them with a JSON file
(`python -m edge.ble_main --ble-config path.json`); see ble_nodes.example.json.
Only the keys present in the file are changed.
"""

import json
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from edge.tank_rules import RefillRule, TankRule  # noqa: F401 - re-exported


@dataclass(frozen=True)
class SoilCal:
    """Capacitive sensor: a HIGHER raw ADC value means DRIER soil."""
    dry_adc: int = 2900      # sensor in dry soil / air      -> 0 %
    wet_adc: int = 1300      # sensor in water-saturated soil -> 100 %

    def pct(self, raw):
        if raw is None or self.dry_adc == self.wet_adc:
            return None
        value = (self.dry_adc - raw) * 100.0 / (self.dry_adc - self.wet_adc)
        return round(min(100.0, max(0.0, value)), 1)


@dataclass(frozen=True)
class TankCal:
    """Ultrasonic sensor at the top of the tank: distance to the water surface."""
    empty_mm: int = 600      # distance when the tank is empty -> 0 %
    full_mm: int = 250       # distance when the tank is full  -> 100 % (keep >= the ~200 mm blind zone)

    def pct(self, distance_mm):
        if distance_mm is None or self.empty_mm == self.full_mm:
            return None
        value = (self.empty_mm - distance_mm) * 100.0 / (self.empty_mm - self.full_mm)
        return round(min(100.0, max(0.0, value)), 1)


@dataclass(frozen=True)
class Node:
    role: str                # "soil" | "tanks"
    channels: tuple          # channel names in advert order: sensor ids or tank names


# Channels a node of each role must have: soil = 4 sensors (advert format 2),
# tanks = 2 distances (advert format 1). See ble_protocol.py.
CHANNELS_PER_ROLE = {"soil": 4, "tanks": 2}


@dataclass(frozen=True)
class BleConfig:
    nodes: dict = field(default_factory=lambda: {
        # ONE soil board for both zones: GPIO 32, 33 -> zone 1; GPIO 34, 35 -> zone 2.
        "esp32-1": Node("soil", ("SM1A", "SM1B", "SM2A", "SM2B")),
        "esp32-3": Node("tanks", ("water", "fert")),  # tank levels
        # esp32-2 (old Zone 2 soil board) is retired: its adverts are ignored as unknown.
    })
    soil: dict = field(default_factory=lambda: {s: SoilCal() for s in ("SM1A", "SM1B", "SM2A", "SM2B")})
    tanks: dict = field(default_factory=lambda: {t: TankCal() for t in ("water", "fert")})
    soil_stale_s: float = 60.0       # soil reading older than this = sensor not reporting
    tank_rule: TankRule = field(default_factory=TankRule)
    refill: RefillRule = field(default_factory=RefillRule)
    adapter: str | None = None       # e.g. "hci0"; None = default adapter


def parse_ble_list(text):
    """--ble value -> tuple of the readings BLE replaces: "soil,tanks" -> ("soil", "tanks")."""
    items = tuple(dict.fromkeys(x.strip() for x in text.split(",") if x.strip()))
    bad = set(items) - {"soil", "tanks"}
    if not items or bad:
        raise ValueError(f"--ble: use soil, tanks or soil,tanks (got {text!r})")
    return items


def _merge(obj, data):
    names = {f.name for f in fields(obj)}
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"unknown {type(obj).__name__} keys: {sorted(unknown)}")
    return replace(obj, **data)


def load_ble_config(path=None):
    """Defaults, with the keys from the JSON file at `path` (if given) applied on top."""
    cfg = BleConfig()
    if path is None:
        return cfg
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    data.pop("_comment", None)
    changes = {}
    if "nodes" in data:
        changes["nodes"] = {nid: Node(n["role"], tuple(n["channels"])) for nid, n in data.pop("nodes").items()}
    if "soil" in data:
        changes["soil"] = {**cfg.soil, **{k: _merge(cfg.soil.get(k, SoilCal()), v)
                                          for k, v in data.pop("soil").items()}}
    if "tanks" in data:
        changes["tanks"] = {**cfg.tanks, **{k: _merge(cfg.tanks.get(k, TankCal()), v)
                                            for k, v in data.pop("tanks").items()}}
    if "tank_rule" in data:
        changes["tank_rule"] = _merge(cfg.tank_rule, data.pop("tank_rule"))
    if "refill" in data:
        changes["refill"] = _merge(cfg.refill, data.pop("refill"))
    cfg = _merge(cfg, {**data, **changes})
    validate(cfg)
    return cfg


def validate(cfg):
    owner = {}
    for nid, node in cfg.nodes.items():
        want = CHANNELS_PER_ROLE.get(node.role)
        if want is None or len(node.channels) != want:
            raise ValueError(f"{nid}: role must be soil (4 channels) or tanks (2 channels), "
                             f"got {node.role!r} with {len(node.channels)}")
        table = cfg.soil if node.role == "soil" else cfg.tanks
        for ch in node.channels:
            if ch not in table:
                raise ValueError(f"{nid}: no {node.role} calibration for {ch!r}")
            if ch in owner:
                raise ValueError(f"{nid}: channel {ch!r} is already on {owner[ch]}")
            owner[ch] = nid
    r = cfg.tank_rule
    if not r.empty_below_pct <= r.recover_above_pct:
        raise ValueError("tank_rule: empty_below_pct must be <= recover_above_pct")
    f = cfg.refill
    if not f.start_at_pct < f.stop_at_pct or f.max_run_s <= 0 or f.cooldown_s < 0:
        raise ValueError("refill: need start_at_pct < stop_at_pct, max_run_s > 0, cooldown_s >= 0")
