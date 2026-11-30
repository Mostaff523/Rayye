
import sqlite3
import json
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

    def log_event(self, severity, message):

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
