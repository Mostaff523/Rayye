"""Offline checks for the actuator behaviour simulation (edge/behaviour_sim.py).

    python -m tests.check_behaviour          virtual time, no Mega, radio or cloud

The simulation is only worth something if its checks notice a broken controller, so most of these
break the controller (or the Mega) on purpose and expect the matching fault.
"""

import logging

from edge import behaviour_sim as sim      # first: it blanks the cloud settings
from edge.mega_link import OUTPUTS

STOP = "stop_all turns everything off"
HOLD = "no automatic watering for 15 min after stop_all"


def bench(soil=60, tanks=(70, 70), **kwargs):
    b = sim.Bench([soil] * 4, tanks, speed=1.0, **kwargs)
    b.run(10)
    return b


def found(b):
    return {check for _, check, _ in b.faults}


def t_same_seed_same_run():
    a, b = (sim.random_run(5, 10) for _ in range(2))
    assert a.changes == b.changes and a.events == b.events and a.changes
    assert sim.random_run(6, 10).changes != a.changes


def t_random_runs():
    used = set()
    for seed in range(8):
        b = sim.random_run(seed, 20)
        used |= {name for _, name, _ in b.changes}
        assert not b.faults, (seed, b.faults)
        assert not b.world.breaches
    assert used == set(OUTPUTS)


def t_refill_start():
    for level, start, runs in ((22, 20, False), (22, 25, True), (19, 20, True)):
        b = bench(tanks=(level, 70), refill_start=start)
        assert ("P2" in b.on) == runs, (level, start)


def t_table():
    rows = sim.bench_table().rows
    assert len(rows) == 8 and all(ok for *_, ok, _ in rows), rows


def t_finds_both_sources_open():
    b = bench()
    b.mega._set("SV1", True)
    b.mega._set("SV2", True)
    b.step()
    assert "SV1 and SV2 never both open" in found(b)


def t_finds_pump_without_path():
    b = bench()
    b.mega._set("SV3", True)
    b.mega._set("P1", True)
    b.step()
    assert "P1 only with a zone and a source valve" in found(b)


def t_finds_wrong_stop_order():
    b = bench()
    b.pi.link.valves_may_close = lambda: True
    b.command("water_zone", zone_id=1, source="water", duration_s=10)
    b.run(20)
    assert "pumps off before valves" in found(b)


def t_finds_run_from_bad_tank():
    for lost in (False, True):
        b = bench()
        b.pi.tank_empty = lambda source: None
        b.command("water_zone", zone_id=1, source="fert", duration_s=120)
        b.run(10)
        assert not b.faults
        if lost:
            b.lost["fert"] = 1e9
        else:
            b.world.tanks["fert"] = 10.0
        b.run(80)
        assert found(b) == {"no run from an empty or missing tank"}, lost


def t_finds_broken_stop():
    b = bench()
    b.command("water_zone", zone_id=1, source="water", duration_s=60)
    b.run(10)
    b.pi._cmd_stop_all = lambda: ("done", "ignored")
    b.command("stop_all")
    b.run(5)
    assert found(b) == {STOP}


def t_finds_missing_hold():
    # The behaviour before 2026-12-25: a dry zone starts again right after stop_all.
    b = bench(soil=10, tanks=(70, 70))
    b.pi.s.stop_hold_s = 0.0
    b.run(5)
    b.command("stop_all")                                   # stops an automatic run
    b.run(20)
    assert HOLD in found(b)
    b = bench(soil=60, tanks=(50, 70))
    b.pi.s.stop_hold_s = 0.0
    b.command("refill_tank", duration_s=100)
    b.world.moisture.update(dict.fromkeys(sim.SOIL, 10.0))
    b.run(5)
    b.command("stop_all")                                   # stops a refill: the run started in the same tick
    b.run(20)
    assert found(b) == {STOP, HOLD}


def t_finds_missing_refill_hold():
    b = bench(tanks=(18, 70))
    b.pi.s.stop_hold_s = 0.0
    assert "P2" in b.on
    b.command("stop_all")
    b.run(20)
    assert found(b) == {STOP, "no automatic refill for 15 min after stop_all"}, b.faults


def t_commands_are_not_blamed():
    b = bench()
    b.command("stop_all")
    b.command("water_zone", zone_id=1, source="water", duration_s=30)     # 0.2 s after the stop
    b.run(40)
    b.command("refill_tank", duration_s=10)
    b.run(15)
    b.command("set_actuator", actuator="P2", on=True, duration_s=5)
    b.run(10)
    assert b.p1_runs == 1 and b.auto_refills == 0 and not b.faults, b.faults
    assert [on for _, name, on in b.changes if name == "P2"] == [True, False] * 2


def t_finds_short_lead():
    b = bench()
    b.pi.s.p1_lead_s = 1.0
    b.command("water_zone", zone_id=1, source="water", duration_s=10)
    b.run(10)
    assert "P1 at least 3 s after the valves" in found(b)


TESTS = [
    ("The same seed gives the same run", t_same_seed_same_run),
    ("8 random runs: no fault", t_random_runs),
    ("Refill start level is applied (20 % and 25 %)", t_refill_start),
    ("Bench table: all 8 actions give the listed switching", t_table),
    ("Catches SV1 and SV2 open together", t_finds_both_sources_open),
    ("Catches P1 without a source valve", t_finds_pump_without_path),
    ("Catches valves closing too early", t_finds_wrong_stop_order),
    ("Catches a run from an empty or missing tank", t_finds_run_from_bad_tank),
    ("Catches a stop_all that does nothing", t_finds_broken_stop),
    ("Catches watering that starts again after stop_all", t_finds_missing_hold),
    ("Catches a refill that starts again after stop_all", t_finds_missing_refill_hold),
    ("A run asked for right after stop_all is not a fault", t_commands_are_not_blamed),
    ("Catches P1 starting too early", t_finds_short_lead),
]


def main():
    logging.disable(logging.CRITICAL)
    print("RAYYE - ACTUATOR BEHAVIOUR SIMULATION CHECKS (virtual time)")
    for i, (title, fn) in enumerate(TESTS, 1):
        print(f"\nTest {i}: {title}", flush=True)
        fn()
        print("PASSED")
    print(f"\nALL {len(TESTS)} BEHAVIOUR TESTS PASSED")


if __name__ == "__main__":
    main()
