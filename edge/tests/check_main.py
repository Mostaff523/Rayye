"""Offline checks for edge/main.py (decision-maker) against the Python Mega simulator.

Runs in virtual time (FakeClock), so minutes of simulated operation take ~1 s.
    python -m tests.check_main

Hydraulics under test (docs/HARDWARE.md):
    water tank -SV1-+
                    +-> P1 -> MV1 -> flow meter -+-SV3-> Zone 1 (SM1A, SM1B)
    fert. tank -SV2-+                            +-SV4-> Zone 2 (SM2A, SM2B)
Every run also asserts that World saw no interlock breach (unless the test injects one).
"""

import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from edge.interlocks import check_switch_on, violations
from edge.main import ScenarioHook, Settings, build_simulation
from edge.mega_link import LinkDown, MegaLink
from edge.mega_sim import FakeClock, SimulatedMega
from edge.storage import Storage


def make(folder, name="t", **kwargs):
    clock = FakeClock()
    storage = Storage(Path(folder) / f"{name}.db")
    settings = kwargs.pop("settings", None) or Settings(print_s=1e9)
    controller, mega, world = build_simulation(clock, settings, storage, mv1_travel_s=0,
                                               mv1_async=False, **kwargs)
    return clock, controller, mega, world, storage


def sets(mega):
    """SET commands the Mega received, as (time, 'SV1 1')."""
    out = []
    for t, line in mega.received:
        parts = line.split()
        if parts and parts[0] == "SET":
            out.append((t, f"{parts[2]} {parts[3]}"))
    return out


def names(mega):
    return [x for _, x in sets(mega)]


def ons(mega):
    return [x for x in names(mega) if x.endswith(" 1")]


def events(storage):
    with storage.connect() as db:
        return [r["message"] for r in db.execute("SELECT message FROM events ORDER BY id")]


def run(controller, clock, seconds, scenario=None, mega=None, world=None, hook=None,
        breaches_ok=False):
    if scenario:
        hook = ScenarioHook(scenario, clock, mega=mega, world=world)
    controller.run(duration=seconds, hook=hook)
    if world is not None and not breaches_ok:
        assert world.breaches == [], f"interlock breached: {world.breaches}"


def check(title, fn):
    print(f"\n{title}")
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        fn(folder)
    print("PASSED")


# --------------------------------------------------------------------------- interlocks
def t_interlock_rules(folder):
    off = {n: False for n in ("SV1", "SV2", "SV3", "SV4", "P1", "P2")}
    path = dict(off, SV1=True, SV3=True)
    assert violations(dict(path, P1=True), mv1_open=True) == []
    assert violations(dict(off, SV1=True, SV2=True), mv1_open=False) == ["SV1 and SV2 open together"]
    assert "P1 on with 0 source valves open" in violations(dict(off, SV3=True, P1=True), True)
    assert "P1 on with 2 source valves open" in violations(dict(path, SV2=True, P1=True), True)
    assert violations(dict(path, P1=True), mv1_open=False) == ["P1 on with MV1 not open"]
    assert violations(dict(off, SV1=True, P1=True), True) == ["P1 on with no zone valve open"]
    assert violations(dict(path, SV4=True, P1=True), True) == [], "both zones is allowed"
    # Switching ON is checked, the rest is not.
    assert check_switch_on(dict(off, SV1=True), False, "SV2") == "SV1 and SV2 open together"
    assert check_switch_on(path, True, "P1") is None
    assert "MV1" in check_switch_on(path, False, "P1")
    assert check_switch_on(dict(off, SV1=True), True, "P1") == "P1 on with no zone valve open"
    assert check_switch_on(off, False, "SV3") is None
    assert check_switch_on(off, False, "P2") is None, "P2 has no interlock yet (TBD)"


# --------------------------------------------------------------------------- runs
def t_normal(folder):
    clock, c, mega, world, storage = make(folder)
    mv1_opened = []
    real_open = c.mv1.valve.open
    c.mv1.valve.open = lambda: (mv1_opened.append(clock.now()), real_open())[1]

    run(c, clock, 40, world=world)
    s = sets(mega)
    n = [x for _, x in s]
    assert n[:3] == ["SV1 1", "SV3 1", "P1 1"], n
    assert mv1_opened and mv1_opened[0] <= s[2][0], "MV1 must open before P1"
    t_p_off = s[n.index("P1 0")][0]
    for valve in ("SV3 0", "SV1 0"):
        assert n.index("P1 0") < n.index(valve), "pump off before valves off"
        assert s[n.index(valve)][0] - t_p_off >= 2.0, "valves close >= 2 s after P1 off"
    assert min(world.moisture["SM1A"], world.moisture["SM1B"]) >= 40.0, world.moisture
    assert "SV4 1" not in n and "SV2 1" not in n, "zone 2 not dry, source = water"
    assert world.litres_used["fert"] == 0 and world.litres_used["water"] > 0
    assert not mega.any_on and c.mv1.state == "closed" and c.phase == "idle"
    assert c.lockout is None
    assert any("run finished (wet" in e for e in events(storage)), events(storage)
    assert mega.trips == 0, "keep-alive must never let the Mega watchdog trip"
    gaps = [b[0] - a[0] for a, b in zip(mega.received, mega.received[1:])]
    assert max(gaps) < 1.0, f"longest silence {max(gaps):.2f} s"


def t_two_zones(folder):
    # Both dry: driest first, one zone at a time, zone 1 not re-watered during its soak.
    clock, c, mega, world, storage = make(
        folder, moisture={"SM1A": 24.0, "SM1B": 26.0, "SM2A": 27.0, "SM2B": 29.0})
    run(c, clock, 150, world=world)
    n = names(mega)
    assert n.index("SV3 1") < n.index("SV4 1"), n
    assert n.index("SV3 0") < n.index("SV4 1"), "never two zones at once"
    assert n.count("SV3 1") == 1, "soak time respected"
    assert not mega.any_on and c.lockout is None


def t_fert_source(folder):
    settings = Settings(print_s=1e9, source="fert")
    clock, c, mega, world, storage = make(folder, settings=settings)
    run(c, clock, 40, world=world)
    assert ons(mega) == ["SV2 1", "SV3 1", "P1 1"], ons(mega)
    assert "SV1 1" not in names(mega)
    assert world.litres_used["water"] == 0 and world.litres_used["fert"] > 0
    assert world.tanks["water"] == 80.0 and world.tanks["fert"] < 60.0


def t_schedule_source(folder):
    settings = Settings(print_s=1e9, source_mode="schedule", fert_hours=(6, 18))
    clock, c, mega, world, storage = make(folder, settings=settings,
                                          wallclock=lambda: SimpleNamespace(tm_hour=18))
    run(c, clock, 40, world=world)
    assert ons(mega)[0] == "SV2 1", "18:00 is a fertigation hour"
    clock, c, mega, world, storage = make(folder, name="t2", settings=settings,
                                          wallclock=lambda: SimpleNamespace(tm_hour=12))
    run(c, clock, 40, world=world)
    assert ons(mega)[0] == "SV1 1", "12:00 uses the water tank"


def t_source_change_between_runs(folder):
    # Zone 1 on water, then the source is switched to fert: zone 2 must use SV2 and
    # SV1 must be closed before SV2 opens (World checks every tick).
    clock, c, mega, world, storage = make(
        folder, moisture={"SM1A": 24.0, "SM1B": 26.0, "SM2A": 27.0, "SM2B": 29.0})

    def hook(ctrl):
        if ctrl.phase == "running" and ctrl.zone == "1":
            ctrl.s.source = "fert"
    run(c, clock, 150, world=world, hook=hook)
    on = ons(mega)
    assert on.index("SV1 1") < on.index("SV2 1"), on
    n = names(mega)
    assert n.index("SV1 0") < n.index("SV2 1"), "SV1 closed before SV2 opens"
    assert world.litres_used["water"] > 0 and world.litres_used["fert"] > 0


def t_one_sensor_offline(folder):
    # One of the two zone-1 sensors stops: the zone uses the other one.
    clock, c, mega, world, storage = make(folder)
    world.sensors_offline.add("SM1A")
    run(c, clock, 40, world=world)
    assert "SV3 1" in ons(mega)
    assert any("run finished (wet" in e for e in events(storage))


def t_no_sensor(folder):
    clock, c, mega, world, storage = make(folder)
    world.sensors_offline.update({"SM1A", "SM1B"})
    run(c, clock, 30, world=world)
    assert ons(mega) == [], "no soil data for zone 1 -> no watering"


# --------------------------------------------------------------------------- tanks / hooks
def t_tank_empty_mid_run(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 120, "tankempty", mega, world)
    ev = events(storage)
    assert any("stopping - water tank empty" in e for e in ev), ev
    assert ons(mega).count("P1 1") == 1, "no restart while the tank is empty"
    assert not mega.any_on and c.lockout is None


def t_tank_empty_blocks_start(folder):
    clock, c, mega, world, storage = make(folder, tanks={"water": 10.0, "fert": 60.0})
    run(c, clock, 30, world=world)
    assert ons(mega) == [], "water tank empty -> P1 never starts"
    # The fert tank is fine, so a fert run would be allowed.
    settings = Settings(print_s=1e9, source="fert")
    clock, c, mega, world, storage = make(folder, name="t2", settings=settings,
                                          tanks={"water": 10.0, "fert": 60.0})
    run(c, clock, 30, world=world)
    assert "P1 1" in ons(mega)


def t_tank_hook_override(folder):
    # The hook is the one place to change the rule: replace it, behaviour follows.
    clock, c, mega, world, storage = make(folder)
    c.tank_empty = lambda source: "ultrasonic says empty" if source == "water" else None
    run(c, clock, 30, world=world)
    assert ons(mega) == []


def t_refill_hook(folder):
    # P2 never runs by default; when the hook asks for it, P2 refills the water tank.
    clock, c, mega, world, storage = make(folder, tanks={"water": 50.0, "fert": 60.0},
                                          moisture={"SM1A": 40, "SM1B": 40, "SM2A": 40, "SM2B": 40})
    run(c, clock, 20, world=world)
    assert "P2 1" not in names(mega)
    clock, c, mega, world, storage = make(folder, name="t2", tanks={"water": 50.0, "fert": 60.0},
                                          moisture={"SM1A": 40, "SM1B": 40, "SM2A": 40, "SM2B": 40})
    c.refill_wanted = lambda: world.tanks["water"] < 60.0
    run(c, clock, 60, world=world)
    assert "P2 1" in names(mega) and "P2 0" in names(mega)
    assert world.tanks["water"] >= 59.0, world.tanks


# --------------------------------------------------------------------------- faults
def t_interlock_breach(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 30, "interlock", mega, world, breaches_ok=True)
    assert c.lockout and "SV1 and SV2 open together" in c.lockout, c.lockout
    first_breach = world.breaches[0][0]
    p1_off = [t for t, x in sets(mega) if x == "P1 0"][0]
    # A relay the Pi did not command is only seen via STATUS (every 1 s while pumping).
    assert p1_off - first_breach <= 1.5, f"P1 off {p1_off - first_breach:.2f} s after the breach"
    assert not mega.any_on and c.mv1.state == "closed"


def t_noflow(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 60, "noflow", mega, world)
    assert c.lockout and "no flow" in c.lockout, c.lockout
    assert not mega.any_on and c.mv1.state == "closed"
    assert storage.get_setting("controller_lockout") == c.lockout


def t_reboot(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 40, "reboot", mega, world)
    ev = events(storage)
    assert any("Mega rebooted" in e or "link lost" in e for e in ev), ev
    zone_ons = [x for x in ons(mega) if x in ("SV3 1", "SV4 1")]
    assert zone_ons == ["SV3 1", "SV3 1"], f"zone 1 (still dry) restarts, no soak: {zone_ons}"
    assert any("run finished (wet" in e for e in ev), "restarted run completes"
    assert c.lockout is None and not mega.any_on and c.phase == "idle"


def t_reboot_loop(folder):
    # Pump inrush browns out the Mega every time P1 starts -> lockout after 3.
    clock, c, mega, world, storage = make(folder)
    seen = {"on": None}

    def hook(ctrl):
        if mega.outputs["P1"] and seen["on"] is None:
            seen["on"] = clock.now()
        if seen["on"] is not None and clock.now() - seen["on"] > 1.0:
            mega.reboot("BROWNOUT")
            seen["on"] = None

    run(c, clock, 120, world=world, hook=hook)
    assert c.lockout and "reboots/link losses" in c.lockout, c.lockout
    assert ons(mega).count("P1 1") == 3, "gave up after 3 tries"
    assert not mega.any_on


def t_stall(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 40, "stall", mega, world)
    assert mega.trips == 1, mega.trips
    assert any("watchdog tripped" in e for e in events(storage)), events(storage)
    assert ons(mega).count("P1 1") == 2, "P1 re-sent after the watchdog trip"
    assert c.lockout is None and not mega.any_on


def t_mute(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 120, "mute", mega, world)
    ev = events(storage)
    assert any("link lost" in e for e in ev), ev
    assert sum("Mega link up" in e for e in ev) >= 2, "reconnected"
    assert not mega.any_on and c.lockout is None


def t_rain(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 60, "rain", mega, world)
    assert any("stopping - rain" in e for e in events(storage))
    assert not mega.any_on


def t_maxrun(folder):
    settings = Settings(print_s=1e9, max_run_s=20)
    clock, c, mega, world, storage = make(folder, settings=settings, speed=1.0)
    run(c, clock, 60, world=world)
    assert any("max run time" in e for e in events(storage)), events(storage)
    assert not mega.any_on and c.lockout is None


def t_mega_maxon(folder):
    settings = Settings(print_s=1e9, max_run_s=600)
    clock, c, mega, world, storage = make(folder, settings=settings, speed=1.0, mega_max_on_s=10)
    run(c, clock, 40, world=world, breaches_ok=True)   # Mega cuts outputs on its own
    assert c.lockout and ("max-ON" in c.lockout or "interlock" in c.lockout), c.lockout
    assert not mega.any_on and not any(mega.latched.values())


def t_proto_mismatch(folder):
    clock, c, mega, world, storage = make(folder, mega_proto="2")
    run(c, clock, 30, world=world)
    assert c.mismatch and "PROTO=2" in c.mismatch
    assert sets(mega) == [], "no SET sent to a Mega with another PROTO"


def t_link_unit(folder):
    clock = FakeClock()
    mega = SimulatedMega(clock)
    link = MegaLink(lambda: mega, clock=clock)
    link.connect()
    assert link.ready and link.version["PROTO"] == "1"
    assert link.set_output("SV3", True).ok and link.state["SV3"]
    mega.mute(5)
    try:
        link.command("PING")
        raise AssertionError("expected LinkDown")
    except LinkDown:
        pass
    assert not link.ready


TESTS = [
    ("Interlock rules (pure functions)", t_interlock_rules),
    ("Normal run: SV1 + SV3 + MV1 -> P1, stop when wet", t_normal),
    ("Two dry zones: driest first, one at a time", t_two_zones),
    ("Fertigation source: SV2 instead of SV1", t_fert_source),
    ("Scheduled source by hour", t_schedule_source),
    ("Source switched between runs: SV1 closed before SV2", t_source_change_between_runs),
    ("One of two soil sensors offline: zone still runs", t_one_sensor_offline),
    ("Both soil sensors offline: no watering", t_no_sensor),
    ("Tank empty mid-run: P1 stops, no restart", t_tank_empty_mid_run),
    ("Tank empty blocks start (other tank still usable)", t_tank_empty_blocks_start),
    ("Tank-empty hook can be replaced", t_tank_hook_override),
    ("P2 refill hook: off by default, works when enabled", t_refill_hook),
    ("Stuck SV2 relay: both sources open -> P1 off + lockout", t_interlock_breach),
    ("No flow -> lockout", t_noflow),
    ("Mega reboot mid-run -> reconnect, zone restarts", t_reboot),
    ("Mega brown-out loop -> lockout after 3", t_reboot_loop),
    ("Pi stalls 4 s -> Mega watchdog, restore", t_stall),
    ("Serial dead 4 s -> link down, reconnect", t_mute),
    ("Rain mid-run -> stop", t_rain),
    ("Pi max run time -> stop", t_maxrun),
    ("Mega max-ON cap -> lockout", t_mega_maxon),
    ("Wrong PROTO -> refuse to drive", t_proto_mismatch),
    ("MegaLink timeout -> LinkDown", t_link_unit),
]


def main():
    logging.basicConfig(level=logging.CRITICAL + 1)   # quiet; asserts tell the story
    print("RAYYE - DECISION-MAKER DIAGNOSTICS (virtual time)")
    for i, (title, fn) in enumerate(TESTS, 1):
        check(f"Test {i}: {title}", fn)
    print(f"\nALL {len(TESTS)} DECISION-MAKER TESTS PASSED")


if __name__ == "__main__":
    main()
