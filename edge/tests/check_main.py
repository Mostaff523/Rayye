"""Offline checks for edge/main.py (decision-maker) against the Python Mega simulator.

Runs in virtual time (FakeClock), so minutes of simulated operation take ~1 s.
    python -m tests.check_main

Hydraulics under test (docs/HARDWARE.md):
    water tank -SV1-+
                    +-> P1 -> MV1 -> flow meter -+-SV3-> Zone 1 (SM1A, SM1B)
    fert. tank -SV2-+                            +-SV4-> Zone 2 (SM2A, SM2B)
Every run also asserts (unless the test injects a fault):
  * World saw no interlock breach, and
  * the Mega never closed a valve while a pump ran or within 1 s of the last pump stop
    (PROTO=2 shutdown order - whether the Pi or the Mega did the closing).
"""

import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from edge.interlocks import check_switch_on, violations
from edge.main import ScenarioHook, Settings, build_simulation, startup_lockout
from edge.mega_link import PUMPS, LinkDown, MegaLink
from edge.mega_sim import FakeClock, SimulatedMega
from edge.storage import Storage
from edge.tank_rules import RefillRule

NO_REFILL = RefillRule(enabled=False)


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


def valve_order_faults(mega):
    """Valve OFF transitions that happened with a pump ON or < 1 s after the last pump OFF."""
    faults = []
    pumps_on = set()
    last_pump_off = float("-inf")
    for t, name, on in mega.transitions:
        if name in PUMPS:
            if on:
                pumps_on.add(name)
            else:
                pumps_on.discard(name)
                last_pump_off = t
        elif not on and (pumps_on or t - last_pump_off < 1.0 - 1e-9):
            faults.append((round(t, 2), name, sorted(pumps_on), round(t - last_pump_off, 2)))
    return faults


def busy_naks(mega):
    return [line for _, line in mega.sent if line.endswith(" BUSY")]


def run(controller, clock, seconds, scenario=None, mega=None, world=None, hook=None,
        breaches_ok=False):
    if scenario:
        hook = ScenarioHook(scenario, clock, mega=mega, world=world)
    controller.run(duration=seconds, hook=hook)
    if world is not None and not breaches_ok:
        assert world.breaches == [], f"interlock breached: {world.breaches}"
        assert valve_order_faults(world.mega) == [], \
            f"valve closed under / too soon after a pump: {valve_order_faults(world.mega)}"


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
        gap = s[n.index(valve)][0] - t_p_off
        assert 1.0 <= gap < 1.5, f"valves close 1 s after P1 off (was {gap:.2f} s)"
    assert busy_naks(mega) == [], "the Pi never sends SET x 1 into a safe shutdown"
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
    # Auto refill off: nothing refills the tank, so the zone must not restart.
    clock, c, mega, world, storage = make(folder, settings=Settings(print_s=1e9, refill=NO_REFILL))
    run(c, clock, 120, "tankempty", mega, world)
    ev = events(storage)
    assert any("stopping - water tank empty" in e for e in ev), ev
    assert ons(mega).count("P1 1") == 1, "no restart while the tank is empty"
    assert not mega.any_on and c.lockout is None


def t_tank_empty_mid_run_refill(folder):
    # Default: the run stops at the empty tank, THEN P2 refills to 90 % (no overlap; the dry
    # zones wait for it instead of cutting it short at 16 %), then watering resumes.
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 150, "tankempty", mega, world)
    ev = events(storage)
    i_fin = next(i for i, e in enumerate(ev) if "run finished (water tank empty" in e)
    i_on = next(i for i, e in enumerate(ev) if "P2 refill ON" in e)
    i_full = next(i for i, e in enumerate(ev) if "P2 refill OFF: water tank full" in e)
    i_next = next(i for i, e in enumerate(ev) if i > i_fin and "opening SV1" in e)
    assert i_fin < i_on < i_full < i_next, ev
    assert ons(mega).count("P1 1") == 2, "watering resumes once the tank is refilled"
    assert overlaps(mega) == [], overlaps(mega)


def t_tank_empty_blocks_start(folder):
    clock, c, mega, world, storage = make(folder, tanks={"water": 10.0, "fert": 60.0},
                                          settings=Settings(print_s=1e9, refill=NO_REFILL))
    run(c, clock, 30, world=world)
    assert ons(mega) == [], "water tank empty -> P1 never starts"
    # The fert tank is fine, so a fert run would be allowed.
    settings = Settings(print_s=1e9, source="fert", refill=NO_REFILL)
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
    # Auto refill leaves a 50 % tank alone; the hook can still be replaced.
    clock, c, mega, world, storage = make(folder, tanks={"water": 50.0, "fert": 60.0},
                                          moisture={"SM1A": 40, "SM1B": 40, "SM2A": 40, "SM2B": 40})
    run(c, clock, 20, world=world)
    assert "P2 1" not in names(mega), "50 % is above the 25 % start level"
    clock, c, mega, world, storage = make(folder, name="t2", tanks={"water": 50.0, "fert": 60.0},
                                          moisture={"SM1A": 40, "SM1B": 40, "SM2A": 40, "SM2B": 40})
    c.refill_wanted = lambda: world.tanks["water"] < 60.0
    run(c, clock, 60, world=world)
    assert "P2 1" in names(mega) and "P2 0" in names(mega)
    assert world.tanks["water"] >= 59.0, world.tanks


WET = {"SM1A": 60, "SM1B": 60, "SM2A": 60, "SM2B": 60}


def overlaps(mega):
    """Moments where P1 and P2 were both ON (Mega transitions)."""
    on, out = set(), []
    for t, name, state in mega.transitions:
        if name in ("P1", "P2"):
            (on.add if state else on.discard)(name)
            if {"P1", "P2"} <= on:
                out.append(round(t, 2))
    return out


def t_auto_refill(folder):
    # Default rule: starts at <= 25 %, stops at 90 %; 25.1 % does not start it.
    clock, c, mega, world, storage = make(folder, tanks={"water": 25.1, "fert": 60.0}, moisture=WET)
    run(c, clock, 10, world=world)
    assert "P2 1" not in names(mega), "25.1 % > 25 %"
    clock, c, mega, world, storage = make(folder, name="t2", tanks={"water": 25.0, "fert": 60.0}, moisture=WET)
    run(c, clock, 120, world=world)
    ev = events(storage)
    assert any("P2 refill ON (water tank 25% <= 25%)" in e for e in ev), ev
    assert any("P2 refill OFF: water tank full" in e for e in ev), ev
    assert names(mega).count("P2 1") == 1 and world.tanks["water"] >= 89.0, world.tanks
    # --no-refill / Settings.refill.enabled=False: never.
    clock, c, mega, world, storage = make(folder, name="t3", tanks={"water": 5.0, "fert": 60.0}, moisture=WET,
                                          settings=Settings(print_s=1e9, refill=NO_REFILL))
    run(c, clock, 30, world=world)
    assert "P2 1" not in names(mega)


def t_refill_cap(folder):
    # Dry well: P2 runs 300 s, stops (warning event), rests 600 s, then the automatic refill
    # starts again (the tank is still <= 25 %). speed=1 keeps the soil wet: no zone run interferes.
    clock, c, mega, world, storage = make(folder, tanks={"water": 20.0, "fert": 60.0}, moisture=WET,
                                          speed=1.0)
    world.refill_lpm = 0.0
    run(c, clock, 1000, world=world)
    p2 = [(t, x) for t, x in sets(mega) if x.startswith("P2")]
    assert [x for _, x in p2][:3] == ["P2 1", "P2 0", "P2 1"], p2
    assert 299 <= p2[1][0] - p2[0][0] <= 302, f"300 s cap: {p2}"
    assert 599 <= p2[2][0] - p2[1][0] <= 602, f"600 s rest, then the next refill: {p2}"
    ev = events(storage)
    assert any("max refill time 300 s" in e and "resting 600 s" in e for e in ev), ev
    assert sum("P2 refill ON (water tank 20% <= 25%)" in e for e in ev) == 2, ev
    assert overlaps(mega) == [] and "P1 1" not in names(mega)


def t_refill_no_overlap(folder):
    # Water 20 % (usable for P1, refill wanted) + dry zone: the automatic run waits for the
    # refill, never P1 and P2 at once. allow_during_zone_run=True lets them overlap.
    moist = {"SM1A": 20, "SM1B": 20, "SM2A": 60, "SM2B": 60}
    clock, c, mega, world, storage = make(folder, tanks={"water": 20.0, "fert": 60.0}, moisture=moist)
    run(c, clock, 150, world=world)
    s = sets(mega)
    p2_on = next(t for t, x in s if x == "P2 1")
    p2_off = next(t for t, x in s if x == "P2 0")
    p1_on = next(t for t, x in s if x == "P1 1")
    assert p2_on < p2_off < p1_on, s
    assert any("P2 refill OFF: water tank full" in e for e in events(storage)), "run waited for a full tank"
    assert overlaps(mega) == [], overlaps(mega)
    settings = Settings(print_s=1e9, refill=RefillRule(allow_during_zone_run=True))
    clock, c, mega, world, storage = make(folder, name="t2", settings=settings,
                                          tanks={"water": 20.0, "fert": 60.0}, moisture=moist)
    world.tank_litres["water"] = 2000.0
    run(c, clock, 60, world=world)
    assert overlaps(mega), "configured to allow the overlap"


def t_refill_stopped_by_command(folder):
    # A cloud water_zone command does not wait: it stops the refill (P2 OFF before P1 ON).
    clock, c, mega, world, storage = make(folder, tanks={"water": 20.0, "fert": 60.0}, moisture=WET)
    start, sent = clock.now(), []

    def hook(ctl):
        if not sent and clock.now() - start >= 5:
            assert ctl.refill.running and mega.outputs["P2"], "refilling when the command arrives"
            sent.append(ctl.execute_command({"id": "c1", "type": "water_zone",
                                             "args": {"zone_id": 1, "duration_s": 20, "source": "water"}}))
    run(c, clock, 40, world=world, hook=hook)
    assert sent and sent[0][0] == "done", sent
    assert any("P2 refill OFF: zone 1 run" in e for e in events(storage)), events(storage)
    assert "P1 1" in names(mega) and overlaps(mega) == [], (names(mega), overlaps(mega))


def refill_cmd(ctl, duration_s, cid="r1"):
    return ctl.execute_command({"id": cid, "type": "refill_tank", "args": {"duration_s": duration_s}})


def steps(clock, plan):
    """Hook: plan = [(seconds, action)]; each action(ctl) runs once, that many seconds into the
    run, while the link is up (run() shuts the link down at its end). Results go to hook.out."""
    start, pending = clock.now(), list(plan)

    def hook(ctl):
        while pending and clock.now() - start >= pending[0][0]:
            hook.out.append(pending.pop(0)[1](ctl))
    hook.out = []
    return hook


def t_manual_refill_duration(folder):
    # refill_tank 30 s on a 50 % tank (dry well: level stays): ACK done = started, P2 off
    # after 30 s, and the automatic rule does not restart it (50 % > 25 %).
    clock, c, mega, world, storage = make(folder, tanks={"water": 50.0, "fert": 60.0}, moisture=WET)
    world.refill_lpm = 0.0
    hook = steps(clock, [(2, lambda ctl: refill_cmd(ctl, 30))])
    run(c, clock, 60, world=world, hook=hook)
    result, detail = hook.out[0]
    assert result == "done" and "refill started" in detail, hook.out
    p2 = [(t, x) for t, x in sets(mega) if x.startswith("P2")]
    assert [x for _, x in p2] == ["P2 1", "P2 0"], p2
    assert 29 <= p2[1][0] - p2[0][0] <= 31.5, p2
    ev = events(storage)
    assert any("P2 refill ON (manual, water tank 50%, up to 30 s)" in e for e in ev), ev
    assert any("P2 refill OFF: manual refill time up (30 s)" in e for e in ev), ev
    assert c.manual_refill is None and not c.refill.running


def t_manual_refill_stops_full(folder):
    # The automatic stop rule applies: a 300 s manual refill from 85 % stops at 90 %.
    clock, c, mega, world, storage = make(folder, tanks={"water": 85.0, "fert": 60.0}, moisture=WET)
    hook = steps(clock, [(1, lambda ctl: refill_cmd(ctl, 300))])
    run(c, clock, 200, world=world, hook=hook)
    assert hook.out[0][0] == "done", hook.out
    ev = events(storage)
    assert any("P2 refill OFF: water tank full" in e for e in ev), ev
    assert not any("max refill time" in e for e in ev), ev
    assert names(mega).count("P2 1") == 1 and not mega.outputs["P2"]
    # Same cap as the automatic refill: a dry well stops at 300 s, then rests 600 s.
    clock, c, mega, world, storage = make(folder, name="t2", tanks={"water": 50.0, "fert": 60.0}, moisture={k: 100.0 for k in WET})   # stays wet for 320 s
    world.refill_lpm = 0.0
    hook = steps(clock, [(1, lambda ctl: refill_cmd(ctl, 300)),
                         (310, lambda ctl: refill_cmd(ctl, 60, "r2"))])
    run(c, clock, 320, world=world, hook=hook)
    assert any("max refill time 300 s" in e for e in events(storage)), events(storage)
    result, detail = hook.out[1]
    assert result == "rejected" and "resting" in detail, detail


def set_level(ctl, pct):
    ctl.sensors["tank_pct"]["water"] = pct


def t_manual_refill_rejects(folder):
    clock, c, mega, world, storage = make(folder, tanks={"water": 95.0, "fert": 60.0}, moisture=WET)
    hook = steps(clock, [
        (3, lambda ctl: refill_cmd(ctl, 301)),
        (3, lambda ctl: refill_cmd(ctl, 0)),
        (3, lambda ctl: ctl.execute_command({"id": "x", "type": "refill_tank", "args": {}})),
        (3, lambda ctl: refill_cmd(ctl, 60)),
        (4, lambda ctl: (set_level(ctl, None), refill_cmd(ctl, 60))[1]),
    ])
    run(c, clock, 5, world=world, hook=hook)
    over, zero, missing, full, no_level = hook.out
    assert over[0] == zero[0] == missing[0] == "rejected", hook.out
    assert "exceeds the refill cap 300 s" in over[1], over
    assert full[0] == "rejected" and "already full" in full[1], full
    assert no_level[0] == "rejected" and "no water tank level" in no_level[1], no_level
    # --no-refill: the Pi refuses manual refills too.
    clock, c, mega, world, storage = make(folder, name="t2", tanks={"water": 50.0, "fert": 60.0}, moisture=WET,
                                          settings=Settings(print_s=1e9, refill=NO_REFILL))
    hook = steps(clock, [(3, lambda ctl: refill_cmd(ctl, 60))])
    run(c, clock, 5, world=world, hook=hook)
    assert hook.out[0][0] == "rejected" and "turned off" in hook.out[0][1], hook.out
    # Lockout.
    clock, c, mega, world, storage = make(folder, name="t3", tanks={"water": 50.0, "fert": 60.0}, moisture=WET)
    hook = steps(clock, [(3, lambda ctl: (ctl.set_lockout("test"), refill_cmd(ctl, 60))[1])])
    run(c, clock, 5, world=world, hook=hook)
    assert hook.out[0][0] == "rejected" and "lockout" in hook.out[0][1], hook.out
    # A zone run in progress: rejected, P2 never on.
    dry = {"SM1A": 20, "SM1B": 20, "SM2A": 60, "SM2B": 60}
    clock, c, mega, world, storage = make(folder, name="t4", tanks={"water": 60.0, "fert": 60.0}, moisture=dry)
    hook = steps(clock, [(8, lambda ctl: (ctl.phase, refill_cmd(ctl, 60)))])
    run(c, clock, 20, world=world, hook=hook)
    phase, (result, detail) = hook.out[0]
    assert phase == "running" and result == "rejected" and "no refill during a run" in detail, hook.out
    assert "P2 1" not in names(mega)


def t_manual_refill_no_overlap(folder):
    # A dry zone waits for a manual refill (like the automatic one); a cloud water_zone or
    # stop_all stops it; P1 and P2 are never on together.
    dry = {"SM1A": 20, "SM1B": 20, "SM2A": 60, "SM2B": 60}
    clock, c, mega, world, storage = make(folder, tanks={"water": 50.0, "fert": 60.0}, moisture=WET)
    world.refill_lpm = 0.0
    hook = steps(clock, [(1, lambda ctl: (world.moisture.update(dry), refill_cmd(ctl, 20))[1])])
    run(c, clock, 60, world=world, hook=hook)
    s = sets(mega)
    p2_off = next(t for t, x in s if x == "P2 0")
    p1_on = next(t for t, x in s if x == "P1 1")
    assert hook.out[0][0] == "done" and p2_off < p1_on, s
    assert overlaps(mega) == [], overlaps(mega)
    # Cloud water_zone during a manual refill: P2 off first.
    clock, c, mega, world, storage = make(folder, name="t2", tanks={"water": 50.0, "fert": 60.0}, moisture=WET)
    world.refill_lpm = 0.0
    water = {"id": "w", "type": "water_zone", "args": {"zone_id": 1, "duration_s": 10, "source": "water"}}
    hook = steps(clock, [(1, lambda ctl: refill_cmd(ctl, 120)),
                         (5, lambda ctl: (ctl.refill.running and mega.outputs["P2"], ctl.execute_command(water)))])
    run(c, clock, 35, world=world, hook=hook)
    refilling, (result, _) = hook.out[1]
    assert refilling and result == "done", hook.out
    assert any("P2 refill OFF: zone 1 run" in e for e in events(storage)), events(storage)
    assert "P1 1" in names(mega) and overlaps(mega) == [], overlaps(mega)
    # stop_all stops a manual refill.
    clock, c, mega, world, storage = make(folder, name="t3", tanks={"water": 50.0, "fert": 60.0}, moisture=WET)
    world.refill_lpm = 0.0
    hook = steps(clock, [(1, lambda ctl: refill_cmd(ctl, 120)),
                         (5, lambda ctl: ctl.execute_command({"id": "s", "type": "stop_all", "args": {}}))])
    run(c, clock, 10, world=world, hook=hook)
    result, detail = hook.out[1]
    assert result == "done" and "manual P2 refill" in detail, detail
    p2 = [(t, x) for t, x in sets(mega) if x.startswith("P2")]
    assert [x for _, x in p2][:2] == ["P2 1", "P2 0"] and p2[1][0] - p2[0][0] < 5, p2
    assert c.manual_refill is None
    assert any("P2 refill OFF: cloud stop_all" in e for e in events(storage)), events(storage)


def t_stop_all_holds_auto_refill(folder):
    # Auto refill running (20 %, dry well) -> stop_all stops it and holds it off for 600 s;
    # a manual refill_tank is still accepted during the hold; afterwards auto refill resumes.
    clock, c, mega, world, storage = make(folder, tanks={"water": 20.0, "fert": 60.0},
                                          moisture={k: 100.0 for k in WET})
    world.refill_lpm = 0.0
    t0 = clock.now()
    hook = steps(clock, [
        (5, lambda ctl: (ctl.refill.running, ctl.execute_command({"id": "s", "type": "stop_all", "args": {}}))),
        (300, lambda ctl: (ctl.refill.running, refill_cmd(ctl, 20))),
    ])
    run(c, clock, 700, world=world, hook=hook)
    (was_running, (result, detail)), (running_later, manual) = hook.out
    assert was_running and result == "done" and "automatic P2 refill" in detail, hook.out
    assert not running_later, "auto refill held after stop_all"
    assert manual[0] == "done", manual
    p2 = [(round(t - t0), x) for t, x in sets(mega) if x.startswith("P2")]
    ons_at = [t for t, x in p2 if x == "P2 1"]
    assert len(ons_at) == 3, p2                      # auto, manual (300 s), auto again
    assert ons_at[0] < 5 and 300 <= ons_at[1] < 305, p2
    assert ons_at[2] >= 604, f"auto refill resumed only after the 600 s hold: {p2}"
    assert any("P2 refill OFF: cloud stop_all" in e for e in events(storage)), events(storage)


# --------------------------------------------------------------------------- MV1 (Tuya)
# FAKE values only - the real id / local key live in devices.json on the Pi.
FAKE_ID, FAKE_KEY = "fakeDevId0123456789", "fakeLocalKey!0123"


class FakeTuyaDevice:
    """Stands in for tinytuya.OutletDevice. mode: ok | slow (dps follows after 3 reads) |
    stuck (never moves) | offline (tinytuya error dicts) | raise (exceptions quoting the secrets)."""
    instances = []

    def __init__(self, dev_id, address=None, local_key="", version=3.1, **kwargs):
        self.args = {"id": dev_id, "address": address, "key": local_key, "version": version, **kwargs}
        self.mode, self.dps, self.target, self.reads, self.sets = "ok", {"1": True}, None, 0, []
        FakeTuyaDevice.instances.append(self)

    def set_socketTimeout(self, s):
        self.args["socket_timeout"] = s

    def set_socketRetryLimit(self, n):
        self.args["retry_limit"] = n

    def set_value(self, index, value, nowait=False):
        self.sets.append((index, value))
        if self.mode == "raise":
            raise OSError(f"socket to {self.args['id']} failed, key {self.args['key']}")
        if self.mode == "offline":
            return {"Error": "Network Error: Device Unreachable", "Err": "905", "Payload": None}
        if self.mode == "ok":
            self.dps[index] = value
        elif self.mode == "slow":
            self.target, self.reads = (index, value), 0
        return {"dps": dict(self.dps)}

    def status(self, nowait=False):
        if self.mode == "raise":
            raise OSError(f"status {self.args['id']}/{self.args['key']}")
        if self.mode == "offline":
            return {"Error": "Network Error: Device Unreachable", "Err": "905", "Payload": None}
        self.reads += 1
        if self.mode == "slow" and self.target and self.reads >= 3:
            self.dps[self.target[0]] = self.target[1]
        return {"devId": self.args["id"], "dps": dict(self.dps)}


FAKE_TINYTUYA = SimpleNamespace(OutletDevice=FakeTuyaDevice)


class VirtualTime:
    """Driver-local time: its polling sleeps must not move the controller's FakeClock
    (in production the driver runs in MV1Control's worker thread)."""
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def devices_file(folder, devices, filename="devices.json"):
    import json
    path = Path(folder) / filename
    path.write_text(json.dumps(devices), encoding="utf-8")
    return path


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())

    def __enter__(self):
        self._levels = {n: logging.getLogger(n).level for n in ("rayye.mv1", "rayye.main")}
        for n in self._levels:
            logging.getLogger(n).setLevel(logging.DEBUG)
        root = logging.getLogger()
        self._handlers, root.handlers = root.handlers, [self]   # capture only, print nothing
        return self

    def __exit__(self, *exc):
        logging.getLogger().handlers = self._handlers
        for n, level in self._levels.items():
            logging.getLogger(n).setLevel(level)


def no_secrets(*texts):
    for text in texts:
        assert FAKE_ID not in str(text) and FAKE_KEY not in str(text), f"secret leaked: {text}"


def tuya_valve(folder, mode="ok", **kwargs):
    from edge.mv1_tuya import make_mv1
    vt = VirtualTime()
    path = devices_file(folder, [{"name": "Garden valve", "id": FAKE_ID, "key": FAKE_KEY,
                                  "ip": "192.168.1.50", "version": "3.4"}])
    valve = make_mv1("tuya", devices_path=path, tinytuya_module=FAKE_TINYTUYA,
                     sleep=vt.sleep, monotonic=vt.now, **kwargs)
    FakeTuyaDevice.instances[-1].mode = mode
    return valve, FakeTuyaDevice.instances[-1], vt


def t_mv1_tuya_driver(folder):
    from edge.mv1_tuya import MV1ConfigError, MV1Error, load_tuya_device
    with LogCapture() as logs:
        # devices.json: one device -> picked; ip / version taken from it; socket limits set.
        valve, dev, vt = tuya_valve(folder)
        assert dev.args["id"] == FAKE_ID and dev.args["key"] == FAKE_KEY and dev.args["address"] == "192.168.1.50"
        assert dev.args["version"] == 3.4 and dev.args["retry_limit"] == 1 and dev.args["connection_retry_limit"] == 1
        assert valve.state == "unknown" and not valve.simulated, "never assume a position"
        assert valve.read_state() == "open", "state read: dps 1 True = open"
        assert valve.close() and valve.state == "closed" and dev.sets[-1] == ("1", False)
        assert valve.open() and valve.state == "open" and dev.sets[-1] == ("1", True)
        # Slow valve: confirmed once the data point follows (polls, no failure).
        dev.mode = "slow"
        assert valve.close() and valve.state == "closed" and vt.t >= 2.0
        # Stuck valve: no confirmation within the travel timeout -> MV1Error, state unknown,
        # the set command was re-sent while waiting.
        dev.mode, vt.t, n_sets = "stuck", 0.0, len(dev.sets)
        try:
            valve.open()
            raise AssertionError("expected MV1Error")
        except MV1Error as error:
            assert "not confirmed 'open' within 15 s" in str(error) and "still False" in str(error), error
            stuck_msg = str(error)
        assert valve.state == "unknown" and 15.0 <= vt.t <= 16.5, vt.t
        assert len(dev.sets) - n_sets >= 3, "re-sent every 5 s"
        # Offline: tinytuya error dict -> MV1Error with the error text + code; read -> unknown.
        dev.mode = "offline"
        try:
            valve.close()
            raise AssertionError("expected MV1Error")
        except MV1Error as error:
            assert "Device Unreachable (Err 905)" in str(error), error
            offline_msg = str(error)
        assert valve.read_state() == "unknown"
        # Exceptions that quote the id / key are redacted.
        dev.mode = "raise"
        try:
            valve.open()
            raise AssertionError("expected MV1Error")
        except MV1Error as error:
            assert "OSError" in str(error) and "***" in str(error), error
            raise_msg = str(error)
        no_secrets(stuck_msg, offline_msg, raise_msg, repr(valve), valve.status(), *logs.lines)
        # Several devices: --mv1-name picks one (case-insensitive); otherwise a clear error.
        two = devices_file(folder, [{"name": "Lamp", "id": "x1", "key": "k1"},
                                    {"name": "MV1 valve", "id": FAKE_ID, "key": FAKE_KEY}], "two.json")
        assert load_tuya_device(two, name="mv1 VALVE")["id"] == FAKE_ID
        assert load_tuya_device(two, name="mv1 VALVE")["ip"] == "" and \
            load_tuya_device(two, name="mv1 VALVE")["version"] == 3.3
        errors = []
        for path, name in ((two, None), (two, "Pump"), (Path(folder) / "missing.json", None),
                           (devices_file(folder, [{"name": "MV1", "id": FAKE_ID}], "nokey.json"), None)):
            try:
                load_tuya_device(path, name=name)
                raise AssertionError("expected MV1ConfigError")
            except MV1ConfigError as error:
                errors.append(str(error))
        assert "holds 2 devices" in errors[0] and "0 devices named 'Pump'" in errors[1], errors
        assert "not found" in errors[2] and "no id or no local key" in errors[3], errors
        no_secrets(*errors)
        # No ip in devices.json -> tinytuya auto-discovery; RAYYE_MV1_IP override wins.
        valve2, dev2, _ = tuya_valve(folder, address="10.0.0.9")
        assert dev2.args["address"] == "10.0.0.9"


def t_mv1_tuya_run_and_failure(folder):
    # Real driver (fake tinytuya) behind MV1Control: a normal run opens it before P1 and
    # closes it after the valves; a valve that never confirms 'open' -> MV1 failure lockout,
    # P1 never ON. No id / key in events, logs or the status line.
    dry = {"SM1A": 20, "SM1B": 20, "SM2A": 60, "SM2B": 60}
    with LogCapture() as logs:
        valve, dev, _ = tuya_valve(folder)
        dev.dps["1"] = False
        clock, c, mega, world, storage = make(folder, valve=valve, moisture=dry)
        run(c, clock, 120, world=world)
        assert "P1 1" in names(mega) and c.lockout is None, (names(mega), c.lockout)
        # unknown at start -> closed while idle; open for the run; closed after it (+ at shutdown)
        assert dev.sets[:3] == [("1", False), ("1", True), ("1", False)], dev.sets
        assert valve.state == "closed"
        ok_lines = events(storage) + [c.status_line()]

        valve, dev, _ = tuya_valve(folder, mode="stuck")
        dev.dps["1"] = False
        clock, c, mega, world, storage = make(folder, name="t2", valve=valve, moisture=dry)
        run(c, clock, 30, world=world)
        assert c.lockout and "MV1 did not reach 'open'" in c.lockout and "not confirmed" in c.lockout, c.lockout
        assert "P1 1" not in names(mega), names(mega)
        assert any("LOCKOUT: MV1" in e for e in events(storage)), events(storage)
        no_secrets(*ok_lines, *events(storage), c.status_line(), *logs.lines)


def t_main_mv1_select(folder):
    # main(): --mv1 tuya with devices.json -> real driver (fake tinytuya), id/key never printed;
    # missing devices.json -> exit 2 (config error, systemd does not retry); default stays sim.
    import contextlib
    import io
    import sys
    import edge.main as m
    path = devices_file(folder, [{"name": "MV1", "id": FAKE_ID, "key": FAKE_KEY, "ip": "192.168.1.50"}])
    real = sys.modules.get("tinytuya")
    sys.modules["tinytuya"] = FAKE_TINYTUYA
    try:
        with LogCapture() as logs:
            c, mega, out, warnings = run_main_dry(folder, ["--mega-sim", "unused", "--mv1", "tuya",
                                                           "--tuya-devices", str(path)])
        assert not c.mv1.valve.simulated and c.s.mv1_driver == "tuya"
        assert "MV1: tuya (real)" in out, out
        assert any("MV1 (tuya) state at start: open" in e for e in events(Storage(Path(folder) / "dry.db")))
        assert "P1 1" in names(mega) and c.mv1.state == "closed", "run happened, MV1 closed at shutdown"
        no_secrets(out, *warnings, *logs.lines, *events(Storage(Path(folder) / "dry.db")))
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                m.main(["--mv1", "tuya", "--tuya-devices", str(Path(folder) / "nope.json"),
                        "--db", str(Path(folder) / "x.db"), "--duration", "0"])
            raise AssertionError("expected exit 2")
        except SystemExit as exit_:
            assert exit_.code == 2 and "Tuya devices file not found" in err.getvalue(), err.getvalue()
    finally:
        if real is None:
            sys.modules.pop("tinytuya", None)
        else:
            sys.modules["tinytuya"] = real
    c, mega, out, warnings = run_main_dry(folder, ["--mega-sim", "unused"])
    assert c.mv1.valve.simulated and "MV1: simulated" in out


def t_status_line_after_shutdown(folder):
    # Link not up yet -> LINK DOWN; after a normal shutdown -> STOPPED, not LINK DOWN.
    clock, c, mega, world, storage = make(folder, moisture=WET)
    assert "LINK DOWN" in c.status_line()
    run(c, clock, 5, world=world)
    assert "STOPPED" in c.status_line() and "LINK DOWN" not in c.status_line(), c.status_line()


def t_lockout_persists(folder):
    # A lockout survives a restart with a real Mega port or SIMULATION_MODE=false until
    # reset_lockout; only a simulated run (SIMULATION_MODE=true, no port) clears it at start.
    db_name = "edge"
    clock, c, mega, world, storage = make(folder, name=db_name)
    c.set_lockout("no flow (0.0 L/min) 8 s after pump start - dry-running pump?")
    reason = c.lockout

    def restart():
        return make(folder, name=db_name, moisture={"SM1A": 10, "SM1B": 10, "SM2A": 10, "SM2B": 10})

    clock, c, mega, world, storage = restart()
    assert c.lockout == reason, "stored lockout loaded after restart"
    assert startup_lockout(c, False, simulation_mode=True, real_port="/dev/ttyACM0") == "kept"
    assert startup_lockout(c, False, simulation_mode=False, real_port=None) == "kept"
    assert startup_lockout(c, False, simulation_mode=False, real_port="/dev/ttyACM0") == "kept"
    run(c, clock, 20, world=world)
    assert "P1 1" not in names(mega), "locked out: no watering even with dry soil"
    clock, c, mega, world, storage = restart()
    assert c.lockout == reason, "still kept after a second restart"
    assert c.execute_command({"id": "x", "type": "reset_lockout", "args": {}})[0] == "done"
    clock, c, mega, world, storage = restart()
    assert c.lockout is None and storage.get_setting("controller_lockout") is None, "reset_lockout is durable"
    # --reset-lockout, and the pure-simulation start, clear it.
    c.set_lockout(reason)
    assert startup_lockout(c, True, simulation_mode=False, real_port="/dev/ttyACM0") == "reset"
    c.set_lockout(reason)
    assert startup_lockout(c, False, simulation_mode=True, real_port=None) == "reset"
    assert storage.get_setting("controller_lockout") is None
    assert startup_lockout(c, False, simulation_mode=True, real_port=None) == "none"


def t_lockout_persists_main(folder):
    # Through edge.main.main() with --port (serial swapped for the Python Mega): kept.
    import contextlib
    import io
    import edge.main as m
    from edge.mega_link import RealClock
    db = Path(folder) / "edge.db"
    Storage(db).set_setting("controller_lockout", "no flow - dry-running pump?")
    real_serial = m.SerialTransport
    m.SerialTransport = lambda port: SimulatedMega(RealClock)
    try:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            assert m.main(["--port", "COM99", "--db", str(db), "--duration", "0.5"]) == 0
        assert "LOCKED OUT (kept from an earlier run)" in err.getvalue(), err.getvalue()
        assert Storage(db).get_setting("controller_lockout") == "no flow - dry-running pump?"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            m.main(["--db", str(db), "--duration", "0.5"])          # simulated run: cleared
        assert Storage(db).get_setting("controller_lockout") is None
    finally:
        m.SerialTransport = real_serial


def run_main_dry(folder, argv):
    """edge.main.main(argv) in virtual time with a DRY Mega (FLOW stays 0) behind --port / --mega-sim.
    Returns (controller, mega, stdout, warnings logged by rayye.main)."""
    import contextlib
    import io
    import edge.main as m

    clock = FakeClock()
    dry_mega = SimulatedMega(clock)
    seen, warnings = {}, []

    def build(*args, **kwargs):
        controller, sim_mega, world = build_simulation(*args, mv1_travel_s=0, mv1_async=False, **kwargs)
        seen["controller"] = controller
        return controller, sim_mega, world

    class Capture(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                warnings.append(record.getMessage())

    patches = {"RealClock": clock, "SerialTransport": lambda port: dry_mega,
               "ProcessTransport": lambda path: dry_mega, "build_simulation": build}
    real = {name: getattr(m, name) for name in patches}
    handler, logger = Capture(), logging.getLogger("rayye.main")
    disabled = logging.root.manager.disable
    out = io.StringIO()
    try:
        for name, value in patches.items():
            setattr(m, name, value)
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            # --speed 1: the dry soil stays dry for the whole run
            assert m.main(argv + ["--db", str(Path(folder) / "dry.db"), "--speed", "1",
                                  "--duration", "40"]) == 0
    finally:
        logger.removeHandler(handler)
        logger.setLevel(logging.NOTSET)
        logging.disable(disabled)
        for name, value in real.items():
            setattr(m, name, value)
    return seen["controller"], dry_mega, out.getvalue(), warnings


def t_port_noflow_on(folder):
    # Real Mega port, no extra flag: the check is ON, so a dry pump locks out and stays locked.
    c, mega, out, warnings = run_main_dry(folder, ["--port", "COM99"])
    assert c.s.flow_check is True
    assert "No-flow (dry-pump) check: ON" in out, out
    assert not any("CHECK IS OFF" in w for w in warnings), warnings
    assert "P1 1" in names(mega), "the pump was started"
    assert c.lockout and "no flow" in c.lockout, c.lockout
    assert not mega.any_on
    assert "no flow" in Storage(Path(folder) / "dry.db").get_setting("controller_lockout")


def t_port_bench(folder):
    # --port --bench: check OFF with a clear warning (log + stored event); dry run is not locked out.
    c, mega, out, warnings = run_main_dry(folder, ["--port", "COM99", "--bench"])
    assert c.s.flow_check is False
    assert "No-flow (dry-pump) check: OFF (--bench)" in out, out
    assert any("NO-FLOW (DRY-PUMP) CHECK IS OFF (--bench)" in w for w in warnings), warnings
    assert any("CHECK IS OFF" in e for e in events(Storage(Path(folder) / "dry.db")))
    assert "P1 1" in names(mega), "the pump was started"
    assert c.lockout is None, c.lockout


def t_mega_sim_noflow_off(folder):
    # The C++ simulator has no flow model: the check stays off there, and says so.
    c, mega, out, warnings = run_main_dry(folder, ["--mega-sim", "unused"])
    assert c.s.flow_check is False and c.lockout is None, c.lockout
    assert any("CHECK IS OFF (--mega-sim" in w for w in warnings), warnings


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
    assert busy_naks(mega) == [], "restore waits for STOPPING=0 (no NAK BUSY)"
    trip = [t for t, line in mega.sent if line == "EVT WATCHDOG ALLOFF"][0]
    restore = [t for t, x in sets(mega) if x.endswith(" 1") and t > trip][0]
    assert restore - trip >= 1.0, f"re-sent {restore - trip:.2f} s after the trip, before run-down"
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
    run(c, clock, 40, world=world)   # PROTO=2: whole-system safe shutdown, no interlock breach
    assert c.lockout and "max-ON" in c.lockout, c.lockout
    assert not mega.any_on and not any(mega.latched.values())


def t_proto_mismatch(folder):
    # A Mega still on firmware 0.2.0 (PROTO=1) has no safe shutdown: refuse it.
    clock, c, mega, world, storage = make(folder, mega_proto="1")
    run(c, clock, 30, world=world)
    assert c.mismatch and "PROTO=1" in c.mismatch and "PROTO=2" in c.mismatch, c.mismatch
    assert sets(mega) == [], "no SET sent to a Mega with another PROTO"


def t_mega_safe_shutdown(folder):
    # Firmware 0.3.0 behaviour of the Python Mega (mirrors host_test/test_protocol.cpp).
    clock = FakeClock()
    mega = SimulatedMega(clock)
    link = MegaLink(lambda: mega, clock=clock)
    link.connect()
    for out in ("SV1", "SV3", "P1"):
        assert link.set_output(out, True).ok
    assert link.command("ALLOFF").ok
    assert not mega.outputs["P1"] and mega.outputs["SV1"] and mega.outputs["SV3"], mega.outputs
    assert link.stopping and not link.state["P1"] and link.state["SV1"], "ACK != all off"
    link.status()
    assert link.stopping, "STATUS STOPPING=1 during the run-down"
    reply = link.set_output("SV4", True)
    assert not reply.ok and reply.reason == "BUSY"
    assert ("BUSY", "SV4") in link.take_events()
    assert link.set_output("P2", False).ok, "SET x 0 is always accepted"
    clock.sleep(0.5)
    link.status()
    assert link.stopping and mega.outputs["SV1"], "valves wait 1 s after the pump"
    assert link.wait_stopped(2.0) and not mega.any_on
    assert valve_order_faults(mega) == []
    # No pump ran in the last second -> valves close at once.
    clock.sleep(2.0)
    assert link.set_output("SV2", True).ok
    link.command("ALLOFF")
    assert not mega.any_on and not mega.stopping


def t_busy_handled(folder):
    # The Mega starts a safe shutdown the Pi did not see (EVT lost) and the Pi tries a
    # SET 1: NAK BUSY must not lock out; the Pi waits for STOPPING=0 and restores the run.
    clock, c, mega, world, storage = make(folder)
    done = {"x": False}

    def hook(ctrl):
        if not done["x"] and ctrl.phase == "running" and clock.now() - ctrl.run_started > 3:
            done["x"] = True
            mega._start_safe_shutdown()          # pumps off, no EVT sent
            ctrl.link.state["P1"] = False        # Pi sees P1 off, not STOPPING -> SET P1 1
    run(c, clock, 40, world=world, hook=hook)
    assert len(busy_naks(mega)) == 1, busy_naks(mega)
    assert c.lockout is None, c.lockout
    t_busy = [t for t, line in mega.sent if line.endswith(" BUSY")][0]
    p1_on = [t for t, x in sets(mega) if x == "P1 1"]
    assert len(p1_on) == 3, "start, refused (BUSY), restored"
    assert p1_on[2] - t_busy >= 1.0, "restored only after the Mega's run-down"
    assert any("run finished (wet" in e for e in events(storage)), events(storage)


def t_pi_stop_order_with_refill(folder):
    # P2 running (refill hook) when a zone run ends: Pi stops P1 AND P2, waits 1 s, then
    # closes the valves; P2 may restart afterwards.
    clock, c, mega, world, storage = make(folder, tanks={"water": 50.0, "fert": 60.0})
    c.refill_wanted = lambda: True
    run(c, clock, 40, world=world)
    n = names(mega)
    i_p1, i_p2, i_sv3 = n.index("P1 0"), n.index("P2 0"), n.index("SV3 0")
    assert max(i_p1, i_p2) < i_sv3, n
    assert valve_order_faults(mega) == []


def t_link_unit(folder):
    clock = FakeClock()
    mega = SimulatedMega(clock)
    link = MegaLink(lambda: mega, clock=clock)
    link.connect()
    assert link.ready and link.version["PROTO"] == "2" and link.version["FW"] == "0.3.0"
    assert link.set_output("SV3", True).ok and link.state["SV3"]
    mega.mute(5)
    try:
        link.command("PING")
        raise AssertionError("expected LinkDown")
    except LinkDown:
        pass
    assert not link.ready


# --------------------------------------------------------------------------- P1 lead (2026-12-18)
# Valves open first, P1 only Settings.p1_lead_s (3 s) after the LAST path-valve ON command and
# not before MV1 is confirmed open. An abort during the lead never switches P1 on.
LEAD = Settings().p1_lead_s
PATH_VALVES = ("SV1", "SV2", "SV3", "SV4")


def lead_gaps(mega):
    """For every P1 ON command: seconds since the last valve ON command before it."""
    gaps, last_valve = [], None
    for t, x in sets(mega):
        if x.split()[0] in PATH_VALVES and x.endswith(" 1"):
            last_valve = t
        elif x == "P1 1":
            gaps.append(t - last_valve)
    return gaps


def p1_on_times(mega):
    """When the Mega actually switched P1 ON."""
    return [t for t, name, on in mega.transitions if name == "P1" and on]


class PhaseProbe:
    """Hook: samples (seconds since the first valve ON command, phase, P1 as the Mega has it)."""

    def __init__(self, clock, mega):
        self.clock, self.mega, self.samples, self.t_valves = clock, mega, [], None

    def __call__(self, ctl):
        if self.t_valves is None:
            on = [t for t, x in sets(self.mega) if x.split()[0] in PATH_VALVES and x.endswith(" 1")]
            if not on:
                return
            self.t_valves = on[0]
        self.samples.append((self.clock.now() - self.t_valves, ctl.phase, self.mega.outputs["P1"]))


def t_p1_lead_auto(folder):
    clock, c, mega, world, storage = make(folder)
    probe = PhaseProbe(clock, mega)
    run(c, clock, 40, world=world, hook=probe)
    assert LEAD == 3.0, LEAD
    gaps = lead_gaps(mega)
    assert len(gaps) == 1 and LEAD <= gaps[0] < LEAD + 0.5, f"P1 {gaps} s after the valves"
    s = sets(mega)
    t_valves = max(t for t, x in s if x in ("SV1 1", "SV3 1"))
    assert all(t >= t_valves + LEAD for t in p1_on_times(mega)), "P1 relay never before 3 s"
    early = [x for x in probe.samples if x[0] < LEAD]
    assert early and all(phase == "opening" and not p1 for _, phase, p1 in early), early[:5]
    late = [x for x in probe.samples if LEAD + 0.5 <= x[0] < LEAD + 1.5]
    assert late and all(phase == "running" and p1 for _, phase, p1 in late), late[:5]
    ev = events(storage)
    assert any("P1 ON from the water tank" in e and "s after the valves" in e for e in ev), ev
    assert any("run finished (wet" in e for e in ev) and c.lockout is None


def t_p1_lead_command(folder):
    # water_zone: same lead; the commanded duration counts from P1 ON; stop order unchanged.
    clock, c, mega, world, storage = make(folder, moisture=WET)
    world.tank_litres["fert"] = 2000.0             # big enough not to run empty in 20 s
    closes = []
    real_close = c.mv1.valve.close
    c.mv1.valve.close = lambda: (closes.append(clock.now()), real_close())[1]
    water = {"id": "w", "type": "water_zone", "args": {"zone_id": 2, "duration_s": 20, "source": "fert"}}
    hook = steps(clock, [(1, lambda ctl: ctl.execute_command(water))])
    run(c, clock, 40, world=world, hook=hook)
    assert hook.out[0][0] == "done", hook.out
    gaps = lead_gaps(mega)
    assert len(gaps) == 1 and LEAD <= gaps[0] < LEAD + 0.5, gaps
    s = sets(mega)
    n = [x for _, x in s]
    assert n[:3] == ["SV2 1", "SV4 1", "P1 1"], n
    t_on, t_off = s[n.index("P1 1")][0], s[n.index("P1 0")][0]
    assert 20.0 <= t_off - t_on < 20.5, f"20 s of pumping from P1 ON (was {t_off - t_on:.2f})"
    for valve in ("SV4 0", "SV2 0"):
        gap = s[n.index(valve)][0] - t_off
        assert 1.0 <= gap < 1.5, f"stop order: P1 off -> 1 s -> {valve} (was {gap:.2f} s)"
    assert closes and closes[-1] >= s[n.index("SV2 0")][0], "MV1 closes after the valves"
    assert not mega.any_on and c.mv1.state == "closed" and c.phase == "idle" and c.lockout is None


def _abort_during_lead(folder, name, at, abort):
    """Start a zone-1 run with 0.1 s ticks, call abort(ctl, world) `at` s after the valves
    were commanded open. P1 must never be commanded, the valves close (safe order) at once."""
    settings = Settings(print_s=1e9, tick_s=0.1)
    clock, c, mega, world, storage = make(folder, name=name, settings=settings)
    fired = {}

    def hook(ctl):
        on = [t for t, x in sets(mega) if x.split()[0] in PATH_VALVES and x.endswith(" 1")]
        if on and not fired and clock.now() - max(on) >= at - 0.05:
            fired["t"], fired["elapsed"], fired["phase"] = clock.now(), clock.now() - max(on), ctl.phase
            fired["result"] = abort(ctl, world)
    run(c, clock, 15, world=world, hook=hook)
    assert fired and fired["phase"] == "opening", (name, fired)
    assert at - 0.06 <= fired["elapsed"] < LEAD, (name, fired)
    s = sets(mega)
    # Relay transitions (covers SET x 0 from the Pi and the Mega's own ALLOFF on a lockout).
    closed = [t for t, out, on in mega.transitions if out in ("SV1", "SV3") and not on][:2]
    assert len(closed) == 2 and max(closed) - fired["t"] <= 0.5, (name, mega.transitions, fired)
    # The aborted run: no P1 command, no P1 relay. (A stop_all on an AUTOMATIC run uses no
    # soak, so a still-dry zone may start a NEW run afterwards - with its own 3 s lead.)
    aborted = [x for t, x in s if t <= max(closed)]
    assert "P1 1" not in aborted, (name, aborted)
    assert not [t for t in p1_on_times(mega) if t <= max(closed)], name
    assert all(LEAD <= g < LEAD + 0.5 for g in lead_gaps(mega)), (name, lead_gaps(mega))
    ev = events(storage)
    assert any("Zone 1: run finished (" in e for e in ev), (name, ev)   # valves off, MV1 closed
    assert not mega.any_on and c.mv1.state == "closed", name
    return c, storage, fired


def t_p1_lead_abort(folder):
    stop_all = {"id": "s", "type": "stop_all", "args": {}}

    def tank_empty(ctl, world):
        world.tanks["water"] = 5.0

    def wet_threshold(ctl, world):
        ctl.apply_thresholds({"1": (10.0, 20.0)})     # cloud high below the current moisture

    def rain(ctl, world):
        world.rain = True

    for at in (1.0, 2.9):
        c, storage, fired = _abort_during_lead(folder, f"stop{at}", at, lambda ctl, w: ctl.execute_command(stop_all))
        assert fired["result"][0] == "done" and "zone 1 run" in fired["result"][1], fired
        assert c.lockout is None, c.lockout
        c, storage, _ = _abort_during_lead(folder, f"tank{at}", at, tank_empty)
        assert c.lockout is None and any("stopping - water tank empty" in e for e in events(storage))
        c, storage, _ = _abort_during_lead(folder, f"wet{at}", at, wet_threshold)
        assert c.lockout is None and any("stopping - wet" in e for e in events(storage)), events(storage)
        c, storage, _ = _abort_during_lead(folder, f"rain{at}", at, rain)
        assert c.lockout is None and any("stopping - rain" in e for e in events(storage)), events(storage)
        c, storage, _ = _abort_during_lead(folder, f"lock{at}", at, lambda ctl, w: ctl.set_lockout("test lockout"))
        assert c.lockout == "test lockout", "only the lockout itself, nothing added by the abort"


class SlowMV1:
    """Simulated MV1 confirming 'open' only `delay` s (virtual time) after the open request."""
    simulated, driver = True, "sim"

    def __init__(self, clock, delay):
        self.clock, self.delay, self._target, self.requested_at = clock, delay, "closed", None

    @property
    def state(self):
        if self._target != "open":
            return "closed"
        return "open" if self.clock.now() >= self.requested_at + self.delay else "opening"

    def open(self):
        self._target, self.requested_at = "open", self.clock.now()
        return True

    def close(self):
        self._target = "closed"
        return True

    def read_state(self):
        return self.state

    def status(self):
        return {"id": "MV1", "state": self.state, "simulated": True, "driver": self.driver}


def t_p1_lead_slow_mv1(folder):
    # MV1 confirms 6 s after the request: P1 waits for MV1 (later than the 3 s lead).
    clock = FakeClock()
    valve = SlowMV1(clock, delay=6.0)
    storage = Storage(Path(folder) / "slow.db")
    c, mega, world = build_simulation(clock, Settings(print_s=1e9), storage, valve=valve, mv1_async=False)
    run(c, clock, 40, world=world)
    s = sets(mega)
    t_valves = max(t for t, x in s if x in ("SV1 1", "SV3 1"))
    t_p1 = next(t for t, x in s if x == "P1 1")
    first_open = min(t for t, x in s if x == "SV1 1")
    assert t_p1 - t_valves >= LEAD + 2.0, f"P1 {t_p1 - t_valves:.2f} s after the valves: MV1 decides"
    assert 5.5 <= t_p1 - first_open < 6.5, f"P1 right after MV1 confirms (was {t_p1 - first_open:.2f})"
    assert c.lockout is None and any("run finished (wet" in e for e in events(storage)), events(storage)
    # MV1 confirms at 1 s (faster than the lead): the 3 s lead decides.
    clock = FakeClock()
    valve = SlowMV1(clock, delay=1.0)
    storage = Storage(Path(folder) / "fast.db")
    c, mega, world = build_simulation(clock, Settings(print_s=1e9), storage, valve=valve, mv1_async=False)
    run(c, clock, 40, world=world)
    gaps = lead_gaps(mega)
    assert gaps and LEAD <= gaps[0] < LEAD + 0.5, gaps


def t_p1_lead_p2_unchanged(folder):
    # P2 has no valves: the automatic refill, refill_tank and set_actuator P2 start at once.
    clock, c, mega, world, storage = make(folder, tanks={"water": 20.0, "fert": 60.0}, moisture=WET)
    link_up = []
    run(c, clock, 5, world=world, hook=lambda ctl: link_up.append(clock.now()) if ctl.link.ready else None)
    p2 = [t for t, x in sets(mega) if x == "P2 1"]
    assert names(mega)[0] == "P2 1" and p2[0] - link_up[0] < 0.5, (names(mega), p2, link_up[:1])
    assert not [x for x in names(mega) if x.split()[0] in PATH_VALVES], names(mega)
    clock, c, mega, world, storage = make(folder, name="t2", tanks={"water": 50.0, "fert": 60.0}, moisture=WET)
    hook = steps(clock, [(1, lambda ctl: (clock.now(), refill_cmd(ctl, 20)))])
    run(c, clock, 5, world=world, hook=hook)
    t_cmd, (result, _) = hook.out[0]
    p2 = [t for t, x in sets(mega) if x == "P2 1"]
    assert result == "done" and p2 and p2[0] - t_cmd < 0.5, (hook.out, p2)
    clock, c, mega, world, storage = make(folder, name="t3", moisture=WET,
                                          settings=Settings(print_s=1e9, refill=NO_REFILL))
    act = {"id": "a", "type": "set_actuator", "args": {"actuator": "P2", "on": True, "duration_s": 10}}
    hook = steps(clock, [(1, lambda ctl: (clock.now(), ctl.execute_command(act)))])
    run(c, clock, 5, world=world, hook=hook)
    t_cmd, (result, _) = hook.out[0]
    p2 = [t for t, x in sets(mega) if x == "P2 1"]
    assert result == "done" and p2 and p2[0] - t_cmd < 0.5, (hook.out, p2)


def t_p1_lead_restore(folder):
    # Mega watchdog trip mid-run (Pi stall): the valves are re-sent first, P1 3 s later.
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 40, "stall", mega, world)
    gaps = lead_gaps(mega)
    assert len(gaps) == 2 and all(LEAD <= g < LEAD + 0.5 for g in gaps), gaps
    assert c.lockout is None and not mega.any_on


TESTS = [
    ("Interlock rules (pure functions)", t_interlock_rules),
    ("Normal run: SV1 + SV3 + MV1 -> P1, stop when wet", t_normal),
    ("Two dry zones: driest first, one at a time", t_two_zones),
    ("Fertigation source: SV2 instead of SV1", t_fert_source),
    ("Scheduled source by hour", t_schedule_source),
    ("Source switched between runs: SV1 closed before SV2", t_source_change_between_runs),
    ("One of two soil sensors offline: zone still runs", t_one_sensor_offline),
    ("Both soil sensors offline: no watering", t_no_sensor),
    ("Tank empty mid-run, refill off: P1 stops, no restart", t_tank_empty_mid_run),
    ("Tank empty mid-run: stop, then P2 refills, zone resumes", t_tank_empty_mid_run_refill),
    ("Tank empty blocks start (other tank still usable)", t_tank_empty_blocks_start),
    ("Tank-empty hook can be replaced", t_tank_hook_override),
    ("P2 refill hook: 50 % tank left alone, hook replaceable", t_refill_hook),
    ("P2 auto refill: <= 25 % -> 90 %, --no-refill", t_auto_refill),
    ("P2 auto refill: 300 s cap on a dry well, 600 s rest, then again", t_refill_cap),
    ("P2 auto refill never overlaps a zone run (configurable)", t_refill_no_overlap),
    ("Cloud water_zone stops a running refill first", t_refill_stopped_by_command),
    ("refill_tank: ACK done = started, P2 off after duration_s", t_manual_refill_duration),
    ("refill_tank: same stop rules as auto (90 %, 300 s cap + rest)", t_manual_refill_stops_full),
    ("refill_tank: rejected (cap, full, no level, --no-refill, lockout, zone run)", t_manual_refill_rejects),
    ("refill_tank: no overlap with a zone run; water_zone / stop_all stop it", t_manual_refill_no_overlap),
    ("stop_all stops an automatic refill and holds it off 600 s", t_stop_all_holds_auto_refill),
    ("Lockout persists across restarts (real port / SIMULATION_MODE=false)", t_lockout_persists),
    ("Lockout kept through main() with --port, cleared in a sim run", t_lockout_persists_main),
    ("Stuck SV2 relay: both sources open -> P1 off + lockout", t_interlock_breach),
    ("No flow -> lockout", t_noflow),
    ("main() --port: no-flow check ON, dry pump -> lockout", t_port_noflow_on),
    ("main() --port --bench: check OFF + warning, no lockout", t_port_bench),
    ("main() --mega-sim: check OFF + warning (no flow model)", t_mega_sim_noflow_off),
    ("Mega reboot mid-run -> reconnect, zone restarts", t_reboot),
    ("Mega brown-out loop -> lockout after 3", t_reboot_loop),
    ("Pi stalls 4 s -> Mega watchdog, restore", t_stall),
    ("Serial dead 4 s -> link down, reconnect", t_mute),
    ("Rain mid-run -> stop", t_rain),
    ("Pi max run time -> stop", t_maxrun),
    ("Mega max-ON cap -> lockout", t_mega_maxon),
    ("Old firmware (PROTO=1) -> refuse to drive", t_proto_mismatch),
    ("PROTO=2 safe shutdown: pumps -> 1 s -> valves, NAK BUSY", t_mega_safe_shutdown),
    ("NAK BUSY mid-run -> no lockout, restore after STOPPING=0", t_busy_handled),
    ("Run end stops P1 and P2, then 1 s, then valves", t_pi_stop_order_with_refill),
    ("MegaLink timeout -> LinkDown", t_link_unit),
    ("MV1 Tuya driver (fake tinytuya): devices.json, confirm, timeout, errors, no secrets", t_mv1_tuya_driver),
    ("MV1 Tuya driver in a run: opens before P1; no confirmation -> MV1 lockout", t_mv1_tuya_run_and_failure),
    ("main() --mv1 tuya / sim selection; missing devices.json -> exit 2", t_main_mv1_select),
    ("Status line after a normal shutdown says STOPPED, not LINK DOWN", t_status_line_after_shutdown),
    ("P1 lead: automatic run, P1 only 3 s after the valves", t_p1_lead_auto),
    ("P1 lead: water_zone, duration from P1 ON, stop order unchanged", t_p1_lead_command),
    ("P1 lead: abort at 1 s / 2.9 s (stop_all, tank, wet, rain, lockout) -> no P1", t_p1_lead_abort),
    ("P1 lead: slow MV1 confirm decides; fast MV1 -> 3 s lead decides", t_p1_lead_slow_mv1),
    ("P1 lead: P2 refill / refill_tank / set_actuator P2 start at once", t_p1_lead_p2_unchanged),
    ("P1 lead: restore after a Mega watchdog trip waits 3 s too", t_p1_lead_restore),
]


def main():
    logging.basicConfig(level=logging.CRITICAL + 1)   # quiet; asserts tell the story
    print("RAYYE - DECISION-MAKER DIAGNOSTICS (virtual time)")
    for i, (title, fn) in enumerate(TESTS, 1):
        check(f"Test {i}: {title}", fn)
    print(f"\nALL {len(TESTS)} DECISION-MAKER TESTS PASSED")


if __name__ == "__main__":
    main()
