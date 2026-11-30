"""Pi side of the cloud API v0.4 (docs/ARCHITECTURE.md "Cloud API v0.4").

    CommandPoller     GET  /devices/{id}/commands          every 5 s
                      POST /devices/{id}/commands/{cid}/ack
    TelemetryUploader POST /devices/{id}/telemetry/batch   every ~10 s

Both run on their own threads (start_cloud_threads): a slow HTTP call must never delay the
1 s Mega keep-alive. They never touch hardware: a command is handed to the Controller
(Controller.submit_command), which executes it on the control thread, interlocks and all.

Exactly-once execution: the command id is written to the edge SQLite BEFORE it runs. A command
that comes back un-ACKed is only re-ACKed with the stored result. A command found in the DB
without a result (the Pi restarted mid-command) is ACKed "failed" and never run again.
"""

import logging
import threading

log = logging.getLogger("rayye.cloud")

ACK_RESULTS = ("done", "rejected", "failed")


class CommandPoller:

    def __init__(self, client, storage, execute):
        """execute(command_dict) -> (result, detail). It may block (it waits for the control
        thread) - that blocks this poller thread, never the control thread."""
        self.client = client
        self.storage = storage
        self.execute = execute
        self.in_flight = set()

    def poll_once(self):
        """One GET + execute/ACK of everything it returned. Returns the number of commands seen."""
        reply = self.client.get_commands()
        if not reply["success"]:
            log.debug("Command poll failed: %s", reply["error"] or reply["status_code"])
            return 0
        data = reply["data"]
        commands = data.get("commands") if isinstance(data, dict) else None
        if not isinstance(commands, list):
            log.warning("Command poll: unexpected response")
            return 0
        for command in commands:
            try:
                self._handle(command)
            except Exception as error:  # noqa: BLE001 - one bad command must not block the rest
                log.exception("Command handling failed (%r): %s", command, error)
        return len(commands)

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
            self.storage.mark_command_acked(cid)
        elif reply["status_code"] in (404, 409):
            # Unknown / other device / the cloud already holds a different result: nothing more
            # we can say, so stop re-sending.
            log.warning("Command %s ACK refused (HTTP %s)", cid, reply["status_code"])
            self.storage.mark_command_acked(cid)
        else:
            log.warning("Command %s ACK failed (%s) - will re-send on the next poll", cid,
                        reply["error"] or reply["status_code"])


class TelemetryUploader:

    MAX_BATCH = 500

    def __init__(self, client, storage):
        self.client = client
        self.storage = storage
        self.limit = self.MAX_BATCH     # shrinks on 422 to isolate a record the cloud cannot parse
        self._uuid = storage.edge_uuid()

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
                return 1
            self.limit = max(1, len(rows) // 2)          # bisect: isolate the bad record over the next cycles
        log.debug("Telemetry upload failed (%s) - %d records stay queued",
                  reply["error"] or reply["status_code"], len(rows))
        return 0


def start_cloud_threads(controller, client=None, command_interval=5.0, upload_interval=10.0):
    """Start the command poller and the telemetry uploader threads (they stop with controller.stop())."""
    from edge.api_client import APIClient
    client = client or APIClient()
    poller = CommandPoller(client, controller.storage, controller.submit_command)
    uploader = TelemetryUploader(client, controller.storage)

    def loop(name, fn, interval):
        while not controller._stop.wait(interval):
            try:
                fn()
            except Exception as error:  # noqa: BLE001 - never kill the thread
                log.warning("%s failed: %s", name, error)

    def drain():
        while uploader.upload_once() >= uploader.MAX_BATCH:
            pass                                          # backlog: keep going until it fits one batch
        uploader.storage.prune_outbox()

    for name, fn, every in (("commands", poller.poll_once, command_interval),
                            ("telemetry", drain, upload_interval)):
        threading.Thread(target=loop, args=(name, fn, every), name=name, daemon=True).start()
    return poller, uploader
