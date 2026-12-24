"""Offline checks for tank readings on demand (edge/tank_demand.py) and its simulation.

    python -m tests.check_tank_demand         virtual time, no radio, Mega or cloud

Runs every case of edge.tank_sim without its timeline, plus the checks below.
"""

import logging
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from edge import tank_sim            # first: it blanks the cloud settings before edge.config loads
from edge import ble_protocol as bp
from edge.ble_config import BleConfig
from edge.ble_sensors import NodeCache
from edge.config import Config
from edge.mega_sim import FakeClock
from edge.tank_demand import (DemandSource, TankLink, TankSettings, decode_request, encode_answer,
                              encode_request, split_answer)

EDGE_DIR = Path(__file__).resolve().parents[1]


def t_messages():
    p = encode_answer(3, 7, 200, 150, None)
    assert len(p) == 12 and p[0] == 4 and p[7] == 200
    assert split_answer(p) == (bp.encode(3, "tanks", 7, 150, None), 200), "same fields as format 1"
    assert 3 + 4 + len(p) + 2 + len("esp32-3") <= bp.MAX_ADVERT, "fits with the full name"
    q = encode_request(3, 200)
    assert decode_request(q, 3) == 200 and decode_request(q, 1) is None
    assert decode_request(encode_request(3, 0), 3) is None and decode_request(b"", 3) is None
    assert bp.decode(p) is None and bp.decode(q) is None, "the live decoder ignores both"
    assert split_answer(q) is None and split_answer(None) is None and decode_request(p, 3) is None


def _link(number=0):
    clock = FakeClock(0.0)
    cache = NodeCache(BleConfig(), clock=clock.now)
    return clock, TankLink(cache, lambda n: None, TankSettings(), number=number)


def t_only_answers_count():
    clock, link = _link(number=41)
    link.feed(encode_answer(3, 1, 0, 150, 150))
    clock.t = 10.0
    link.new_request(10.0)                                     # number 42
    clock.t = 10.1
    link.feed(encode_answer(3, 2, 0, 150, 150))                # started before the request, arrives after it
    assert not link.answered("water", 10.0)
    link.feed(encode_answer(3, 3, 41, 150, 150))               # answers somebody's older request
    assert not link.answered("water", 10.0)
    link.feed(encode_answer(3, 4, 42, None, 150))              # water sensor invalid
    assert link.answered("fert", 10.0) and not link.answered("water", 10.0)
    link.feed(encode_answer(3, 5, 42, 150, 150))
    assert link.answered("water", 10.0)
    assert not link.answered("water", 10.05), "does not answer a request made later"
    clock.t = 15.1
    assert link.answered("water", 10.0)
    clock.t = 15.2
    assert not link.answered("water", 10.0), "older than 5 s"
    link.number = 255
    link.new_request(20.0)
    assert link.number == 1, "0 is never used"


def t_restart_number():
    # Quick Pi restart: the node still sends readings that carry the old Pi's last number.
    b = tank_sim.Bench("restart", show=False, water=80, litres=100)
    b.run(20)
    b.command("water_zone", zone_id=1, duration_s=300)
    b.run(20)
    old = b.pi.tank.number
    b.kill_pi()
    b.start_pi()
    assert b.node.live and b.pi.tank.number == old, "kept in the database"
    b.command("refill_tank", duration_s=30)
    b.run(20)
    assert b.pi.tank.number != old and not b.finish().failed, b.failed


def t_limits_exact():
    clock, pumping = FakeClock(0.0), [True]
    cache = NodeCache(BleConfig(), clock=clock.now)
    source = DemandSource(cache, TankSettings(), lambda: pumping[0])
    cache.feed(bp.encode(3, "tanks", 1, 425, 425))
    for t, on, count in ((15.0, True, 2), (15.1, True, 0), (15.1, False, 2), (660.0, False, 2), (660.1, False, 0)):
        clock.t, pumping[0] = t, on
        assert len(source.tanks()) == count, (t, on)
    assert TankSettings(period_s=60).idle_stale_s == 180
    try:
        TankSettings(period_s=1)
    except ValueError:
        return
    raise AssertionError("a period under 10 s is refused")


def t_gap_both_sides():
    # 14.6 s without a reading: the pump runs on. 16 s: it stops just after 15 s. P1, P2, manual P2.
    for pump, command, args in (("P1", "water_zone", {"zone_id": 1, "duration_s": 120}),
                                ("P2", "refill_tank", {"duration_s": 120}),
                                ("P2", "set_actuator", {"actuator": "P2", "on": True, "duration_s": 120})):
        for gap in (14.6, 16.0):
            b = tank_sim.Bench("gap", show=False, water=60, litres=100)
            b.run(20)
            b.command(command, **args)
            b.run(20, until=lambda: b.on(pump))
            b.run(20)
            heard = b.heard[-1][0]
            b.deaf_until = heard + gap
            b.run(40)
            on, off = b.runs(pump)[0]
            if gap < 15:
                assert off is None, (command, "stopped too early")
            else:
                assert off and 15.0 < off - heard <= 15.5, (command, off and off - heard)
            assert len(b.runs(pump)) == 1 and not b.finish().failed, (command, b.failed)


def t_missed_idle_readings():
    b = tank_sim.Bench("missed", show=False)
    b.run(20)
    b.deaf_until = b.clock.now() + 320                         # the reading at 5 min is not heard
    b.run(560)
    r = b.pi.tank_report()["water"]
    assert 500 < r["age_s"] < 660 and not r["stale"] and b.pi.tank_empty("water") is None, r
    b.run(60)
    assert b.pi.tank_report()["water"]["age_s"] < 60, "the next one is"
    b.deaf_until = b.clock.now() + 900
    b.run(800)
    r = b.pi.tank_report()["water"]
    assert r["stale"] and r["pct"] is not None and b.pi.tank_empty("water"), "two missed: old value kept, not used"


def t_broken_sensor():
    # Water sensor invalid (0xFFFF), node alive: no pump that needs water starts; fert still works.
    b = tank_sim.Bench("broken", show=False, water=18, fert=80, litres=100)
    b.run(1)
    b.node.broken = ("water",)
    b.run(400)
    b.command("refill_tank", duration_s=30)
    b.run(20)
    assert not b.mega.transitions and b.said("Waiting refill cancelled")
    b.command("water_zone", zone_id=1, duration_s=30, source="fert")
    b.run(20)
    assert b.on("P1") and b.mega.outputs["SV2"]
    # The sensor fails while P2 runs.
    b = tank_sim.Bench("fails", show=False, water=40)
    b.run(20)
    b.command("refill_tank", duration_s=120)
    b.run(20)
    assert b.on("P2")
    b.node.broken = ("water",)
    b.run(17)
    assert not b.on("P2")


def t_hung_node():
    # The radio repeats the last advert while the node's program hangs: no new reading, P1 stops.
    b = tank_sim.Bench("hung", show=False, water=80, litres=100)
    b.run(20)
    b.command("water_zone", zone_id=1, duration_s=300)
    b.run(20)
    assert b.on("P1")
    node, payload, sample = b.node, b.node.payload, b.node.sample
    node.step = lambda: b.uplink(payload, "tanks", sample)
    b.run(17)
    assert not b.on("P1")


def t_packet_loss():
    for seed in (1, 2, 3, 4):
        b = tank_sim.case_packets(False, seed=seed)
        assert not b.failed, (seed, b.failed)


def t_commands():
    b = tank_sim.Bench("commands", show=False, water=50, litres=100)
    b.run(20)
    asked = len(b.requests)
    # The live command's own refusals still come at once, without asking the node or an "ON" event.
    assert "refill cap" in b.command("refill_tank", duration_s=301)[1]
    assert b.command("refill_tank")[0] == "rejected"
    assert b.command("set_actuator", actuator="P1", on=True, duration_s=5)[0] == "rejected"
    assert len(b.requests) == asked and not b.said("P2 refill ON")
    b.command("refill_tank", duration_s=100)
    assert not b.said("P2 refill ON"), "announced only when it starts"
    for ctype, args in (("water_zone", {"zone_id": 1, "duration_s": 5}), ("refill_tank", {"duration_s": 5}),
                        ("set_actuator", {"actuator": "SV1", "on": True, "duration_s": 5})):
        assert "already waiting" in b.command(ctype, **args)[1], ctype
    b.run(10)
    assert b.on("P2") and "already running" in b.command("refill_tank", duration_s=5)[1]
    # A commanded zone run ends the refill, as live, but only once its own reading is there.
    b.command("water_zone", zone_id=1, duration_s=30)
    b.run(10)
    assert b.on("P1") and not b.on("P2")
    b.pi.set_lockout("test")
    b.run(5)
    assert not b.mega.any_on
    assert "lockout" in b.command("refill_tank", duration_s=5)[1]
    assert not b.start_faults and not b.world.breaches


def t_mega_reboot():
    # The Mega drops P2; it comes back on only with a fresh level.
    b = tank_sim.Bench("mega", show=False, water=40, litres=100)
    b.run(20)
    b.command("refill_tank", duration_s=120)
    b.run(20)
    b.deaf_until = b.clock.now() + 12
    b.run(6)
    assert b.on("P2")
    b.mega.reboot()
    b.run(5)
    assert b.pi.link.ready and not b.on("P2"), "level older than 5 s: P2 waits"
    b.run(6)
    assert b.on("P2") and not b.start_faults


def t_period_setting():
    before, tank_sim.PERIOD_S = tank_sim.PERIOD_S, 60.0
    try:
        b = tank_sim.Bench("period", show=False)
        assert all(abs(g - 60) <= 1.5 for g in b.idle_gap(300)) and b.pi.tank.s.idle_stale_s == 180
    finally:
        tank_sim.PERIOD_S = before
    assert TankSettings().period_s == 300


def t_records_carry_reading_time():
    b = tank_sim.Bench("records", show=False)
    b.run(1000)
    at = [r["at"] for r in b.storage.get_pending_records(5000)
          if r["kind"] == "tank_level" and r["data"]["sensor_id"] == "tank-water"]
    idle = [t for t in at if t > b.t0 + 10]
    assert len(idle) == 3 and all(290 < y - x < 310 for x, y in zip(idle, idle[1:])), at


def t_isolated():
    assert Config.API_BASE_URL == "" and Config.API_TOKEN == "", "cloud settings are blank"
    code = ("import socket\nfrom edge import tank_sim\ntank_sim.lock_down()\n"
            "try:\n    socket.create_connection(('127.0.0.1', 9), 1)\n"
            "except RuntimeError as e:\n    assert 'refused' in str(e)\nelse:\n    raise SystemExit(1)")
    subprocess.run([sys.executable, "-c", code], cwd=EDGE_DIR, check=True)


def t_live_code_untouched():
    code = ("import sys, edge.main, edge.service, edge.ble_main; "
            "assert not [m for m in sys.modules if m.startswith('edge.tank_') and m != 'edge.tank_rules']")
    subprocess.run([sys.executable, "-c", code], cwd=EDGE_DIR, check=True)


TESTS = [(f"Case: {name}", lambda fn=fn: _case(fn)) for name, fn in tank_sim.CASES.items()] + [
    ("Messages: layout, size, ignored by the live decoder", t_messages),
    ("Only a reading that answers the request counts", t_only_answers_count),
    ("Quick Pi restart: readings for the old Pi do not count", t_restart_number),
    ("Limits: exactly 15 s pumping, 660 s idle, follows the period setting", t_limits_exact),
    ("Gap of 14.6 s runs on, 16 s stops: P1, P2, manual P2", t_gap_both_sides),
    ("One missed 5-minute reading is fine, two are not", t_missed_idle_readings),
    ("Broken water sensor: no start, P2 stops, fert still works", t_broken_sensor),
    ("Hung node repeating its last advert: P1 stops", t_hung_node),
    (f"Packet loss {tank_sim.NORMAL_LOSS:.0%}, 4 more seeds: no false stop", t_packet_loss),
    ("Commands: refusals, one waiting start at a time, lockout", t_commands),
    ("Mega reboot: P2 returns only with a fresh level", t_mega_reboot),
    ("Period setting: 60 s instead of 300 s", t_period_setting),
    ("Cloud records: one per idle reading, with the reading's time", t_records_carry_reading_time),
    ("Isolation: no network", t_isolated),
    ("edge.main / edge.service do not load the new code", t_live_code_untouched),
]


def _case(fn):
    b = fn(False)
    assert not b.failed, b.failed


def _run(index):
    logging.disable(logging.CRITICAL)
    TESTS[index][1]()


def main():
    print("RAYYE - TANK READINGS ON DEMAND CHECKS (virtual time)")
    with ProcessPoolExecutor(2) as pool:
        jobs = [pool.submit(_run, i) for i in range(len(TESTS))]
        for i, ((title, _), job) in enumerate(zip(TESTS, jobs), 1):
            print(f"\nTest {i}: {title}", flush=True)
            job.result()                      # raises the test's own AssertionError
            print("PASSED")
    print(f"\nALL {len(TESTS)} TANK ON DEMAND TESTS PASSED")


if __name__ == "__main__":
    main()
