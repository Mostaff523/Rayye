
import sqlite3
import json
import time
import uuid
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "edge.db"


class Storage:

    def __init__(self, db_path=DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(
            parents=True, exist_ok=True
        )
        self.initialize()

    @staticmethod
    def timestamp():
        return datetime.now(timezone.utc).isoformat()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(
            self.db_path, timeout=10
        )
        db.row_factory = sqlite3.Row

        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):

        with self.connect() as db:

            db.execute("PRAGMA journal_mode=WAL")

            db.executescript("""
                CREATE TABLE IF NOT EXISTS telemetry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    simulated INTEGER NOT NULL,
                    synced INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    message TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS heartbeat (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    online INTEGER NOT NULL,
                    status_code INTEGER
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                -- Records waiting for the cloud (telemetry batch upload).
                -- status: 0 = pending, 1 = uploaded (cloud answered 200), 2 = rejected by the cloud
                CREATE TABLE IF NOT EXISTS outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    data TEXT NOT NULL,
                    status INTEGER NOT NULL DEFAULT 0
                );

                -- Cloud commands this Pi has seen. result IS NULL = started but no result
                -- recorded (e.g. the Pi restarted mid-command): never execute it again.
                CREATE TABLE IF NOT EXISTS commands (
                    command_id TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    result TEXT,
                    detail TEXT,
                    acked INTEGER NOT NULL DEFAULT 0
                );
            """)

    def save_telemetry(
        self, device_id, payload, simulated=True
    ):
        with self.connect() as db:
            cursor = db.execute("""
                INSERT INTO telemetry
                (timestamp, device_id, payload, simulated)
                VALUES (?, ?, ?, ?)
            """, (
                self.timestamp(),
                device_id,
                json.dumps(payload),
                int(simulated)
            ))
            return cursor.lastrowid

    def get_pending_telemetry(self, limit=100):

        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM telemetry
                WHERE synced = 0
                ORDER BY id
                LIMIT ?
            """, (limit,)).fetchall()

            records = [dict(row) for row in rows]

            for record in records:
                record["payload"] = json.loads(
                    record["payload"]
                )

            return records

    def mark_synced(self, record_id):

        with self.connect() as db:
            db.execute("""
                UPDATE telemetry
                SET synced = 1
                WHERE id = ?
            """, (record_id,))

    def log_event(self, severity, message, alert=None, zone_id=None, upload=True):

        with self.connect() as db:
            db.execute("""
                INSERT INTO events
                (timestamp, severity, message)
                VALUES (?, ?, ?)
            """, (
                self.timestamp(),
                severity,
                message
            ))
        if not upload:
            return
        data = {
            "severity": severity if severity in ("info", "warning", "high", "critical") else "info",
            "message": (message or "-")[:500],
        }
        if alert:
            data["alert"] = alert
        if zone_id is not None:
            data["zone_id"] = zone_id
        self.enqueue_record("event", data)

    # ------------------------------------------------------------ cloud outbox
    def edge_uuid(self):
        """Random id of this edge DB, created once. Record ids are <uuid>-<outbox row id>,
        so a rebuilt DB (row ids restart at 1) never reuses an id the cloud has seen."""
        value = self.get_setting("edge_uuid", None)
        if not value:
            value = uuid.uuid4().hex
            self.set_setting("edge_uuid", value)
        return value

    def enqueue_record(self, kind, data, at=None):
        """Queue one record for the batch upload. `data` = the kind-specific fields."""
        with self.connect() as db:
            return db.execute(
                "INSERT INTO outbox (at, kind, data) VALUES (?, ?, ?)",
                (time.time() if at is None else at, kind, json.dumps(data))
            ).lastrowid

    def get_pending_records(self, limit=500):
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM outbox WHERE status = 0 ORDER BY id LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r, data=json.loads(r["data"])) for r in rows]

    def mark_records(self, row_ids, status):
        """status 1 = uploaded, 2 = rejected by the cloud (never resent)."""
        row_ids = list(row_ids)
        if not row_ids:
            return
        with self.connect() as db:
            db.executemany("UPDATE outbox SET status = ? WHERE id = ?",
                           [(status, i) for i in row_ids])

    def prune_outbox(self, keep_s=7 * 86400):
        with self.connect() as db:
            db.execute("DELETE FROM outbox WHERE status != 0 AND at < ?", (time.time() - keep_s,))

    # ------------------------------------------------------------ cloud commands
    def get_command(self, command_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM commands WHERE command_id = ?",
                             (str(command_id),)).fetchone()
        return dict(row) if row else None

    def begin_command(self, command_id, ctype):
        """Remember a command BEFORE running it. False if it was seen before."""
        with self.connect() as db:
            return db.execute(
                "INSERT OR IGNORE INTO commands (command_id, type, received_at) VALUES (?, ?, ?)",
                (str(command_id), ctype, self.timestamp())
            ).rowcount == 1

    def finish_command(self, command_id, result, detail):
        with self.connect() as db:
            db.execute("UPDATE commands SET result = ?, detail = ? WHERE command_id = ?",
                       (result, detail, str(command_id)))

    def mark_command_acked(self, command_id):
        with self.connect() as db:
            db.execute("UPDATE commands SET acked = 1 WHERE command_id = ?", (str(command_id),))

    def save_heartbeat(self, online, status_code=None):

        with self.connect() as db:
            db.execute("""
                INSERT INTO heartbeat
                (timestamp, online, status_code)
                VALUES (?, ?, ?)
            """, (
                self.timestamp(),
                int(online),
                status_code
            ))

    def set_setting(self, key, value):

        with self.connect() as db:
            db.execute("""
                INSERT INTO settings (key, value)
                VALUES (?, ?)
                ON CONFLICT(key)
                DO UPDATE SET value = excluded.value
            """, (key, json.dumps(value)))

    def get_setting(self, key, default=None):

        with self.connect() as db:
            row = db.execute("""
                SELECT value FROM settings
                WHERE key = ?
            """, (key,)).fetchone()

            return (
                json.loads(row["value"])
                if row else default
            )
