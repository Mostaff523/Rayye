"""Offline checks for the ESP32 BLE sensor path and the tank rules (no radio needed).

    python -m tests.check_ble

Covers: advert formats 1 (tanks, 2 channels) and 2 (soil, 4 channels), the 31-byte advert
limit, that they match firmware/esp32/rayye_node (config.h + a host build of buildPayload),
calibration, the node cache (sequence dedupe, reboot, invalid channels per sensor, stale
readings, wrong role, wrong channel count, retired esp32-2), the tank-empty rule (hysteresis, 60 s stale = empty), the automatic P2 refill
rule (on by default, <= 20 -> 80 %, 300 s cap, cooldown, no zone-run overlap), config overrides, and full decision-maker runs
in virtual time where "virtual ESP32 nodes" advertise the simulated plant over the cache.
"""

import json
import logging
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from edge import ble_protocol as bp
from edge.ble_config import BleConfig, RefillRule, SoilCal, TankCal, TankRule, load_ble_config, parse_ble_list
from edge.ble_sensors import BleSensorSource, NodeCache, install, merged_reader
from edge.main import Settings, build_simulation
from edge.mega_sim import FakeClock
from edge.storage import Storage
from edge.tank_rules import RefillLogic, TankGuard

REPO = Path(__file__).resolve().parents[2]
FIRMWARE_CONFIG = REPO / "firmware" / "esp32" / "rayye_node" / "config.h"


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


# --------------------------------------------------------------------------- protocol
def t_protocol(folder):
    # Format 1: tanks, 2 channels, 11 bytes (unchanged from firmware 0.1.0).
    p = bp.encode(3, "tanks", 7, 412, None)
    assert len(p) == 11 and p[0] == 1 and p[1] == 2 and p[2] == 3
    assert p[3:7] == (7).to_bytes(4, "little") and p[7:9] == (412).to_bytes(2, "little")
    assert p[9:11] == b"\xff\xff", "None -> 0xFFFF"
    a = bp.decode(p)
    assert a == bp.Advert("esp32-3", "tanks", 7, (412, None)), a
    # A literal format-1 tanks packet as the 0.1.0 / 0.2.0 tanks firmware sends it.
    old = bytes.fromhex("01" "02" "03" "2a000000" "9c01" "a00f")
    assert bp.decode(old) == bp.Advert("esp32-3", "tanks", 42, (412, 4000))
    # Format 2: soil, 4 channels, 15 bytes; round trip incl. one invalid channel among four.
    s = bp.encode(1, "soil", 2**32 - 1, 2100, None, 0, 4095)
    assert len(s) == 15 and s[0] == 2 and s[1] == 1 and s[2] == 1
    assert s[7:15] == bytes.fromhex("3408" "ffff" "0000" "ff0f"), s.hex()
    assert bp.decode(s) == bp.Advert("esp32-1", "soil", 2**32 - 1, (2100, None, 0, 4095))
    assert bp.decode(bp.encode(1, "soil", 3, 1, 2, 3, 4)).channels == (1, 2, 3, 4), "channel order kept"
    for n in (0, 1, 3, 5):
        try:
            bp.encode(1, "soil", 0, *range(n))
        except ValueError:
            continue
        raise AssertionError(f"encode accepted {n} channels")
    # Not ours: wrong length for the format, unknown format, role, node 0.
    assert bp.decode(p[:-1]) is None and bp.decode(p + b"\0") is None and bp.decode(None) is None
    assert bp.decode(s[:-1]) is None and bp.decode(s + b"\0") is None and bp.decode(b"") is None
    assert bp.decode(b"\x02" + p[1:]) is None, "format 2 needs 15 bytes"
    assert bp.decode(b"\x01" + s[1:]) is None, "format 1 needs 11 bytes"
    for fmt in (0, 3, 9, 255):
        assert bp.decode(bytes([fmt]) + p[1:]) is None and bp.decode(bytes([fmt]) + s[1:]) is None, fmt
    assert bp.decode(p[:1] + b"\x09" + p[2:]) is None
    assert bp.decode(p[:2] + b"\x00" + p[2 + 1:]) is None


def t_advert_size(folder):
    # Legacy advert: flags 3 + manufacturer data (4 + payload) + name "esp32-N" (2 + 7) <= 31.
    assert bp.payload_len(bp.FORMAT_2CH) == 11 and bp.payload_len(bp.FORMAT_4CH) == 15
    assert bp.advert_len(bp.FORMAT_4CH, "esp32-1") == 31 == bp.MAX_ADVERT, "soil: exactly 31"
    assert bp.advert_len(bp.FORMAT_2CH, "esp32-3") == 27
    for n in range(1, 10):
        for fmt in bp.FORMATS:
            assert bp.advert_len(fmt, f"esp32-{n}") <= bp.MAX_ADVERT, (n, fmt)
    assert len(bp.encode(1, "soil", 0, None, None, None, None)) == 15


def t_firmware_matches(folder):
    text = FIRMWARE_CONFIG.read_text(encoding="utf-8")
    define = lambda name: int(re.search(rf"#define\s+{name}\s+(\w+)", text).group(1), 0)
    assert define("ADV_COMPANY_ID") == bp.COMPANY_ID
    assert define("ADV_FORMAT_2CH") == bp.FORMAT_2CH and define("ADV_FORMAT_4CH") == bp.FORMAT_4CH
    assert define("CHANNEL_INVALID") == bp.CHANNEL_INVALID
    assert define("ROLE_SOIL") == bp.ROLE_SOIL and define("ROLE_TANKS") == bp.ROLE_TANKS
    assert define("ADV_MAX_LEN") == bp.MAX_ADVERT
    assert [define(f"SOIL_PIN_{i}") for i in (1, 2, 3, 4)] == [32, 33, 34, 35], "final soil wiring"
    assert define("TANK_WATER_TRIG") == 25 and define("TANK_WATER_ECHO") == 34, "tanks unchanged"
    assert define("TANK_FERT_TRIG") == 26 and define("TANK_FERT_ECHO") == 35, "tanks unchanged"
    assert re.search(r'#define FW_VERSION "0\.3\.0"', text)
    # Compile the firmware's own buildPayload() + its 31-byte static_assert for the PC,
    # for both roles, and compare the bytes.
    gxx = shutil.which("g++")
    if not gxx:
        print("  (g++ not found - skipped the host compile of buildPayload)")
        return
    ino = (FIRMWARE_CONFIG.parent / "rayye_node.ino").read_text(encoding="utf-8")
    func = re.search(r"static size_t buildPayload\(.*?\n\}\n", ino, re.S).group(0)
    size_check = re.search(r"#define STR2.*?\n(static_assert\(.*?\);)\n", ino, re.S)
    assert size_check, "static_assert on the 31-byte advert is in rayye_node.ino"
    names_and_check = ino[ino.index("#define STR2"):size_check.end()]
    for node, role, n in ((3, "tanks", 2), (1, "soil", 4)):
        src = Path(folder) / f"payload{node}.cpp"
        src.write_text(
            "#include <cstdint>\n#include <cstddef>\n#include <cstdio>\n#include <cstdlib>\n"
            f"#define RAYYE_NODE {node}\n"
            f'#include "{FIRMWARE_CONFIG.as_posix()}"\n{names_and_check}\n{func}\n'
            "int main(int c, char** v) { uint8_t b[32]; uint16_t ch[ADV_CHANNELS];"
            " for (int i = 0; i < ADV_CHANNELS; i++) ch[i] = atoi(v[2 + i]);"
            " size_t n = buildPayload(b, strtoul(v[1], 0, 10), ch);"
            " if (n != ADV_PAYLOAD_LEN) return 3;"
            " for (size_t i = 0; i < n; i++) printf(\"%02x\", b[i]);"
            " printf(\" %s %d\", NODE_NAME, 3 + (2 + 2 + ADV_PAYLOAD_LEN) + (2 + (int)sizeof(NODE_NAME) - 1));"
            " return 0; }\n", encoding="utf-8")
        exe = Path(folder) / f"payload{node}.exe"
        subprocess.run([gxx, "-std=c++17", "-Wall", "-Werror", str(src), "-o", str(exe)], check=True)
        cases = [(0, (0xFFFF,) * n), (2**32 - 1, (0, 65534) * (n // 2))]
        cases += [(7, (412, 3999))] if n == 2 else [(7, (2100, 0xFFFF, 1300, 2900))]
        for seq, chans in cases:
            out = subprocess.run([str(exe), str(seq), *map(str, chans)], capture_output=True, text=True, check=True)
            hexbytes, name, total = out.stdout.split()
            # buildPayload() = the bytes after the company id (core 4.x setManufacturerData adds it).
            expected = bp.encode(node, role, seq, *(None if v == 0xFFFF else v for v in chans))
            assert bytes.fromhex(hexbytes) == expected, (role, out.stdout, expected.hex())
            assert name == f"esp32-{node}" and int(total) == bp.advert_len(expected[0], name), out.stdout
        print(f"  host build {role}: {len(expected)}-byte payload, {total}-byte advert")
    # The retired node id refuses to build.
    bad = subprocess.run([gxx, "-std=c++17", "-fsyntax-only", "-DRAYYE_NODE=2", "-x", "c++", str(FIRMWARE_CONFIG)],
                         capture_output=True, text=True)
    assert bad.returncode != 0 and "esp32-2 is retired" in bad.stderr, bad.stderr
    assert "setManufacturerData(ADV_COMPANY_ID, raw, len)" in ino, "company id goes in front of the payload"
    assert ino.index("data.setFlags") < ino.index("data.setManufacturerData") < ino.index("data.setName"), "name last"


# --------------------------------------------------------------------------- calibration
def t_calibration(folder):
    s = SoilCal(dry_adc=2900, wet_adc=1300)
    assert s.pct(2900) == 0.0 and s.pct(1300) == 100.0 and s.pct(2100) == 50.0
    assert s.pct(3500) == 0.0 and s.pct(900) == 100.0, "clamped"
    assert s.pct(None) is None
    t = TankCal(empty_mm=600, full_mm=250)
    assert t.pct(600) == 0.0 and t.pct(250) == 100.0 and t.pct(425) == 50.0
    assert t.pct(800) == 0.0 and t.pct(210) == 100.0 and t.pct(None) is None


# --------------------------------------------------------------------------- node cache
def t_cache(folder):
    clock = Clock()
    cache = NodeCache(BleConfig(), clock=clock)
    src = BleSensorSource(cache)
    assert src.soil() == {} and src.tanks() == {}, "nothing heard yet"
    assert cache.feed(bp.encode(1, "soil", 1, 2100, 1300, 2900, 2500))
    assert src.soil() == {"SM1A": 50.0, "SM1B": 100.0, "SM2A": 0.0, "SM2B": 25.0}

    # Same seq again (radio still advertising, node loop hung) is NOT a new reading.
    clock.t += 50
    assert cache.feed(bp.encode(1, "soil", 1, 2100, 1300, 2900, 2500)) is None
    clock.t += 11
    assert src.soil() == {}, "61 s without a new sequence number -> all four stale"

    # New reading; ONE invalid channel among four keeps its last valid value until that
    # is stale - the other three are fresh (per sensor, not per node).
    assert cache.feed(bp.encode(1, "soil", 2, 2900, 2100, 2100, 2100))
    clock.t += 30
    cache.feed(bp.encode(1, "soil", 3, 2900, None, 1300, 2100))
    assert src.soil() == {"SM1A": 0.0, "SM1B": 50.0, "SM2A": 100.0, "SM2B": 50.0}
    clock.t += 31
    cache.feed(bp.encode(1, "soil", 4, 2900, None, 1300, 2100))
    assert src.soil() == {"SM1A": 0.0, "SM2A": 100.0, "SM2B": 50.0}, "SM1B: last valid 61 s old"
    cache.feed(bp.encode(1, "soil", 5, None, 2100, 2100, None))
    assert src.soil() == {"SM1A": 0.0, "SM1B": 50.0, "SM2A": 50.0, "SM2B": 50.0}, "SM1B back"

    # Reboot: sequence restarts at 0 -> accepted.
    assert cache.feed(bp.encode(1, "soil", 0, 2100, 2100, 2100, 2100)).seq == 0
    assert src.soil() == {s: 50.0 for s in ("SM1A", "SM1B", "SM2A", "SM2B")}

    # Tanks node (format 1, unchanged).
    cache.feed(bp.encode(3, "tanks", 1, 425, 600))
    assert src.tanks() == {"water": 50.0, "fert": 0.0}
    # Ignored: unknown node, a stale esp32-2 board (retired, either format), wrong role,
    # and a soil board still on the 0.1.0 firmware (format 1, 2 channels).
    assert cache.feed(bp.encode(9, "soil", 1, 2000, 2000, 2000, 2000)) is None
    assert cache.feed(bp.encode(2, "soil", 7, 1300, 1300)) is None, "old esp32-2 board"
    assert cache.feed(bp.encode(2, "soil", 8, 1300, 1300, 1300, 1300)) is None, "esp32-2 retired"
    assert cache.feed(bp.encode(1, "tanks", 9, 300, 300)) is None, "esp32-1 is the soil node"
    assert cache.feed(bp.encode(1, "soil", 10, 1300, 1300)) is None, "2-channel soil packet"
    assert cache.feed(bp.encode(3, "tanks", 2, 300, 300, 300, 300)) is None, "4-channel tanks packet"
    assert src.soil() == {s: 50.0 for s in ("SM1A", "SM1B", "SM2A", "SM2B")}, "nothing changed"
    assert cache.seq["esp32-1"] == 0 and "esp32-2" not in cache.seq
    assert len(cache.ignored) == 5 and sum(cache.ignored.values()) == 6, cache.ignored
    assert any("esp32-2" in why and "unknown node" in why for why in cache.ignored)
    raw = src.raw()
    assert raw["channels"]["water"] == {"raw": 425, "age_s": 0.0}, raw
    assert set(raw["channels"]) == {"SM1A", "SM1B", "SM2A", "SM2B", "water", "fert"}

    # Spare board flashed as esp32-1 just works (identity comes from the advert).
    cache.feed(bp.encode(1, "soil", 0, 1300, 1300, 1300, 1300))
    assert cache.feed(bp.encode(1, "soil", 1, 1300, 1300, 1300, 2900))
    assert src.soil()["SM2A"] == 100.0 and src.soil()["SM2B"] == 0.0


def t_merged_reader(folder):
    clock = Clock()
    cache = NodeCache(BleConfig(), clock=clock)
    cache.feed(bp.encode(3, "tanks", 1, 425, 425))
    base = lambda: {"soil_moisture": {"SM1A": 33.0}, "tank_pct": {"water": 99.0}, "rain": True}
    only_tanks = merged_reader(base, BleSensorSource(cache), ("tanks",))()
    assert only_tanks["soil_moisture"] == {"SM1A": 33.0}, "soil stays simulated"
    assert only_tanks["tank_pct"] == {"water": 50.0, "fert": 50.0} and only_tanks["rain"] is True
    both = merged_reader(base, BleSensorSource(cache))()
    assert both["soil_moisture"] == {} and "ble" in both


# --------------------------------------------------------------------------- tank rule
def t_tank_guard(folder):
    g = TankGuard(TankRule(empty_below_pct=15, recover_above_pct=25))
    g.update({})
    assert g.reason("water") and "no level reading" in g.reason("water"), "unknown at start = empty"
    steps = [(20, True), (25, True), (25.1, False), (20, False), (15, False), (14.9, True),
             (24, True), (26, False), (None, True), (20, True), (30, False)]
    for pct, empty in steps:
        g.update({"water": pct, "fert": 50})
        assert (g.reason("water") is not None) == empty, (pct, g.reason("water"))
    assert g.reason("fert") is None
    g.update({"water": 10})
    assert "< 15%" in g.reason("water") and "no level reading" in g.reason("fert"), "fert missing"
    g.update({"water": 20})
    assert "until above 25%" in g.reason("water")


# --------------------------------------------------------------------------- refill rule
def t_refill(folder):
    assert RefillRule().enabled and RefillRule().start_at_pct == 20 and RefillRule().stop_at_pct == 80 and not RefillRule().allow_during_zone_run
    off = RefillLogic(RefillRule(enabled=False))
    assert not any(off.wanted(pct, t) for t, pct in enumerate((5, 10, 25, None))), "disabled"

    r = RefillLogic(RefillRule())                      # the default: ON
    assert r.wanted(50, 0) is False and r.wanted(None, 1) is False and r.wanted(25.1, 2) is False
    assert r.wanted(20, 3) is True and "20% <= 20%" in r.last_change, "starts AT 20 %"
    assert r.wanted(60, 50) is True and r.wanted(79.9, 100) is True, "keeps running up to 80 %"
    assert r.wanted(80, 110) is False and "full" in r.last_change and not r.cap_hit
    assert r.wanted(50, 120) is False, "20-80 % band: stays off"
    # Stale level mid-refill -> stop.
    assert r.wanted(20, 200) is True and r.wanted(None, 210) is False and "no water tank level" in r.last_change
    # Blocked (zone run / lockout): stops a running refill and does not start one.
    assert r.wanted(20, 220) is True and r.wanted(20, 230, blocked="zone 1 run") is False
    assert "zone 1 run" in r.last_change and r.wanted(20, 240, blocked="lockout") is False
    # Disabled while running (--no-refill / config change) -> stops.
    assert r.wanted(20, 250) is True
    r.rule = RefillRule(enabled=False)
    assert r.wanted(20, 260) is False and "disabled" in r.last_change
    r.rule = RefillRule()
    # Hard cap: 300 s, then 600 s rest even if the tank is still low.
    assert r.wanted(20, 1000) is True
    assert r.wanted(25, 1299) is True
    assert r.wanted(25, 1300) is False and "max refill time 300 s" in r.last_change and r.cap_hit
    assert r.wanted(10, 1500) is False and r.wanted(10, 1899) is False, "cooldown"
    assert r.wanted(10, 1900) is True


# --------------------------------------------------------------------------- config
def t_config(folder):
    cfg = load_ble_config()
    assert cfg.refill.enabled is True and cfg.refill.start_at_pct == 20 and cfg.tank_rule.stale_s == 60
    assert cfg.nodes["esp32-3"].channels == ("water", "fert")
    assert cfg.nodes["esp32-1"].channels == ("SM1A", "SM1B", "SM2A", "SM2B") and cfg.nodes["esp32-1"].role == "soil"
    assert set(cfg.nodes) == {"esp32-1", "esp32-3"}, "esp32-2 retired"
    path = Path(folder) / "ble.json"
    path.write_text(json.dumps({"soil": {"SM1A": {"dry_adc": 3100}},
                                "tanks": {"fert": {"empty_mm": 900}},
                                "tank_rule": {"recover_above_pct": 30},
                                "refill": {"enabled": False, "allow_during_zone_run": True},
                                "soil_stale_s": 90}))
    cfg = load_ble_config(path)
    assert cfg.soil["SM1A"] == SoilCal(3100, 1300) and cfg.soil["SM1B"] == SoilCal()
    assert cfg.tanks["fert"] == TankCal(900, 250) and cfg.tank_rule.recover_above_pct == 30
    assert cfg.tank_rule.empty_below_pct == 15 and cfg.soil_stale_s == 90
    assert not cfg.refill.enabled and cfg.refill.allow_during_zone_run and cfg.refill.stop_at_pct == 80
    example = REPO / "edge" / "edge" / "ble_nodes.example.json"
    assert load_ble_config(example) == BleConfig(), "example file = the placeholders"
    ex = json.loads(example.read_text(encoding="utf-8"))
    assert set(ex["soil"]) == {"SM1A", "SM1B", "SM2A", "SM2B"} and "nodes" not in ex
    assert all(v == {"dry_adc": 2900, "wet_adc": 1300} for v in ex["soil"].values())
    # A "nodes" block with a 4-channel soil node + 2-channel tanks node is accepted.
    good = {"nodes": {"esp32-1": {"role": "soil", "channels": ["SM1A", "SM1B", "SM2A", "SM2B"]},
                      "esp32-3": {"role": "tanks", "channels": ["water", "fert"]}}}
    path.write_text(json.dumps(good))
    assert load_ble_config(path) == BleConfig(), "same as the defaults"
    for bad in ({"tank_rule": {"typo": 1}}, {"tank_rule": {"empty_below_pct": 30}},
                {"refill": {"start_below_pct": 25}}, {"refill": {"start_at_pct": 95}},
                {"nodes": {"esp32-5": {"role": "soil", "channels": ["X", "Y", "Z", "W"]}}},          # no calibration
                {"nodes": {"esp32-1": {"role": "soil", "channels": ["SM1A", "SM1B"]}}},              # old 2-ch soil
                {"nodes": {"esp32-1": {"role": "soil", "channels": ["SM1A", "SM1B", "SM2A"]}}},
                {"nodes": {"esp32-3": {"role": "tanks", "channels": ["water", "fert", "SM1A", "SM1B"]}}},
                {"nodes": {"esp32-1": {"role": "soil", "channels": ["SM1A", "SM1B", "SM2A", "SM2B"]},
                           "esp32-2": {"role": "soil", "channels": ["SM2A", "SM2B", "SM1A", "SM1B"]}}},  # twice
                {"nodes": {"esp32-1": {"role": "rain", "channels": ["SM1A", "SM1B", "SM2A", "SM2B"]}}}):
        path.write_text(json.dumps(bad))
        try:
            load_ble_config(path)
        except ValueError:
            continue
        raise AssertionError(f"accepted bad config {bad}")
    assert parse_ble_list("tanks") == ("tanks",) and parse_ble_list(" soil, tanks ") == ("soil", "tanks")
    for bad in ("", "none", "soil,rain"):
        try:
            parse_ble_list(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted --ble {bad!r}")


def t_main_flags(folder):
    # Simulated sensors stay the default; BLE is opt-in, refill opt-out; misuse fails loudly.
    import contextlib, io
    import edge.main as m
    def exits(argv):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                m.main(argv)
            except SystemExit as e:
                return e.code, err.getvalue()
        raise AssertionError(f"{argv} did not exit")
    code, err = exits(["--refill", "--duration", "0"])
    assert code == 2 and "unrecognized arguments: --refill" in err, "old opt-in flag is gone"
    code, err = exits(["--sensors", "ble", "--ble", "rain", "--duration", "0"])
    assert code == 2 and "--ble: use soil, tanks" in err, err
    try:
        import bleak  # noqa: F401
    except ImportError:
        code, err = exits(["--sensors", "ble", "--duration", "0"])
        assert code == 2 and "needs the 'bleak' package" in err, err
    cfg, rep = m._ble_setup(None, type("A", (), {"ble": "tanks", "ble_config": None, "no_refill": True})())         if _has_bleak() else (None, None)
    if cfg is not None:
        assert rep == ("tanks",) and not cfg.refill.enabled
    help_text = io.StringIO()
    with contextlib.redirect_stdout(help_text):
        try:
            m.main(["--help"])
        except SystemExit:
            pass
    assert "{sim,ble}" in help_text.getvalue() and "sim (default)" in help_text.getvalue()
    assert "--no-refill" in help_text.getvalue()


def _has_bleak():
    try:
        import bleak  # noqa: F401
        return True
    except ImportError:
        return False


# --------------------------------------------------------------------------- full runs
class VirtualNodes:
    """Run hook: the simulated plant advertised like the real ESP32s would (raw values),
    every 2 s. `silent` = node ids that stopped producing new readings."""

    def __init__(self, cache, world, clock, cfg):
        self.cache, self.world, self.clock, self.cfg = cache, world, clock, cfg
        self.seq = {}
        self.silent = set()
        self.invalid = set()    # channel names sent as 0xFFFF
        self.next = clock.now()
        self.events = []        # (time, callable) to change things mid-run

    def __call__(self, controller):
        now = self.clock.now()
        for at, fn in [e for e in self.events if e[0] <= now]:
            fn()
            self.events.remove((at, fn))
        if now < self.next:
            return
        self.next = now + 2.0
        for nid, node in self.cfg.nodes.items():
            seq = self.seq.get(nid, 0) + (nid not in self.silent)
            self.seq[nid] = seq
            if node.role == "soil":
                raw = [self._soil(s) for s in node.channels]
            else:
                raw = [self._tank(t) for t in node.channels]
            raw = [None if ch in self.invalid else v for ch, v in zip(node.channels, raw)]
            self.cache.feed(bp.encode(int(nid.split("-")[1]), node.role, seq, *raw))

    def _soil(self, s):
        c = self.cfg.soil[s]
        return round(c.dry_adc - self.world.moisture[s] / 100 * (c.dry_adc - c.wet_adc))

    def _tank(self, t):
        c = self.cfg.tanks[t]
        return round(c.empty_mm - self.world.tanks[t] / 100 * (c.empty_mm - c.full_mm))


def make(folder, name="t", cfg=None, replace_set=("soil", "tanks"), settings=None, **kwargs):
    clock = FakeClock()
    storage = Storage(Path(folder) / f"{name}.db")
    controller, mega, world = build_simulation(clock, settings or Settings(print_s=1e9), storage, **kwargs)
    cfg = cfg or BleConfig()
    cache = NodeCache(cfg, clock=clock.now)
    install(controller, cfg, cache=cache, replace=replace_set)
    nodes = VirtualNodes(cache, world, clock, cfg)
    return clock, controller, mega, world, storage, nodes


def ons(mega):
    return [f"{p[2]} {p[3]}" for _, line in mega.received
            for p in [line.split()] if p and p[0] == "SET" and p[3] == "1"]


def events(storage):
    with storage.connect() as db:
        return [r["message"] for r in db.execute("SELECT message FROM events ORDER BY id")]


def t_run_no_nodes(folder):
    # No ESP32 heard at all: no soil, no tank level -> nothing starts.
    clock, c, mega, world, storage, nodes = make(folder, moisture={"SM1A": 20, "SM1B": 20, "SM2A": 40, "SM2B": 40})
    c.run(duration=30)
    assert ons(mega) == [], ons(mega)
    assert "no level reading" in c.tank_empty("water")


def t_run_ble_normal(folder):
    clock, c, mega, world, storage, nodes = make(folder, moisture={"SM1A": 20, "SM1B": 22, "SM2A": 40, "SM2B": 40})
    c.run(duration=60, hook=nodes)
    assert ["SV1 1", "SV3 1", "P1 1"] == [x for x in ons(mega) if x != "P2 1"][:3], ons(mega)
    assert 15 < c.sensors["soil_moisture"]["SM1A"] < 60, "BLE soil drives the zone"
    assert set(c.sensors["tank_pct"]) == {"water", "fert"} and "ble" in c.sensors
    assert "P2 1" not in ons(mega), "water tank 80 %: no refill"
    assert world.breaches == []


def t_run_tank_node_silent(folder):
    # Tank node stops producing new readings mid-run -> 60 s later P1 stops, no restart.
    clock, c, mega, world, storage, nodes = make(folder, settings=Settings(print_s=1e9, wet_pct=99),
                                                 moisture={"SM1A": 10, "SM1B": 10, "SM2A": 40, "SM2B": 40})
    world.tank_litres["water"] = 5000.0   # sim runs x30: keep real water in the tank for 70 s
    start = clock.now()
    nodes.events.append((start + 10, lambda: nodes.silent.add("esp32-3")))
    c.run(duration=100, hook=nodes)
    ev = events(storage)
    stop = [e for e in ev if "no level reading for 60 s" in e]
    assert stop, ev
    assert ons(mega).count("P1 1") == 1 and not mega.any_on
    p1_off = [t for t, line in mega.received if line.split()[:1] == ["SET"] and line.split()[2:4] == ["P1", "0"]][0]
    assert 68 <= p1_off - start <= 75, f"P1 off {p1_off - start:.1f} s after start (silent at 10 s + 60 s)"


def t_run_tank_hysteresis(folder):
    # Refill off: water tank 20 % -> blocked (unknown at start = empty, needs > 25 %); 30 % -> starts.
    cfg = replace(BleConfig(), refill=RefillRule(enabled=False))
    clock, c, mega, world, storage, nodes = make(folder, cfg=cfg, tanks={"water": 20.0, "fert": 60.0},
                                                 moisture={"SM1A": 10, "SM1B": 10, "SM2A": 40, "SM2B": 40})
    c.run(duration=30, hook=nodes)
    assert "P1 1" not in ons(mega)
    assert "until above 25%" in c.tank_empty("water") or "< 15%" in c.tank_empty("water")
    world.tanks["water"] = 30.0
    c._stop.clear()
    c.run(duration=30, hook=nodes)
    assert "P1 1" in ons(mega), ons(mega)


def t_run_one_soil_sensor_invalid(folder):
    # SM1A sends 0xFFFF from the start: zone 1 still runs on SM1B alone (mean of the
    # zone's sensors that report, as before), zone 2 is untouched. At +20 s SM1B goes
    # invalid too -> 60 s later (its last valid reading is stale) zone 1 "not reporting" stop.
    clock, c, mega, world, storage, nodes = make(folder, settings=Settings(print_s=1e9, wet_pct=99),
                                                 moisture={"SM1A": 80, "SM1B": 10, "SM2A": 60, "SM2B": 60})
    world.tank_litres["water"] = 5000.0
    nodes.invalid.add("SM1A")
    start = clock.now()
    seen = []
    nodes.events.append((start + 15, lambda: seen.append(dict(c.sensors["soil_moisture"]))))
    nodes.events.append((start + 20, lambda: nodes.invalid.add("SM1B")))
    c.run(duration=100, hook=nodes)
    assert set(seen[0]) == {"SM1B", "SM2A", "SM2B"}, seen
    assert "SV3 1" in ons(mega) and "SV4 1" not in ons(mega), ons(mega)
    ev = events(storage)
    assert any("Zone 1: P1 ON" in e for e in ev), ev
    assert seen[0]["SM1B"] < 30, "zone 1 mean = SM1B alone (SM1A at 80 % would make it ~45 %)"
    assert any("zone 1 soil sensors not reporting" in e for e in ev), ev
    assert set(c.sensors["soil_moisture"]) == {"SM2A", "SM2B"} and not mega.any_on


def t_run_soil_node_silent(folder):
    clock, c, mega, world, storage, nodes = make(folder, settings=Settings(print_s=1e9, wet_pct=99),
                                                 moisture={"SM1A": 10, "SM1B": 10, "SM2A": 40, "SM2B": 40})
    world.tank_litres["water"] = 5000.0
    nodes.events.append((clock.now() + 10, lambda: nodes.silent.add("esp32-1")))
    c.run(duration=100, hook=nodes)
    assert any("soil sensors not reporting" in e for e in events(storage)), events(storage)
    assert not mega.any_on
    assert c.sensors["soil_moisture"] == {}, "one board for all four: both zones lose soil"


def t_run_tank_hysteresis_refill(folder):
    # Default refill: water 20 % with a dry zone -> P2 refills to 80 % first (the zone waits,
    # no overlap), then the zone runs from the refilled tank.
    clock, c, mega, world, storage, nodes = make(folder, tanks={"water": 19.0, "fert": 60.0},
                                                 moisture={"SM1A": 10, "SM1B": 10, "SM2A": 40, "SM2B": 40})
    c.run(duration=120, hook=nodes)
    ev = events(storage)
    i_full = next(i for i, e in enumerate(ev) if "P2 refill OFF: water tank full" in e)
    i_run = next(i for i, e in enumerate(ev) if "P1 ON" in e)
    assert i_full < i_run, ev
    on = set()
    for _, name, state in mega.transitions:
        if name in ("P1", "P2"):
            (on.add if state else on.discard)(name)
            assert on != {"P1", "P2"}, "P1 and P2 overlapped"


def t_run_refill_default(folder):
    clock, c, mega, world, storage, nodes = make(folder, tanks={"water": 19.0, "fert": 60.0},  # 19 %: mm rounding
                                                 moisture={s: 60 for s in ("SM1A", "SM1B", "SM2A", "SM2B")})
    c.run(duration=120, hook=nodes)
    assert "P1 1" not in ons(mega), "no zone run in this test"
    ev = events(storage)
    assert "P2 1" in ons(mega) and any("P2 refill ON" in e for e in ev), ev
    assert any("P2 refill OFF: water tank full" in e for e in ev), ev
    assert world.tanks["water"] >= 79.0 and not mega.outputs["P2"]


def t_refill_levels_from_app(folder):
    # Levels stored from the cloud config win over ble_nodes.json after a restart; nothing else of the refill
    # rule and nothing of the tank-empty rule (15/25 %) changes.
    cfg = replace(BleConfig(), refill=RefillRule(start_at_pct=22, stop_at_pct=70, max_run_s=200, enabled=False))
    _, c, *_ = make(folder, cfg=cfg)
    assert (c.refill.rule.start_at_pct, c.refill.rule.stop_at_pct) == (22, 70), "nothing from the cloud: the file's levels"
    c.storage.set_setting("cloud_config", {"version": "v", "zones": {}, "refill": [40, 60]})
    _, c, *_ = make(folder, cfg=cfg)
    assert c.refill.rule == replace(cfg.refill, start_at_pct=40, stop_at_pct=60), c.refill.rule
    guard = c.tank_empty.__self__
    assert guard.rule == TankRule()
    guard.update({"water": 14})
    guard.update({"water": 24})
    assert "empty until above 25%" in c.tank_empty("water")
    # A full run with the BLE tank: starts at 35 % (<= 40), stops at 60 %.
    _, c, mega, world, storage, nodes = make(folder, cfg=BleConfig(), tanks={"water": 35.0, "fert": 60.0},
                                             moisture={s: 60 for s in ("SM1A", "SM1B", "SM2A", "SM2B")})
    c.run(duration=100, hook=nodes)
    assert ons(mega) == ["P2 1"] and not mega.outputs["P2"] and 59 <= world.tanks["water"] <= 66, world.tanks


def t_run_refill_dry_well(folder):
    clock, c, mega, world, storage, nodes = make(folder, tanks={"water": 20.0, "fert": 60.0},
                                                 moisture={s: 60 for s in ("SM1A", "SM1B", "SM2A", "SM2B")})
    world.refill_lpm = 0.0          # well is dry: P2 runs, the level never rises
    start = clock.now()
    c.run(duration=400, hook=nodes)
    ev = events(storage)
    assert any("max refill time 300 s" in e for e in ev), ev
    p2 = [(t, p[3]) for t, line in mega.received for p in [line.split()]
          if len(p) > 3 and p[0] == "SET" and p[2] == "P2"]
    on_t = [t for t, v in p2 if v == "1"][0]
    off_t = [t for t, v in p2 if v == "0"][0]
    assert 299 <= off_t - on_t <= 302, off_t - on_t
    assert ons(mega).count("P2 1") == 1, "rests 600 s after the cap"
    assert on_t - start < 5


def t_run_tanks_only(folder):
    # --ble tanks: soil stays simulated, tank levels come over BLE.
    clock, c, mega, world, storage, nodes = make(folder, replace_set=("tanks",),
                                                 moisture={"SM1A": 20, "SM1B": 20, "SM2A": 40, "SM2B": 40})
    nodes.silent = {"esp32-1"}               # soil node says nothing: does not matter
    c.run(duration=30, hook=nodes)
    assert "P1 1" in ons(mega)


TESTS = [
    ("Advert encode/decode: format 1 (tanks) + format 2 (4-ch soil)", t_protocol),
    ("Advert fits the 31-byte legacy limit (name included)", t_advert_size),
    ("Python decoder matches firmware config.h", t_firmware_matches),
    ("Calibration: dry/wet ADC, empty/full mm", t_calibration),
    ("Node cache: seq dedupe, stale, invalid per sensor, reboot, wrong role/count, esp32-2", t_cache),
    ("Merged reader replaces only the chosen sensors", t_merged_reader),
    ("Tank rule: < 15 % empty, until > 25 %, missing = empty", t_tank_guard),
    ("P2 refill rule: on by default; <= 20 -> 80 %, 300 s cap, blocked", t_refill),
    ("P2 refill levels set in the app: kept with BLE tanks, tank-empty rule unchanged", t_refill_levels_from_app),
    ("Config file overrides + validation + --ble list", t_config),
    ("edge.main flags: sim default, --sensors ble opt-in, --no-refill", t_main_flags),
    ("Run: no nodes heard -> nothing starts", t_run_no_nodes),
    ("Run: BLE soil + tanks -> normal zone run", t_run_ble_normal),
    ("Run: tank node silent 60 s -> P1 stops", t_run_tank_node_silent),
    ("Run: refill off, tank at 20 % blocked until > 25 %", t_run_tank_hysteresis),
    ("Run: tank at 20 % -> refill first, then the zone", t_run_tank_hysteresis_refill),
    ("Run: one soil sensor invalid -> zone uses its partner", t_run_one_soil_sensor_invalid),
    ("Run: soil node silent -> run stops", t_run_soil_node_silent),
    ("Run: default refill below 20 % -> P2 until 80 %", t_run_refill_default),
    ("Run: dry well -> P2 stops at 300 s, rests", t_run_refill_dry_well),
    ("Run: --ble tanks keeps simulated soil", t_run_tanks_only),
]


def main():
    logging.basicConfig(level=logging.CRITICAL + 1)
    print("RAYYE - ESP32 BLE + TANK RULES DIAGNOSTICS (offline, virtual time)")
    for i, (title, fn) in enumerate(TESTS, 1):
        print(f"\nTest {i}: {title}")
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            fn(folder)
        print("PASSED")
    print(f"\nALL {len(TESTS)} BLE TESTS PASSED")


if __name__ == "__main__":
    main()
