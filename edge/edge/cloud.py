"""Pi side of the cloud API v0.4 (docs/ARCHITECTURE.md "Cloud API v0.4").

    CommandPoller     GET  /devices/{id}/commands          every 5 s
                      POST /devices/{id}/commands/{cid}/ack
    TelemetryUploader POST /devices/{id}/telemetry/batch   every ~5 s
    ConfigPoller      GET  /devices/{id}/config            at start, then every 60 s

Both run on their own threads (start_cloud_threads): a slow HTTP call must never delay the
1 s Mega keep-alive. They never touch hardware: a command is handed to the Controller
(Controller.submit_command), which executes it on the control thread, interlocks and all.

Exactly-once execution: the command id is written to the edge SQLite BEFORE it runs. A command
that comes back un-ACKed is only re-ACKed with the stored result. A command found in the DB
without a result (the Pi restarted mid-command) is ACKed "failed" and never run again.
"""

import logging
import math
import threading
import time

from edge.api_client import redact

log = logging.getLogger("rayye.cloud")

ACK_RESULTS = ("done", "rejected", "failed")


# ------------------------------------------------------------------ link failures in the journal
def reason_of(reply):
    """Why a request failed, as one short line without the token."""
    code, error = reply["status_code"], reply["error"]
    if code is None:             # requests wraps the real cause: "... (Caused by <cause>)"
        return (error or "no answer").split("(Caused by ")[-1]
    return f"HTTP {code} ({error})" if error else f"HTTP {code}"


def duration(seconds):
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


class LinkLog:
    """Shows at the normal log level that one kind of cloud request keeps failing, without a line
    per request: a WARNING when it starts failing, a reminder every REMIND_S, one INFO line when it
    works again. If the link flaps, a new failure is announced at least HOLD_S after the previous
    line; interruptions that ended before that are counted and named in the next failure line."""

    REMIND_S = 300.0
    HOLD_S = 60.0

    def __init__(self, what, clock=time.monotonic):
        self.what = what
        self.clock = clock
        self.since = None            # first failure of the current outage (None = working)
        self.attempts = 0
        self.announced = False
        self.unlogged = 0            # short interruptions held back since the last failure line
        self.last_line = None

    def failed(self, reason):
        now = self.clock()
        if self.since is None:
            self.since, self.attempts, self.announced = now, 0, False
        self.attempts += 1
        wait = self.REMIND_S if self.announced else self.HOLD_S
        if self.last_line is not None and now - self.last_line < wait:
            return
        reason = " ".join(redact(reason).split())[:300]
        if self.announced:
            log.warning("%s still failing after %s (%d attempts): %s",
                        self.what, duration(now - self.since), self.attempts, reason)
        else:
            extra = f" ({self.unlogged} short interruption(s) before this not logged)" if self.unlogged else ""
            log.warning("%s failing: %s%s", self.what, reason, extra)
            self.announced, self.unlogged = True, 0
        self.last_line = now

    def ok(self, outcome="working again"):
        if self.since is None:
            return
        now = self.clock()
        if self.announced:
            log.info("%s %s after %s (%d failed attempts)",
                     self.what, outcome, duration(now - self.since), self.attempts)
            self.last_line = now
        else:
            self.unlogged += 1
        self.since = None


# ------------------------------------------------------------------ watering thresholds
# docs/ARCHITECTURE.md "Watering thresholds": per zone, low = the Pi starts an AUTOMATIC run
# below this moisture % (Settings.dry_pct), high = wet enough, the automatic run stops at or
# above it (Settings.wet_pct). They change WHEN automatic watering starts and stops, nothing
# else: commanded runs, max run time, soak, tank, rain, no-flow, interlocks and lockouts are
# untouched. A config is all-or-nothing: one bad value rejects it and the last good one stays.
# The same config carries the water tank refill levels ("refill": start_pct / stop_pct = where P2
# starts / stops). They move those two levels only: --no-refill, the Stop hold, the 300 s cap and
# rest, and the tank-empty rule are untouched. No "refill" in the config = keep the current levels.
CONFIG_KEY = "cloud_config"      # edge SQLite settings key: last GOOD config
MIN_GAP_PCT = 5.0                # high - low >= 5 (same rule as the backend's PUT)
REFILL_START_RANGE = (15.0, 50.0)     # refill levels: same limits as the backend's PUT
REFILL_STOP_RANGE = (40.0, 95.0)
MIN_REFILL_GAP_PCT = 20.0


class ConfigError(ValueError):
    pass


def check_pair(zone, low, high):
    """Raise ConfigError unless low/high are numbers in 0-100 with high >= low + 5."""
    for name, value in (("low", low), ("high", high)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ConfigError(f"zone {zone}: {name} is not a number ({value!r})")
        if not 0 <= value <= 100:
            raise ConfigError(f"zone {zone}: {name} {value:g} is outside 0-100")
    if high - low < MIN_GAP_PCT:
        raise ConfigError(f"zone {zone}: high {high:g} must be at least {MIN_GAP_PCT:g} above low {low:g}")


def check_refill_levels(start, stop):
    """Raise ConfigError unless start is 15-50, stop 40-95 and stop >= start + 20."""
    for name, value, (lowest, highest) in (("start", start, REFILL_START_RANGE), ("stop", stop, REFILL_STOP_RANGE)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ConfigError(f"refill {name} is not a number ({value!r})")
        if not lowest <= value <= highest:
            raise ConfigError(f"refill {name} {value:g} is outside {lowest:g}-{highest:g}")
    if stop - start < MIN_REFILL_GAP_PCT:
        raise ConfigError(f"refill stop {stop:g} must be at least {MIN_REFILL_GAP_PCT:g} above start {start:g}")


def stored_refill_levels(stored):
    """(start, stop) from the stored config, or None if it has none. Raises ConfigError if they are bad."""
    levels = stored.get("refill") if isinstance(stored, dict) else None
    if levels is None:
        return None
    if not isinstance(levels, (list, tuple)) or len(levels) != 2:
        raise ConfigError("stored refill levels are unreadable")
    check_refill_levels(*levels)
    return float(levels[0]), float(levels[1])


def parse_device_config(data, zone_names, default_low, default_high):
    """GET /devices/{id}/config body -> {"version": str, "zones": {"1": [low, high], ...},
    "refill": [start, stop] | None}.

    low/high null = the Pi's own default (Settings.dry_pct / wet_pct); the effective pair must
    pass check_pair. Zones the Pi does not have are ignored (listed in "ignored"); zones the
    cloud does not list keep the built-in defaults. No "refill" (older backend) = None: the current
    refill levels stay. Raises ConfigError for anything else."""
    if not isinstance(data, dict):
        raise ConfigError("reply is not a JSON object")
    version = data.get("version")
    if not isinstance(version, str) or not version.strip() or len(version) > 64:
        raise ConfigError("missing or bad version")
    zones = data.get("zones")
    if not isinstance(zones, list):
        raise ConfigError("zones is not a list")
    out, ignored = {}, []
    for entry in zones:
        if not isinstance(entry, dict):
            raise ConfigError("zone entry is not an object")
        zid = entry.get("zone_id")
        if isinstance(zid, bool) or not isinstance(zid, int):
            raise ConfigError(f"bad zone_id {zid!r}")
        name = str(zid)
        if name in out:
            raise ConfigError(f"zone {name} listed twice")
        low = default_low if entry.get("low") is None else entry.get("low")
        high = default_high if entry.get("high") is None else entry.get("high")
        check_pair(name, low, high)
        if name not in zone_names:
            ignored.append(name)
            continue
        out[name] = [float(low), float(high)]
    refill = data.get("refill")
    if refill is not None:
        if not isinstance(refill, dict):
            raise ConfigError("refill is not an object")
        start, stop = refill.get("start_pct"), refill.get("stop_pct")
        check_refill_levels(start, stop)
        refill = [float(start), float(stop)]
    return {"version": version.strip(), "zones": out, "refill": refill, "ignored": ignored}


class ConfigPoller:
    """Reads the watering thresholds and refill levels. Acts only when the cloud's content-hash version changes.
    Never blocks watering: on any failure the controller keeps the values it has (last good
    config from SQLite, else the built-in defaults)."""

    def __init__(self, client, storage, controller):
        self.client = client
        self.storage = storage
        self.controller = controller
        stored = storage.get_setting(CONFIG_KEY, None)
        self.version = stored.get("version") if isinstance(stored, dict) else None
        try:
            stored_refill_levels(stored)
            if self.version is not None and "refill" not in stored:
                self.version = None    # stored by older edge code, which skipped the refill levels: read it again
        except ConfigError:
            self.version = None        # damaged: take the cloud's copy again
        self.rejected_version = None
        self._last_reject = None       # (version, reason): log a repeated rejection only once
        self.link = LinkLog("Cloud config polls")

    def poll_once(self):
        """Returns "accepted" | "unchanged" | "rejected" | "unreachable"."""
        reply = self.client.get_config()
        if not reply["success"]:
            self.link.failed(f"{reason_of(reply)} - keeping the current thresholds")
            return "unreachable"
        self.link.ok()
        data = reply["data"]
        version = data.get("version") if isinstance(data, dict) else None
        if version is not None and version in (self.version, self.rejected_version):
            return "unchanged"
        s = self.controller.s
        try:
            cfg = parse_device_config(data, set(self.controller.zones), s.dry_pct, s.wet_pct)
        except ConfigError as error:
            self.rejected_version = version
            if self._last_reject == (version, str(error)):
                return "rejected"
            self._last_reject = (version, str(error))
            self.storage.log_event("warning", f"Cloud config {version or '?'} rejected: {error} - "
                                              f"keeping {self.controller.thresholds_desc()}, "
                                              f"refill {self.controller.refill_desc()}")
            log.warning("Cloud config %s rejected: %s", version, error)
            return "rejected"
        before, refill_before = self.controller.thresholds_desc(), self.controller.refill_desc()
        # No levels in this config: keep the ones in use, also after a restart.
        levels = cfg["refill"] or self.controller.refill_levels
        self.storage.set_setting(CONFIG_KEY, {"version": cfg["version"], "zones": cfg["zones"],
                                              "refill": list(levels) if levels else None})
        self.controller.apply_thresholds(cfg["zones"], cfg["version"])
        if cfg["refill"]:
            self.controller.apply_refill_levels(*cfg["refill"])
        self.version, self.rejected_version, self._last_reject = cfg["version"], None, None
        extra = f" (zones not on this Pi ignored: {', '.join(cfg['ignored'])})" if cfg["ignored"] else ""
        self.storage.log_event("info", f"Cloud config {cfg['version']} accepted: thresholds {before} -> "
                                       f"{self.controller.thresholds_desc()}; refill {refill_before} -> "
                                       f"{self.controller.refill_desc()}{extra}")
        return "accepted"


class CommandPoller:

    def __init__(self, client, storage, execute):
        """execute(command_dict) -> (result, detail). It may block (it waits for the control
        thread) - that blocks this poller thread, never the control thread."""
        self.client = client
        self.storage = storage
        self.execute = execute
        self.in_flight = set()
        self.link = LinkLog("Command polls")
        self.ack_link = LinkLog("Command ACKs")
        self.unacked = set()           # ids whose ACK failed and is re-sent while the cloud lists them

    def poll_once(self):
        """One GET + execute/ACK of everything it returned. Returns the number of commands seen."""
        reply = self.client.get_commands()
        if not reply["success"]:
            self.link.failed(reason_of(reply))
            return 0
        data = reply["data"]
        commands = data.get("commands") if isinstance(data, dict) else None
        if not isinstance(commands, list):
            self.link.failed("unexpected response (no command list)")
            return 0
        self.link.ok()
        self._forget_unlisted(commands)
        for command in commands:
            try:
                self._handle(command)
            except Exception as error:  # noqa: BLE001 - one bad command must not block the rest
                log.exception("Command handling failed (%r): %s", command, error)
        return len(commands)

    def _forget_unlisted(self, commands):
        """An ACK is re-sent only while the cloud lists its command. Once it is gone there is nothing
        left to retry, so end the ACK outage here instead of leaving it open until the next command."""
        gone = self.unacked - {c.get("id") for c in commands if isinstance(c, dict)}
        self.unacked -= gone
        if gone and not self.unacked:
            self.ack_link.ok(f"no longer re-sent (command {', '.join(sorted(map(str, gone)))} not listed any more: "
                             f"expired, or an ACK did arrive)")

    def _handle(self, command):
        if not isinstance(command, dict) or command.get("id") is None or not command.get("type"):
            log.warning("Ignoring malformed command: %r", command)
            return
        cid, ctype = command["id"], command["type"]
        if cid in self.in_flight:
            return
        known = self.storage.get_command(cid)
        if known is None:
            self.storage.begin_command(cid, ctype)       # remembered BEFORE it runs
            self.in_flight.add(cid)
            try:
                result, detail = self.execute(command)
            except Exception as error:  # noqa: BLE001
                log.exception("Command %s (%s) crashed", cid, ctype)
                result, detail = "failed", f"edge error: {error}"
            finally:
                self.in_flight.discard(cid)
            if result not in ACK_RESULTS:
                result = "failed"
            self.storage.finish_command(cid, result, detail)
            self.storage.log_event("info" if result == "done" else "warning",
                                   f"Cloud command {cid} {ctype}: {result} - {detail}")
        elif known["result"] is None:
            # Started earlier but no result was stored: the Pi died mid-command. Never run it again.
            result, detail = "failed", "edge restarted before the command finished; not re-executed"
            self.storage.finish_command(cid, result, detail)
        elif known["acked"]:
            return                                       # cloud still lists it (race): already confirmed
        else:
            result, detail = known["result"], known["detail"] or ""
        self._ack(cid, result, detail)

    def _ack(self, cid, result, detail):
        reply = self.client.ack_command(cid, result, detail)
        if reply["success"]:
            self.unacked.discard(cid)
            self.ack_link.ok()
            self.storage.mark_command_acked(cid)
        elif reply["status_code"] in (404, 409):
            # Unknown / other device / the cloud already holds a different result: nothing more
            # we can say, so stop re-sending.
            self.unacked.discard(cid)
            self.ack_link.ok()
            log.warning("Command %s ACK refused (HTTP %s)", cid, reply["status_code"])
            self.storage.mark_command_acked(cid)
        else:
            self.unacked.add(cid)
            self.ack_link.failed(f"command {cid}: {reason_of(reply)} - re-sent on every poll")


class TelemetryUploader:

    MAX_BATCH = 500

    def __init__(self, client, storage):
        self.client = client
        self.storage = storage
        self.limit = self.MAX_BATCH     # shrinks on 422 to isolate a record the cloud cannot parse
        self._uuid = storage.edge_uuid()
        self.link = LinkLog("Telemetry uploads")

    def record_id(self, row_id):
        return f"{self._uuid}-{row_id}"

    def upload_once(self):
        """Send up to `limit` pending records. Returns how many rows were settled (0 = none/failed)."""
        rows = self.storage.get_pending_records(self.limit)
        if not rows:
            return 0
        by_id, records = {}, []
        for row in rows:
            rid = self.record_id(row["id"])
            by_id[rid] = row["id"]
            records.append({"id": rid, "kind": row["kind"], "at": row["at"], **row["data"]})

        reply = self.client.post_telemetry_batch(records)
        if reply["success"]:
            self.link.ok()
            data = reply["data"] if isinstance(reply["data"], dict) else {}
            bad = {}
            for item in data.get("rejected") or []:
                if isinstance(item, dict) and item.get("id") in by_id:
                    bad[by_id[item["id"]]] = item.get("error", "")
            for row_id, error in bad.items():
                log.warning("Cloud rejected record %s: %s", self.record_id(row_id), error)
                self.storage.log_event("warning", f"Cloud rejected telemetry record {row_id}: {error}"[:300],
                                       upload=False)      # no feedback loop through the outbox
            # Only now (HTTP 200) are the rows settled. Rejected ones are done too: resending a
            # record the cloud can never use would loop forever.
            self.storage.mark_records([r for r in by_id.values() if r not in bad], 1)
            self.storage.mark_records(bad, 2)
            self.limit = self.MAX_BATCH
            return len(rows)

        if reply["status_code"] == 422:
            if len(rows) == 1:
                log.error("Cloud cannot parse record %s (422) - dropping it: %r", records[0]["id"], records[0])
                self.storage.mark_records([rows[0]["id"]], 2)
                self.limit = self.MAX_BATCH
                self.link.ok()                           # the cloud answers; only this record was bad
                return 1
            self.limit = max(1, len(rows) // 2)          # bisect: isolate the bad record over the next cycles
        more = "+" if len(rows) >= self.MAX_BATCH else ""
        self.link.failed(f"{reason_of(reply)} - {len(rows)}{more} records stay queued")
        return 0


def start_cloud_threads(controller, client=None, command_interval=5.0, upload_interval=5.0,
                        config_interval=60.0):
    """Start the command poller, telemetry uploader and config poller threads (they stop with
    controller.stop()). The config is read once at start, then every config_interval s."""
    from edge.api_client import APIClient
    client = client or APIClient()
    poller = CommandPoller(client, controller.storage, controller.submit_command)
    uploader = TelemetryUploader(client, controller.storage)
    config = ConfigPoller(client, controller.storage, controller)

    def loop(link, fn, interval, first_now=False):
        wait = 0.0 if first_now else interval
        while not controller._stop.wait(wait):
            wait = interval
            try:
                fn()
            except Exception as error:  # noqa: BLE001 - never kill the thread
                link.failed(f"{type(error).__name__}: {error}")

    def drain():
        while uploader.upload_once() >= uploader.MAX_BATCH:
            pass                                          # backlog: keep going until it fits one batch
        uploader.storage.prune_outbox()

    for name, link, fn, every, now in (
            ("commands", poller.link, poller.poll_once, command_interval, False),
            ("telemetry", uploader.link, drain, upload_interval, False),
            ("config", config.link, config.poll_once, config_interval, True)):
        threading.Thread(target=loop, args=(link, fn, every, now), name=name, daemon=True).start()
    return poller, uploader, config
