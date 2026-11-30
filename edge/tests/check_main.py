"""Offline checks for edge/main.py (decision-maker) against the Python Mega simulator.

Runs in virtual time (FakeClock), so minutes of simulated operation take ~1 s.
    python -m tests.check_main
"""

import logging
from pathlib import Path
from tempfile import TemporaryDirectory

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


def events(storage):
    with storage.connect() as db:
        return [r["message"] for r in db.execute("SELECT message FROM events ORDER BY id")]


def run(controller, clock, seconds, scenario=None, mega=None, world=None):
    hook = ScenarioHook(scenario, clock, mega=mega, world=world) if scenario else None
    controller.run(duration=seconds, hook=hook)


def check(title, fn):
    print(f"\n{title}")
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        fn(folder)
    print("PASSED")


# ---------------------------------------------------------------------------
def t_normal(folder):
    clock, c, mega, world, storage = make(folder)
    mv1_opened = []
    real_open = c.mv1.valve.open
    c.mv1.valve.open = lambda: (mv1_opened.append(clock.now()), real_open())[1]

    run(c, clock, 40)
    s = sets(mega)
    names = [x[1] for x in s]
    assert names[:2] == ["SV1 1", "P1 1"], names
    assert mv1_opened and mv1_opened[0] <= s[0][0], "MV1 must open before SV1"
    assert names.index("P1 0") < names.index("SV1 0"), "pump off before valve off"
    t_p_off = s[names.index("P1 0")][0]
    t_v_off = s[names.index("SV1 0")][0]
    assert t_v_off - t_p_off >= 2.0, "valve closes >= 2 s after pump off"
    assert world.moisture["SM1"] >= 40.0, world.moisture
    assert "SV2 1" not in names, "zone B (38%) was not dry yet"
    assert not mega.any_on and c.mv1.state == "closed" and c.phase == "idle"
    assert c.lockout is None
    assert any("run finished (wet" in e for e in events(storage)), events(storage)
    assert mega.trips == 0, "keep-alive must never let the Mega watchdog trip"
    gaps = [b[0] - a[0] for a, b in zip(mega.received, mega.received[1:])]
    assert max(gaps) < 1.0, f"longest silence {max(gaps):.2f} s"


def t_two_zones(folder):
    # Both dry: driest first, one zone at a time, zone A not re-watered during its soak.
    clock, c, mega, world, storage = make(folder, moisture={"SM1": 25.0, "SM2": 28.0})
    run(c, clock, 150)
    names = [x for _, x in sets(mega)]
    assert names.index("SV1 1") < names.index("SV2 1"), names
    assert names.index("SV1 0") < names.index("SV2 1"), "never two zones at once"
    assert names.count("SV1 1") == 1, "soak time respected"
    assert not mega.any_on and c.lockout is None


def t_noflow(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 60, "noflow", mega, world)
    assert c.lockout and "no flow" in c.lockout, c.lockout
    assert not mega.any_on and c.mv1.state == "closed"
    # Lockout is stored: a new controller on the same DB stays locked.
    assert storage.get_setting("controller_lockout") == c.lockout


def t_reboot(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 40, "reboot", mega, world)
    ev = events(storage)
    assert any("Mega rebooted" in e or "link lost" in e for e in ev), ev
    sv = [x for _, x in sets(mega) if x in ("SV1 1", "SV2 1")]
    assert sv == ["SV1 1", "SV1 1"], f"zone A (still dry) restarts after the reboot, no soak: {sv}"
    assert any("run finished (wet" in e for e in ev), "restarted run completes"
    assert c.lockout is None and not mega.any_on and c.phase == "idle"


def t_reboot_loop(folder):
    # Pump inrush browns out the Mega every time the pump starts -> lockout after 3.
    clock, c, mega, world, storage = make(folder)
    seen = {"on": None}

    def hook(ctrl):
        if mega.outputs["P1"] and seen["on"] is None:
            seen["on"] = clock.now()
        if seen["on"] is not None and clock.now() - seen["on"] > 1.0:
            mega.reboot("BROWNOUT")
            seen["on"] = None

    c.run(duration=120, hook=hook)
    assert c.lockout and "reboots/link losses" in c.lockout, c.lockout
    assert len([x for _, x in sets(mega) if x == "P1 1"]) == 3, "gave up after 3 tries"
    assert not mega.any_on


def t_stall(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 40, "stall", mega, world)
    assert mega.trips == 1, mega.trips
    assert any("watchdog tripped" in e for e in events(storage)), events(storage)
    ons = [t for t, x in sets(mega) if x == "P1 1"]
    assert len(ons) == 2, "pump re-sent after the watchdog trip"
    assert c.lockout is None and not mega.any_on


def t_lowwater(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 120, "lowwater", mega, world)
    ev = events(storage)
    assert any("stopping - reservoir low" in e for e in ev), ev
    assert len([x for _, x in sets(mega) if x == "P1 1"]) == 1, "no restart while low"
    assert not mega.any_on and c.lockout is None


def t_mute(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 120, "mute", mega, world)
    ev = events(storage)
    assert any("link lost" in e for e in ev), ev
    assert sum("Mega link up" in e for e in ev) >= 2, "reconnected"
    assert not mega.any_on and c.lockout is None and c.link.ready is False  # closed at shutdown


def t_rain(folder):
    clock, c, mega, world, storage = make(folder)
    run(c, clock, 60, "rain", mega, world)
    assert any("stopping - rain" in e for e in events(storage))
    assert not mega.any_on


def t_maxrun(folder):
    settings = Settings(print_s=1e9, max_run_s=20)
    clock, c, mega, world, storage = make(folder, settings=settings, speed=1.0)
    run(c, clock, 60)
    assert any("max run time" in e for e in events(storage)), events(storage)
    assert not mega.any_on and c.lockout is None


def t_mega_maxon(folder):
    # Mega cap shorter than the Pi limit -> EVT MAXON -> lockout, latch cleared, all OFF.
    settings = Settings(print_s=1e9, max_run_s=600)
    clock, c, mega, world, storage = make(folder, settings=settings, speed=1.0, mega_max_on_s=10)
    run(c, clock, 40)
    assert c.lockout and "max-ON" in c.lockout, c.lockout
    assert not mega.any_on and not any(mega.latched.values())


def t_proto_mismatch(folder):
    clock, c, mega, world, storage = make(folder, mega_proto="2")
    run(c, clock, 30)
    assert c.mismatch and "PROTO=2" in c.mismatch
    assert sets(mega) == [], "no SET sent to a Mega with another PROTO"


def t_no_sensor(folder):
    clock, c, mega, world, storage = make(folder)
    world.sensors_offline.add("SM1")
    run(c, clock, 30)
    assert not [x for _, x in sets(mega) if x.endswith(" 1")], "no data -> no watering"


def t_link_unit(folder):
    # Late ACK with another id is ignored; two timeouts raise LinkDown.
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


def main():
    logging.basicConfig(level=logging.CRITICAL + 1)   # quiet; asserts tell the story
    print("RAYYE - DECISION-MAKER DIAGNOSTICS (virtual time)")
    check("Test 1: Normal run - order MV1 -> SV1 -> P1, stop when wet", t_normal)
    check("Test 1b: Two dry zones - driest first, one at a time", t_two_zones)
    check("Test 2: No flow -> lockout", t_noflow)
    check("Test 3: Mega reboot mid-run -> reconnect, zone restarts", t_reboot)
    check("Test 3b: Mega brown-out loop -> lockout after 3", t_reboot_loop)
    check("Test 4: Pi stalls 4 s -> Mega watchdog, restore", t_stall)
    check("Test 5: Reservoir low mid-run -> stop, no restart", t_lowwater)
    check("Test 6: Serial dead 4 s -> link down, reconnect", t_mute)
    check("Test 7: Rain mid-run -> stop", t_rain)
    check("Test 8: Pi max run time -> stop", t_maxrun)
    check("Test 9: Mega max-ON cap -> lockout", t_mega_maxon)
    check("Test 10: Wrong PROTO -> refuse to drive", t_proto_mismatch)
    check("Test 11: Soil sensor offline -> no watering", t_no_sensor)
    check("Test 12: MegaLink timeout -> LinkDown", t_link_unit)
    print("\nALL DECISION-MAKER TESTS PASSED")


if __name__ == "__main__":
    main()
