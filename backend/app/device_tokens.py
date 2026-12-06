"""Per-device tokens (docs/ARCHITECTURE.md, "Cloud API v0.4" -> "Auth").

Each device_id has at most one active token. Only a SHA-256 hash is stored: the tokens are 256-bit random
values, so a fast hash is enough (no password-style KDF needed) and the plain token never touches the DB.
Tokens are issued by backend/tools/issue_device_token.py, which writes the token to a file once.

Stdlib only, no FastAPI import: the issuing tool uses this module directly against the SQLite file.
"""
import hashlib
import secrets
import time

PREFIX = 'rdt_'                 # "Rayye device token": easy to spot in a file, never sent anywhere else
LAST_USED_EVERY_S = 60          # write last_used_at at most once a minute per device

DDL = '''
CREATE TABLE IF NOT EXISTS device_tokens(
    device_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_used_at REAL,
    revoked_at REAL
);
'''


def init_table(db):
    db.executescript(DDL)


def new_token():
    return PREFIX + secrets.token_urlsafe(32)


def hash_token(token):
    return 'sha256:' + hashlib.sha256(token.encode('utf-8')).hexdigest()


def looks_like_device_token(candidate):
    return isinstance(candidate, str) and candidate.startswith(PREFIX) and 20 <= len(candidate) <= 128


def lookup(db, candidate, now=None):
    """device_id for an active per-device token, else None. Updates last_used_at (throttled)."""
    if not looks_like_device_token(candidate):
        return None
    row = db.execute('SELECT device_id, token_hash, last_used_at FROM device_tokens WHERE token_hash=? AND revoked_at IS NULL',
                     (hash_token(candidate),)).fetchone()
    if row is None:
        return None
    now = time.time() if now is None else now
    if row['last_used_at'] is None or now - row['last_used_at'] >= LAST_USED_EVERY_S:
        db.execute('UPDATE device_tokens SET last_used_at=? WHERE device_id=?', (now, row['device_id']))
    return row['device_id']


def issue(db, device_id, rotate=False, now=None):
    """Store the hash of a new token for device_id and return the plain token (caller writes it to a file).
    Raises ValueError if the device is unknown, or already has an active token and rotate is False."""
    now = time.time() if now is None else now
    if not db.execute('SELECT 1 FROM devices WHERE id=?', (device_id,)).fetchone():
        raise ValueError(f'device {device_id!r} is not registered (POST /devices first)')
    current = db.execute('SELECT revoked_at FROM device_tokens WHERE device_id=?', (device_id,)).fetchone()
    if current is not None and current['revoked_at'] is None and not rotate:
        raise ValueError(f'device {device_id!r} already has an active token (use --rotate to replace it)')
    token = new_token()
    db.execute('INSERT INTO device_tokens(device_id,token_hash,created_at,last_used_at,revoked_at) VALUES(?,?,?,NULL,NULL) '
               'ON CONFLICT(device_id) DO UPDATE SET token_hash=excluded.token_hash, created_at=excluded.created_at, '
               'last_used_at=NULL, revoked_at=NULL', (device_id, hash_token(token), now))
    return token


def revoke(db, device_id, now=None):
    now = time.time() if now is None else now
    return db.execute('UPDATE device_tokens SET revoked_at=? WHERE device_id=? AND revoked_at IS NULL',
                      (now, device_id)).rowcount > 0


def listing(db):
    """No hashes, no tokens: just who has one and when it was used."""
    return [dict(r) for r in db.execute('SELECT device_id, created_at, last_used_at, revoked_at FROM device_tokens ORDER BY device_id')]
