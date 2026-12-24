"""Offline checks for the deep-sleeping soil node (edge/soil_sleep.py) and its simulation.

    python -m tests.check_soil_sleep          virtual time, no radio, Mega or cloud

Runs every case of edge.soil_sim without its timeline, plus the checks below.
"""

import logging
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from edge import soil_sim            # first: it blanks the cloud settings before edge.config loads
from edge import ble_protocol as bp
from edge.config import Config
from edge.ble_config import BleConfig
from edge.ble_sensors import NodeCache
from edge.mega_sim import FakeClock
from edge.soil_sleep import SleepSettings, SleepySource, encode_sleep, split_sleep

EDGE_DIR = Path(__file__).resolve().parents[1]


def t_advert():
    p = encode_sleep(1, 7, 30, 2100, None, 0, 4095)
    assert len(p) == 16 and p[0] == 3 and p[7] == 30
    inner, left = split_sleep(p)
    assert left == 30 and inner == bp.encode(1, "soil", 7, 2100, None, 0, 4095), "same fields as format 2"
    assert bp.decode(p) is None, "the live decoder ignores the new format"
    assert split_sleep(inner) is None and split_sleep(b"") is None and split_sleep(None) is None
    # flags 3 + manufacturer data 4 + payload + name (2 + n): no room for "esp32-1", 6 letters fit.
    assert 3 + 4 + len(p) + 2 + len("esp32-1") > bp.MAX_ADVERT >= 3 + 4 + len(p) + 2 + 6


def t_node_cap():
    # Even a Pi that asks for ever cannot keep the node awake beyond its own limit.
    b = soil_sim.Bench("cap", show=False)
    ended = b.run(4000, until=lambda: b.node.hear(30) or b.node.awake_log)
    start, stop = b.node.awake_log[0]
    assert ended and 1800 <= stop - start <= 1801, (start, stop)


def t_sequence_must_survive_sleep():
    # Firmware rule: with the counter restarting at every wake the Pi sees "the same reading".
    b = soil_sim.Bench("seq", show=False, keep_seq=False)
    b.run(700)
    assert b.node.wakes == 3 and b.pi.sensor_report()["SM1A"]["age_s"] > 660, b.pi.sensor_report()
    assert b.moisture() is None


def t_slow_timer():
    # The sleep timer may run 5 % slow: one missed wake must still be inside 660 s.
    b = soil_sim.Bench("drift", show=False, drift=0.05)
    b.run(20)
    b.node.unheard_wakes = 1
    b.run(700, until=lambda: b.node.wakes == 3 or b.moisture() is None)
    assert b.node.wakes == 3 and b.moisture() is not None


def t_hung_node():
    # The radio repeats the last advert ("30 s left") while the node's program hangs: pump stops.
    b = soil_sim.Bench("hung", show=False, moisture=(28, 50))
    b.run(60, until=lambda: b.p1)
    b.run(20)
    b.node._read = lambda now: setattr(b.node, "read_at", now)      # awake, but no new reading set
    hung = b.clock.now()
    b.run(90, until=lambda: b.p1[0][1])
    assert b.p1[0][1] and b.p1[0][1] - hung <= 17
    b.run(120)
    assert len(b.p1) == 1, "no restart on repeated adverts"


def t_limits_exact():
    # Watering: soil and tank count up to and including 15.0 s. Idle: 660 s and 60 s, as before.
    assert SleepSettings().run_stale_s == 15
    clock, watering = FakeClock(0.0), [True]
    cache = NodeCache(BleConfig(), clock=clock.now)
    source = SleepySource(cache, SleepSettings(), lambda: watering[0])
    cache.feed(bp.encode(1, "soil", 1, 2100, 2100, 2100, 2100))
    cache.feed(bp.encode(3, "tanks", 1, 425, 425))
    for t, wet, soil, tanks in ((14.9, True, 4, 2), (15.0, True, 4, 2), (15.1, True, 0, 0),
                                (15.1, False, 4, 2), (60.0, False, 4, 2), (60.1, False, 4, 0),
                                (660.0, False, 4, 0), (660.1, False, 0, 0)):
        clock.t, watering[0] = t, wet
        assert (len(source.soil()), len(source.tanks())) == (soil, tanks), (t, wet)


def _gap_run(role, channel, gap_s, commanded):
    """A run in which the Pi hears nothing from one node until its last reading is gap_s old."""
    b = soil_sim.Bench("gap", show=False, moisture=(50, 50) if commanded else (28, 50))
    if commanded:
        b.run(20)
        b.command("water_zone", zone_id=1, duration_s=120)
    b.run(400, until=lambda: b.p1)
    b.run(20)
    heard = b.clock.now() - b.age(channel)
    b.muted_until[role] = heard + gap_s
    b.run(60)
    assert not b.pi.lockout and not b.world.breaches
    return b, heard


def t_gap_both_sides():
    # 14.8 s without a reading: the pump runs on. 15.6 s: it stops just after 15 s, once.
    for commanded in (False, True):
        for role, channel, text in (("soil", "SM1A", "no soil reading for 15 s"),
                                    ("tanks", "water", "water tank: no level reading for 15 s")):
            b, _ = _gap_run(role, channel, 14.8, commanded)
            assert len(b.p1) == 1 and b.p1[0][1] is None, (role, commanded, "stopped too early")
            b, heard = _gap_run(role, channel, 15.6, commanded)
            assert len(b.p1) == 1 and b.p1[0][1], (role, commanded, "did not stop")
            assert 15.0 < b.p1[0][1] - heard <= 15.5, (role, commanded, b.p1[0][1] - heard)
            assert b.said(text), (role, commanded)


def t_start_needs_fresh_tank():
    # Idle accepts a tank level up to 60 s old, a run does not: it waits, and opens nothing meanwhile.
    for moisture in ((28, 50), (50, 50)):                 # automatic run, commanded run
        b = soil_sim.Bench("tank start", show=False, moisture=(50, 50))
        b.run(270)
        b.world.moisture.update(SM1A=moisture[0], SM1B=moisture[0])
        if moisture[0] == 50:
            b.command("water_zone", zone_id=1, duration_s=60)
        b.muted_until["tanks"] = b.clock.now() + 50      # the node wakes about 35 s into this gap
        b.run(48)
        assert b.node.held and 40 < b.age("water") < 60 and b.pi.tank_empty("water") is None
        assert not b.mega.transitions and not b.said("stopping"), "no valve opens for a run that cannot last"
        b.run(20, until=lambda: b.p1)
        assert b.p1, "starts once the tank is heard again"


def t_no_working_sensor():
    # Both sensors of zone 1 broken, node awake and confirmed: P1 never starts, cancelled after 330 s.
    b = soil_sim.Bench("broken", show=False)
    b.node.broken = {"SM1A", "SM1B"}
    b.run(20)
    b.command("water_zone", zone_id=1, duration_s=60)
    asked = b.clock.now()
    b.run(340, until=lambda: b.pi.pending is None)
    assert b.node.held and 329 <= b.clock.now() - asked <= 331 and b.said("cancelled")
    assert not b.mega.transitions
    # One working sensor is enough. When that one fails too, zone 2's good sensors do not count.
    b.node.broken = {"SM1A"}
    b.command("water_zone", zone_id=1, duration_s=300)
    b.run(400, until=lambda: b.p1)
    b.run(20)
    b.node.broken = {"SM1A", "SM1B"}
    b.run(20)
    assert len(b.p1) == 1 and b.p1[0][1] and b.said("zone 1: no soil reading for 15 s")


def t_packet_loss():
    # The "packets" case with four other random sequences: about 80 more minutes of P1.
    for seed in (1, 2, 3, 4):
        b = soil_sim.case_packets(False, seed=seed)
        assert not b.failed, (seed, b.failed)


def t_other_rules_still_apply():
    # The normal stops and refusals of the live controller, through the new class.
    b = soil_sim.Bench("rain", show=False, moisture=(28, 50))
    b.run(60, until=lambda: b.p1)
    b.world.rain = True
    b.run(5)
    assert b.p1[0][1] and b.said("stopping - rain")
    result, detail = b.command("water_zone", zone_id=1, duration_s=60)
    assert (result, detail) == ("rejected", "rain")
    b.world.rain = False
    b.run(60)
    result, _ = b.command("water_zone", zone_id=1, duration_s=60)
    assert result == "done" and b.pi.pending
    assert b.command("water_zone", zone_id=2, duration_s=60)[0] == "rejected", "one waiting run at a time"
    assert b.command("set_actuator", actuator="SV1", on=True, duration_s=10)[0] == "rejected"
    b.pi.set_lockout("test")
    assert b.pi.pending is None, "a lockout cancels the waiting run"
    # Rain that starts while the run waits also cancels it.
    b = soil_sim.Bench("rain2", show=False)
    b.run(100)
    b.command("water_zone", zone_id=1, duration_s=60)
    b.world.rain = True
    b.run(330)
    assert b.said("waiting run cancelled - rain") and not b.mega.transitions


def t_records_carry_reading_time():
    b = soil_sim.Bench("records", show=False)
    b.run(620)
    rows = [r for r in b.storage.get_pending_records(5000) if r["kind"] == "soil_moisture"]
    per = {}
    for r in rows:
        per.setdefault(r["data"]["sensor_id"], []).append(r["at"])
    assert set(per) == {"SM1A", "SM1B", "SM2A", "SM2B"}
    for times in per.values():
        assert len(times) == 3, f"one record per wake, got {len(times)}"
        for t, wake in zip(times, b.node.wake_times):
            assert 0 <= t - wake <= 5, "stamped with the reading time"


def t_isolated():
    assert Config.API_BASE_URL == "" and Config.API_TOKEN == "", "cloud settings are blank"
    code = """
import socket, sqlite3
from edge import soil_sim
soil_sim.lock_down()
def refused(fn):
    try:
        fn()
    except RuntimeError as e:
        assert str(e).startswith("simulation:"), e
        return True
    return False
assert refused(lambda: socket.create_connection(("127.0.0.1", 9), 1))
assert refused(lambda: sqlite3.connect("x.db"))
assert refused(lambda: __import__("serial")) and refused(lambda: __import__("bleak"))
sqlite3.connect(":memory:")
"""
    subprocess.run([sys.executable, "-c", code], cwd=EDGE_DIR, check=True)
    assert not (EDGE_DIR / "x.db").exists()


def t_live_code_untouched():
    # The controller and the service must not even load the new module.
    code = ("import sys, edge.main, edge.service, edge.ble_main; "
            "assert not [m for m in sys.modules if m.startswith('edge.soil_')]")
    subprocess.run([sys.executable, "-c", code], cwd=EDGE_DIR, check=True)


TESTS = [(f"Case: {name}", lambda fn=fn: _case(fn)) for name, fn in soil_sim.CASES.items()] + [
    ("Advert format 3: layout, size, ignored by the live decoder", t_advert),
    ("Node: own 30 min limit against endless stay-awake", t_node_cap),
    ("Node: a counter that restarts every wake is not accepted", t_sequence_must_survive_sleep),
    ("Node timer 5 % slow: one missed wake stays inside 660 s", t_slow_timer),
    ("Hung node repeating its last advert: pump stops, no restart", t_hung_node),
    ("Limits: exactly 15 s watering, 660 s / 60 s idle", t_limits_exact),
    ("Gap of 14.8 s runs on, 15.6 s stops: soil and tank, automatic and commanded", t_gap_both_sides),
    ("Start waits for a fresh tank level, no valve opens for nothing", t_start_needs_fresh_tank),
    ("No working soil sensor in the zone: P1 never starts, 330 s cancel", t_no_working_sensor),
    (f"Packet loss {soil_sim.NORMAL_LOSS:.0%}, 4 more seeds: no false stop", t_packet_loss),
    ("Rain, lockout, one-run-at-a-time rules still apply", t_other_rules_still_apply),
    ("Cloud records: one per reading, with the reading's time", t_records_carry_reading_time),
    ("Isolation: no network, database file, serial or BLE", t_isolated),
    ("edge.main / edge.service do not load the new code", t_live_code_untouched),
]


def _case(fn):
    b = fn(False)
    assert not b.failed, b.failed


def _run(index):
    logging.disable(logging.CRITICAL)
    TESTS[index][1]()


def main():
    print("RAYYE - SLEEPING SOIL NODE CHECKS (virtual time)")
    with ProcessPoolExecutor(2) as pool:      # two at a time: the 24 h case is the slow one
        jobs = [pool.submit(_run, i) for i in range(len(TESTS))]
        for i, ((title, _), job) in enumerate(zip(TESTS, jobs), 1):
            print(f"\nTest {i}: {title}", flush=True)
            job.result()                      # raises the test's own AssertionError
            print("PASSED")
    print(f"\nALL {len(TESTS)} SOIL NODE TESTS PASSED")


if __name__ == "__main__":
    main()
