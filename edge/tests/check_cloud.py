"""Offline checks for edge/cloud.py (command poller + telemetry uploader) and the
cloud-command handling in edge/main.py. No network: FakeCloud stands in for APIClient.

    python -m tests.check_cloud

Controller tests run in virtual time (FakeClock) against the Python Mega simulator; the
poller is driven from the controller's hook, i.e. on the "control thread", with
execute = controller.execute_command (the threaded hand-off has its own test).
"""

import logging
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from edge.cloud import CONFIG_KEY, CommandPoller, ConfigPoller, LinkLog, TelemetryUploader
from edge.main import Settings
from edge.storage import Storage
from tests.check_main import NO_REFILL, WET, events, make, names, refill_cmd, run, sets, steps


# ------------------------------------------------------------------ fake cloud
def reply(status=200, data=None):
    ok = 200 <= status < 300
    return {"success": ok, "status_code": status, "data": data, "error": None if ok else f"HTTP {status}"}


class FakeCloud:
    """APIClient stand-in. Commands stay listed until ACKed (like the real backend)."""

    def __init__(self):
        self.commands = []          # dicts as the cloud returns them
        self.acked = set()
        self.acks = []              # (id, result, detail) of every ACK POST received
        self.ack_status = 200       # what the ACK POST answers
        self.get_status = 200
        self.batches = []           # list of record lists, every POST received
        self.batch_reply = None     # callable(records) -> reply dict; default: accept all
        self.seen_ids = set()
        self.config = None          # GET /devices/{id}/config body (None = 404)
        self.config_status = 200
        self.config_gets = 0

    def get_config(self):
        self.config_gets += 1
        if self.config_status != 200 or self.config is None:
            return reply(self.config_status if self.config_status != 200 else 404)
        return reply(200, self.config)

    def get_commands(self):
        if self.get_status != 200:
            return reply(self.get_status)
        return reply(200, {"commands": [c for c in self.commands if not isinstance(c, dict) or c["id"] not in self.acked],
                           "server_time": 0})

    def ack_command(self, cid, result, detail=""):
        self.acks.append((cid, result, detail))
        if self.ack_status == 200:
            self.acked.add(cid)
        return reply(self.ack_status, {"id": cid})

    def post_telemetry_batch(self, records):
        self.batches.append(list(records))
        if self.batch_reply:
            return self.batch_reply(records)
        new = [r for r in records if r["id"] not in self.seen_ids]
        self.seen_ids.update(r["id"] for r in records)
        return reply(200, {"accepted": len(new), "duplicates": len(records) - len(new),
                           "rejected": [], "received_at": 0})


def cmd(cid, ctype, **args):
    return {"id": cid, "device_id": "rayyeport", "type": ctype, "args": args, "status": "queued"}


def storage_at(folder, name="s"):
    return Storage(Path(folder) / f"{name}.db")


# ------------------------------------------------------------------ poller
def t_exactly_once(folder):
    storage, cloud, ran = storage_at(folder), FakeCloud(), []
    poller = CommandPoller(cloud, storage, lambda c: (ran.append(c["id"]), ("done", "ok"))[1])
    cloud.commands = [cmd(1, "stop_all")]
    cloud.ack_status = 500                      # ACK lost: the command stays listed
    assert poller.poll_once() == 1
    assert ran == [1] and cloud.acks == [(1, "done", "ok")]
    assert storage.get_command(1)["acked"] == 0
    for _ in range(3):                          # comes back un-ACKed on every poll
        poller.poll_once()
    assert ran == [1], f"executed more than once: {ran}"
    assert cloud.acks == [(1, "done", "ok")] * 4, "re-ACKed with the stored result each poll"
    cloud.ack_status = 200
    poller.poll_once()
    assert ran == [1] and storage.get_command(1)["acked"] == 1
    n = len(cloud.acks)
    cloud.commands = [cmd(1, "stop_all")]       # cloud still lists it (race after the ACK): silence
    poller.poll_once()
    assert len(cloud.acks) == n and ran == [1]


def t_survives_restart(folder):
    # Same command seen by a NEW poller + NEW Storage object on the same file (Pi restart).
    cloud, ran = FakeCloud(), []
    first = CommandPoller(cloud, storage_at(folder), lambda c: (ran.append(c["id"]), ("rejected", "lockout"))[1])
    cloud.commands = [cmd(5, "water_zone", zone_id=1, duration_s=60)]
    cloud.ack_status = 503
    first.poll_once()
    second = CommandPoller(cloud, storage_at(folder), lambda c: (ran.append(c["id"]), ("done", "x"))[1])
    cloud.ack_status = 200
    second.poll_once()
    assert ran == [5], ran
    assert cloud.acks[-1] == (5, "rejected", "lockout"), "the original result is re-sent, not a new one"


def t_died_mid_command(folder):
    # Row written (command started) but no result: the Pi died. ACK failed, never execute.
    storage, cloud, ran = storage_at(folder), FakeCloud(), []
    storage.begin_command(9, "water_zone")
    poller = CommandPoller(cloud, storage, lambda c: (ran.append(c["id"]), ("done", ""))[1])
    cloud.commands = [cmd(9, "water_zone", zone_id=1, duration_s=60)]
    poller.poll_once()
    assert ran == []
    assert cloud.acks[-1][:2] == (9, "failed") and "not re-executed" in cloud.acks[-1][2]


def t_executor_crash_and_bad_result(folder):
    storage, cloud = storage_at(folder), FakeCloud()

    def execute(c):
        if c["id"] == 1:
            raise RuntimeError("boom")
        return "banana", "x"
    poller = CommandPoller(cloud, storage, execute)
    cloud.commands = [cmd(1, "stop_all"), cmd(2, "stop_all"), {"id": None}, "junk"]
    assert poller.poll_once() == 4
    assert cloud.acks[0][:2] == (1, "failed") and "boom" in cloud.acks[0][2]
    assert cloud.acks[1][:2] == (2, "failed"), "an invalid result becomes failed"
    assert len(cloud.acks) == 2


def t_poll_errors_and_ack_refusal(folder):
    storage, cloud, ran = storage_at(folder), FakeCloud(), []
    poller = CommandPoller(cloud, storage, lambda c: (ran.append(c["id"]), ("done", ""))[1])
    cloud.get_status = 503
    assert poller.poll_once() == 0 and ran == []
    cloud.get_status = 200
    cloud.commands = [cmd(3, "stop_all")]
    cloud.ack_status = 409                      # cloud holds another result / not ours: stop re-sending
    poller.poll_once()
    assert storage.get_command(3)["acked"] == 1
    n = len(cloud.acks)
    poller.poll_once()
    assert len(cloud.acks) == n and ran == [3]


def t_submit_timeout_never_runs_later(folder):
    # Nobody ticks the controller: the poller thread gets "failed", and the command is dropped.
    clock, c, mega, world, storage = make(folder)
    result = c.submit_command(cmd(1, "stop_all"), timeout_s=0.05)
    assert result[0] == "failed", result
    c._run_commands()                           # control thread wakes up later
    assert c._commands.empty()


def t_submit_threaded(folder):
    # Real hand-off: poller thread blocks in submit_command while the control thread ticks.
    clock, c, mega, world, storage = make(folder)
    out = []
    t = threading.Thread(target=lambda: out.append(c.submit_command(cmd(1, "reset_lockout"), 5.0)))
    t.start()
    while t.is_alive():
        c.tick()
        t.join(0.01)
    assert out == [("done", "no lockout was set")], out


# ------------------------------------------------------------------ config (watering thresholds)
def config(version, *zones):
    """zones: (zone_id, low, high) - as GET /devices/{id}/config returns them."""
    return {"device_id": "rayyeport", "version": version, "server_time": 0,
            "zones": [{"zone_id": z, "name": f"Zone {z}", "mode": "manual", "low": lo, "high": hi, "updated_at": None}
                      for z, lo, hi in zones]}


def config_events(storage):
    return [e for e in events(storage) if "Cloud config" in e or "cloud config" in e]


def t_config_accepted_and_unchanged(folder):
    # low -> automatic start (dry_pct), high -> automatic stop (wet_pct), per zone; null = built-in.
    clock, c, mega, world, storage = make(folder, moisture={k: 80.0 for k in ("SM1A", "SM1B", "SM2A", "SM2B")})
    cloud = FakeCloud()
    poller = ConfigPoller(cloud, storage, c)
    assert c.thresholds_desc() == "Z1 30/45 (built-in), Z2 30/45 (built-in)"
    cloud.config = config("aaaa000011112222", (1, 25, 60), (2, None, None), (9, 10, 20))
    assert poller.poll_once() == "accepted"
    assert c.dry_pct("1") == 25 and c.wet_pct("1") == 60, c.thresholds
    assert c.dry_pct("2") == 30 and c.wet_pct("2") == 45, "null = the Pi's own default"
    stored = storage.get_setting(CONFIG_KEY)
    assert stored == {"version": "aaaa000011112222", "zones": {"1": [25.0, 60.0], "2": [30.0, 45.0]},
                      "refill": None}, stored
    ev = config_events(storage)
    assert len(ev) == 1 and "accepted" in ev[0] and "Z1 30/45 (built-in)" in ev[0] and "-> Z1 25/60" in ev[0], ev
    assert "zones not on this Pi ignored: 9" in ev[0], ev
    # Same version again: nothing happens (no store, no event), even if the body differs.
    cloud.config = config("aaaa000011112222", (1, 40, 50))
    assert poller.poll_once() == "unchanged" and c.dry_pct("1") == 25 and len(config_events(storage)) == 1
    # A new poller (restart) starts from the stored version: still unchanged.
    assert ConfigPoller(cloud, storage, c).poll_once() == "unchanged"
    # New version -> applied.
    cloud.config = config("bbbb000011112222", (1, 35, 70), (2, 20, 50))
    assert poller.poll_once() == "accepted" and c.thresholds_desc() == "Z1 35/70, Z2 20/50", c.thresholds_desc()


def t_config_rejected_keeps_last_good(folder):
    clock, c, mega, world, storage = make(folder)
    cloud = FakeCloud()
    poller = ConfigPoller(cloud, storage, c)
    cloud.config = config("good000000000001", (1, 25, 60), (2, 30, 50))
    assert poller.poll_once() == "accepted"
    good = c.thresholds_desc()
    bad = [
        config("bad0000000000001", (1, 40, 43)),                 # gap < 5
        config("bad0000000000002", (1, -1, 50)),                 # < 0
        config("bad0000000000003", (1, 30, 100.5)),              # > 100
        config("bad0000000000004", (1, "30", 50)),               # string
        config("bad0000000000005", (1, True, 50)),               # bool is not a number
        config("bad0000000000006", (1, float("nan"), 50)),       # NaN
        config("bad0000000000007", (1, 25, 60), (1, 20, 60)),    # zone twice
        config("bad0000000000008", (2, 50, None)),               # 50 / built-in 45: high not above low
        config("bad0000000000009", ("1", 25, 60)),               # zone_id not an int
        dict(config("x", (1, 25, 60)), version=""),              # no version
        dict(config("bad000000000000a"), zones="nope"),          # zones not a list
        ["not", "an", "object"],
    ]
    for body in bad:
        cloud.config = body
        assert poller.poll_once() == "rejected", body
        assert c.thresholds_desc() == good, (body, c.thresholds_desc())
    assert storage.get_setting(CONFIG_KEY)["version"] == "good000000000001"
    ev = config_events(storage)
    assert sum("rejected" in e for e in ev) == len(bad) and all(good in e for e in ev if "rejected" in e), ev
    assert any("at least 5 above low 40" in e for e in ev) and any("outside 0-100" in e for e in ev), ev
    # The same bad version polled again (every 60 s): not re-parsed, not re-logged.
    cloud.config = bad[0]
    assert poller.poll_once() == "rejected"
    n = len(config_events(storage))
    assert poller.poll_once() == "unchanged" and poller.poll_once() == "unchanged"
    assert len(config_events(storage)) == n
    cloud.config = bad[-1]                    # no version at all: re-parsed, but logged once
    poller.poll_once(), poller.poll_once()
    assert len(config_events(storage)) == n + 1
    # A fixed config with a new version is accepted.
    cloud.config = config("good000000000002", (1, 40, 45))
    assert poller.poll_once() == "accepted" and c.dry_pct("1") == 40 and c.wet_pct("1") == 45


def t_config_cloud_down(folder):
    # Unreachable cloud: thresholds stay (stored or built-in), nothing logged as a change,
    # and automatic watering still runs on the built-in defaults.
    clock, c, mega, world, storage = make(folder, moisture={"SM1A": 20, "SM1B": 20, "SM2A": 60, "SM2B": 60})
    cloud = FakeCloud()
    cloud.config_status = 503
    poller = ConfigPoller(cloud, storage, c)

    def hook(ctl):
        assert poller.poll_once() == "unreachable"
    run(c, clock, 60, world=world, hook=hook)
    assert cloud.config_gets > 10 and config_events(storage) == []
    assert c.thresholds == {} and "P1 1" in names(mega), "cloud down never blocks watering"
    assert storage.get_setting(CONFIG_KEY) is None
    # With a stored config, a later outage keeps it.
    clock, c, mega, world, storage = make(folder, name="t2")
    cloud = FakeCloud()
    poller = ConfigPoller(cloud, storage, c)
    cloud.config = config("cccc000011112222", (1, 22, 33))
    assert poller.poll_once() == "accepted"
    cloud.config_status = 503
    assert poller.poll_once() == "unreachable" and c.dry_pct("1") == 22 and c.wet_pct("1") == 33


def t_config_restart_uses_stored(folder):
    # Restart without the cloud: the controller loads the last good config from SQLite.
    clock, c, mega, world, storage = make(folder, name="edge")
    cloud = FakeCloud()
    cloud.config = config("dddd000011112222", (1, 35, 70))
    assert ConfigPoller(cloud, storage, c).poll_once() == "accepted"
    clock, c2, mega, world, storage = make(folder, name="edge")          # same edge.db, no cloud
    assert c2.dry_pct("1") == 35 and c2.wet_pct("1") == 70 and c2.thresholds_version == "dddd000011112222"
    assert c2.dry_pct("2") == 30, "zone 2 not in the config: built-in"
    # A damaged stored copy is ignored (warning), built-in values used.
    storage.set_setting(CONFIG_KEY, {"version": "x", "zones": {"1": [50, 52]}})
    clock, c3, mega, world, storage = make(folder, name="edge")
    assert c3.thresholds == {} and any("Stored cloud config ignored" in e for e in events(storage))


def t_config_moves_start_and_stop(folder):
    # Zone 1 at ~35 %: built-in 30 % does not start it; cloud low 40 / high 50 starts it and
    # stops it at 50 % (not the built-in 45 %). high 100: the Pi's max run time still stops it.
    moist = {"SM1A": 35, "SM1B": 35, "SM2A": 80, "SM2B": 80}
    clock, c, mega, world, storage = make(folder, moisture=dict(moist))
    run(c, clock, 30, world=world)
    assert "P1 1" not in names(mega), "35 % is not dry for the built-in 30 %"
    clock, c, mega, world, storage = make(folder, name="t2", moisture=dict(moist))
    c.apply_thresholds({"1": (40, 50)}, "eeee")
    run(c, clock, 200, world=world)
    ev = events(storage)
    assert any("Zone 1: dry (" in e and "< 40%" in e for e in ev), ev
    assert any("Zone 1: stopping - wet (" in e and ">= 50%" in e for e in ev), ev
    clock, c, mega, world, storage = make(folder, name="t3", moisture=dict(moist),
                                          settings=Settings(print_s=1e9, max_run_s=60))
    c.apply_thresholds({"1": (40, 100)}, "ffff")
    world.tank_litres["water"] = 5000.0       # the tank must outlast the 60 s run
    run(c, clock, 120, world=world)
    assert any("max run time 1 min reached" in e for e in events(storage)), events(storage)


def t_config_thread_reads_at_start(folder):
    # start_cloud_threads: the config is read at once (not after the first 60 s), on its own thread.
    import time
    from edge.cloud import start_cloud_threads
    clock, c, mega, world, storage = make(folder)
    cloud = FakeCloud()
    cloud.config = config("1234123412341234", (1, 33, 66))
    start_cloud_threads(c, client=cloud, command_interval=60, upload_interval=60, config_interval=60)
    deadline = time.monotonic() + 5
    while c.thresholds_version is None and time.monotonic() < deadline:
        time.sleep(0.01)
    c.stop()
    assert cloud.config_gets == 1 and c.dry_pct("1") == 33 and c.wet_pct("1") == 66, (cloud.config_gets, c.thresholds)


# ------------------------------------------------------------------ config (water tank refill levels)
def refill_config(version, start, stop, *zones):
    return dict(config(version, *zones), refill={"start_pct": start, "stop_pct": stop, "updated_at": None})


def levels(c):
    return c.refill.rule.start_at_pct, c.refill.rule.stop_at_pct


def p2(mega):
    return [(t, x) for t, x in sets(mega) if x.startswith("P2")]


def t_refill_levels_accepted_kept(folder):
    clock, c, mega, world, storage = make(folder)
    cloud = FakeCloud()
    poller = ConfigPoller(cloud, storage, c)
    assert levels(c) == (20, 80)
    rule = c.refill.rule
    cloud.config = refill_config("aaaa000000000001", 30, 85, (1, 25, 60))
    assert poller.poll_once() == "accepted" and levels(c) == (30, 85) and c.dry_pct("1") == 25
    assert replace(c.refill.rule, start_at_pct=20, stop_at_pct=80) == rule, "only the two levels change"
    assert "refill 20/80 -> 30/85" in config_events(storage)[-1], config_events(storage)
    assert poller.poll_once() == "unchanged"
    # Restart without the cloud: same levels.
    clock, c2, mega, world, storage = make(folder)
    assert levels(c2) == (30, 85) and c2.dry_pct("1") == 25
    # A config without levels (older backend) keeps them, also after another restart.
    cloud.config = config("aaaa000000000002", (1, 35, 70))
    assert ConfigPoller(cloud, storage, c2).poll_once() == "accepted" and levels(c2) == (30, 85) and c2.dry_pct("1") == 35
    clock, c3, mega, world, storage = make(folder)
    assert levels(c3) == (30, 85)
    # The limits themselves are accepted.
    for i, (start, stop) in enumerate([(15, 40), (50, 95), (50, 70), (15, 95)]):
        cloud.config = refill_config(f"aaaa00000000010{i}", start, stop)
        assert ConfigPoller(cloud, storage, c3).poll_once() == "accepted" and levels(c3) == (start, stop)


def t_refill_levels_rejected(folder):
    clock, c, mega, world, storage = make(folder)
    cloud = FakeCloud()
    poller = ConfigPoller(cloud, storage, c)
    cloud.config = refill_config("good000000000001", 30, 85, (1, 25, 60))
    assert poller.poll_once() == "accepted"
    pairs = [(14.9, 80), (50.1, 80), (15, 39.9), (30, 95.1), (40, 59.9), ("30", 80), (True, 80),
             (float("nan"), 80), (30, float("inf")), (None, 80), (30, None)]
    bodies = [refill_config(f"bad{i:013d}", *pair, (1, 35, 70)) for i, pair in enumerate(pairs)]
    bodies += [dict(config(f"worse{i}", (1, 35, 70)), refill=x) for i, x in enumerate(([30, 80], "x", {}))]
    for body in bodies:
        cloud.config = body
        assert poller.poll_once() == "rejected", body
        assert levels(c) == (30, 85) and c.dry_pct("1") == 25, body
    assert storage.get_setting(CONFIG_KEY)["version"] == "good000000000001"
    # Damaged stored levels: built-in ones used, the zones still load, and the cloud's copy is taken again.
    for bad in ([90, 95], [30], "x"):
        storage.set_setting(CONFIG_KEY, {"version": "good000000000001", "zones": {"1": [25, 60]}, "refill": bad})
        clock, c2, mega, world, storage = make(folder)
        assert levels(c2) == (20, 80) and c2.dry_pct("1") == 25, bad
        assert any("Stored refill levels ignored" in e for e in events(storage))
        cloud.config = refill_config("good000000000001", 30, 85, (1, 25, 60))
        assert ConfigPoller(cloud, storage, c2).poll_once() == "accepted" and levels(c2) == (30, 85)


def t_refill_levels_after_edge_update(folder):
    # The backend was updated first: the older edge code stored this version without its levels.
    clock, c, mega, world, storage = make(folder)
    storage.set_setting(CONFIG_KEY, {"version": "aaaa000000000001", "zones": {"1": [25, 60]}})
    clock, c, mega, world, storage = make(folder)
    cloud = FakeCloud()
    cloud.config = refill_config("aaaa000000000001", 30, 85, (1, 25, 60))
    poller = ConfigPoller(cloud, storage, c)
    assert poller.poll_once() == "accepted" and levels(c) == (30, 85) and poller.poll_once() == "unchanged"


def t_refill_levels_move_start_and_stop(folder):
    # 35 %: the built-in 20 % starts nothing; levels 40/60 start P2 and stop it at 60 %.
    clock, c, mega, world, storage = make(folder, tanks={"water": 35.0, "fert": 60.0}, moisture=WET)
    run(c, clock, 10, world=world)
    assert p2(mega) == []
    c.apply_refill_levels(40, 60)
    assert p2(mega) == [] and not c.refill.running, "saving switches nothing; the next control step decides"
    run(c, clock, 100, world=world)
    assert [x for _, x in p2(mega)] == ["P2 1", "P2 0"], p2(mega)
    assert 59 <= world.tanks["water"] <= 63, world.tanks
    assert any("water tank full (60% >= 60%)" in e for e in events(storage)), events(storage)
    # The app's "Refill tank" uses the new stop level too.
    assert refill_cmd(c, 30)[0] == "rejected"


def t_refill_levels_override_nothing(folder):
    low = {"water": 30.0, "fert": 60.0}
    always_wet = {k: 100.0 for k in WET}
    # --no-refill: still off, automatic and by command, also after a restart with stored levels.
    off = Settings(print_s=1e9, refill=NO_REFILL)
    clock, c, mega, world, storage = make(folder, name="off", settings=off, tanks=dict(low), moisture=WET)
    cloud = FakeCloud()
    cloud.config = refill_config("aaaa000000000001", 50, 95)
    assert ConfigPoller(cloud, storage, c).poll_once() == "accepted"
    assert "refill is off on this Pi" in config_events(storage)[-1]
    clock, c, mega, world, storage = make(folder, name="off", settings=off, tanks=dict(low), moisture=WET)
    assert levels(c) == (50, 95) and not c.refill.rule.enabled
    hook = steps(clock, [(3, lambda ctl: refill_cmd(ctl, 30))])
    run(c, clock, 20, world=world, hook=hook)
    assert p2(mega) == [] and hook.out[0][0] == "rejected" and "turned off" in hook.out[0][1], hook.out
    # Stop hold: new levels do not end it.
    clock, c, mega, world, storage = make(folder, name="hold", tanks=dict(low), moisture=dict(always_wet), speed=1.0)
    t0 = clock.now()
    hook = steps(clock, [(2, lambda ctl: ctl.execute_command({"id": "s", "type": "stop_all", "args": {}})),
                         (10, lambda ctl: ctl.apply_refill_levels(50, 95))])
    run(c, clock, 910, world=world, hook=hook)
    assert 901 <= p2(mega)[0][0] - t0 <= 904, (t0, p2(mega))
    # 300 s cap and 600 s rest on a dry well: counted on across changes.
    clock, c, mega, world, storage = make(folder, name="cap", tanks={"water": 20.0, "fert": 60.0},
                                          moisture=dict(always_wet), speed=1.0)
    world.refill_lpm = 0.0
    hook = steps(clock, [(200, lambda ctl: ctl.apply_refill_levels(50, 95)),
                         (400, lambda ctl: ctl.apply_refill_levels(45, 90))])
    run(c, clock, 890, world=world, hook=hook)
    at = p2(mega)
    assert [x for _, x in at] == ["P2 1", "P2 0"] and 299 <= at[1][0] - at[0][0] <= 302, at
    # Tank-empty rule: P1 stays blocked at 10 % whatever the levels are.
    clock, c, mega, world, storage = make(folder, name="empty", settings=off, tanks={"water": 10.0, "fert": 60.0},
                                          moisture={k: 10.0 for k in WET})
    c.apply_refill_levels(15, 40)
    run(c, clock, 20, world=world)
    assert "P1 1" not in names(mega) and "tank empty" in c.tank_empty("water")


# ------------------------------------------------------------------ commands on the controller
def drive(folder, plan, seconds, name="t", **kwargs):
    """plan: {virtual time since start: command}. Commands go through a CommandPoller + FakeCloud
    exactly as in production, executed from the control loop's hook."""
    clock, c, mega, world, storage = make(folder, name=name, **kwargs)
    cloud = FakeCloud()
    poller = CommandPoller(cloud, storage, c.execute_command)
    t0 = clock.now()
    pending = dict(plan)

    def hook(controller):
        due = [t for t in pending if clock.now() - t0 >= t]
        for t in due:
            cloud.commands.append(pending.pop(t))
        if due or cloud.commands:
            poller.poll_once()
    c.run(duration=seconds, hook=hook)
    assert world.breaches == [], world.breaches
    return clock, c, mega, world, storage, cloud


def acks(cloud):
    return {a[0]: a for a in cloud.acks}


DRY_NONE = {"moisture": {"SM1A": 80.0, "SM1B": 80.0, "SM2A": 80.0, "SM2B": 80.0}}


def t_water_zone(folder):
    # Zones are wet (no automatic run); the cloud asks for 20 s on zone 2 from the fert tank.
    clock, c, mega, world, storage, cloud = drive(
        folder, {1: cmd(1, "water_zone", zone_id=2, duration_s=20, source="fert")}, 40,
        tanks={"water": 100.0, "fert": 100.0}, speed=1.0, **DRY_NONE)
    n = names(mega)
    assert n[:3] == ["SV2 1", "SV4 1", "P1 1"], n
    assert acks(cloud)[1][1] == "done" and "run started" in acks(cloud)[1][2]
    t = {x: t for t, x in sets(mega)}
    run_s = t["P1 0"] - t["P1 1"]
    assert 19.0 <= run_s <= 22.0, f"P1 ran {run_s:.1f} s for a 20 s command"
    assert c.phase == "idle" and not mega.any_on and c.lockout is None
    assert any("commanded duration reached" in e for e in events(storage))
    assert len([a for a in cloud.acks if a[0] == 1]) == 1


def t_water_zone_rejections(folder):
    plan = {1: cmd(1, "water_zone", zone_id=9, duration_s=10),                  # unknown zone
            2: cmd(2, "water_zone", zone_id=1, duration_s=5000),                # over the Pi limit
            3: cmd(3, "water_zone", zone_id=1, duration_s=60),                  # ok
            5: cmd(4, "water_zone", zone_id=2, duration_s=60)}                  # busy
    clock, c, mega, world, storage, cloud = drive(folder, plan, 12, **DRY_NONE)
    a = acks(cloud)
    assert a[1][1] == "rejected" and "unknown zone" in a[1][2]
    assert a[2][1] == "rejected" and "run limit" in a[2][2]
    assert a[3][1] == "done"
    assert a[4][1] == "rejected" and "already in progress" in a[4][2]
    assert "SV4 1" not in names(mega)


def t_water_zone_interlocks_still_decide(folder):
    # Tank empty / rain / lockout / link down -> rejected, nothing switched.
    for tanks, rain, lock, expect in (({"water": 5.0, "fert": 80.0}, False, None, "empty"),
                                      (None, True, None, "rain"),
                                      (None, False, "test lockout", "lockout")):
        clock, c, mega, world, storage = make(folder, name=f"i{expect}", tanks=tanks, **DRY_NONE)
        world.rain = rain
        if lock:
            c.set_lockout(lock)
        c.tick()
        result, detail = c.execute_command(cmd(1, "water_zone", zone_id=1, duration_s=30))
        assert result == "rejected" and expect in detail, (result, detail)
        assert c.phase == "idle" and "SV1 1" not in names(mega)


def t_manual_run_ignores_wet_but_not_noflow(folder):
    full = dict(tanks={"water": 100.0, "fert": 100.0}, speed=1.0, **DRY_NONE)
    # Soil is wet, but a commanded run goes on until its time is up ...
    clock, c, mega, world, storage, cloud = drive(
        folder, {1: cmd(1, "water_zone", zone_id=1, duration_s=30)}, 20, **full)
    assert c.phase == "running" and "P1 1" in names(mega) and c.lockout is None
    # ... while the safety stops still end it (blocked pipe -> lockout).
    from edge.main import ScenarioHook
    clock, c, mega, world, storage = make(folder, name="nf", **full)
    hook, sent = ScenarioHook("noflow", clock, mega=mega, world=world), []

    def both(ctl):
        if not sent:
            sent.append(ctl.execute_command(cmd(1, "water_zone", zone_id=1, duration_s=120)))
        hook(ctl)
    c.run(duration=40, hook=both)
    assert sent[0][0] == "done"
    assert c.lockout and "no flow" in c.lockout, c.lockout
    assert not mega.any_on


def t_stop_all(folder):
    plan = {1: cmd(1, "water_zone", zone_id=1, duration_s=300), 12: cmd(2, "stop_all"),
            30: cmd(3, "stop_all")}
    clock, c, mega, world, storage, cloud = drive(folder, plan, 40, **DRY_NONE)
    a = acks(cloud)
    assert a[1][1] == "done" and a[2][1] == "done" and "stopping zone 1 run" in a[2][2], a
    assert a[3][1] == "done" and "nothing was running" in a[3][2]
    n = names(mega)
    assert n.index("P1 0") < n.index("SV3 0"), "safe order: pump before valves"
    assert c.phase == "idle" and not mega.any_on and c.lockout is None
    # a command-ended run is not followed by a soak period
    assert c.last_run_end.get("1") is None


def t_refill_tank(folder):
    # refill_tank through the poller: ACK done = P2 started; a second request while it runs is
    # done (already running); over the cap rejected; P2 off after duration_s; one ACK each.
    plan = {1: cmd(1, "refill_tank", duration_s=20), 3: cmd(2, "refill_tank", duration_s=20),
            4: cmd(3, "refill_tank", duration_s=301), 40: cmd(4, "set_actuator", actuator="P2", on=True, duration_s=30),
            42: cmd(5, "refill_tank", duration_s=20)}
    clock, c, mega, world, storage, cloud = drive(folder, plan, 50, tanks={"water": 50.0, "fert": 60.0},
                                                  speed=1.0, **DRY_NONE)
    a = acks(cloud)
    assert a[1][1] == "done" and "refill started" in a[1][2], a
    assert a[2][1] == "done" and "already running" in a[2][2], a
    assert a[3][1] == "rejected" and "refill cap" in a[3][2], a
    assert a[5][1] == "rejected" and "set_actuator" in a[5][2], a
    assert all(len([x for x in cloud.acks if x[0] == i]) == 1 for i in a), cloud.acks
    t = [(t, x) for t, x in sets(mega) if x.startswith("P2")]
    assert [x for _, x in t][:2] == ["P2 1", "P2 0"], t
    assert 19.0 <= t[1][0] - t[0][0] <= 21.5, t
    assert any("manual refill time up (20 s)" in e for e in events(storage))


def t_set_actuator(folder):
    plan = {1: cmd(1, "set_actuator", actuator="SV3", on=True, duration_s=10),
            2: cmd(2, "set_actuator", actuator="SV4", on=True, duration_s=10),
            3: cmd(3, "set_actuator", actuator="P1", on=True, duration_s=10),
            4: cmd(4, "set_actuator", actuator="SV2", on=True, duration_s=10),
            5: cmd(5, "set_actuator", actuator="MV1", on=True, duration_s=10),
            6: cmd(6, "set_actuator", actuator="SV9", on=True, duration_s=10),
            7: cmd(7, "set_actuator", actuator="SV1", on=True, duration_s=10),
            8: cmd(8, "set_actuator", actuator="SV4", on=False),
            9: cmd(9, "water_zone", zone_id=1, duration_s=30)}
    clock, c, mega, world, storage, cloud = drive(folder, plan, 25, **DRY_NONE)
    a = acks(cloud)
    assert a[1][1] == "done" and a[2][1] == "done" and a[4][1] == "done", a
    assert a[7][1] == "rejected" and "interlock" in a[7][2], "SV1 while SV2 is on"
    assert a[3][1] == "rejected" and "water_zone" in a[3][2]
    assert a[5][1] == "rejected" and "unknown or unsupported" in a[5][2], "MV1 was removed 2026-12-24"
    assert a[6][1] == "rejected"
    assert a[9][1] == "rejected" and "manual outputs" in a[9][2]
    n = names(mega)
    assert "P1 1" not in n
    assert c.manual == {} and not mega.any_on, "all manual outputs timed out"


def t_set_actuator_interlock(folder):
    clock, c, mega, world, storage = make(folder, **DRY_NONE)
    c.tick()
    assert c.execute_command(cmd(1, "set_actuator", actuator="SV1", on=True, duration_s=30))[0] == "done"
    for _ in range(15):                          # let the Mega report SV1 ON
        c.tick()
        clock.sleep(c.s.tick_s)
    assert c.link.state["SV1"]
    result, detail = c.execute_command(cmd(2, "set_actuator", actuator="SV2", on=True, duration_s=30))
    assert result == "rejected" and "interlock" in detail, (result, detail)
    assert c.execute_command(cmd(3, "set_actuator", actuator="SV1", on=False))[0] == "done"


def t_reset_lockout(folder):
    clock, c, mega, world, storage, cloud = drive(folder, {5: cmd(1, "reset_lockout")}, 10, **DRY_NONE)
    assert acks(cloud)[1][:2] == (1, "done")
    clock, c, mega, world, storage = make(folder, name="lk", **DRY_NONE)
    c.tick()
    c.set_lockout("no flow")
    assert c.execute_command(cmd(2, "reset_lockout")) == ("done", "lockout cleared (was: no flow)")
    assert c.lockout is None and storage.get_setting("controller_lockout") is None
    # while locked out, outputs stay refused
    c.set_lockout("again")
    assert c.execute_command(cmd(3, "set_actuator", actuator="SV3", on=True, duration_s=5))[0] == "rejected"
    assert c.execute_command(cmd(4, "bogus"))[0] == "rejected"


# ------------------------------------------------------------------ telemetry
def t_records_queued(folder):
    clock, c, mega, world, storage = make(folder)       # zone 1 dry: an automatic run happens
    run(c, clock, 40, world=world)
    rows = storage.get_pending_records(10000)
    kinds = {r["kind"] for r in rows}
    assert {"soil_moisture", "tank_level", "flow", "actuator_state", "event"} <= kinds, kinds
    soil = [r["data"] for r in rows if r["kind"] == "soil_moisture"]
    assert {d["sensor_id"] for d in soil} == {"SM1A", "SM1B", "SM2A", "SM2B"}
    assert all(d["node_id"] in ("esp32-1", "esp32-2") and d["zone_id"] in (1, 2) for d in soil)
    assert {r["data"]["sensor_id"] for r in rows if r["kind"] == "tank_level"} == {"tank-water", "tank-fert"}
    states = [(r["data"]["actuator"], r["data"]["on"]) for r in rows if r["kind"] == "actuator_state"]
    assert ("P1", True) in states and ("P1", False) in states
    assert {name for name, _ in states} == {"SV1", "SV2", "SV3", "SV4", "P1", "P2"}, "MV1 is never reported"
    assert states.count(("P1", True)) == 1, "state records are written on change only"
    assert any(r["kind"] == "event" and r["data"]["severity"] == "info" for r in rows)
    ids = [r["id"] for r in rows]
    assert ids == sorted(set(ids))
    # every record has only fields the cloud's strict schema knows
    allowed = {"soil_moisture": {"zone_id", "node_id", "sensor_id", "value"},
               "tank_level": {"sensor_id", "value"}, "flow": {"lpm", "litres_total"},
               "actuator_state": {"actuator", "on"}, "event": {"severity", "message", "alert", "zone_id"}}
    for r in rows:
        assert set(r["data"]) <= allowed[r["kind"]], r


def t_lockout_event_has_alert(folder):
    clock, c, mega, world, storage = make(folder)
    c.tick()
    c.set_lockout("no flow")
    ev = [r for r in storage.get_pending_records(1000) if r["kind"] == "event" and "LOCKOUT" in r["data"]["message"]]
    assert ev and ev[0]["data"]["severity"] == "critical" and ev[0]["data"]["alert"] == "actuator_failure"


def fill(storage, n, kind="tank_level"):
    for i in range(n):
        storage.enqueue_record(kind, {"sensor_id": "tank-water", "value": 50.0}, 1_800_000_000.0 + i)


def t_upload_ok(folder):
    storage, cloud = storage_at(folder), FakeCloud()
    fill(storage, 3)
    up = TelemetryUploader(cloud, storage)
    assert up.upload_once() == 3
    batch = cloud.batches[0]
    uuid = storage.edge_uuid()
    assert [r["id"] for r in batch] == [f"{uuid}-{i}" for i in (1, 2, 3)]
    assert all(r["kind"] == "tank_level" and r["sensor_id"] == "tank-water" and "at" in r for r in batch)
    assert storage.get_pending_records() == []
    assert up.upload_once() == 0 and len(cloud.batches) == 1, "nothing pending, nothing sent"
    assert storage.edge_uuid() == uuid and Storage(Path(folder) / "s.db").edge_uuid() == uuid, "uuid stored once"
    other = storage_at(folder, "other")
    assert other.edge_uuid() != uuid, "a rebuilt DB gets a new uuid"


def t_upload_failure_resends(folder):
    storage, cloud = storage_at(folder), FakeCloud()
    fill(storage, 4)
    up = TelemetryUploader(cloud, storage)
    for status in (500, 503, None):
        cloud.batch_reply = (lambda r, s=status: {"success": False, "status_code": s, "data": None, "error": "x"})
        assert up.upload_once() == 0
        assert len(storage.get_pending_records()) == 4, "not marked synced without a 200"
    cloud.batch_reply = None
    assert up.upload_once() == 4
    assert [r["id"] for r in cloud.batches[0]] == [r["id"] for r in cloud.batches[-1]], "same ids resent"
    assert storage.get_pending_records() == []


def t_upload_rejected(folder):
    storage, cloud = storage_at(folder), FakeCloud()
    fill(storage, 4)
    up = TelemetryUploader(cloud, storage)
    bad = up.record_id(2)
    cloud.batch_reply = lambda recs: reply(200, {"accepted": 3, "duplicates": 0,
                                                 "rejected": [{"id": bad, "error": "unknown zone 9"}],
                                                 "received_at": 0})
    assert up.upload_once() == 4
    assert storage.get_pending_records() == [], "rejected ids are done too (never resent)"
    with storage.connect() as db:
        status = {r["id"]: r["status"] for r in db.execute("SELECT id, status FROM outbox")}
    assert status == {1: 1, 2: 2, 3: 1, 4: 1}
    assert any("unknown zone 9" in e for e in events(storage))
    assert up.upload_once() == 0


def t_upload_batches_of_500(folder):
    storage, cloud = storage_at(folder), FakeCloud()
    fill(storage, 1201)
    up = TelemetryUploader(cloud, storage)
    sizes = []
    while up.upload_once():
        sizes.append(len(cloud.batches[-1]))
    assert sizes == [500, 500, 201], sizes
    assert len({r["id"] for b in cloud.batches for r in b}) == 1201


def t_upload_422_isolates_bad_record(folder):
    storage, cloud = storage_at(folder), FakeCloud()
    fill(storage, 8)
    up = TelemetryUploader(cloud, storage)
    poison = up.record_id(6)
    cloud.batch_reply = lambda recs: (reply(422) if any(r["id"] == poison for r in recs)
                                      else reply(200, {"accepted": len(recs), "duplicates": 0, "rejected": []}))
    for _ in range(40):
        if not storage.get_pending_records():
            break
        up.upload_once()
    assert storage.get_pending_records() == [], "good records got through, the poison one was dropped"
    with storage.connect() as db:
        status = {r["id"]: r["status"] for r in db.execute("SELECT id, status FROM outbox")}
    assert status[6] == 2 and all(v == 1 for k, v in status.items() if k != 6), status
    assert up.limit == up.MAX_BATCH


def t_outbox_prune(folder):
    storage = storage_at(folder)
    storage.enqueue_record("tank_level", {"sensor_id": "t", "value": 1.0}, 1.0)        # old, synced below
    storage.enqueue_record("tank_level", {"sensor_id": "t", "value": 1.0}, 1.0)        # old, still pending
    storage.mark_records([1], 1)
    storage.prune_outbox()
    with storage.connect() as db:
        left = [r["id"] for r in db.execute("SELECT id FROM outbox")]
    assert left == [2], "only old settled rows are pruned"


def t_end_to_end(folder):
    # Controller run -> outbox -> uploader -> fake cloud, with the cloud failing half the time.
    clock, c, mega, world, storage = make(folder)
    cloud = FakeCloud()
    up = TelemetryUploader(cloud, storage)
    flaky = {"n": 0}

    def reply_flaky(recs):
        flaky["n"] += 1
        if flaky["n"] % 2:
            return reply(503)
        new = [r for r in recs if r["id"] not in cloud.seen_ids]
        cloud.seen_ids.update(r["id"] for r in recs)
        return reply(200, {"accepted": len(new), "duplicates": len(recs) - len(new), "rejected": []})
    cloud.batch_reply = reply_flaky
    run(c, clock, 40, world=world)
    for _ in range(10):
        up.upload_once()
    assert storage.get_pending_records() == []
    with storage.connect() as db:
        total = db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
    assert len(cloud.seen_ids) == total, "every record arrived exactly once"



# ------------------------------------------------------------------ outages visible in the journal
@contextmanager
def journal():
    """What rayye.cloud writes at the normal log level (INFO), as "LEVEL message" lines."""
    lines, logger = [], logging.getLogger("rayye.cloud")

    class Keep(logging.Handler):
        def emit(self, record):
            lines.append(f"{record.levelname} {record.getMessage()}")
    handler, old = Keep(), (logger.level, logger.propagate)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old[0])
        logger.propagate = old[1]


class Ticks:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def every_5s(ticks, seconds, fn):
    for _ in range(int(seconds / 5)):
        fn()
        ticks.t += 5


def t_poll_outage_visible(folder):
    storage, cloud, ticks = storage_at(folder), FakeCloud(), Ticks()
    poller = CommandPoller(cloud, storage, lambda c: ("done", ""))
    poller.link.clock = ticks
    with journal() as lines:
        every_5s(ticks, 60, poller.poll_once)
        assert lines == [], "a working link logs nothing"
        cloud.get_status = 401
        every_5s(ticks, 720, poller.poll_once)          # 12 min down, 144 polls
        assert len(lines) == 3, lines                   # start + reminders at 5 and 10 min
        assert lines[0].startswith("WARNING Command polls failing: HTTP 401"), lines
        assert lines[1].startswith("WARNING Command polls still failing after 5 min 00 s (61 attempts): HTTP 401"), lines
        assert "after 10 min 00 s" in lines[2], lines
        cloud.get_status = 200
        every_5s(ticks, 60, poller.poll_once)
        assert lines[3:] == ["INFO Command polls working again after 12 min 00 s (144 failed attempts)"], lines
        cloud.get_commands = lambda: reply(200, None)   # HTTP 200 but no command list
        every_5s(ticks, 120, poller.poll_once)
        assert len(lines) == 5 and "failing: unexpected response" in lines[4], lines


def t_flapping_link(folder):
    # Every other poll fails for 10 min: not a line per poll, and the hidden ones are counted.
    ticks = Ticks()
    link = LinkLog("X", ticks)
    with journal() as lines:
        for i in range(120):
            link.failed("HTTP 503") if i % 2 == 0 else link.ok()
            ticks.t += 5
    assert 10 <= len(lines) <= 22, (len(lines), lines)
    assert "short interruption(s) before this not logged" in lines[2], lines
    # An outage that starts inside the quiet minute is still announced once that minute is over.
    ticks = Ticks()
    link = LinkLog("X", ticks)
    with journal() as lines:
        link.failed("a"), link.ok()
        every_5s(ticks, 90, lambda: link.failed("b"))
    assert len(lines) == 3 and lines[2] == "WARNING X failing: b", lines


def t_ack_outage_visible(folder):
    storage, cloud, ticks = storage_at(folder), FakeCloud(), Ticks()
    poller = CommandPoller(cloud, storage, lambda c: ("done", "ok"))
    poller.link.clock = poller.ack_link.clock = ticks
    cloud.commands, cloud.ack_status = [cmd(7, "stop_all")], 500
    with journal() as lines:
        every_5s(ticks, 400, poller.poll_once)
        assert len(lines) == 2 and lines[0].startswith("WARNING Command ACKs failing: command 7: HTTP 500"), lines
        assert "still failing after 5 min 00 s" in lines[1], lines
        cloud.ack_status = 200
        poller.poll_once()
        assert lines[2:] == ["INFO Command ACKs working again after 6 min 40 s (80 failed attempts)"], lines
        # The command expires in the cloud while its ACK fails: said once, not left open for hours.
        ticks.t += 600
        cloud.commands, cloud.ack_status = [cmd(8, "stop_all")], 500
        every_5s(ticks, 100, poller.poll_once)
        cloud.commands = []
        every_5s(ticks, 1000, poller.poll_once)
        assert len(lines) == 5 and "no longer re-sent (command 8 not listed any more" in lines[4], lines
    assert poller.unacked == set() and storage.get_command(8)["acked"] == 0


def t_upload_and_config_outage_visible(folder):
    clock, c, mega, world, storage = make(folder)
    cloud, ticks = FakeCloud(), Ticks()
    fill(storage, 4)
    up, conf = TelemetryUploader(cloud, storage), ConfigPoller(cloud, storage, c)
    up.link.clock = conf.link.clock = ticks
    with journal() as lines:
        cloud.batch_reply = lambda r: {"success": False, "status_code": None, "data": None, "error": "Request timed out"}
        every_5s(ticks, 400, up.upload_once)
        assert len(lines) == 2 and "Telemetry uploads failing: Request timed out - " in lines[0], lines
        assert "records stay queued" in lines[0] and "still failing after 5 min 00 s" in lines[1], lines
        cloud.batch_reply = None
        up.upload_once()
        assert len(lines) == 3 and lines[2].startswith("INFO Telemetry uploads working again after 6 min 40 s"), lines
        del lines[:]
        cloud.config_status = 503
        conf.poll_once(), conf.poll_once()
        cloud.config, cloud.config_status = config("cafe000000000001", (1, 25, 60)), 200
        ticks.t += 120
        conf.poll_once()
        assert len(lines) == 2 and "Cloud config polls failing: HTTP 503" in lines[0], lines
        assert "Cloud config polls working again after 2 min 00 s" in lines[1], lines


def t_no_token_in_errors(folder):
    # A header error quotes the header, token included: neither the client nor the log may pass it on.
    from edge.api_client import APIClient, redact
    from edge.config import Config
    old = Config.API_BASE_URL, Config.API_TOKEN
    fake = "rdt_not-a-real-token"
    try:
        Config.API_BASE_URL, Config.API_TOKEN = "http://127.0.0.1:9", fake + "\n"
        client = APIClient()
        with journal() as lines:
            CommandPoller(client, storage_at(folder), None).poll_once()
        error = client.get_commands()["error"]
        assert "header" in error and fake not in error, error
        assert len(lines) == 1 and "Command polls failing" in lines[0] and fake not in lines[0], lines
        Config.API_TOKEN = fake                          # real client, nothing listening: the cause is shown
        with journal() as lines:
            CommandPoller(APIClient(), storage_at(folder), None).poll_once()
        assert len(lines) == 1 and "failing: NewConnectionError" in lines[0] and "Max retries" not in lines[0], lines
        assert fake not in redact(f"{{'Authorization': 'Bearer {fake}'}}")
    finally:
        Config.API_BASE_URL, Config.API_TOKEN = old


def t_cloud_thread_crash_is_an_outage(folder):
    # An exception in a cloud thread: one line, not one per cycle, and the thread lives on.
    import time
    from edge.cloud import start_cloud_threads
    clock, c, mega, world, storage = make(folder)
    cloud, calls = FakeCloud(), []

    def boom():
        calls.append(1)
        raise RuntimeError("boom")
    cloud.get_commands = boom
    with journal() as lines:
        start_cloud_threads(c, client=cloud, command_interval=0.01, upload_interval=60, config_interval=60)
        deadline = time.monotonic() + 5
        while len(calls) < 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        c.stop()
    mine = [line for line in lines if "Command polls" in line]
    assert len(calls) >= 5 and mine == ["WARNING Command polls failing: RuntimeError: boom"], (len(calls), lines)


TESTS = [
    ("Command comes back un-ACKed: only re-ACKed, never executed twice", t_exactly_once),
    ("Pi restart between polls: same stored result is re-ACKed", t_survives_restart),
    ("Command found started-without-result (Pi died): ACK failed, no re-run", t_died_mid_command),
    ("Executor crash / bad result / malformed commands", t_executor_crash_and_bad_result),
    ("Poll error, ACK refused (409)", t_poll_errors_and_ack_refusal),
    ("submit_command timeout: command never runs later", t_submit_timeout_never_runs_later),
    ("submit_command hand-off from another thread", t_submit_threaded),
    ("water_zone: runs the commanded zone, source and duration", t_water_zone),
    ("water_zone: unknown zone, over the limit, busy -> rejected", t_water_zone_rejections),
    ("water_zone: tank empty / rain / lockout still decide", t_water_zone_interlocks_still_decide),
    ("Commanded run ignores wet soil but not the no-flow stop", t_manual_run_ignores_wet_but_not_noflow),
    ("stop_all: safe order, no soak, idempotent", t_stop_all),
    ("refill_tank: P2 for duration_s, ACK done = started, cap / busy refused", t_refill_tank),
    ("set_actuator: timed manual outputs, P1/MV1/unknown refused", t_set_actuator),
    ("set_actuator: hard interlock (SV1+SV2) refused", t_set_actuator_interlock),
    ("reset_lockout + commands during lockout", t_reset_lockout),
    ("Controller queues soil/tank/flow/actuator/event records", t_records_queued),
    ("Lockout event carries the actuator_failure alert", t_lockout_event_has_alert),
    ("Upload: ids <uuid>-<row>, marked synced after 200", t_upload_ok),
    ("Upload: failures keep rows, same ids resent", t_upload_failure_resends),
    ("Upload: rejected ids are settled and logged", t_upload_rejected),
    ("Upload: 500 records per batch", t_upload_batches_of_500),
    ("Upload: 422 isolates the poison record", t_upload_422_isolates_bad_record),
    ("Outbox prune keeps pending rows", t_outbox_prune),
    ("End to end with a flaky cloud: every record exactly once", t_end_to_end),
    ("Config: accepted (low/high per zone, null = built-in), same version = no action", t_config_accepted_and_unchanged),
    ("Config: bad values rejected, last good kept, logged once", t_config_rejected_keeps_last_good),
    ("Config: cloud down -> stored / built-in values, watering continues", t_config_cloud_down),
    ("Config: restart without cloud uses the stored config", t_config_restart_uses_stored),
    ("Config: low/high move the automatic start/stop; max run time still applies", t_config_moves_start_and_stop),
    ("Refill levels: accepted, kept without the cloud, missing = unchanged", t_refill_levels_accepted_kept),
    ("Refill levels: bad values rejected, damaged stored copy replaced", t_refill_levels_rejected),
    ("Refill levels: picked up after an edge update with the same version", t_refill_levels_after_edge_update),
    ("Refill levels: move the P2 start and stop", t_refill_levels_move_start_and_stop),
    ("Refill levels: --no-refill, Stop hold, 300 s cap + rest, tank-empty rule stay", t_refill_levels_override_nothing),
    ("Config thread: first read at start, then every 60 s", t_config_thread_reads_at_start),
    ("Journal: poll outage = start, 5 min reminders, recovery; no line per poll", t_poll_outage_visible),
    ("Journal: flapping link is rate-limited and counted", t_flapping_link),
    ("Journal: ACK outage, also when the command expires meanwhile", t_ack_outage_visible),
    ("Journal: telemetry upload and config poll outages", t_upload_and_config_outage_visible),
    ("Journal: the token never appears in an error", t_no_token_in_errors),
    ("Journal: exception in a cloud thread = one line, thread goes on", t_cloud_thread_crash_is_an_outage),
]


def main():
    logging.basicConfig(level=logging.CRITICAL + 1)
    print("RAYYE - CLOUD (v0.4) DIAGNOSTICS")
    for i, (title, fn) in enumerate(TESTS, 1):
        print(f"\nTest {i}: {title}")
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            fn(folder)
        print("PASSED")
    print(f"\nALL {len(TESTS)} CLOUD TESTS PASSED")


if __name__ == "__main__":
    main()
